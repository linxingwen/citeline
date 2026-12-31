"""Regression tests for tail-cutoff auditing and Qwen3-TTS auto-retry loop."""

from __future__ import annotations

import json
import sys
import wave
from pathlib import Path

import numpy as np

from citeline.audio.qwen3_tts_cli import (
    _apply_studio_af,
    _tail_rank_key,
    assess_tail_health,
    build_effective_af,
    finalize_post_af_tail,
    trim_natural_edges,
)
from citeline.produce.audio_audit import audit_tts_audio, detect_tail_cutoff
from citeline.produce.tts_pipeline import synthesize_voiceover


def _write_pcm_wav(path: Path, samples: np.ndarray, sr: int = 24000) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    pcm = np.clip(samples, -1.0, 1.0)
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sr)
        wf.writeframes((pcm * 32767.0).astype(np.int16).tobytes())
    return path


def _make_bad_tail_clip(sr: int = 24000) -> np.ndarray:
    t = np.arange(int(sr * 1.2), dtype=np.float32) / sr
    speech = 0.25 * np.sin(2.0 * np.pi * 260.0 * t)
    tail_zero = np.zeros(int(sr * 0.02), dtype=np.float32)
    return np.concatenate([speech, tail_zero]).astype(np.float32)


def _make_good_tail_clip(sr: int = 24000) -> np.ndarray:
    t = np.arange(int(sr * 1.2), dtype=np.float32) / sr
    speech = 0.25 * np.sin(2.0 * np.pi * 260.0 * t)
    fade_n = int(sr * 0.08)
    speech[-fade_n:] *= 0.5 * (1.0 + np.cos(np.pi * np.linspace(0.0, 1.0, fade_n, dtype=np.float32)))
    tail_zero = np.zeros(int(sr * 0.18), dtype=np.float32)
    return np.concatenate([speech, tail_zero]).astype(np.float32)


def test_audit_tts_audio_flags_tail_cutoff_and_passes_smooth_decay(tmp_path: Path) -> None:
    bad_wav = _write_pcm_wav(tmp_path / "bad_tail.wav", _make_bad_tail_clip())
    good_wav = _write_pcm_wav(tmp_path / "good_tail.wav", _make_good_tail_clip())

    res_bad = audit_tts_audio(bad_wav, "这是一句测试句。", engine="qwen3_tts", key="bad1")
    assert res_bad["flagged"] is True
    assert res_bad["tail_cutoff"]["flagged"] is True
    assert "tail_cutoff" in res_bad["reason"]

    res_good = audit_tts_audio(good_wav, "这是一句测试句。", engine="qwen3_tts", key="good1")
    assert res_good["flagged"] is False
    assert res_good["tail_cutoff"]["flagged"] is False
    assert res_good["reason"] == ""


def test_qwen3_tts_retries_with_new_seed_on_tail_cutoff_and_caches_clean_retry(tmp_path: Path) -> None:
    seed_log = tmp_path / "seeds.json"
    mock_cli = tmp_path / "mock_qwen3_cli.py"
    mock_cli.write_text(
        "import argparse, json, wave, numpy as np\n"
        "from pathlib import Path\n"
        "ap = argparse.ArgumentParser()\n"
        "ap.add_argument('--text-file'); ap.add_argument('--voice'); ap.add_argument('--ref-text', default='');\n"
        "ap.add_argument('--pause-ms', type=int, default=260); ap.add_argument('--temperature', default='0.45');\n"
        "ap.add_argument('--subtalker-temperature', default='0.40'); ap.add_argument('--out'); ap.add_argument('--timeline');\n"
        "ap.add_argument('--speed', default='1.0'); ap.add_argument('--cache-root', default='');\n"
        "ap.add_argument('--seed', type=int, default=42);\n"
        "a = ap.parse_args()\n"
        f"log_p = Path({str(seed_log)!r})\n"
        "seen = json.loads(log_p.read_text(encoding='utf-8')) if log_p.is_file() else []\n"
        "seen.append(a.seed)\n"
        "log_p.write_text(json.dumps(seen), encoding='utf-8')\n"
        "sr = 24000\n"
        "t = np.arange(int(sr * 1.4), dtype=np.float32) / sr\n"
        "speech = 0.25 * np.sin(2.0 * np.pi * 260.0 * t)\n"
        "if a.seed == 42:\n"
        "    sig = np.concatenate([speech, np.zeros(int(sr * 0.02), dtype=np.float32)])\n"
        "else:\n"
        "    fade_n = int(sr * 0.08)\n"
        "    speech[-fade_n:] *= 0.5 * (1.0 + np.cos(np.pi * np.linspace(0.0, 1.0, fade_n, dtype=np.float32)))\n"
        "    sig = np.concatenate([speech, np.zeros(int(sr * 0.18), dtype=np.float32)])\n"
        "with wave.open(a.out, 'wb') as wf:\n"
        "    wf.setnchannels(1); wf.setsampwidth(2); wf.setframerate(sr)\n"
        "    wf.writeframes((np.clip(sig, -1.0, 1.0) * 32767.0).astype(np.int16).tobytes())\n"
        "Path(a.timeline).write_text(json.dumps({'duration': len(sig)/sr, 'sentences': [{'i': 0, 'a': 0.0, 'b': len(sig)/sr, 'text': 't'}]}), encoding='utf-8')\n",
        encoding="utf-8",
    )

    ref_wav = _write_pcm_wav(tmp_path / "ref.wav", _make_good_tail_clip())
    vo = tmp_path / "vo_lines.txt"
    vo.write_text("第一句尾音截断重试测试。 || 第一句尾音截断重试测试。\n", encoding="utf-8")
    out_wav = tmp_path / "vo.wav"
    out_tl = tmp_path / "timeline.json"
    cache_dir = tmp_path / "tts_cache"

    synthesize_voiceover(
        vo,
        out_wav,
        out_tl,
        tts_engine="qwen3_tts",
        tts_python=sys.executable,
        tts_script=str(mock_cli),
        tts_ref_wav=str(ref_wav),
        tts_ref_text="参考音频",
        speed=1.0,
        cache_dir=cache_dir,
    )

    seeds = json.loads(seed_log.read_text(encoding="utf-8"))
    assert len(seeds) == 2
    assert seeds[0] == 42
    assert seeds[1] != 42
    assert len(list(cache_dir.glob("*.wav"))) == 1
    audit = json.loads((tmp_path / "audio_audit.json").read_text(encoding="utf-8"))
    assert audit["flagged_count"] == 0
    assert audit["items"] == []


def test_qwen3_tts_records_persistent_tail_cutoff_in_audio_audit_items(tmp_path: Path) -> None:
    seed_log = tmp_path / "seeds_persist.json"
    mock_cli = tmp_path / "mock_qwen3_bad.py"
    mock_cli.write_text(
        "import argparse, json, wave, numpy as np\n"
        "from pathlib import Path\n"
        "ap = argparse.ArgumentParser()\n"
        "ap.add_argument('--text-file'); ap.add_argument('--voice'); ap.add_argument('--ref-text', default='');\n"
        "ap.add_argument('--pause-ms', type=int, default=260); ap.add_argument('--temperature', default='0.45');\n"
        "ap.add_argument('--subtalker-temperature', default='0.40'); ap.add_argument('--out'); ap.add_argument('--timeline');\n"
        "ap.add_argument('--speed', default='1.0'); ap.add_argument('--cache-root', default='');\n"
        "ap.add_argument('--seed', type=int, default=42);\n"
        "a = ap.parse_args()\n"
        f"log_p = Path({str(seed_log)!r})\n"
        "seen = json.loads(log_p.read_text(encoding='utf-8')) if log_p.is_file() else []\n"
        "seen.append(a.seed)\n"
        "log_p.write_text(json.dumps(seen), encoding='utf-8')\n"
        "sr = 24000\n"
        "t = np.arange(int(sr * 1.4), dtype=np.float32) / sr\n"
        "speech = 0.25 * np.sin(2.0 * np.pi * 260.0 * t)\n"
        "sig = np.concatenate([speech, np.zeros(int(sr * 0.02), dtype=np.float32)])\n"
        "with wave.open(a.out, 'wb') as wf:\n"
        "    wf.setnchannels(1); wf.setsampwidth(2); wf.setframerate(sr)\n"
        "    wf.writeframes((np.clip(sig, -1.0, 1.0) * 32767.0).astype(np.int16).tobytes())\n"
        "Path(a.timeline).write_text(json.dumps({'duration': len(sig)/sr, 'sentences': [{'i': 0, 'a': 0.0, 'b': len(sig)/sr, 'text': 't'}]}), encoding='utf-8')\n",
        encoding="utf-8",
    )

    ref_wav = _write_pcm_wav(tmp_path / "ref.wav", _make_good_tail_clip())
    vo = tmp_path / "vo_lines.txt"
    vo.write_text("持续尾音截断测试句。 || 持续尾音截断测试句。\n", encoding="utf-8")
    out_wav = tmp_path / "vo.wav"
    out_tl = tmp_path / "timeline.json"
    cache_dir = tmp_path / "tts_cache"

    synthesize_voiceover(
        vo,
        out_wav,
        out_tl,
        tts_engine="qwen3_tts",
        tts_python=sys.executable,
        tts_script=str(mock_cli),
        tts_ref_wav=str(ref_wav),
        tts_ref_text="参考音频",
        speed=1.0,
        cache_dir=cache_dir,
    )

    seeds = json.loads(seed_log.read_text(encoding="utf-8"))
    assert len(seeds) == 3
    assert len(set(seeds)) == 3
    assert list(cache_dir.glob("*.wav")) == []
    assert len(list((cache_dir / "_flagged").glob("*.wav"))) == 1

    audit = json.loads((tmp_path / "audio_audit.json").read_text(encoding="utf-8"))
    assert audit["flagged_count"] == 1
    item = audit["items"][0]
    assert item["flagged"] is True
    assert item["tail_cutoff"]["flagged"] is True
    assert "tail_cutoff" in item["reason"]


def _make_hot_cliff_with_zero_tail(sr: int = 24000, amp: float = 0.19, zero_ms: float = 50.0) -> np.ndarray:
    """Reproduce yinxian13 line[24]/[50]/[51]: abrupt mid-syllable drop followed by ~45-50ms exact zero."""
    t = np.arange(int(sr * 0.8), dtype=np.float32) / sr
    speech = amp * np.sin(2.0 * np.pi * 240.0 * t)
    # 5ms sudden drop mimicking aborted EOS, then exact zeros
    drop_n = int(sr * 0.005)
    drop = np.full(drop_n, 0.0001, dtype=np.float32)
    zeros = np.zeros(int(sr * zero_ms / 1000.0), dtype=np.float32)
    return np.concatenate([speech, drop, zeros]).astype(np.float32)


def _make_weak_cliff_with_zero_tail(sr: int = 24000, zero_ms: float = 40.0) -> np.ndarray:
    """Reproduce yinxian13 line[19] ('tì'): ~0.031 RMS final syllable crashing to ~0.0004 + 40ms zero."""
    t_body = np.arange(int(sr * 0.6), dtype=np.float32) / sr
    body = 0.14 * np.sin(2.0 * np.pi * 240.0 * t_body)
    # Brief smooth transition down to weak final syllable (~0.031 RMS)
    t_mid = np.arange(int(sr * 0.06), dtype=np.float32) / sr
    env_mid = np.linspace(0.14, 0.044, t_mid.size, dtype=np.float32)
    mid = env_mid * np.sin(2.0 * np.pi * 240.0 * t_mid)
    t_weak = np.arange(int(sr * 0.04), dtype=np.float32) / sr
    weak = 0.044 * np.sin(2.0 * np.pi * 260.0 * t_weak)  # RMS ~ 0.031
    drop = np.full(int(sr * 0.005), 0.0004, dtype=np.float32)
    zeros = np.zeros(int(sr * zero_ms / 1000.0), dtype=np.float32)
    return np.concatenate([body, mid, weak, drop, zeros]).astype(np.float32)


def _make_smooth_cosine_decay_clip(sr: int = 24000, zero_ms: float = 120.0) -> np.ndarray:
    """Natural smooth cosine decay (0.13 -> 0.05 -> 0.01 -> 0.001) followed by silence."""
    t = np.arange(int(sr * 0.8), dtype=np.float32) / sr
    speech = 0.18 * np.sin(2.0 * np.pi * 240.0 * t)
    fade_n = int(sr * 0.10)
    speech[-fade_n:] *= 0.5 * (1.0 + np.cos(np.pi * np.linspace(0.0, 1.0, fade_n, dtype=np.float32)))
    zeros = np.zeros(int(sr * zero_ms / 1000.0), dtype=np.float32)
    return np.concatenate([speech, zeros]).astype(np.float32)


def test_detect_tail_cutoff_catches_hot_and_weak_cliffs_with_zero_tail() -> None:
    sr = 24000
    hot_cliff = _make_hot_cliff_with_zero_tail(sr=sr, zero_ms=50.0)
    res_hot = detect_tail_cutoff(hot_cliff, sr)
    assert res_hot["flagged"] is True
    assert "tail_cliff" in res_hot["reason"]
    assert res_hot["drop_ratio"] >= 20.0

    weak_cliff = _make_weak_cliff_with_zero_tail(sr=sr, zero_ms=40.0)
    res_weak = detect_tail_cutoff(weak_cliff, sr)
    assert res_weak["flagged"] is True
    assert "weak_tail_cliff" in res_weak["reason"]
    assert res_weak["drop_ratio"] >= 20.0

    smooth = _make_smooth_cosine_decay_clip(sr=sr, zero_ms=120.0)
    res_smooth = detect_tail_cutoff(smooth, sr)
    assert res_smooth["flagged"] is False
    assert res_smooth["reason"] == ""


def test_detect_tail_cutoff_ignores_multiframe_smooth_decay_with_short_zero_tail() -> None:
    """Model a73b68b1-style decay: 0.031 -> 0.0115 -> 0.004 -> 0.0007 -> 0.0 + 40ms zero."""
    sr = 24000
    seg_n = int(sr * 0.010)  # 10ms frames matching detect_tail_cutoff default

    def _tone(rms_target: float, frames: int = 1) -> np.ndarray:
        n = seg_n * frames
        t = np.arange(n, dtype=np.float32) / sr
        return (rms_target * np.sqrt(2.0) * np.sin(2.0 * np.pi * 240.0 * t)).astype(np.float32)

    wave_arr = np.concatenate(
        [
            _tone(0.12, frames=20),
            _tone(0.055, frames=1),
            _tone(0.031, frames=1),
            _tone(0.0115, frames=1),  # intermediate decay frame must NOT be skipped
            _tone(0.004, frames=1),
            _tone(0.0007, frames=1),
            np.zeros(seg_n * 4, dtype=np.float32),  # 40ms zero tail
        ]
    ).astype(np.float32)

    res = detect_tail_cutoff(wave_arr, sr)
    assert res["flagged"] is False
    assert res["reason"] == ""


def test_assess_tail_health_triggers_retry_on_cliff_behind_50ms_zeros() -> None:
    sr = 24000
    hot_cliff = _make_hot_cliff_with_zero_tail(sr=sr, zero_ms=50.0)
    h_hot = assess_tail_health(hot_cliff, sr, trim_thresh_db=-54.0)
    # Last 20ms is exact zero — old last-20ms guard was blind to this!
    assert h_hot["end_rms"] == 0.0
    assert h_hot["is_hot_boundary"] is False
    assert h_hot["is_cliff"] is True
    assert h_hot["needs_retry"] is True

    weak_cliff = _make_weak_cliff_with_zero_tail(sr=sr, zero_ms=40.0)
    h_weak = assess_tail_health(weak_cliff, sr, trim_thresh_db=-54.0)
    assert h_weak["is_cliff"] is True
    assert h_weak["needs_retry"] is True

    smooth = _make_smooth_cosine_decay_clip(sr=sr, zero_ms=120.0)
    h_smooth = assess_tail_health(smooth, sr, trim_thresh_db=-54.0)
    assert h_smooth["needs_retry"] is False
    assert _tail_rank_key(h_smooth) < _tail_rank_key(h_weak) < _tail_rank_key(h_hot)


def test_post_af_tail_padding_survives_atempo_1_08(tmp_path: Path) -> None:
    sr = 24000
    raw = _make_hot_cliff_with_zero_tail(sr=sr, zero_ms=50.0)
    health = assess_tail_health(raw, sr, trim_thresh_db=-54.0)
    assert health["needs_retry"] is True

    # Default trim_natural_edges still appends >= 140ms trailing zero buffer for cliff tails
    trimmed_direct = trim_natural_edges(raw, sr, trim_thresh_db=-54.0, append_hard_tail=True)
    trailing_zeros_direct = len(trimmed_direct) - int(np.max(np.nonzero(np.abs(trimmed_direct) > 1e-6))) - 1
    assert (trailing_zeros_direct / sr) * 1000.0 >= 140.0

    # When running FFmpeg atempo=1.080, padding AFTER AF preserves the full >= 140ms zero buffer
    trimmed_pre_af = trim_natural_edges(raw, sr, trim_thresh_db=-54.0, append_hard_tail=False)
    seg_wav = _write_pcm_wav(tmp_path / "seg_atempo.wav", trimmed_pre_af, sr=sr)
    eff_af = build_effective_af("", speed=1.08, use_studio_eq=False)
    assert "atempo=1.080" in eff_af
    _apply_studio_af(seg_wav, eff_af, sr=sr)

    with wave.open(str(seg_wav), "rb") as wf:
        post_af = np.frombuffer(wf.readframes(wf.getnframes()), dtype=np.int16).astype(np.float32) / 32768.0
    final = finalize_post_af_tail(post_af, sr, is_hard_tail=bool(health["needs_retry"]), hard_tail_extra_ms=140.0)
    trailing_zeros_final = len(final) - int(np.max(np.nonzero(np.abs(final) > 1e-6))) - 1
    assert (trailing_zeros_final / sr) * 1000.0 >= 140.0
    end_rms = float(np.sqrt(np.mean(final[-int(sr * 0.020) :] ** 2)))
    assert end_rms == 0.0


def test_assess_tail_health_catches_quiet_raw_qwen3_cliff_and_passes_smooth() -> None:
    """Raw Qwen3-TTS outputs at ~0.03 RMS (3.8x quieter than post-loudnorm 0.12 RMS)."""
    sr = 24000
    seg_n = int(sr * 0.010)

    def _tone(rms_target: float, frames: int = 1) -> np.ndarray:
        n = seg_n * frames
        t = np.arange(n, dtype=np.float32) / sr
        return (rms_target * np.sqrt(2.0) * np.sin(2.0 * np.pi * 240.0 * t)).astype(np.float32)

    quiet_raw_cliff = np.concatenate(
        [
            _tone(0.032, frames=30),
            _tone(0.024, frames=1),
            _tone(0.0028, frames=1),
            np.zeros(seg_n * 7, dtype=np.float32),
        ]
    ).astype(np.float32)
    h_cliff = assess_tail_health(quiet_raw_cliff, sr, trim_thresh_db=-54.0)
    assert h_cliff["is_cliff"] is True
    assert h_cliff["needs_retry"] is True

    quiet_raw_smooth = np.concatenate(
        [
            _tone(0.032, frames=30),
            _tone(0.022, frames=1),
            _tone(0.014, frames=1),
            _tone(0.008, frames=1),
            _tone(0.004, frames=1),
            _tone(0.001, frames=1),
            np.zeros(seg_n * 10, dtype=np.float32),
        ]
    ).astype(np.float32)
    h_smooth = assess_tail_health(quiet_raw_smooth, sr, trim_thresh_db=-54.0)
    assert h_smooth["is_cliff"] is False
    assert h_smooth["needs_retry"] is False


def test_detect_tail_cutoff_catches_2frame_hard_drop_without_flagging_smooth_decay() -> None:
    """Catch line[19] 2-frame cliff (0.043 -> 0.012 -> 0.0003) while passing smooth decay."""
    sr = 24000
    seg_n = int(sr * 0.010)

    def _tone(rms_target: float, frames: int = 1) -> np.ndarray:
        n = seg_n * frames
        t = np.arange(n, dtype=np.float32) / sr
        return (rms_target * np.sqrt(2.0) * np.sin(2.0 * np.pi * 240.0 * t)).astype(np.float32)

    hard_2frame = np.concatenate(
        [
            _tone(0.12, frames=20),
            _tone(0.043, frames=1),
            _tone(0.012, frames=1),
            _tone(0.0003, frames=1),
            np.zeros(seg_n * 4, dtype=np.float32),
        ]
    ).astype(np.float32)
    res_hard = detect_tail_cutoff(hard_2frame, sr)
    assert res_hard["flagged"] is True
    assert "weak_tail_cliff" in res_hard["reason"]

    smooth_decay = np.concatenate(
        [
            _tone(0.12, frames=20),
            _tone(0.022, frames=1),
            _tone(0.012, frames=1),
            _tone(0.004, frames=1),
            _tone(0.0009, frames=1),
            np.zeros(seg_n * 4, dtype=np.float32),
        ]
    ).astype(np.float32)
    res_smooth = detect_tail_cutoff(smooth_decay, sr)
    assert res_smooth["flagged"] is False
    assert res_smooth["reason"] == ""

