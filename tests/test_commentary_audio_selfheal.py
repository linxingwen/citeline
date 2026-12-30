from __future__ import annotations

import json
import sys
from pathlib import Path

import numpy as np
import pytest

import citeline.commentary.audio as ca_mod
from citeline.commentary.audio import (
    DEAD_AIR_BLOCKING_SEC,
    DEFAULT_MAX_RESYNTH_RETRIES,
    MICRO_SFX_MAX_DB,
    MICRO_SFX_MIN_DB,
    RESYNTH_SEED_STRIDE,
    _resynth_score,
    _resynth_seed,
    _synth_speaker_batch,
    apply_editorial_micro_sfx,
    derive_micro_sfx_events,
    load_commentary_profile,
    produce_commentary_audio,
    synthesize_editorial_micro_sfx,
)


def _tone_with_gap(gap_sec: float, *, sr: int = 24000, flank_sec: float = 0.8) -> np.ndarray:
    t = np.linspace(0.0, flank_sec, int(round(sr * flank_sec)), endpoint=False, dtype=np.float32)
    tone = 0.25 * np.sin(2.0 * np.pi * 220.0 * t).astype(np.float32)
    if gap_sec <= 0.0:
        return np.concatenate([tone, tone])
    gap = np.zeros(int(round(sr * gap_sec)), dtype=np.float32)
    return np.concatenate([tone, gap, tone])


def _noop_loudness(*args, **kwargs):
    return {
        "integrated_lufs": -16.0,
        "lra_lu": 2.0,
        "true_peak_dbfs": -1.4,
        "target_lufs": -16.0,
        "within_1lu": True,
    }


def test_default_profile_micro_sfx_on_zero_bgm_and_retry_budget() -> None:
    prof = load_commentary_profile(Path("__nonexistent_profile__.yaml"))
    aud = prof["audio"]
    assert aud["micro_sfx_enabled"] is True
    assert aud["bgm_enabled"] is False
    assert aud["max_resynth_retries"] == DEFAULT_MAX_RESYNTH_RETRIES == 2
    assert MICRO_SFX_MIN_DB <= float(aud["micro_sfx_gain_db"]) <= MICRO_SFX_MAX_DB


def test_dead_air_selfheal_swaps_seed_picks_best_and_caps_at_max_retries(tmp_path: Path, monkeypatch) -> None:
    # Seed 42 -> 0.85s (blocking), seed 1051 -> 0.62s (blocking, better), seed 2060 -> 0.90s (worse)
    seen_seeds: list[int] = []
    gap_by_seed = {
        42: 0.85,
        _resynth_seed(42, 1): 0.62,
        _resynth_seed(42, 2): 0.90,
        _resynth_seed(42, 3): 0.0,  # must never be called because max_resynth_retries=2
    }

    def _fake_qwen_run(cmd, stdout=None, stderr=None, check=False):
        raise AssertionError("subprocess should not run when mock writes directly")

    def _fake_read_wav(path: Path):
        return 24000, _tone_with_gap(gap_by_seed[seen_seeds[-1]])

    import subprocess

    def _fake_subproc(cmd, stdout=None, stderr=None, check=False):
        # Capture batch timeline + cache seed by inspecting retry batch tags
        tl_path = Path(cmd[cmd.index("--timeline") + 1])
        wav_path = Path(cmd[cmd.index("--out") + 1])
        if "_retry_1" in wav_path.name:
            seed = _resynth_seed(42, 1)
        elif "_retry_2" in wav_path.name:
            seed = _resynth_seed(42, 2)
        else:
            seed = 42
        seen_seeds.append(seed)
        sig = _tone_with_gap(gap_by_seed[seed])
        ca_mod.write_wav_mono(wav_path, 24000, sig)
        tl_path.write_text(json.dumps([{"start": 0.0, "end": len(sig) / 24000.0}]), encoding="utf-8")

        class _R:
            returncode = 0

        return _R()

    monkeypatch.setattr(subprocess, "run", _fake_subproc)
    items = [{"id": "S001", "display": "这是一句触发硬断拍自愈的测试句。", "pron": "这是一句触发硬断拍自愈的测试句。"}]
    out_map, anoms = _synth_speaker_batch(
        "shenqing",
        items,
        host_cfg={"voice": "test", "seed": 42, "speed": 1.0, "pause_ms": 160, "target_rms_db": -18.0},
        audio_dir=tmp_path,
        cache_dir=tmp_path / "cache",
        omnivoice_python=sys.executable,
        omnivoice_tts="mock.py",
        max_resynth_retries=2,
        dead_air_retry_sec=DEAD_AIR_BLOCKING_SEC,
    )

    assert seen_seeds == [42, 42 + RESYNTH_SEED_STRIDE, 42 + 2 * RESYNTH_SEED_STRIDE]
    assert len(anoms) == 1
    anom = anoms[0]
    assert anom["auto_retried"] is True
    assert anom["retry_count"] == 2
    assert anom["selected_attempt"] == 1
    assert anom["selected_seed"] == _resynth_seed(42, 1)
    assert anom["exhausted"] is True

    sh = out_map["S001"]["selfheal"]
    assert sh["auto_retried"] is True
    assert sh["retry_count"] == 2
    assert sh["selected_attempt"] == 1
    assert sh["selected_seed"] == _resynth_seed(42, 1)
    assert sh["exhausted"] is True
    assert 0.58 <= out_map["S001"]["max_dead_air_sec"] <= 0.68
    assert [a["selected"] for a in sh["attempts"]] == [False, True, False]


def test_dead_air_selfheal_stops_early_when_clean_take_found(tmp_path: Path, monkeypatch) -> None:
    import subprocess

    calls = {"n": 0}

    def _fake_subproc(cmd, stdout=None, stderr=None, check=False):
        calls["n"] += 1
        tl_path = Path(cmd[cmd.index("--timeline") + 1])
        wav_path = Path(cmd[cmd.index("--out") + 1])
        # Initial take has 0.70s hard break; retry 1 is clean (0.0s, natural ~5.3 cps)
        gap = 0.70 if calls["n"] == 1 else 0.0
        sig = _tone_with_gap(gap, flank_sec=1.6)
        ca_mod.write_wav_mono(wav_path, 24000, sig)
        tl_path.write_text(json.dumps([{"start": 0.0, "end": len(sig) / 24000.0}]), encoding="utf-8")

        class _R:
            returncode = 0

        return _R()

    monkeypatch.setattr(subprocess, "run", _fake_subproc)
    items = [{"id": "S001", "display": "这是一句一次重试就恢复正常的测试句。", "pron": "这是一句一次重试就恢复正常的测试句。"}]
    out_map, anoms = _synth_speaker_batch(
        "xiaoxia",
        items,
        host_cfg={"voice": "test", "seed": 7, "speed": 1.0, "pause_ms": 160, "target_rms_db": -18.0},
        audio_dir=tmp_path,
        cache_dir=tmp_path / "cache",
        omnivoice_python=sys.executable,
        omnivoice_tts="mock.py",
        max_resynth_retries=2,
        dead_air_retry_sec=DEAD_AIR_BLOCKING_SEC,
    )
    assert calls["n"] == 2
    sh = out_map["S001"]["selfheal"]
    assert sh["auto_retried"] is True
    assert sh["retry_count"] == 1
    assert sh["selected_attempt"] == 1
    assert sh["selected_seed"] == _resynth_seed(7, 1)
    assert sh["exhausted"] is False
    assert out_map["S001"]["max_dead_air_sec"] < DEAD_AIR_BLOCKING_SEC
    assert anoms[0]["auto_retried"] is True
    assert anoms[0]["retry_count"] == 1


def test_resynth_score_ranks_clean_over_blocking_and_smaller_gap() -> None:
    pron = "这是一句用于排序评分比较的标准测试句子。"
    clean = {"max_dead_air_sec": 0.12, "dur": 3.8, "cps": 4.7}
    bad_small = {"max_dead_air_sec": 0.60, "dur": 3.8, "cps": 4.7}
    bad_large = {"max_dead_air_sec": 0.92, "dur": 3.8, "cps": 4.7}
    assert _resynth_score(clean, pron) < _resynth_score(bad_small, pron) < _resynth_score(bad_large, pron)


def test_produce_commentary_audio_prosody_split_selfheal_and_records_meta(tmp_path: Path, monkeypatch) -> None:
    import citeline.produce.audio_sfx as sfx_mod
    import citeline.produce.subtitle_align as align_mod

    script_md = tmp_path / "script_final.md"
    script_md.write_text(
        "<!-- CHAPTER: 01 开场 -->\n"
        "**沈清**：这是一句需要检验句内劈词自愈闭环的测试台词。\n\n"
        "<!-- CARD: chart_01 -->\n"
        "**小夏**：这张图表用来验证默认微音效会自动混入。\n",
        encoding="utf-8",
    )
    out_dir = tmp_path / "audio"

    seen_calls: list[tuple[str, int, str]] = []

    def _fake_synth_batch(speaker, speaker_items, **kwargs):
        sr = 24000
        host_seed = int((kwargs.get("host_cfg") or {}).get("seed", 42))
        batch_tag = str(kwargs.get("batch_tag") or "")
        out = {}
        for it in speaker_items:
            seen_calls.append((it["id"], host_seed, batch_tag))
            wave = _tone_with_gap(0.0, sr=sr, flank_sec=1.0)
            out[it["id"]] = {
                "sr": sr,
                "wave": wave,
                "dur": len(wave) / sr,
                "cps": 4.6,
                "max_dead_air_sec": 0.0,
                "dropout": {"flagged": False, "max_dead_air_sec": 0.0, "reason": ""},
                "path": None,
                "cache_hit": False,
                "cache_key": "",
                "seed": host_seed,
                "attempt": 0,
                "selfheal": {
                    "auto_retried": False,
                    "retry_count": 0,
                    "max_resynth_retries": 2,
                    "selected_attempt": 0,
                    "selected_seed": host_seed,
                    "exhausted": False,
                    "attempts": [
                        {
                            "attempt": 0,
                            "seed": host_seed,
                            "phase": "synth",
                            "max_dead_air_sec": 0.0,
                            "cps": 4.6,
                            "blocking": False,
                            "selected": True,
                        }
                    ],
                },
            }
        return out, []

    align_calls = {"n": 0}

    def _fake_align(manifest, audio_path, **kwargs):
        align_calls["n"] += 1
        # First align reports blocking split (0.28s) on S001; retry 1 reduces it to 0.0s (clean)
        splits = (
            [{"tts_group": "S001", "speaker": "shenqing", "speaker_cn": "沈清", "snippet": "劈|词", "gap_sec": 0.28, "t": 0.8}]
            if align_calls["n"] == 1
            else []
        )
        return manifest, {"aligned": True, "backend": "mock", "prosody_splits": splits}

    monkeypatch.setattr(ca_mod, "_synth_speaker_batch", _fake_synth_batch)
    monkeypatch.setattr(align_mod, "align_manifest_subtitles", _fake_align)
    monkeypatch.setattr(sfx_mod, "measure_ebur128_loudness", _noop_loudness)

    res = produce_commentary_audio(
        script_md=script_md,
        out_dir=out_dir,
        omnivoice_python="fake_py",
        omnivoice_tts="fake_tts.py",
        run_whisper=True,
        preview_sec=0.0,
        skip_approval_check=True,
    )
    assert res["ok"] is True
    assert res["auto_retried"] is True
    assert res["retry_count"] == 1
    assert any(gid == "S001" and tag.startswith("prosody_retry_") for gid, _, tag in seen_calls)

    audit = json.loads((out_dir / "audio_audit.json").read_text(encoding="utf-8"))
    assert audit["auto_retried"] is True
    assert audit["retry_count"] == 1
    assert audit["max_resynth_retries"] == 2
    assert audit["selfheal_items"][0]["id"] == "S001"
    assert audit["selfheal_items"][0]["selected_attempt"] == 1

    manifest = json.loads((out_dir / "vo_manifest.json").read_text(encoding="utf-8"))
    assert manifest["auto_retried"] is True
    assert manifest["retry_count"] == 1
    assert manifest["selfheal"]["auto_retried"] is True
    assert manifest["selfheal"]["retry_count"] == 1
    # Micro-SFX ON by default at chapter/card anchors, strictly zero BGM
    assert manifest["micro_sfx"]["enabled"] is True
    assert manifest["micro_sfx"]["bgm_enabled"] is False
    assert MICRO_SFX_MIN_DB <= manifest["micro_sfx"]["gain_db"] <= MICRO_SFX_MAX_DB
    assert manifest["micro_sfx"]["applied_count"] >= 2


def test_micro_sfx_default_on_explicit_false_and_gain_clamping(tmp_path: Path, monkeypatch) -> None:
    import citeline.produce.audio_sfx as sfx_mod

    sr = 24000
    base = np.zeros(sr * 3, dtype=np.float32)
    events = derive_micro_sfx_events(
        [
            {"chapter_label": "01 开场", "card_id": ""},
            {"chapter_label": "01 开场", "card_id": "data_bar_01"},
            {"chapter_label": "01 开场", "card_id": "evidence_doc", "card_focus": True},
        ],
        [0.4, 3.0, 6.0],
    )
    assert [e["kind"] for e in events] == ["chapter_thump", "data_pop", "highlight"]

    # Default call (enabled omitted) -> ON
    mixed, cnt_default = apply_editorial_micro_sfx(base, sr, events[:1], gain_db=-2.0)
    assert cnt_default == 1
    assert float(np.max(np.abs(mixed))) <= (10.0 ** (MICRO_SFX_MAX_DB / 20.0)) + 1e-6

    # Too-quiet gain is clamped up to -24 dB
    quiet_cue = synthesize_editorial_micro_sfx("data_pop", sample_rate=sr, gain_db=-60.0)
    assert pytest.approx(float(np.max(np.abs(quiet_cue))), rel=1e-3) == 10.0 ** (MICRO_SFX_MIN_DB / 20.0)

    # Explicit enabled=False turns SFX off
    untouched, cnt_off = apply_editorial_micro_sfx(base, sr, events[:1], enabled=False)
    assert cnt_off == 0
    assert np.allclose(untouched, base)

    # End-to-end explicit micro_sfx_enabled=False overrides default True
    script_md = tmp_path / "script_sfx_off.md"
    script_md.write_text(
        "<!-- CHAPTER: 01 开场 -->\n"
        "**沈清**：关闭微音效的回归测试句子。\n",
        encoding="utf-8",
    )
    out_dir = tmp_path / "audio_off"

    def _fake_synth(speaker, speaker_items, **kwargs):
        return {it["id"]: {"sr": sr, "wave": _tone_with_gap(0.0, sr=sr, flank_sec=0.8)} for it in speaker_items}, []

    monkeypatch.setattr(ca_mod, "_synth_speaker_batch", _fake_synth)
    monkeypatch.setattr(sfx_mod, "measure_ebur128_loudness", _noop_loudness)

    produce_commentary_audio(
        script_md=script_md,
        out_dir=out_dir,
        omnivoice_python="fake_py",
        omnivoice_tts="fake_tts.py",
        run_whisper=False,
        preview_sec=0.0,
        skip_approval_check=True,
        micro_sfx_enabled=False,
    )
    manifest_off = json.loads((out_dir / "vo_manifest.json").read_text(encoding="utf-8"))
    assert manifest_off["micro_sfx"]["enabled"] is False
    assert manifest_off["micro_sfx"]["bgm_enabled"] is False
    assert manifest_off["micro_sfx"]["applied_count"] == 0
