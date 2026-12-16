"""Procedural broadcast sound-effects synthesis and deterministic WAV mixing."""

from __future__ import annotations

import json
import math
import os
import re
import shutil
import subprocess
import tempfile
import wave
from pathlib import Path
from typing import Any, Optional

import numpy as np


def synthesize_intro_chime(sample_rate: int = 24000, duration_s: float = 0.55) -> np.ndarray:
    """Synthesize a warm, understated two-tone broadcast intro chime (float32 in [-1, 1])."""
    n = max(1, int(round(sample_rate * duration_s)))
    t = np.arange(n, dtype=np.float32) / float(sample_rate)

    # Note 1 (C5: 523.25 Hz) at t=0.0, Note 2 (G5: 783.99 Hz) softly blooming at t=0.09s
    env1 = np.exp(-t * 7.5) * np.minimum(1.0, t / 0.012)
    tone1 = (0.72 * np.sin(2.0 * np.pi * 523.25 * t) + 0.22 * np.sin(2.0 * np.pi * 1046.5 * t)) * env1

    t2 = np.maximum(0.0, t - 0.09)
    mask2 = (t >= 0.09).astype(np.float32)
    env2 = np.exp(-t2 * 6.2) * np.minimum(1.0, t2 / 0.015) * mask2
    tone2 = (0.68 * np.sin(2.0 * np.pi * 783.99 * t2) + 0.18 * np.sin(2.0 * np.pi * 1567.98 * t2)) * env2

    out = (tone1 + 0.85 * tone2) * 0.14
    return out.astype(np.float32)


def synthesize_page_turn_sfx(sample_rate: int = 24000, duration_s: float = 0.36) -> np.ndarray:
    """Synthesize a crisp, natural paper/newspaper page-turn swish (float32 in [-1, 1])."""
    n = max(1, int(round(sample_rate * duration_s)))
    t = np.arange(n, dtype=np.float32) / float(sample_rate)
    rng = np.random.default_rng(20261206)
    white = rng.standard_normal(n).astype(np.float32)

    # Simple deterministic band-shaping: smooth low-pass minus slower moving average -> airy paper rustle
    k_fast = max(3, int(sample_rate / 4200))
    k_slow = max(7, int(sample_rate / 750))
    fast_lp = np.convolve(white, np.ones(k_fast, dtype=np.float32) / k_fast, mode="same")
    slow_lp = np.convolve(white, np.ones(k_slow, dtype=np.float32) / k_slow, mode="same")
    band = fast_lp - 0.85 * slow_lp

    # Two-stage paper flick envelope (lift + settle)
    p = t / max(duration_s, 1e-4)
    env = (
        0.95 * np.exp(-((p - 0.30) / 0.16) ** 2)
        + 0.55 * np.exp(-((p - 0.66) / 0.18) ** 2)
    ).astype(np.float32)
    # Taper edges cleanly to zero
    fade = np.minimum(1.0, p / 0.06) * np.minimum(1.0, (1.0 - p) / 0.12)
    out = band * env * fade
    peak = float(np.max(np.abs(out))) if out.size else 1.0
    if peak > 1e-6:
        out = out / peak * 0.16
    return out.astype(np.float32)


def detect_chapter_transition_times(manifest: dict[str, Any]) -> list[float]:
    """Return exact timestamps (seconds) where the active chapter_id changes."""
    sentences = manifest.get("sentences") or []
    times: list[float] = []
    prev_cid: str | None = None
    for s in sentences:
        cid = str(s.get("chapter_id") or "")
        if prev_cid is not None and cid and cid != prev_cid:
            times.append(float(s.get("a") or 0.0))
        if cid:
            prev_cid = cid
    return times


_LOUDNORM_JSON_RE = re.compile(r"\{[^{}]*\"input_i\"[^{}]*\}", re.DOTALL)


def measure_wav_loudness(
    wav_path: Path,
    *,
    target_lufs: float = -16.0,
    true_peak: float = -1.5,
    lra: float = 11.0,
) -> Optional[dict[str, float]]:
    """Run FFmpeg EBU R128 1-pass loudness measurement and return parsed metrics (or None if silent/unavailable)."""
    ffmpeg_bin = shutil.which("ffmpeg")
    if not ffmpeg_bin or not Path(wav_path).is_file():
        return None
    cmd = [
        ffmpeg_bin,
        "-hide_banner",
        "-nostats",
        "-i",
        str(wav_path),
        "-af",
        f"loudnorm=I={target_lufs:.2f}:TP={true_peak:.2f}:LRA={lra:.2f}:print_format=json",
        "-f",
        "null",
        "-",
    ]
    try:
        res = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60)
    except Exception:
        return None
    if res.returncode != 0:
        return None
    m = _LOUDNORM_JSON_RE.search(res.stderr or "")
    if not m:
        return None
    try:
        data = json.loads(m.group(0))
        metrics = {
            "input_i": float(data["input_i"]),
            "input_tp": float(data["input_tp"]),
            "input_lra": float(data["input_lra"]),
            "input_thresh": float(data["input_thresh"]),
            "target_offset": float(data["target_offset"]),
        }
        if any(math.isnan(v) or math.isinf(v) for v in metrics.values()):
            return None
        return metrics
    except Exception:
        return None


def normalize_wav_loudness(
    in_wav_path: Path,
    out_wav_path: Path,
    *,
    target_lufs: float = -16.0,
    true_peak: float = -1.5,
    lra: float = 11.0,
) -> Path:
    """Apply 2-pass linear EBU R128 loudnorm via FFmpeg while preserving original WAV sample rate & channels."""
    ffmpeg_bin = shutil.which("ffmpeg")
    if not ffmpeg_bin or not Path(in_wav_path).is_file():
        return in_wav_path

    try:
        with wave.open(str(in_wav_path), "rb") as wf:
            n_channels = wf.getnchannels()
            sample_rate = wf.getframerate()
            n_frames = wf.getnframes()
    except (wave.Error, EOFError, OSError):
        return in_wav_path

    if n_frames == 0:
        return in_wav_path

    metrics = measure_wav_loudness(
        in_wav_path,
        target_lufs=target_lufs,
        true_peak=true_peak,
        lra=lra,
    )
    out_wav_path.parent.mkdir(parents=True, exist_ok=True)
    if metrics is None:
        if in_wav_path.resolve() != out_wav_path.resolve():
            shutil.copy2(in_wav_path, out_wav_path)
        return out_wav_path

    af_filter = (
        f"loudnorm=I={target_lufs:.2f}:TP={true_peak:.2f}:LRA={lra:.2f}:"
        f"measured_I={metrics['input_i']:.4f}:"
        f"measured_TP={metrics['input_tp']:.4f}:"
        f"measured_LRA={metrics['input_lra']:.4f}:"
        f"measured_thresh={metrics['input_thresh']:.4f}:"
        f"offset={metrics['target_offset']:.4f}:linear=true:print_format=summary"
    )
    fd, tmp_name = tempfile.mkstemp(prefix="citeline_ln_", suffix=".wav", dir=str(out_wav_path.parent))
    os.close(fd)
    tmp_path = Path(tmp_name)
    try:
        cmd = [
            ffmpeg_bin,
            "-y",
            "-hide_banner",
            "-nostats",
            "-i",
            str(in_wav_path),
            "-af",
            af_filter,
            "-ar",
            str(sample_rate),
            "-ac",
            str(n_channels),
            "-c:a",
            "pcm_s16le",
            str(tmp_path),
        ]
        res = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=90)
        if res.returncode == 0 and tmp_path.is_file() and tmp_path.stat().st_size > 44:
            os.replace(tmp_path, out_wav_path)
            return out_wav_path
    except Exception:
        pass
    finally:
        if tmp_path.is_file():
            try:
                tmp_path.unlink()
            except OSError:
                pass

    if in_wav_path.resolve() != out_wav_path.resolve():
        shutil.copy2(in_wav_path, out_wav_path)
    return out_wav_path


def mix_broadcast_sfx(
    vo_wav_path: Path,
    out_wav_path: Path,
    manifest: dict[str, Any],
    *,
    enable_intro_chime: bool = True,
    enable_page_turn: bool = True,
    enable_loudnorm: bool = False,
    target_lufs: float = -16.0,
    true_peak: float = -1.5,
    lra: float = 11.0,
) -> Path:
    """Mix subtle intro chime and chapter page-turn SFX into a 16-bit PCM voiceover WAV."""
    if not enable_intro_chime and not enable_page_turn:
        if enable_loudnorm:
            return normalize_wav_loudness(
                vo_wav_path,
                out_wav_path,
                target_lufs=target_lufs,
                true_peak=true_peak,
                lra=lra,
            )
        return vo_wav_path

    try:
        with wave.open(str(vo_wav_path), "rb") as wf:
            n_channels = wf.getnchannels()
            sampwidth = wf.getsampwidth()
            sample_rate = wf.getframerate()
            n_frames = wf.getnframes()
            raw = wf.readframes(n_frames)
    except (wave.Error, EOFError, OSError):
        return vo_wav_path

    if sampwidth != 2 or n_frames == 0:
        return vo_wav_path

    pcm = np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768.0
    if n_channels > 1:
        pcm = pcm.reshape(-1, n_channels)
    else:
        pcm = pcm.reshape(-1, 1)

    def _overlay(sfx_mono: np.ndarray, start_sec: float) -> None:
        start_idx = max(0, int(round(start_sec * sample_rate)))
        if start_idx >= pcm.shape[0]:
            return
        end_idx = min(pcm.shape[0], start_idx + sfx_mono.shape[0])
        seg = sfx_mono[: end_idx - start_idx].reshape(-1, 1)
        pcm[start_idx:end_idx, :] += seg

    if enable_intro_chime:
        chime = synthesize_intro_chime(sample_rate=sample_rate)
        _overlay(chime, 0.0)

    if enable_page_turn:
        page_sfx = synthesize_page_turn_sfx(sample_rate=sample_rate)
        for t_sec in detect_chapter_transition_times(manifest):
            _overlay(page_sfx, max(0.0, t_sec - 0.14))

    mixed = np.clip(pcm, -0.98, 0.98)
    out_i16 = (mixed * 32767.0).astype(np.int16)

    out_wav_path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(out_wav_path), "wb") as wf_out:
        wf_out.setnchannels(n_channels)
        wf_out.setsampwidth(2)
        wf_out.setframerate(sample_rate)
        wf_out.writeframes(out_i16.tobytes())

    if enable_loudnorm:
        return normalize_wav_loudness(
            out_wav_path,
            out_wav_path,
            target_lufs=target_lufs,
            true_peak=true_peak,
            lra=lra,
        )

    return out_wav_path
