"""Regression tests for Remotion motion_studio migration, 60fps pipeline, and motion_clip slot."""
from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import Any

import pytest
from PIL import Image

import citeline.commentary.renderer as cr_mod
from citeline.commentary.spec_builder import (
    build_cards_from_spec,
    compile_storyboard_from_script,
)
from citeline.commentary.visual_gate import audit_storyboard_rhythm


def _make_minimal_episode(
    tmp_path: Path,
    *,
    shots: list[dict[str, Any]],
    sb_extra: dict[str, Any] | None = None,
    duration_sec: float = 0.5,
) -> Path:
    ep_dir = tmp_path / "ep_motion"
    (ep_dir / "audio").mkdir(parents=True, exist_ok=True)
    (ep_dir / "cards").mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (1260, 708), (30, 35, 50)).save(ep_dir / "cards" / "c1.png")

    sb: dict[str, Any] = {
        "show_name": "引线观察",
        "chapters": [{"id": 1, "label": "01 开场", "turns": [1]}],
        "shots": shots,
    }
    if sb_extra:
        sb.update(sb_extra)
    (ep_dir / "storyboard.json").write_text(json.dumps(sb, ensure_ascii=False), encoding="utf-8")
    (ep_dir / "audio" / "vo_manifest.json").write_text(
        json.dumps(
            {
                "duration_sec": duration_sec,
                "sentences": [
                    {
                        "id": "S001_1",
                        "tts_group": "S001",
                        "turn_idx": 1,
                        "speaker": "dawei",
                        "speaker_cn": "大维",
                        "text": "测试字幕。",
                        "a": 0.0,
                        "b": duration_sec,
                    }
                ],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    (ep_dir / "audio" / "vo_full.wav").write_bytes(b"RIFFfake")
    return ep_dir


def test_motion_studio_pure_source_migration_and_gitignore() -> None:
    repo_root = Path(__file__).resolve().parents[1]
    ms = repo_root / "motion_studio"
    assert (ms / "package.json").is_file()
    assert (ms / "tsconfig.json").is_file()
    assert (ms / "src" / "Root.tsx").is_file()
    assert (ms / "src" / "tokens.ts").is_file()
    assert not (ms / "node_modules").exists()
    assert not (ms / "out").exists()

    tokens_src = (ms / "src" / "tokens.ts").read_text(encoding="utf-8")
    assert 'DEFAULT_THEME_ID = "brand_purple"' in tokens_src

    gitignore = (repo_root / ".gitignore").read_text(encoding="utf-8")
    assert "motion_studio/node_modules/" in gitignore
    assert "motion_studio/out/" in gitignore


def test_resolve_fps_defaults_priority_and_validation() -> None:
    assert cr_mod._resolve_fps(None, {}, {}) == 30
    assert cr_mod._resolve_fps(None, {}, {"render": {"fps": 60}}) == 60
    assert cr_mod._resolve_fps(None, {"fps": 60}, {"render": {"fps": 30}}) == 60
    assert cr_mod._resolve_fps(60, {"fps": 30}, {"render": {"fps": 30}}) == 60
    assert cr_mod._resolve_fps(30, {"fps": 60}, {"render": {"fps": 60}}) == 30

    with pytest.raises(ValueError):
        cr_mod._resolve_fps(0, {}, {})
    with pytest.raises(ValueError):
        cr_mod._resolve_fps(-30, {}, {})
    with pytest.raises(ValueError):
        cr_mod._resolve_fps("not_a_number", {}, {})  # type: ignore[arg-type]


def test_renderer_30fps_default_and_60fps_pipeline_path(tmp_path: Path, monkeypatch) -> None:
    import citeline.produce.audio_sfx as sfx_mod

    recorded: list[dict[str, Any]] = []

    class _FakeStdin:
        def __init__(self, rec: dict[str, Any]) -> None:
            self._rec = rec

        def write(self, data: bytes) -> int:
            self._rec["frames"] += 1
            if self._rec["first_frame"] is None:
                self._rec["first_frame"] = data
            return len(data)

        def close(self) -> None:
            pass

    class _FakeProc:
        def __init__(self, cmd, *args, **kwargs) -> None:
            rec = {"cmd": list(cmd), "frames": 0, "first_frame": None}
            recorded.append(rec)
            self.stdin = _FakeStdin(rec)

        def wait(self) -> int:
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

    # 1. Default 30fps compatibility
    ep30 = _make_minimal_episode(
        tmp_path / "run30",
        shots=[{"from_s": 1, "to_s": 1, "asset": "cards/c1.png", "focus": False}],
        duration_sec=0.5,
    )
    out30 = ep30 / "out_30.mp4"
    cr_mod.render_commentary_episode(
        episode_dir=ep30,
        out_video=out30,
        duration_sec=0.5,
        skip_approval_check=True,
    )
    assert len(recorded) == 1
    cmd30 = recorded[0]["cmd"]
    assert cmd30[cmd30.index("-r") + 1] == "30"
    assert recorded[0]["frames"] == 15
    audit30 = json.loads((ep30 / "render_audit.json").read_text(encoding="utf-8"))
    assert audit30["fps"] == 30
    assert audit30["video"] == str(out30)

    # 2. Explicit 60fps via storyboard.json
    ep60 = _make_minimal_episode(
        tmp_path / "run60",
        shots=[{"from_s": 1, "to_s": 1, "asset": "cards/c1.png", "focus": False}],
        sb_extra={"fps": 60},
        duration_sec=0.5,
    )
    out60 = ep60 / "out_60.mp4"
    cr_mod.render_commentary_episode(
        episode_dir=ep60,
        out_video=out60,
        duration_sec=0.5,
        skip_approval_check=True,
    )
    assert len(recorded) == 2
    cmd60 = recorded[1]["cmd"]
    assert cmd60[cmd60.index("-r") + 1] == "60"
    assert recorded[1]["frames"] == 30
    audit60 = json.loads((ep60 / "render_audit.json").read_text(encoding="utf-8"))
    assert audit60["fps"] == 60

    # 3. Explicit fps kwarg overrides storyboard fps
    cr_mod.render_commentary_episode(
        episode_dir=ep30,
        out_video=ep30 / "out_kw60.mp4",
        duration_sec=0.5,
        skip_approval_check=True,
        fps=60,
    )
    assert len(recorded) == 3
    cmd_kw = recorded[2]["cmd"]
    assert cmd_kw[cmd_kw.index("-r") + 1] == "60"
    assert recorded[2]["frames"] == 30


def test_renderer_fullscreen_motion_clip_slot_and_fallback(tmp_path: Path, monkeypatch) -> None:
    import citeline.produce.audio_sfx as sfx_mod

    # Solid teal RGB frame emitted by our stubbed ffmpeg decoder for the fullscreen motion clip
    clip_rgb = (18, 160, 140)
    raw_clip_frame = Image.new("RGB", (cr_mod.W, cr_mod.H), clip_rgb).tobytes()

    decoder_calls: list[list[str]] = []
    encoder_calls: list[dict[str, Any]] = []

    class _FakeDecoderStdout:
        def __init__(self, total_emit: int = 3) -> None:
            self._left = total_emit
            self.closed = False

        def read(self, n: int) -> bytes:
            if self._left <= 0:
                return b""
            self._left -= 1
            return raw_clip_frame

        def close(self) -> None:
            self.closed = True

    class _FakeEncoderStdin:
        def __init__(self, rec: dict[str, Any]) -> None:
            self._rec = rec

        def write(self, data: bytes) -> int:
            self._rec["frames"] += 1
            self._rec["last_frame"] = data
            return len(data)

        def close(self) -> None:
            pass

    class _FakePopen:
        def __init__(self, cmd, *args, **kwargs) -> None:
            cmd_list = list(cmd)
            if "pipe:1" in cmd_list:
                decoder_calls.append(cmd_list)
                self.stdout = _FakeDecoderStdout(total_emit=3)
                self.stdin = None
            else:
                rec = {"cmd": cmd_list, "frames": 0, "last_frame": None}
                encoder_calls.append(rec)
                self.stdin = _FakeEncoderStdin(rec)
                self.stdout = None
            self._terminated = False

        def poll(self):
            return 0

        def terminate(self) -> None:
            self._terminated = True

        def wait(self, timeout=None) -> int:
            return 0

    monkeypatch.setattr(cr_mod, "_has_nvenc", lambda: False)
    monkeypatch.setattr(subprocess, "Popen", _FakePopen)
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

    # 1. Fullscreen motion_clip without asset, rendered at 60fps (clip has only 3 frames -> holds last frame for 30 frames)
    ep = _make_minimal_episode(
        tmp_path / "ep_clip",
        shots=[
            {
                "from_s": 1,
                "to_s": 1,
                "motion_clip": "motion/doc_scroll.mp4",
                "stage_mode": "fullbleed",
                "overlay_subtitles": False,
                "overlay_chapters": False,
            }
        ],
        sb_extra={"fps": 60},
        duration_sec=0.5,
    )
    (ep / "motion").mkdir(parents=True, exist_ok=True)
    (ep / "motion" / "doc_scroll.mp4").write_bytes(b"fake-mp4-bytes")

    cr_mod.render_commentary_episode(
        episode_dir=ep,
        out_video=ep / "out_clip_60.mp4",
        duration_sec=0.5,
        skip_approval_check=True,
    )
    assert len(decoder_calls) == 1
    assert any("fps=60" in arg for arg in decoder_calls[0])
    assert any("1920:1080" in arg for arg in decoder_calls[0])
    assert len(encoder_calls) == 1
    assert encoder_calls[0]["frames"] == 30

    # Verify top-left pixel is the fullscreen clip's RGB (not studio purple background)
    last_im = Image.frombytes("RGB", (cr_mod.W, cr_mod.H), encoder_calls[0]["last_frame"])
    assert last_im.getpixel((10, 10)) == clip_rgb
    assert last_im.getpixel((1900, 10)) == clip_rgb

    # 2. Missing motion_clip with NO fallback asset must raise FileNotFoundError
    ep_missing = _make_minimal_episode(
        tmp_path / "ep_missing",
        shots=[{"from_s": 1, "to_s": 1, "motion_clip": "motion/nope.mp4"}],
        duration_sec=0.5,
    )
    with pytest.raises(FileNotFoundError, match="motion_clip"):
        cr_mod.render_commentary_episode(
            episode_dir=ep_missing,
            out_video=ep_missing / "out.mp4",
            duration_sec=0.5,
            skip_approval_check=True,
        )

    # 3. Missing motion_clip WITH fallback asset gracefully falls back to studio card
    ep_fb = _make_minimal_episode(
        tmp_path / "ep_fb",
        shots=[{"from_s": 1, "to_s": 1, "asset": "cards/c1.png", "motion_clip": "motion/missing.mp4"}],
        duration_sec=0.5,
    )
    cr_mod.render_commentary_episode(
        episode_dir=ep_fb,
        out_video=ep_fb / "out_fb.mp4",
        duration_sec=0.5,
        skip_approval_check=True,
    )
    assert len(encoder_calls) == 2
    assert encoder_calls[1]["frames"] == 15


def test_spec_builder_and_visual_gate_support_motion_clip_and_fps(tmp_path: Path) -> None:
    ep_dir = tmp_path / "ep_spec"
    (ep_dir / "motion").mkdir(parents=True)
    (ep_dir / "motion" / "m1.mp4").write_bytes(b"fake-mp4")

    spec = {
        "fps": 60,
        "cards": [
            {"id": "c1", "type": "dark_chapter", "headline": "标题", "gold_lines": ["要点"]},
            {"id": "m1", "type": "motion_clip", "src": "motion/m1.mp4", "motion_kind": "doc_scroll_highlight"},
        ],
    }
    md = ep_dir / "script.md"
    md.write_text(
        "<!-- CHAPTER: 01 开场 -->\n"
        "<!-- CARD: c1 -->\n"
        "**小夏**：开场白。\n\n"
        "<!-- CARD: m1 -->\n"
        "**大维**：看财政部原文。\n",
        encoding="utf-8",
    )

    sb, warns = compile_storyboard_from_script(md, spec)
    assert warns == []
    assert sb["fps"] == 60
    assert sb["shots"][0] == {"from_s": 1, "to_s": 1, "asset": "cards/c1.png", "focus": False}
    assert sb["shots"][1] == {
        "from_s": 2,
        "to_s": 2,
        "motion_clip": "motion/m1.mp4",
        "stage_mode": "fullbleed",
        "focus": False,
        "motion_kind": "doc_scroll_highlight",
    }

    res = build_cards_from_spec(spec, out_dir=ep_dir, run_gate=False)
    assert res["ok"] is True
    assert any("m1.mp4" in p for p in res["custom_checked"])

    # Missing motion_clip raises FileNotFoundError in build_cards_from_spec
    bad_spec = {"cards": [{"id": "m_bad", "type": "motion_clip", "src": "motion/absent.mp4"}]}
    with pytest.raises(FileNotFoundError, match="motion_clip"):
        build_cards_from_spec(bad_spec, out_dir=ep_dir, run_gate=False)

    # visual_gate rhythm audit counts motion_clip shots as motion
    rhythm = audit_storyboard_rhythm(
        [
            {"asset_path": "cards/c1.png", "a": 0.0, "b": 8.0, "chapter_id": 1},
            {"motion_clip": "motion/m1.mp4", "a": 8.0, "b": 18.0, "chapter_id": 1},
        ]
    )
    assert rhythm["motion_clips"] == 1
