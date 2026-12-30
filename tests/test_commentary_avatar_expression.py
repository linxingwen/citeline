"""Tests for audio-reactive studio avatar pulse and listener depth in commentary renderer."""

from __future__ import annotations

import json
import math
import subprocess
import wave
from pathlib import Path
from typing import Any

import numpy as np
import pytest
from PIL import Image

import citeline.commentary.renderer as cr_mod


class _Recorder:
    def __init__(self, keep: set[int]) -> None:
        self.keep = keep
        self.frames = 0
        self.kept: dict[int, bytes] = {}

    def write(self, data: bytes) -> int:
        if self.frames in self.keep:
            self.kept[self.frames] = data
        self.frames += 1
        return len(data)

    def close(self) -> None:
        pass


def _install_fake_encoder(monkeypatch: pytest.MonkeyPatch, keep: set[int]) -> _Recorder:
    import citeline.produce.audio_sfx as sfx_mod

    rec = _Recorder(keep)

    class _FakeProc:
        def __init__(self, cmd, *args, **kwargs) -> None:
            self.stdin = rec

        def wait(self, timeout=None) -> int:
            return 0

    monkeypatch.setattr(cr_mod, "_has_nvenc", lambda: False)
    monkeypatch.setattr(subprocess, "Popen", _FakeProc)
    monkeypatch.setattr(
        sfx_mod,
        "measure_ebur128_loudness",
        lambda *a, **kw: {
            "integrated_lufs": -16.0,
            "lra_lu": 2.0,
            "true_peak_dbfs": -1.5,
            "target_lufs": -16.0,
            "within_1lu": True,
        },
    )
    return rec


def _write_test_wav(path: Path, *, sr: int = 16000, segments: list[tuple[float, float]]) -> Path:
    """Write a mono 16-bit PCM WAV composed of (duration_sec, amplitude_0_to_1) sine/silence segments."""
    chunks: list[np.ndarray] = []
    for dur, amp in segments:
        n = int(round(dur * sr))
        t = np.arange(n, dtype=np.float32) / float(sr)
        if amp <= 0.0:
            chunks.append(np.zeros(n, dtype=np.int16))
        else:
            wave_f = amp * np.sin(2.0 * math.pi * 440.0 * t)
            chunks.append(np.clip(wave_f * 32767.0, -32768, 32767).astype(np.int16))
    pcm = np.concatenate(chunks) if chunks else np.zeros(0, dtype=np.int16)
    path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sr)
        wf.writeframes(pcm.tobytes())
    return path


def _make_avatar(path: Path, color: tuple[int, int, int, int]) -> Path:
    im = Image.new("RGBA", (300, 400), color)
    im.save(path)
    return path


def _make_episode(
    root: Path,
    *,
    wav_segments: list[tuple[float, float]],
    sentences: list[tuple[float, float, str]],
    shots: list[dict[str, Any]],
    fps: int = 10,
) -> Path:
    ep = root / "ep"
    (ep / "audio").mkdir(parents=True, exist_ok=True)
    (ep / "cards").mkdir(parents=True, exist_ok=True)
    _make_avatar(ep / "left.png", (190, 175, 220, 255))
    _make_avatar(ep / "right.png", (215, 190, 165, 255))
    Image.new("RGB", (1260, 708), (42, 48, 76)).save(ep / "cards" / "studio_c.png")
    Image.new("RGB", (cr_mod.W, cr_mod.H), (28, 32, 54)).save(ep / "cards" / "fb_c.png")

    sb = {
        "show_name": "引线观察",
        "fps": fps,
        "hosts": {
            "left": {"id": "xiaoxia", "name": "小夏", "avatar": str(ep / "left.png")},
            "right": {"id": "shenqing", "name": "沈清", "avatar": str(ep / "right.png")},
        },
        "chapters": [{"id": 1, "label": "01 开场", "turns": [1]}],
        "shots": shots,
    }
    (ep / "storyboard.json").write_text(json.dumps(sb, ensure_ascii=False), encoding="utf-8")
    manifest = {
        "duration_sec": sentences[-1][1],
        "sentences": [
            {
                "id": f"S{i + 1:03d}_1",
                "tts_group": f"S{i + 1:03d}",
                "turn_idx": 1,
                "speaker": spk,
                "speaker_cn": "沈清" if spk == "shenqing" else "小夏",
                "text": "测试字幕。",
                "a": a,
                "b": b,
            }
            for i, (a, b, spk) in enumerate(sentences)
        ],
    }
    (ep / "audio" / "vo_manifest.json").write_text(json.dumps(manifest, ensure_ascii=False), encoding="utf-8")
    _write_test_wav(ep / "audio" / "vo_full.wav", segments=wav_segments)
    return ep


def _frame_img(data: bytes) -> Image.Image:
    return Image.frombytes("RGB", (cr_mod.W, cr_mod.H), data)


def _mean_abs_diff(a: Image.Image, b: Image.Image) -> float:
    arr_a = np.asarray(a, dtype=np.float32)
    arr_b = np.asarray(b, dtype=np.float32)
    return float(np.mean(np.abs(arr_a - arr_b)))


def _audit(ep: Path) -> dict[str, Any]:
    return json.loads((ep / "render_audit.json").read_text(encoding="utf-8"))


# --------------------------------------------------------------------------------------
# Envelope extraction & EMA smoothing
# --------------------------------------------------------------------------------------
def test_envelope_extraction_normalizes_and_ema_smooths(tmp_path: Path) -> None:
    wav = _write_test_wav(
        tmp_path / "env.wav",
        segments=[(0.5, 0.0), (1.0, 0.6), (0.5, 0.0)],
    )
    env = cr_mod._extract_avatar_audio_envelope(wav, fps=10, total_frames=20, ema_alpha=0.28)
    assert len(env) == 20
    assert all(0.0 <= v <= 1.0 for v in env)
    # Initial silence stays silent
    assert max(env[:4]) == pytest.approx(0.0, abs=1e-4)
    # EMA smooth rise on onset (doesn't jump instantaneously to 1.0 on frame 5)
    assert 0.1 < env[5] < env[10]
    # Sustained loud region stays high
    assert env[12] > 0.75
    # Trailing silence decays smoothly rather than snapping to 0 on the first silent frame
    assert 0.0 < env[16] < env[14]


def test_envelope_extraction_gracefully_handles_missing_or_fake_wav(tmp_path: Path) -> None:
    assert cr_mod._extract_avatar_audio_envelope(tmp_path / "nope.wav", fps=10, total_frames=8) == [0.0] * 8
    fake = tmp_path / "fake.wav"
    fake.write_bytes(b"RIFFfake")
    assert cr_mod._extract_avatar_audio_envelope(fake, fps=10, total_frames=8) == [0.0] * 8


def test_envelope_extraction_respects_start_sec(tmp_path: Path) -> None:
    wav = _write_test_wav(
        tmp_path / "offset.wav",
        segments=[(1.0, 0.0), (1.0, 0.7)],
    )
    env_loud = cr_mod._extract_avatar_audio_envelope(wav, fps=10, total_frames=10, start_sec=1.0)
    assert len(env_loud) == 10
    assert max(env_loud) > 0.7


# --------------------------------------------------------------------------------------
# Sprite visual differences (active pulse ring + listener depth dimming)
# --------------------------------------------------------------------------------------
def test_avatar_sprite_shows_pulse_ring_and_listener_dim_difference(tmp_path: Path) -> None:
    av = _make_avatar(tmp_path / "av.png", (205, 195, 225, 255))
    pal = cr_mod.DEFAULT_PALETTE

    sp_quiet, cx, cy = cr_mod._build_round_avatar_sprite(
        av, r=114, name="沈清", active=True, h_ratio=1.46, top_pad_ratio=0.04,
        pal=pal, compact=False, enable_pulse_ring=True, pulse_level=0.0,
    )
    sp_loud, _, _ = cr_mod._build_round_avatar_sprite(
        av, r=114, name="沈清", active=True, h_ratio=1.46, top_pad_ratio=0.04,
        pal=pal, compact=False, enable_pulse_ring=True, pulse_level=0.95,
    )
    assert sp_quiet.size == sp_loud.size
    # Outer ring + radial ticks + micro-scale change pixels between quiet and loud states
    assert _mean_abs_diff(sp_quiet, sp_loud) > 0.25

    sp_listener, lx, ly = cr_mod._build_round_avatar_sprite(
        av, r=108, name="沈清", active=False, h_ratio=1.46, top_pad_ratio=0.04,
        pal=pal, compact=False, listener_dim=cr_mod.AVATAR_LISTENER_DIM,
    )
    # Center of active disc must be measurably brighter than dimmed listener disc
    act_center = np.asarray(sp_quiet.crop((cx - 40, cy - 40, cx + 40, cy + 40)).convert("RGB"), dtype=np.float32)
    lst_center = np.asarray(sp_listener.crop((lx - 40, ly - 40, lx + 40, ly + 40)).convert("RGB"), dtype=np.float32)
    assert float(np.mean(act_center)) > float(np.mean(lst_center)) * 1.2


# --------------------------------------------------------------------------------------
# End-to-end renderer integration (stubbed ffmpeg)
# --------------------------------------------------------------------------------------
def test_studio_avatar_pulse_animates_speaker_and_records_audit(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    ep = _make_episode(
        tmp_path,
        wav_segments=[(0.5, 0.0), (1.5, 0.7)],
        sentences=[(0.0, 2.0, "shenqing")],
        shots=[{"from_s": 1, "to_s": 1, "asset": "cards/studio_c.png", "stage_mode": "studio"}],
        fps=10,
    )
    rec = _install_fake_encoder(monkeypatch, keep={1, 15})
    cr_mod.render_commentary_episode(
        episode_dir=ep,
        out_video=ep / "out_on.mp4",
        skip_approval_check=True,
        enable_avatar_audio_pulse=True,
    )
    audit = _audit(ep)
    assert audit["avatar_audio_pulse_enabled"] is True
    assert audit["studio_pulse_frames"] == 20

    f_quiet = _frame_img(rec.kept[1])
    f_loud = _frame_img(rec.kept[15])
    # Right speaker (shenqing) avatar region centered around (1755, 450)
    right_box = (1600, 300, 1910, 620)
    left_box = (10, 300, 320, 620)
    card_box = (400, 150, 1500, 750)
    assert _mean_abs_diff(f_quiet.crop(right_box), f_loud.crop(right_box)) > 0.2
    # Listener avatar on the left stays quiet and unchanged
    assert _mean_abs_diff(f_quiet.crop(left_box), f_loud.crop(left_box)) == pytest.approx(0.0, abs=1e-5)
    # Center studio card pixels remain untouched
    assert _mean_abs_diff(f_quiet.crop(card_box), f_loud.crop(card_box)) == pytest.approx(0.0, abs=1e-5)


def test_avatar_pulse_disabled_falls_back_to_static_avatars(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    ep = _make_episode(
        tmp_path,
        wav_segments=[(0.5, 0.0), (1.5, 0.7)],
        sentences=[(0.0, 2.0, "shenqing")],
        shots=[{"from_s": 1, "to_s": 1, "asset": "cards/studio_c.png", "stage_mode": "studio"}],
        fps=10,
    )
    rec = _install_fake_encoder(monkeypatch, keep={1, 15})
    cr_mod.render_commentary_episode(
        episode_dir=ep,
        out_video=ep / "out_off.mp4",
        skip_approval_check=True,
        enable_avatar_audio_pulse=False,
    )
    audit = _audit(ep)
    assert audit["avatar_audio_pulse_enabled"] is False
    assert audit["studio_pulse_frames"] == 0

    f_quiet = _frame_img(rec.kept[1])
    f_loud = _frame_img(rec.kept[15])
    right_box = (1600, 300, 1910, 620)
    assert _mean_abs_diff(f_quiet.crop(right_box), f_loud.crop(right_box)) == pytest.approx(0.0, abs=1e-5)


def test_fullbleed_static_card_unaffected_by_avatar_pulse(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    ep = _make_episode(
        tmp_path,
        wav_segments=[(0.5, 0.0), (1.5, 0.7)],
        sentences=[(0.0, 2.0, "shenqing")],
        shots=[{
            "from_s": 1,
            "to_s": 1,
            "asset": "cards/fb_c.png",
            "stage_mode": "fullbleed",
            "overlay_subtitles": False,
            "overlay_chapters": False,
        }],
        fps=10,
    )
    rec_on = _install_fake_encoder(monkeypatch, keep={10})
    cr_mod.render_commentary_episode(
        episode_dir=ep,
        out_video=ep / "fb_on.mp4",
        skip_approval_check=True,
        enable_avatar_audio_pulse=True,
    )
    audit_on = _audit(ep)
    assert audit_on["avatar_audio_pulse_enabled"] is True
    assert audit_on["studio_pulse_frames"] == 0

    rec_off = _install_fake_encoder(monkeypatch, keep={10})
    cr_mod.render_commentary_episode(
        episode_dir=ep,
        out_video=ep / "fb_off.mp4",
        skip_approval_check=True,
        enable_avatar_audio_pulse=False,
    )
    assert rec_on.kept[10] == rec_off.kept[10]
