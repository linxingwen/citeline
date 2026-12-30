"""Regression tests for P0/P1/P2 AV, TTS seed retry, renderer memory, and OTIO fixes."""

from __future__ import annotations

import json
import logging
from collections import OrderedDict
from pathlib import Path
from unittest.mock import patch

import numpy as np
import pytest

from citeline.audio.tts_backend import (
    TTSBackendConfig,
    build_tts_cli_command,
    resolve_tts_backend_config,
)
from citeline.commentary.audio import (
    _assemble_tts_track,
    _synth_speaker_batch,
    apply_editorial_micro_sfx,
    write_wav_mono,
)
from citeline.commentary.renderer import (
    _MAX_CARD_CACHE_ITEMS,
    _MAX_FULLBLEED_STATIC_CACHE_ITEMS,
    _lru_get,
    _lru_put,
)


def test_tts_backend_config_and_cli_seed_passthrough(tmp_path: Path) -> None:
    cfg_default = resolve_tts_backend_config(engine="qwen3_tts", tts_ref_wav="ref.wav")
    assert cfg_default.seed is None
    cmd_default = build_tts_cli_command(
        cfg_default,
        text_file=tmp_path / "in.txt",
        out_wav=tmp_path / "out.wav",
        out_tl=tmp_path / "tl.json",
    )
    assert "--seed" not in cmd_default

    cfg_seeded = resolve_tts_backend_config(engine="qwen3_tts", tts_ref_wav="ref.wav", seed=1051)
    assert isinstance(cfg_seeded, TTSBackendConfig)
    assert cfg_seeded.seed == 1051
    cmd_seeded = build_tts_cli_command(
        cfg_seeded,
        text_file=tmp_path / "in.txt",
        out_wav=tmp_path / "out.wav",
        out_tl=tmp_path / "tl.json",
    )
    idx = cmd_seeded.index("--seed")
    assert cmd_seeded[idx + 1] == "1051"


def test_synth_speaker_batch_passes_swapped_seed_and_engine_to_dropout(tmp_path: Path) -> None:
    audio_dir = tmp_path / "audio"
    cache_dir = tmp_path / "cache"
    audio_dir.mkdir()
    cache_dir.mkdir()
    ref_wav = tmp_path / "ref.wav"
    sr = 24000
    write_wav_mono(ref_wav, sr, np.zeros(sr // 2, dtype=np.float32))

    seen_seeds: list[str | None] = []
    seen_engines: list[str] = []

    def fake_run(cmd: list[str], stdout=None, stderr=None, check: bool = False):
        seed_val = cmd[cmd.index("--seed") + 1] if "--seed" in cmd else None
        seen_seeds.append(seed_val)
        out_wav = Path(cmd[cmd.index("--out") + 1])
        out_tl = Path(cmd[cmd.index("--timeline") + 1])
        # Build a clean 2.0s sine wave
        t = np.arange(int(sr * 2.0), dtype=np.float32) / sr
        tone = 0.25 * np.sin(2.0 * np.pi * 220.0 * t)
        write_wav_mono(out_wav, sr, tone)
        out_tl.write_text(json.dumps([{"start": 0.0, "end": 2.0}]), encoding="utf-8")

        class _Proc:
            returncode = 0

        return _Proc()

    call_n = {"count": 0}

    def fake_dropout(wav_or_pcm, spoken_text, *, engine="omnivoice", **kwargs):
        seen_engines.append(engine)
        call_n["count"] += 1
        # First take has blocking dead air so retry triggers once with swapped seed
        if call_n["count"] == 1:
            return {"flagged": True, "max_dead_air_sec": 0.80, "reason": "dead_air"}
        return {"flagged": False, "max_dead_air_sec": 0.05, "reason": "ok"}

    items = [
        {
            "id": "S001",
            "speaker": "shenqing",
            "display": "这是一句用于测试换种子重试机制的中文句子。",
            "pron": "这是一句用于测试换种子重试机制的中文句子。",
        }
    ]
    host_cfg = {
        "tts_engine": "qwen3_tts",
        "ref_wav": str(ref_wav),
        "speed": 1.0,
        "pause_ms": 200,
        "seed": 42,
    }

    with (
        patch("citeline.commentary.audio.subprocess.run", side_effect=fake_run),
        patch("citeline.produce.audio_audit.detect_audio_dropout", side_effect=fake_dropout),
    ):
        out_map, _anoms = _synth_speaker_batch(
            "shenqing",
            items,
            host_cfg=host_cfg,
            audio_dir=audio_dir,
            cache_dir=cache_dir,
            omnivoice_python="",
            omnivoice_tts="",
            allow_retry=True,
            max_retries=1,
        )

    assert seen_seeds == ["42", "1051"]
    assert all(e == "qwen3_tts" for e in seen_engines)
    assert out_map["S001"]["selected_seed" if "selected_seed" in out_map["S001"] else "seed"] == 1051
    assert out_map["S001"]["engine"] == "qwen3_tts"


def test_apply_editorial_micro_sfx_mono_and_tanh_soft_limit() -> None:
    sr = 24000
    # Stereo (N, 2) input normalized to mono
    stereo = np.full((sr // 2, 2), 0.96, dtype=np.float32)
    mixed, applied = apply_editorial_micro_sfx(
        stereo,
        sr,
        [{"time_sec": 0.05, "kind": "data_pop"}],
        enabled=True,
        gain_db=-20.0,
    )
    assert mixed.ndim == 1
    assert mixed.shape[0] == sr // 2
    assert applied == 1
    # Soft-limited smoothly strictly below 1.0 (not hard-clipped to exactly 1.0)
    assert float(np.max(np.abs(mixed))) < 1.0
    assert float(np.max(np.abs(mixed))) > 0.90

    # Channel-first (2, N) input normalized to mono
    ch_first = np.full((2, sr // 4), 0.1, dtype=np.float32)
    mixed_cf, applied_cf = apply_editorial_micro_sfx(
        ch_first,
        sr,
        [{"time_sec": 0.02, "kind": "highlight"}],
        enabled=True,
    )
    assert mixed_cf.ndim == 1
    assert mixed_cf.shape[0] == sr // 4
    assert applied_cf == 1

    # Invalid 3D array rejected explicitly
    with pytest.raises(ValueError, match="1D mono audio"):
        apply_editorial_micro_sfx(
            np.zeros((2, 2, 100), dtype=np.float32),
            sr,
            [{"time_sec": 0.0, "kind": "data_pop"}],
            enabled=True,
        )


def test_assemble_tts_track_logs_warnings_on_loudnorm_and_audit_write_errors(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    sr = 24000
    items = [
        {
            "id": "S001",
            "turn_idx": 1,
            "para_idx": 0,
            "speaker": "shenqing",
            "speaker_cn": "沈清",
            "display": "测试警告日志输出。",
            "pron": "测试警告日志输出。",
            "citations": [],
        }
    ]
    wav_map = {
        "S001": {
            "sr": sr,
            "wave": np.zeros(sr // 2, dtype=np.float32),
            "engine": "qwen3_tts",
            "selfheal": {"auto_retried": False, "retry_count": 0, "attempts": []},
        }
    }
    aud_cfg = {
        "intro_pad_sec": 0.0,
        "pause_sentence_sec": 0.1,
        "pause_intra_sentence_sec": 0.05,
        "pause_speaker_switch_sec": 0.1,
        "pause_paragraph_sec": 0.1,
        "min_cps_guard": 2.1,
        "max_cps_guard": 8.5,
    }
    vo_full = tmp_path / "vo_full.wav"
    orig_write_text = Path.write_text

    def failing_write_text(self: Path, *args, **kwargs):
        if self.name == "audio_audit.json":
            raise OSError("disk full")
        return orig_write_text(self, *args, **kwargs)

    with (
        caplog.at_level(logging.WARNING, logger="citeline.commentary.audio"),
        patch("citeline.produce.audio_sfx.normalize_wav_loudness", side_effect=RuntimeError("ffmpeg failed")),
        patch.object(Path, "write_text", failing_write_text),
    ):
        _assemble_tts_track(
            items=items,
            wav_map=wav_map,
            out_dir=tmp_path,
            vo_full_path=vo_full,
            aud_cfg=aud_cfg,
            max_clause_len=29,
            enable_asr_audit=False,
            asr_auditor=None,
            asr_model_size="base",
            sfx_enabled=False,
            sfx_gain_db=-22.0,
            sfx_kinds_cfg=None,
            explicit_sfx_events=None,
            max_resynth_retries=0,
        )

    assert "EBU R128 loudness normalization failed" in caplog.text
    assert "Failed to write audio_audit.json" in caplog.text


def test_renderer_bounded_lru_and_streaming_motion_reader() -> None:
    cache: OrderedDict[str, int] = OrderedDict()
    _lru_put(cache, "a", 1, 2)
    _lru_put(cache, "b", 2, 2)
    assert _lru_get(cache, "a") == 1  # promotes "a"
    _lru_put(cache, "c", 3, 2)  # evicts "b"
    assert list(cache.keys()) == ["a", "c"]
    assert _lru_get(cache, "b") is None

    assert _MAX_CARD_CACHE_ITEMS > 0
    assert _MAX_FULLBLEED_STATIC_CACHE_ITEMS > 0

    renderer_src = Path(__file__).resolve().parents[1] / "src/citeline/commentary/renderer.py"
    src_text = renderer_src.read_text(encoding="utf-8")
    assert "_get_motion_frames" not in src_text
    assert "motion_cache" not in src_text
    assert "_ensure_studio_clip_reader" in src_text


def test_otio_bridge_no_undrained_stderr_pipe() -> None:
    otio_src = Path(__file__).resolve().parents[1] / "src/citeline/commentary/otio_bridge.py"
    src_text = otio_src.read_text(encoding="utf-8")
    assert "stderr=subprocess.PIPE" not in src_text
