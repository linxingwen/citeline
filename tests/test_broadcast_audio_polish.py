"""Unit tests for broadcast-standard Dimension 1 audio polish:
- Vocal-presence band carving (`1.5-3.5 kHz`) for micro-SFX
- Calibrated brief SFX peaks inside `[-24, -20] dBFS`
- Deterministic subtle room-tone floor replacing `-inf dBFS` digital zero
- Multi-tier pause hierarchy (chapter / rhetorical beat / speaker / paragraph / override)
- EBU R128 LRA health evaluation and alignment
"""

from __future__ import annotations

import math
import wave
from pathlib import Path

import numpy as np
import pytest

from citeline.audio.qwen3_tts_cli import DEFAULT_FEMALE_STUDIO_AF
from citeline.commentary.audio import (
    DEFAULT_PROFILE,
    resolve_item_pause_sec,
    synthesize_editorial_micro_sfx,
)
from citeline.produce.audio_sfx import (
    mix_broadcast_sfx,
    synthesize_intro_chime,
    synthesize_page_turn_sfx,
)
from citeline.shared.audio_utils import (
    DEFAULT_LOUDNORM_LRA_BRIEF,
    DEFAULT_LOUDNORM_LRA_COMMENTARY,
    apply_room_tone_floor,
    build_loudnorm_pass1_filter,
    carve_vocal_presence_band,
    evaluate_lra_health,
    generate_room_tone_bed,
)


def _band_energy_ratio(wave_arr: np.ndarray, sr: int, lo_hz: float, hi_hz: float) -> float:
    spec = np.abs(np.fft.rfft(wave_arr.astype(np.float64))) ** 2
    freqs = np.fft.rfftfreq(wave_arr.shape[0], d=1.0 / float(sr))
    total = float(np.sum(spec))
    if total <= 1e-18:
        return 0.0
    mask = (freqs >= lo_hz) & (freqs <= hi_hz)
    return float(np.sum(spec[mask])) / total


def _write_silent_wav(path: Path, sample_rate: int = 24000, duration_s: float = 2.0) -> None:
    n = int(round(sample_rate * duration_s))
    pcm = np.zeros(n, dtype=np.int16)
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(pcm.tobytes())


def test_carve_vocal_presence_band_reduces_presence_energy() -> None:
    sr = 24000
    rng = np.random.default_rng(42)
    noise = rng.standard_normal(sr).astype(np.float32)

    raw_ratio = _band_energy_ratio(noise, sr, 1500.0, 3500.0)
    carved = carve_vocal_presence_band(noise, sample_rate=sr, low_hz=1500.0, high_hz=3500.0, dip_db=-4.5)
    carved_ratio = _band_energy_ratio(carved, sr, 1500.0, 3500.0)

    assert carved.shape == noise.shape
    assert carved.dtype == np.float32
    # -4.5 dB cut in 1.5-3.5 kHz should noticeably reduce share of energy inside that band
    assert carved_ratio < raw_ratio * 0.65


def test_micro_sfx_carved_and_peak_within_charter_bounds() -> None:
    sr = 24000
    chime = synthesize_intro_chime(sr, 0.55)
    page_turn_brief = synthesize_page_turn_sfx(sr, 0.36)
    highlight = synthesize_editorial_micro_sfx("highlight", sample_rate=sr, gain_db=-22.0)
    page_turn_comm = synthesize_editorial_micro_sfx("page_turn", sample_rate=sr, gain_db=-22.5)

    for arr in (chime, page_turn_brief, highlight, page_turn_comm):
        peak = float(np.max(np.abs(arr)))
        peak_db = 20.0 * math.log10(max(peak, 1e-9))
        assert peak <= 0.10
        assert -24.5 <= peak_db <= -20.0

    # Verify highlight actually dips the 1.5-3.5 kHz region compared to uncarved band-limited noise
    dur = 0.16
    n = max(1, int(round(sr * dur)))
    t = np.arange(n, dtype=np.float32) / float(sr)
    p = t / dur
    rng = np.random.default_rng(20261230)
    noise = rng.standard_normal(n).astype(np.float32)
    k_fast = max(3, int(sr / 3600))
    k_slow = max(7, int(sr / 900))
    lp_fast = np.convolve(noise, np.ones(k_fast, dtype=np.float32) / k_fast, mode="same")
    lp_slow = np.convolve(noise, np.ones(k_slow, dtype=np.float32) / k_slow, mode="same")
    uncarved = ((lp_fast - 0.8 * lp_slow) * (np.sin(np.pi * np.clip(p, 0.0, 1.0)) ** 1.4)).astype(np.float32)

    assert _band_energy_ratio(highlight, sr, 1500.0, 3500.0) < _band_energy_ratio(uncarved, sr, 1500.0, 3500.0)


def test_room_tone_bed_deterministic_level_and_no_digital_zero() -> None:
    sr = 24000
    bed1 = generate_room_tone_bed(sr, sample_rate=sr, level_dbfs=-64.0, seed=12345)
    bed2 = generate_room_tone_bed(sr, sample_rate=sr, level_dbfs=-64.0, seed=12345)
    assert np.array_equal(bed1, bed2)

    rms = float(np.sqrt(np.mean(np.square(bed1))))
    rms_db = 20.0 * math.log10(max(rms, 1e-12))
    assert -65.0 <= rms_db <= -63.0

    # Applying room tone to digital silence produces non-zero floor without clipping
    silent = np.zeros(sr * 2, dtype=np.float32)
    filled = apply_room_tone_floor(silent, sample_rate=sr, level_dbfs=-64.0)
    assert float(np.max(np.abs(filled))) > 0.0
    assert float(np.max(np.abs(filled))) < 0.01

    # Clamping bounds prevent accidentally loud noise floor
    loud_bed = generate_room_tone_bed(sr, sample_rate=sr, level_dbfs=-10.0)
    loud_rms_db = 20.0 * math.log10(max(float(np.sqrt(np.mean(np.square(loud_bed)))), 1e-12))
    assert loud_rms_db <= -55.0


def test_mix_broadcast_sfx_applies_subtle_room_tone(tmp_path: Path) -> None:
    src = tmp_path / "vo.wav"
    out = tmp_path / "vo_rt.wav"
    _write_silent_wav(src, sample_rate=24000, duration_s=2.0)

    mix_broadcast_sfx(
        src,
        out,
        {"sentences": [{"i": 0, "chapter_id": "c1", "a": 0.0, "b": 2.0}]},
        enable_intro_chime=False,
        enable_page_turn=False,
        enable_room_tone=True,
        room_tone_dbfs=-62.0,
    )
    with wave.open(str(out), "rb") as wf:
        pcm = np.frombuffer(wf.readframes(wf.getnframes()), dtype=np.int16).astype(np.float32) / 32768.0
    # Room tone replaces exact digital zeros across the middle of the track
    mid = pcm[12000:36000]
    assert np.count_nonzero(mid) > int(mid.size * 0.5)
    assert float(np.max(np.abs(mid))) < 0.01


def test_resolve_item_pause_sec_multi_tier_hierarchy() -> None:
    cfg = DEFAULT_PROFILE["audio"]
    assert cfg["pause_chapter_sec"] == pytest.approx(0.95)
    assert cfg["pause_rhetorical_beat_sec"] == pytest.approx(0.60)
    assert cfg["room_tone_enabled"] is True

    # 1. Explicit override wins over everything
    p, tier = resolve_item_pause_sec(
        {"display": "第一句。", "chapter_label": "甲", "turn_idx": 0, "para_idx": 0, "pause_after_sec_override": 1.25},
        {"display": "第二句。", "chapter_label": "乙", "turn_idx": 1, "para_idx": 1},
        cfg,
    )
    assert (p, tier) == (1.25, "override")

    # 2. Outro tail when no next item
    p, tier = resolve_item_pause_sec({"display": "收尾。"}, None, cfg)
    assert (p, tier) == (0.60, "outro")

    # 3. Chapter transition takes precedence over speaker switch & paragraph
    p, tier = resolve_item_pause_sec(
        {"display": "本章完。", "chapter_label": "第一章", "turn_idx": 0, "para_idx": 0},
        {"display": "下一章。", "chapter_label": "第二章", "turn_idx": 1, "para_idx": 1},
        cfg,
    )
    assert (p, tier) == (pytest.approx(0.95), "chapter")

    # 4. Rhetorical beat expands normal sentence/paragraph/turn pause
    p, tier = resolve_item_pause_sec(
        {"display": "关键数字在这里。", "chapter_label": "第一章", "turn_idx": 0, "para_idx": 0, "pause_role": "rhetorical_beat"},
        {"display": "接着拆。", "chapter_label": "第一章", "turn_idx": 0, "para_idx": 0},
        cfg,
    )
    assert (p, tier) == (pytest.approx(0.60), "rhetorical_beat")

    # 5. Speaker switch & paragraph & sentence defaults
    p, tier = resolve_item_pause_sec(
        {"display": "换人。", "chapter_label": "第一章", "turn_idx": 0, "para_idx": 0},
        {"display": "接话。", "chapter_label": "第一章", "turn_idx": 1, "para_idx": 1},
        cfg,
    )
    assert (p, tier) == (pytest.approx(cfg["pause_speaker_switch_sec"]), "speaker_switch")

    p, tier = resolve_item_pause_sec(
        {"display": "换段。", "chapter_label": "第一章", "turn_idx": 0, "para_idx": 0},
        {"display": "下段。", "chapter_label": "第一章", "turn_idx": 0, "para_idx": 1},
        cfg,
    )
    assert (p, tier) == (pytest.approx(cfg["pause_paragraph_sec"]), "paragraph")

    p, tier = resolve_item_pause_sec(
        {"display": "普通句，", "chapter_label": "第一章", "turn_idx": 0, "para_idx": 0},
        {"display": "续句。", "chapter_label": "第一章", "turn_idx": 0, "para_idx": 0},
        cfg,
    )
    assert (p, tier) == (pytest.approx(cfg["pause_intra_sentence_sec"]), "intra_sentence")


def test_lra_constants_and_health_evaluation() -> None:
    assert "LRA=6" in DEFAULT_FEMALE_STUDIO_AF
    assert f"LRA={DEFAULT_LOUDNORM_LRA_COMMENTARY:.2f}" in build_loudnorm_pass1_filter()
    assert DEFAULT_LOUDNORM_LRA_BRIEF == pytest.approx(5.0)

    assert evaluate_lra_health(3.8, mode="brief")["status"] == "OK"
    warn_brief = evaluate_lra_health(5.2, mode="brief")
    assert warn_brief["status"] == "WARN"
    assert "4.5" in warn_brief["warning"]

    assert evaluate_lra_health(5.8, mode="commentary")["status"] == "OK"
    warn_comm = evaluate_lra_health(7.1, mode="commentary")
    assert warn_comm["status"] == "WARN"
    assert "6.0" in warn_comm["warning"]

    assert evaluate_lra_health(None, mode="commentary")["status"] == "UNKNOWN"


def test_room_tone_short_buffer_and_mix_early_return(tmp_path: Path) -> None:
    sr = 24000
    # Short buffer smaller than low-pass kernel (~53 samples at 24 kHz)
    short = np.zeros(12, dtype=np.float32)
    bed = generate_room_tone_bed(12, sample_rate=sr, level_dbfs=-64.0)
    assert bed.shape == (12,)
    filled = apply_room_tone_floor(short, sample_rate=sr, level_dbfs=-64.0)
    assert filled.shape == (12,)

    # 2D stereo array support in carve_vocal_presence_band
    stereo = np.zeros((240, 2), dtype=np.float32)
    stereo[:, 0] = 0.1
    stereo[:, 1] = -0.1
    carved_2d = carve_vocal_presence_band(stereo, sample_rate=sr)
    assert carved_2d.shape == (240, 2)

    # Early return when chime, page_turn, and room_tone are all disabled
    src = tmp_path / "vo_early.wav"
    out = tmp_path / "vo_early_out.wav"
    _write_silent_wav(src, sample_rate=sr, duration_s=0.5)
    res = mix_broadcast_sfx(
        src,
        out,
        {"sentences": [{"i": 0, "chapter_id": "c1", "a": 0.0, "b": 0.5}]},
        enable_intro_chime=False,
        enable_page_turn=False,
        enable_room_tone=False,
        enable_loudnorm=False,
    )
    assert res == src
    assert not out.exists()

