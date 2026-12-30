"""Regression tests for the subtle Ken Burns push-in on fullbleed static commentary cards
and for Remotion motion-prop passthrough / fps handling in ``spec_builder``.

All renderer tests stub ffmpeg (fake ``subprocess.Popen``) and capture raw RGB frames, so they run without ffmpeg/GPU
and never depend on local ``profiles/`` assets (avatars are generated under ``tmp_path``).
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest
from PIL import Image

import citeline.commentary.renderer as cr_mod
from citeline.commentary.spec_builder import build_cards_from_spec, sync_motion_props_with_vo

BG = (20, 22, 40)
TEXT = (250, 250, 250)
TEXT_BOX = (400, 300, 800, 360)  # x0, y0, x1, y1 of the synthetic "body text" block
HL_RECT = {"x": 400, "y": 300, "w": 400, "h": 60}


# --------------------------------------------------------------------------------------
# Render harness (fake ffmpeg encoder that keeps only selected raw frames)
# --------------------------------------------------------------------------------------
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

    def close(self) -> None:  # noqa: D401 - file-like stub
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


def _make_text_card(path: Path) -> Image.Image:
    im = Image.new("RGB", (cr_mod.W, cr_mod.H), BG)
    im.paste(TEXT, TEXT_BOX)
    path.parent.mkdir(parents=True, exist_ok=True)
    im.save(path)
    return im


def _make_episode(
    root: Path,
    *,
    sentences: list[tuple[float, float]],
    shots: list[dict[str, Any]],
    fps: int = 10,
    with_highlight: bool = False,
) -> Path:
    ep = root / "ep"
    (ep / "audio").mkdir(parents=True, exist_ok=True)
    (ep / "cards").mkdir(parents=True, exist_ok=True)
    for name in ("left.png", "right.png"):
        Image.new("RGBA", (300, 400), (120, 140, 200, 255)).save(ep / name)
    _make_text_card(ep / "cards" / "doc_a.png")
    _make_text_card(ep / "cards" / "doc_b.png")
    Image.new("RGB", (1260, 708), (40, 60, 90)).save(ep / "cards" / "studio_c.png")
    if with_highlight:
        (ep / "cards" / "doc_a.hl.json").write_text(json.dumps({"rects": [HL_RECT]}), encoding="utf-8")

    sb = {
        "show_name": "引线观察",
        "fps": fps,
        "hosts": {
            "left": {"id": "xiaoxia", "name": "小夏", "avatar": str(ep / "left.png")},
            "right": {"id": "dawei", "name": "大维", "avatar": str(ep / "right.png")},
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
                "speaker": "dawei",
                "speaker_cn": "大维",
                "text": "测试字幕。",
                "a": a,
                "b": b,
            }
            for i, (a, b) in enumerate(sentences)
        ],
    }
    (ep / "audio" / "vo_manifest.json").write_text(json.dumps(manifest, ensure_ascii=False), encoding="utf-8")
    (ep / "audio" / "vo_full.wav").write_bytes(b"RIFFfake")
    return ep


def _static_fb_shot(asset: str, from_s: int, to_s: int, **extra: Any) -> dict[str, Any]:
    return {
        "from_s": from_s,
        "to_s": to_s,
        "asset": asset,
        "stage_mode": "fullbleed",
        "overlay_subtitles": False,
        "overlay_chapters": False,
        **extra,
    }


def _frame_img(data: bytes) -> Image.Image:
    return Image.frombytes("RGB", (cr_mod.W, cr_mod.H), data)


def _audit(ep: Path) -> dict[str, Any]:
    return json.loads((ep / "render_audit.json").read_text(encoding="utf-8"))


def _render(ep: Path, **kwargs: Any) -> Path:
    return cr_mod.render_commentary_episode(
        episode_dir=ep,
        out_video=ep / "out.mp4",
        skip_approval_check=True,
        **kwargs,
    )


# --------------------------------------------------------------------------------------
# Pure helper tests
# --------------------------------------------------------------------------------------
def test_ken_burns_zoom_curve_is_restrained_smoothstep() -> None:
    assert cr_mod.KEN_BURNS_MAX_ZOOM == pytest.approx(1.035)
    assert cr_mod._ken_burns_zoom(0.0) == pytest.approx(1.0)
    assert cr_mod._ken_burns_zoom(1.0) == pytest.approx(1.035)
    assert cr_mod._ken_burns_zoom(0.5) == pytest.approx(1.0175)
    # clamps outside [0, 1] and is monotonic
    assert cr_mod._ken_burns_zoom(-3.0) == pytest.approx(1.0)
    assert cr_mod._ken_burns_zoom(9.0) == pytest.approx(1.035)
    samples = [cr_mod._ken_burns_zoom(i / 20) for i in range(21)]
    assert samples == sorted(samples)
    # smoothstep: ease-in/ease-out (slower than linear near both ends)
    assert cr_mod._ken_burns_zoom(0.1) - 1.0 < 0.1 * 0.035
    assert 1.035 - cr_mod._ken_burns_zoom(0.9) < 0.1 * 0.035


def test_apply_ken_burns_zoom_preserves_size_and_scales_about_center() -> None:
    src = Image.new("RGB", (cr_mod.W, cr_mod.H), BG)
    src.paste(TEXT, TEXT_BOX)
    assert cr_mod._apply_ken_burns_zoom(src, 1.0) is src
    z = 1.035
    out = cr_mod._apply_ken_burns_zoom(src, z)
    assert out.size == src.size
    # Left edge of the box moves outward from center: x=400 -> 960 + (400-960)*z
    expect_left = 960 + (TEXT_BOX[0] - 960) * z
    assert out.getpixel((int(expect_left) - 3, 330)) == BG
    assert out.getpixel((int(expect_left) + 3, 330)) == TEXT
    # Center pixel of the frame stays put
    assert out.getpixel((960, 540)) == BG


# --------------------------------------------------------------------------------------
# End-to-end renderer behaviour (stubbed ffmpeg)
# --------------------------------------------------------------------------------------
def test_static_fullbleed_card_pushes_in_between_first_and_last_frame(tmp_path: Path, monkeypatch) -> None:
    rec = _install_fake_encoder(monkeypatch, keep={0, 19})
    ep = _make_episode(
        tmp_path,
        sentences=[(0.0, 2.0)],
        shots=[_static_fb_shot("cards/doc_a.png", 1, 1)],
    )
    _render(ep)
    assert rec.frames == 20
    first, last = _frame_img(rec.kept[0]), _frame_img(rec.kept[19])

    # First frame: zoom == 1.0 exactly, so pixel-identical to the source card
    src = Image.open(ep / "cards" / "doc_a.png").convert("RGB")
    assert list(first.getdata()) == list(src.getdata())

    # Last frame: zoom ~= 1.035 * smoothstep(1.9/2.0) -> text box edge pushed outward from center
    z_last = cr_mod._ken_burns_zoom(19 / 10 / 2.0)
    assert 1.03 < z_last <= 1.035
    exp_left = 960 + (TEXT_BOX[0] - 960) * z_last
    assert first.getpixel((int(exp_left) - 3, 330)) == BG  # originally outside the box
    assert last.getpixel((int(exp_left) + 3, 330)) == TEXT  # box edge has moved outward
    assert last.getpixel((960, 540)) == BG

    audit = _audit(ep)
    assert audit["subtle_ken_burns_enabled"] is True
    assert audit["ken_burns_clip_count"] == 1
    assert audit["ken_burns_clips"][0]["asset"] == "doc_a.png"


def test_studio_stage_and_chapter_bar_are_not_scaled(tmp_path: Path, monkeypatch) -> None:
    # Studio shot (avatar stage) must be byte-identical with Ken Burns on vs off
    studio_shots = [{"from_s": 1, "to_s": 1, "asset": "cards/studio_c.png", "focus": False}]
    frames: dict[bool, dict[int, bytes]] = {}
    for enabled in (True, False):
        rec = _install_fake_encoder(monkeypatch, keep={0, 9})
        ep = _make_episode(tmp_path / f"studio_{enabled}", sentences=[(0.0, 1.0)], shots=studio_shots)
        _render(ep, enable_subtle_ken_burns=enabled)
        frames[enabled] = dict(rec.kept)
        assert _audit(ep)["ken_burns_clip_count"] == 0
    assert frames[True][0] == frames[False][0]
    assert frames[True][9] == frames[False][9]

    # Fullbleed static shot with subtitle + chapter overlays: bottom chapter bar pixels are identical on/off
    bar: dict[bool, Image.Image] = {}
    for enabled in (True, False):
        rec = _install_fake_encoder(monkeypatch, keep={9})
        shot = _static_fb_shot("cards/doc_a.png", 1, 1, overlay_subtitles=True, overlay_chapters=True)
        ep = _make_episode(tmp_path / f"bar_{enabled}", sentences=[(0.0, 1.0)], shots=[shot])
        _render(ep, enable_subtle_ken_burns=enabled)
        bar[enabled] = _frame_img(rec.kept[9]).crop((0, 1020, cr_mod.W, cr_mod.H))
    assert list(bar[True].getdata()) == list(bar[False].getdata())


def test_highlight_is_composited_before_zoom_zero_drift(tmp_path: Path, monkeypatch) -> None:
    fps = 10
    rec = _install_fake_encoder(monkeypatch, keep={14})
    ep = _make_episode(
        tmp_path,
        sentences=[(0.0, 1.5)],
        shots=[
            _static_fb_shot(
                "cards/doc_a.png",
                1,
                1,
                highlight_start_sec=0.0,
                highlight_meta="cards/doc_a.hl.json",
            )
        ],
        fps=fps,
        with_highlight=True,
    )
    _render(ep)
    assert rec.frames == 15
    last = _frame_img(rec.kept[14])

    card = Image.open(ep / "cards" / "doc_a.png").convert("RGBA")
    t_last = 14 / fps
    z = cr_mod._ken_burns_zoom(t_last / 1.5)
    highlighted = cr_mod._apply_dynamic_highlight_sweep(card, [HL_RECT], t_last, 0.0, sweep_dur=0.48)
    expected = cr_mod._apply_ken_burns_zoom(highlighted, z).convert("RGB")
    # Highlight box + text scale together: frame == zoom(highlight(card)) with ZERO pixel difference
    assert list(last.getdata()) == list(expected.getdata())

    # Negative control: zooming first and highlighting afterwards would drift the box vs the body text
    drifted = cr_mod._apply_dynamic_highlight_sweep(
        cr_mod._apply_ken_burns_zoom(card, z), [HL_RECT], t_last, 0.0, sweep_dur=0.48
    ).convert("RGB")
    assert list(last.getdata()) != list(drifted.getdata())

    audit = _audit(ep)
    assert audit["dynamic_highlights_applied"] and audit["dynamic_highlights_applied"][0]["rects"] == 1
    assert audit["ken_burns_clip_count"] == 1


def test_disabled_ken_burns_keeps_static_frames_and_audit_counts(tmp_path: Path, monkeypatch) -> None:
    sentences = [(0.0, 1.0), (1.0, 2.0), (2.0, 3.0), (3.0, 4.0)]
    shots = [
        _static_fb_shot("cards/doc_a.png", 1, 2),  # two contiguous sentences -> ONE run
        {"from_s": 3, "to_s": 3, "asset": "cards/studio_c.png", "focus": False},  # studio: never zoomed
        _static_fb_shot("cards/doc_b.png", 4, 4),  # second static run
    ]

    # Disabled: every frame of a static card is identical to the source and audit reports zero
    rec_off = _install_fake_encoder(monkeypatch, keep={0, 5, 19})
    ep_off = _make_episode(tmp_path / "off", sentences=sentences, shots=shots)
    _render(ep_off, enable_subtle_ken_burns=False)
    assert rec_off.frames == 40
    assert rec_off.kept[0] == rec_off.kept[5] == rec_off.kept[19]
    src = Image.open(ep_off / "cards" / "doc_a.png").convert("RGB")
    assert list(_frame_img(rec_off.kept[19]).getdata()) == list(src.getdata())
    audit_off = _audit(ep_off)
    assert audit_off["subtle_ken_burns_enabled"] is False
    assert audit_off["ken_burns_clip_count"] == 0
    assert audit_off["ken_burns_clips"] == []

    # Default (enabled): two distinct static runs counted, studio shot excluded, frames evolve
    rec_on = _install_fake_encoder(monkeypatch, keep={0, 19})
    ep_on = _make_episode(tmp_path / "on", sentences=sentences, shots=shots)
    _render(ep_on)
    assert rec_on.frames == 40
    assert rec_on.kept[0] != rec_on.kept[19]
    audit_on = _audit(ep_on)
    assert audit_on["subtle_ken_burns_enabled"] is True
    assert audit_on["ken_burns_clip_count"] == 2
    assert [c["asset"] for c in audit_on["ken_burns_clips"]] == ["doc_a.png", "doc_b.png"]
    assert audit_on["ken_burns_clips"][0]["end_sec"] == pytest.approx(2.0)


def test_ken_burns_rejects_shrinking_zoom(tmp_path: Path, monkeypatch) -> None:
    _install_fake_encoder(monkeypatch, keep=set())
    ep = _make_episode(tmp_path, sentences=[(0.0, 1.0)], shots=[_static_fb_shot("cards/doc_a.png", 1, 1)])
    with pytest.raises(ValueError, match="ken_burns_max_zoom"):
        _render(ep, ken_burns_max_zoom=0.9)


# --------------------------------------------------------------------------------------
# spec_builder: dynamic Remotion block passthrough + fps
# --------------------------------------------------------------------------------------
VO = {
    "sentences": [
        {"tts_group": "S001", "a": 10.0, "b": 20.0, "text": "我们先看第一项数据，再看第二项数据。"},
    ]
}


def _kw_items(key_extra: dict[str, Any] | None = None) -> list[dict[str, Any]]:
    extra = key_extra or {}
    return [
        {"label": "A", "trigger_keyword": "第一项数据", **extra},
        {"label": "B", "trigger_keyword": "第二项数据", **extra},
    ]


def test_sync_subtractive_bar_chart_rows_use_seconds_not_frames() -> None:
    card = {
        "id": "bars",
        "type": "motion_clip",
        "remotion_composition": "SubtractiveBarChart",
        "props": {"heading": "对照", "rows": _kw_items({"sub": "", "value": 1})},
    }
    p = sync_motion_props_with_vo(card, VO, 1, 1, fps=30)
    r0, r1 = p["rows"]
    # "第一项数据" at char 4/16 of a 10s sentence -> 12.5s -> 2.5s into the shot; second at 6.875s
    assert r0["enterSec"] == pytest.approx(2.5)
    assert r1["enterSec"] == pytest.approx(6.875)
    assert "enterFrame" not in r0 and "blurFrame" not in r0
    assert r0["blurSec"] is not None and r0["blurSec"] > r0["enterSec"]
    assert r1["blurSec"] is None
    assert p["durationInFrames"] == 300 and p["fps"] == 30
    # restoreAllAtSec is only for layered/cutout scenes
    assert "restoreAllAtSec" not in p


def test_sync_layered_nodes_seconds_vs_timeline_nodes_frames() -> None:
    layered = {
        "id": "mech",
        "type": "layered_svg_scene",
        "remotion_composition": "LayeredSvgScene",
        "props": {"heading": "传导", "nodes": _kw_items()},
    }
    timeline = {
        "id": "tl",
        "type": "motion_clip",
        "remotion_composition": "TimelineProgression",
        "props": {"nodes": _kw_items()},
    }
    pl = sync_motion_props_with_vo(layered, VO, 1, 1, fps=60)
    n0, n1 = pl["nodes"]
    assert n0["enterSec"] == pytest.approx(2.5) and n1["enterSec"] == pytest.approx(6.875)
    assert "enterFrame" not in n0
    assert n1["blurSec"] is None
    assert pl["restoreAllAtSec"] == pytest.approx(6.875 + 1.6)
    assert pl["fps"] == 60 and pl["durationInFrames"] == 600  # seconds props are fps-independent, duration is not

    pt = sync_motion_props_with_vo(timeline, VO, 1, 1, fps=60)
    t0, t1 = pt["nodes"]
    assert t0["enterFrame"] == 150 and t1["enterFrame"] == 412  # round(6.875 * 60) == round(412.5) == 412 (banker's rounding)
    assert "enterSec" not in t0
    assert t0["blurFrame"] is not None and t1["blurFrame"] is None
    assert [t0["enterFrame"], t1["enterFrame"]] == sorted([t0["enterFrame"], t1["enterFrame"]])


def test_sync_cutout_annotations_progressive_ledger_and_doc_scroll() -> None:
    cutout = {
        "id": "chip",
        "type": "cutout_annotated",
        "remotion_composition": "CutoutAnnotated",
        "props": {
            "heading": "拆解",
            "annotations": [
                {"id": "a", "label": "A", "trigger_keyword": "第一项数据", "enterSec": 0.6},
                {"id": "b", "label": "B", "trigger_keyword": "第二项数据", "enterSec": 2.3},
            ],
        },
    }
    pc = sync_motion_props_with_vo(cutout, VO, 1, 1)
    a0, a1 = pc["annotations"]
    assert a0["enterSec"] == pytest.approx(2.5) and a1["enterSec"] == pytest.approx(6.875)
    assert a1["blurSec"] is None and pc["restoreAllAtSec"] > a1["enterSec"]

    ledger = {
        "id": "led",
        "type": "motion_clip",
        "remotion_composition": "ProgressiveLedger",
        "props": {"rows": _kw_items({"value": 1})},
    }
    p30 = sync_motion_props_with_vo(ledger, VO, 1, 1, fps=30)
    p60 = sync_motion_props_with_vo(ledger, VO, 1, 1, fps=60)
    assert p30["rows"][0]["enterFrame"] == 75 and p60["rows"][0]["enterFrame"] == 150
    assert "enterSec" not in p30["rows"][0]
    assert p30["rows"][0]["blurFrame"] is not None and p30["rows"][1]["blurFrame"] is None

    doc = {
        "id": "doc",
        "type": "motion_clip",
        "remotion_composition": "DocScrollHighlight",
        "props": {"highlight_trigger": "第二项数据"},
    }
    d30 = sync_motion_props_with_vo(doc, VO, 1, 1, fps=30)
    d60 = sync_motion_props_with_vo(doc, VO, 1, 1, fps=60)
    assert d30["highlightStartFrame"] == 206 and d60["highlightStartFrame"] == 412  # round(6.875*30)=206, round(6.875*60)=412 (banker's rounding)
    assert d30["fps"] == 30 and d60["fps"] == 60


def test_build_cards_syncs_remotion_props_from_storyboard_and_passes_through_without(tmp_path: Path) -> None:
    fake_studio = tmp_path / "motion_studio"
    remotion_bin = fake_studio / "node_modules" / ".bin" / "remotion.cmd"
    remotion_bin.parent.mkdir(parents=True)
    remotion_bin.write_text("@echo off\n", encoding="utf-8")

    captured: list[dict[str, Any]] = []

    def _fake_run(cmd, cwd=None, **kwargs):
        for arg in cmd:
            if arg.startswith("--props="):
                captured.append(json.loads(Path(arg.split("=", 1)[1]).read_text(encoding="utf-8")))
        out_file = Path(cmd[4])
        out_file.parent.mkdir(parents=True, exist_ok=True)
        out_file.write_bytes(b"mp4-bytes")

        class _R:
            returncode = 0
            stdout = "ok"

        return _R()

    spec = {
        "fps": 60,
        "cards": [
            {
                "id": "mech",
                "type": "layered_svg_scene",
                "src": "motion/mech.mp4",
                "remotion_composition": "LayeredSvgScene",
                "props": {"heading": "传导", "nodes": _kw_items()},
            }
        ],
    }
    storyboard = {"shots": [{"from_s": 1, "to_s": 1, "motion_clip": "motion/mech.mp4", "stage_mode": "fullbleed"}]}

    with patch("citeline.commentary.spec_builder.os.name", "nt"), patch(
        "citeline.commentary.spec_builder.subprocess.run", side_effect=_fake_run
    ):
        # 1. With storyboard + vo manifest: trigger keywords are resolved and fps/duration travel together
        res = build_cards_from_spec(
            spec,
            out_dir=tmp_path / "ep_sync",
            run_gate=False,
            motion_studio_dir=fake_studio,
            storyboard=storyboard,
            vo_manifest=VO,
        )
        assert res["ok"] is True and res["generated"] == ["mech"]
        props = captured[0]
        assert props["fps"] == 60 and props["durationInFrames"] == 600
        assert props["nodes"][0]["enterSec"] == pytest.approx(2.5)
        assert props["nodes"][1]["blurSec"] is None

        # 2. Without storyboard/manifest: props pass through verbatim (+ fps) -- no surprise durationInFrames
        res2 = build_cards_from_spec(
            spec,
            out_dir=tmp_path / "ep_plain",
            run_gate=False,
            motion_studio_dir=fake_studio,
        )
        assert res2["generated"] == ["mech"]
        plain = captured[1]
        assert plain["fps"] == 60
        assert "durationInFrames" not in plain
        assert "enterSec" not in plain["nodes"][0]

    # The caller's spec dict is never mutated by the sync pass
    assert "enterSec" not in spec["cards"][0]["props"]["nodes"][0]
