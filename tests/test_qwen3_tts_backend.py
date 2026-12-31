"""Regression tests for Citeline v2.4 Qwen3-TTS-1.7B-Base backend & breath/tail preservation."""

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import patch

import numpy as np

from citeline.audio.qwen3_tts_cli import (
    compute_max_new_tokens,
    trim_natural_edges,
)
from citeline.audio.tts_backend import (
    build_tts_cli_command,
    make_tts_cache_key,
    resolve_tts_backend_config,
)
from citeline.produce.profiles import load_show_profile
from citeline.shared.audio_utils import compile_tts_spoken_text


def test_qwen3_tts_backend_resolve_and_build_command(tmp_path: Path):
    ref_wav = tmp_path / "xiaoxia_p1_ref.wav"
    blend_wav = tmp_path / "shenqing_serena_ref.wav"
    ref_wav.write_bytes(b"RIFF0000WAVE")
    blend_wav.write_bytes(b"RIFF0000WAVE")

    cfg = resolve_tts_backend_config(
        engine="qwen3_tts",
        tts_ref_wav=str(ref_wav),
        tts_ref_text="参考文本甲。",
        tts_blend_ref_wav=str(blend_wav),
        tts_blend_ref_text="参考文本乙。",
        tts_blend_weight=0.30,
        temperature=0.45,
        subtalker_temperature=0.40,
        pause_ms=300,
    )
    assert cfg.engine == "qwen3_tts"
    assert cfg.script_path.endswith("qwen3_tts_cli.py")
    assert cfg.blend_weight == 0.30
    assert cfg.temperature == 0.45

    cmd = build_tts_cli_command(
        cfg,
        text_file=tmp_path / "vo.txt",
        out_wav=tmp_path / "out.wav",
        out_tl=tmp_path / "tl.json",
    )
    assert "--ref-text" in cmd
    assert "参考文本甲。" in cmd
    assert "--blend-ref-wav" in cmd
    assert "--blend-weight" in cmd
    assert "0.300" in cmd
    assert "--pause-ms" in cmd
    assert "300" in cmd


def test_qwen3_tts_cache_key_namespacing_and_legacy_compat():
    legacy = make_tts_cache_key(
        engine="omnivoice",
        voice_or_ref="female_news_low",
        speed=0.84,
        spoken_text="测试句子。",
    )
    k_solo = make_tts_cache_key(
        engine="qwen3_tts",
        voice_or_ref="profiles/voices/xiaoxia_p1_ref.wav",
        speed=1.0,
        spoken_text="测试句子。",
        blend_weight=0.0,
        temperature=0.45,
    )
    k_blend = make_tts_cache_key(
        engine="qwen3_tts",
        voice_or_ref="profiles/voices/shenqing_serena_ref.wav",
        speed=1.0,
        spoken_text="测试句子。",
        blend_ref_wav="profiles/voices/xiaoxia_p1_ref.wav",
        blend_weight=0.30,
        temperature=0.45,
    )
    k_temp = make_tts_cache_key(
        engine="qwen3_tts",
        voice_or_ref="profiles/voices/xiaoxia_p1_ref.wav",
        speed=1.0,
        spoken_text="测试句子。",
        blend_weight=0.0,
        temperature=0.60,
    )
    k_sub = make_tts_cache_key(
        engine="qwen3_tts",
        voice_or_ref="profiles/voices/xiaoxia_p1_ref.wav",
        speed=1.0,
        spoken_text="测试句子。",
        blend_weight=0.0,
        temperature=0.45,
        subtalker_temperature=0.55,
    )
    k_reftxt = make_tts_cache_key(
        engine="qwen3_tts",
        voice_or_ref="profiles/voices/xiaoxia_p1_ref.wav",
        speed=1.0,
        spoken_text="测试句子。",
        blend_weight=0.0,
        temperature=0.45,
        ref_text="不同参考文本。",
    )
    assert len(legacy) == 16
    assert len({legacy, k_solo, k_blend, k_temp, k_sub, k_reftxt}) == 6


def test_compile_tts_spoken_text_qwen3_applies_dict_without_indextts_tags():
    out = compile_tts_spoken_text(
        "央行发布10年期国债，<引线|YIN3 XIAN4>简报。",
        engine="qwen3_tts",
        pronunciation_map={"央行": "阳行"},
    )
    assert "十年期" in out
    assert "阳行" in out
    assert "<" not in out and "|" not in out


def test_compute_max_new_tokens_and_relaxed_trim():
    assert compute_max_new_tokens("短句") == 128
    assert compute_max_new_tokens("长" * 200) == 512

    sr = 24000
    # 0.5s silence + 0.5s tone + 0.5s silence
    silence = np.zeros(sr // 2, dtype=np.float32)
    t = np.linspace(0, 0.5, sr // 2, endpoint=False, dtype=np.float32)
    tone = 0.2 * np.sin(2 * np.pi * 440.0 * t)
    wav = np.concatenate([silence, tone, silence])

    trimmed = trim_natural_edges(
        wav,
        sr,
        trim_thresh_db=-50.0,
        lead_pad_ms=70.0,
        tail_pad_ms=110.0,
        fade_ms=22.0,
    )
    expected_len = int(round(sr * (0.070 + 0.500 + 0.110)))
    assert abs(len(trimmed) - expected_len) <= int(sr * 0.025)
    # Smooth fade-in and fade-out prevent abrupt clicks
    assert abs(float(trimmed[0])) < 1e-4
    assert abs(float(trimmed[-1])) < 1e-4


def test_show_profile_accepts_qwen3_tts_fields(tmp_path: Path):
    prof_path = tmp_path / "brief.yaml"
    prof_path.write_text(
        json.dumps(
            {
                "profile_id": "test_q3",
                "tts_engine": "qwen3_tts",
                "tts_ref_wav": "profiles/voices/xiaoxia_p1_ref.wav",
                "tts_ref_text": "参考文本。",
                "tts_blend_weight": 0.3,
                "tts_temperature": 0.45,
                "tts_subtalker_temperature": 0.40,
                "tts_pause_ms": 300,
            }
        ),
        encoding="utf-8",
    )
    prof = load_show_profile(prof_path)
    assert prof.tts_engine == "qwen3_tts"
    assert prof.tts_pause_ms == 300
    assert prof.tts_blend_weight == 0.3


def test_commentary_does_not_require_omnivoice_when_hosts_use_qwen3_tts(tmp_path: Path):
    from citeline.commentary import audio as c_audio

    script = tmp_path / "script.md"
    script.write_text("**小夏**：测试句子一。\n\n**沈清**：测试句子二。\n", encoding="utf-8")

    fake_profile = {
        "hosts": {
            "left": {"id": "xiaoxia", "name": "小夏", "tts_engine": "qwen3_tts", "ref_wav": "a.wav", "ref_text": "甲", "voice": "x", "speed": 1.0, "pause_ms": 280},
            "right": {"id": "shenqing", "name": "沈清", "tts_engine": "qwen3_tts", "ref_wav": "b.wav", "ref_text": "乙", "voice": "s", "speed": 1.0, "pause_ms": 280},
        },
        "audio": {
            "max_tts_chunk_len": 72,
            "intro_pad_sec": 0.0,
            "pause_speaker_switch_sec": 0.42,
            "pause_paragraph_sec": 0.36,
            "pause_sentence_sec": 0.28,
            "pause_intra_sentence_sec": 0.11,
            "trim_silence_db": -50.0,
            "trim_pad_ms": 85.0,
            "edge_fade_ms": 22.0,
            "min_cps_guard": 2.1,
            "max_cps_guard": 8.5,
            "peak_ceiling_db": -1.0,
            "whisper_model_size": "base",
            "whisper_onset_lead_sec": 0.12,
        },
        "subtitles": {"strict_single_line": True, "max_clause_len": 29, "anti_flicker_gap_sec": 0.18},
    }

    def fake_synth(spk, spk_items, **kwargs):
        assert kwargs["omnivoice_python"] == ""
        assert kwargs["omnivoice_tts"] == ""
        return {it["id"]: {"wave": np.zeros(2400, dtype=np.float32), "sr": 24000, "path": None} for it in spk_items}, []

    with (
        patch.object(c_audio, "load_commentary_profile", return_value=fake_profile),
        patch.object(c_audio, "_resolve_omnivoice_paths", side_effect=AssertionError("must not resolve omnivoice")),
        patch.object(c_audio, "_synth_speaker_batch", side_effect=fake_synth),
    ):
        res = c_audio.produce_commentary_audio(
            script,
            tmp_path / "audio_out",
            skip_approval_check=True,
            align_backend="none",
        )
    assert res["duration_sec"] > 0


def test_qwen3_x_vector_only_and_top_p_wiring_and_cache_isolation(tmp_path: Path):
    from citeline.audio import qwen3_tts_cli

    ref_wav = tmp_path / "xiaoxia_p1_ref.wav"
    ref_wav.write_bytes(b"RIFF0000WAVE")

    prof_path = tmp_path / "brief_xvec.yaml"
    prof_path.write_text(
        json.dumps(
            {
                "profile_id": "test_xvec",
                "tts_engine": "qwen3_tts",
                "tts_ref_wav": str(ref_wav),
                "tts_x_vector_only": True,
                "tts_temperature": 0.85,
                "tts_subtalker_temperature": 0.85,
                "tts_top_p": 0.98,
            }
        ),
        encoding="utf-8",
    )
    prof = load_show_profile(prof_path)
    assert prof.tts_x_vector_only is True
    assert prof.tts_top_p == 0.98

    default_prof = load_show_profile("reference")
    assert default_prof.tts_x_vector_only is False
    assert default_prof.tts_top_p is None

    cfg = resolve_tts_backend_config(
        engine="qwen3_tts",
        tts_ref_wav=str(ref_wav),
        temperature=0.85,
        subtalker_temperature=0.85,
        tts_x_vector_only=True,
        tts_top_p=0.98,
    )
    assert cfg.x_vector_only is True
    assert cfg.top_p == 0.98

    cmd = build_tts_cli_command(
        cfg,
        text_file=tmp_path / "vo.txt",
        out_wav=tmp_path / "out.wav",
        out_tl=tmp_path / "tl.json",
    )
    assert "--x-vector-only" in cmd
    assert "--top-p" in cmd
    assert "0.98" in cmd

    k_base = make_tts_cache_key(
        engine="qwen3_tts",
        voice_or_ref=str(ref_wav),
        speed=1.08,
        spoken_text="测试句子。",
        temperature=0.85,
        subtalker_temperature=0.85,
    )
    k_xvec = make_tts_cache_key(
        engine="qwen3_tts",
        voice_or_ref=str(ref_wav),
        speed=1.08,
        spoken_text="测试句子。",
        temperature=0.85,
        subtalker_temperature=0.85,
        x_vector_only=True,
    )
    k_top_p = make_tts_cache_key(
        engine="qwen3_tts",
        voice_or_ref=str(ref_wav),
        speed=1.08,
        spoken_text="测试句子。",
        temperature=0.85,
        subtalker_temperature=0.85,
        x_vector_only=True,
        top_p=0.98,
    )
    assert len({k_base, k_xvec, k_top_p}) == 3

    parsed = qwen3_tts_cli.build_arg_parser().parse_args(
        [
            "--text-file",
            str(tmp_path / "vo.txt"),
            "--voice",
            str(ref_wav),
            "--x-vector-only",
            "--top-p",
            "0.98",
            "--out",
            str(tmp_path / "out.wav"),
            "--timeline",
            str(tmp_path / "tl.json"),
        ]
    )
    assert parsed.x_vector_only is True
    assert parsed.ref_text == ""
    assert parsed.top_p == 0.98
