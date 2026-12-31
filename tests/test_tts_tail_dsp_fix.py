"""Regression tests for TTS tail DSP preservation and cliff detection calibration."""

from __future__ import annotations

import numpy as np
import soundfile as sf

from citeline.audio import qwen3_tts_cli
from citeline.audio.qwen3_tts_cli import _apply_studio_af, build_effective_af, trim_natural_edges
from citeline.shared.audio_utils import detect_tail_cutoff


def _make_rms_frame_wave(frame_rms_list: list[float], *, sr: int = 24000, frame_ms: float = 10.0) -> np.ndarray:
    """Build a deterministic sine-per-frame waveform whose 10ms RMS values match ``frame_rms_list``."""
    seg_n = int(round(sr * frame_ms / 1000.0))
    t = np.arange(seg_n, dtype=np.float32) / float(sr)
    unit = np.sin(2.0 * np.pi * 220.0 * t).astype(np.float32)
    unit_rms = float(np.sqrt(np.mean(unit ** 2))) or 1.0
    parts = [unit * (float(r) / unit_rms) for r in frame_rms_list]
    return np.concatenate(parts) if parts else np.zeros(0, dtype=np.float32)


def test_trim_natural_edges_does_not_fade_active_vowel_when_tail_silence_short() -> None:
    """When trailing silence is only ~20ms, trim_natural_edges must NOT apply a 60ms fade over active speech."""
    sr = 24000
    # 90 frames of 0.15 RMS speech, then 2 frames (20ms) fading down to 0.0005 (not hot boundary)
    frames = [0.15] * 90 + [0.004, 0.0005]
    raw = _make_rms_frame_wave(frames, sr=sr)

    out = trim_natural_edges(raw, sr)
    hop = int(round(sr * 0.010))
    # Energy in the final 40-60ms of the original active speech (frames 86..89) must remain >= 85%
    orig_vowel_rms = float(np.sqrt(np.mean(raw[86 * hop : 90 * hop] ** 2)))
    out_vowel_rms = float(np.sqrt(np.mean(out[86 * hop : 90 * hop] ** 2)))
    assert out_vowel_rms >= 0.85 * orig_vowel_rms, (
        f"60ms fade ate active vowel! orig={orig_vowel_rms:.4f}, out={out_vowel_rms:.4f}"
    )
    assert abs(float(out[-1])) <= 1e-4


def test_pad_before_studio_af_and_trim_post_af_padding(tmp_path) -> None:
    """Padding 300ms before FFmpeg atempo/EQ preserves the final syllable and trims excess zero tail."""
    assert hasattr(qwen3_tts_cli, "pad_before_studio_af"), "pad_before_studio_af missing"
    assert hasattr(qwen3_tts_cli, "trim_post_af_padding"), "trim_post_af_padding missing"

    sr = 24000
    raw = _make_rms_frame_wave([0.14] * 80 + [0.05, 0.02, 0.002, 0.0], sr=sr)
    padded = qwen3_tts_cli.pad_before_studio_af(raw, sr, pad_ms=300.0)
    assert padded.size == raw.size + int(round(sr * 0.300))

    # Run real FFmpeg atempo=1.08 + studio EQ on the padded clip
    wav_path = tmp_path / "padded.wav"
    sf.write(str(wav_path), padded, sr, subtype="PCM_16")
    af = build_effective_af(qwen3_tts_cli.DEFAULT_FEMALE_STUDIO_AF, speed=1.08, use_studio_eq=True)
    _apply_studio_af(wav_path, af, sr=sr)
    post_af, _ = sf.read(str(wav_path), dtype="float32")

    final = qwen3_tts_cli.trim_post_af_padding(post_af, sr, min_tail_silence_ms=120.0)
    hop = int(round(sr * 0.010))
    n_fr = final.size // hop
    rms = np.array([float(np.sqrt(np.mean(final[k * hop : (k + 1) * hop] ** 2))) for k in range(n_fr)])
    active = np.where(rms >= 0.02)[0]
    assert active.size > 0
    trail_ms = (n_fr - 1 - int(active[-1])) * 10
    assert 110 <= trail_ms <= 260, f"Expected ~120ms trailing buffer after AF, got {trail_ms}ms"
    assert abs(float(final[-1])) <= 1e-4


def test_detect_tail_cutoff_catches_real_yinxian14_missed_cliffs_and_keeps_smooth() -> None:
    """Calibrated thresholds must flag yinxian14 g=00/g=14/g=19/g=64 while ignoring a73b68b1 smooth decay."""
    sr = 24000
    prefix = [0.15] * 40

    # Real yinxian14 g=00: 0.0508 -> 0.0379 -> 0.0283 -> 0.0015 -> 0.0001 -> 0.0 (18.9x 1-frame drop)
    w_g00 = _make_rms_frame_wave(prefix + [0.0508, 0.0379, 0.0283, 0.0015, 0.0001, 0.0], sr=sr)
    r_g00 = detect_tail_cutoff(w_g00, sr)
    assert r_g00["flagged"] is True, f"g=00 should be flagged: {r_g00}"

    # Real yinxian14 g=19: 0.0555 -> 0.0466 -> 0.0382 -> 0.0161 -> 0.0017 -> 0.0001
    w_g19 = _make_rms_frame_wave(prefix + [0.0555, 0.0466, 0.0382, 0.0161, 0.0017, 0.0001], sr=sr)
    r_g19 = detect_tail_cutoff(w_g19, sr)
    assert r_g19["flagged"] is True, f"g=19 should be flagged: {r_g19}"

    # Real yinxian14 g=64: 0.0616 -> 0.0498 -> 0.0335 -> 0.0151 -> 0.0019 -> 0.0
    w_g64 = _make_rms_frame_wave(prefix + [0.0616, 0.0498, 0.0335, 0.0151, 0.0019, 0.0], sr=sr)
    r_g64 = detect_tail_cutoff(w_g64, sr)
    assert r_g64["flagged"] is True, f"g=64 should be flagged: {r_g64}"

    # Real yinxian14 g=14: 0.0743 -> 0.0501 -> 0.0201 -> 0.0051 -> 0.0003 -> 0.0
    w_g14 = _make_rms_frame_wave(prefix + [0.0743, 0.0501, 0.0201, 0.0051, 0.0003, 0.0], sr=sr)
    r_g14 = detect_tail_cutoff(w_g14, sr)
    assert r_g14["flagged"] is True, f"g=14 should be flagged: {r_g14}"

    # Smooth decay a73b68b1 must stay unflagged
    w_smooth = _make_rms_frame_wave(prefix + [0.031, 0.0115, 0.0040, 0.0007, 0.0, 0.0, 0.0, 0.0], sr=sr)
    r_smooth = detect_tail_cutoff(w_smooth, sr)
    assert r_smooth["flagged"] is False, f"smooth decay a73b68b1 must stay clean: {r_smooth}"
