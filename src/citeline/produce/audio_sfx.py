"""Procedural broadcast sound-effects synthesis and deterministic WAV mixing."""

from __future__ import annotations

import wave
from pathlib import Path
from typing import Any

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


def mix_broadcast_sfx(
    vo_wav_path: Path,
    out_wav_path: Path,
    manifest: dict[str, Any],
    *,
    enable_intro_chime: bool = True,
    enable_page_turn: bool = True,
) -> Path:
    """Mix subtle intro chime and chapter page-turn SFX into a 16-bit PCM voiceover WAV."""
    if not enable_intro_chime and not enable_page_turn:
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

    return out_wav_path
