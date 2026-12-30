"""Regression tests for commentary rhythm gate (opening 30s static, >45s static vs motion MP4,
motion_ratio / 20-30s pacing metrics) and 1080p30/1080p60 fps propagation."""

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import patch

import pytest

from citeline.commentary.renderer import _resolve_fps
from citeline.commentary.spec_builder import (
    build_cards_from_spec,
    compile_storyboard_from_script,
    sync_motion_props_with_vo,
)
from citeline.commentary.visual_gate import (
    audit_storyboard_rhythm,
    audit_storyboard_transitions,
)


def test_opening_static_over_30s_flagged_and_motion_opening_clean() -> None:
    # Static opening shot > 30s must trigger explicit warning & risk flag
    static_open = [
        {"asset": "cards/c01_intro.png", "a": 0.0, "b": 34.0, "chapter_id": 1},
        {"asset": "charts/chart1.png", "a": 34.0, "b": 56.0, "chapter_id": 1},
        {"motion_clip": "motion/m1.mp4", "a": 56.0, "b": 80.0, "chapter_id": 2},
    ]
    res_bad = audit_storyboard_rhythm(static_open)
    assert res_bad["opening_shot_is_motion"] is False
    assert res_bad["opening_shot_duration_sec"] == 34.0
    assert res_bad["opening_static_warning"] is True
    assert any("opening_static_over_30s" in f for f in res_bad["findings"])
    assert any("opening_static_over_30s" in w for w in res_bad["rhythm_warnings"])
    assert res_bad["static_holds_over_45s"] == []

    # Dynamic MP4 / Remotion opening > 30s must NOT trigger opening_static_warning
    motion_open = [
        {"motion_clip": "motion/intro_hook.mp4", "a": 0.0, "b": 36.0, "chapter_id": 1},
        {"asset": "charts/chart1.png", "a": 36.0, "b": 60.0, "chapter_id": 1},
        {"asset": "cards/ev_doc.png", "a": 60.0, "b": 84.0, "chapter_id": 2},
    ]
    res_ok = audit_storyboard_rhythm(motion_open)
    assert res_ok["opening_shot_is_motion"] is True
    assert res_ok["opening_static_warning"] is False
    assert not any("opening_static_over_30s" in f for f in res_ok["findings"])


def test_static_over_45s_strictly_distinguishes_remotion_mp4() -> None:
    # A 52s static PNG must trigger static_hold_over_45s, while a 52s Remotion MP4 must NOT
    items = [
        {"motion_clip": "motion/timeline_remotion.mp4", "a": 0.0, "b": 52.0, "chapter_id": 1},
        {"asset": "cards/c02_static.png", "a": 52.0, "b": 104.0, "chapter_id": 2},
        {"asset": "charts/chart_data.png", "a": 104.0, "b": 124.0, "chapter_id": 2},
    ]
    res = audit_storyboard_rhythm(items)
    assert len(res["static_holds_over_45s"]) == 1
    assert res["static_holds_over_45s"][0]["asset"] == "c02_static.png"
    assert res["static_holds_over_45s"][0]["duration_sec"] == 52.0
    assert any("static_hold_over_45s" in f for f in res["findings"])
    assert any("static_hold_over_45s" in w for w in res["rhythm_warnings"])

    # Pure dynamic Remotion timeline >45s should have zero overlong/static warnings
    pure_motion = [
        {"motion_clip": "motion/timeline_remotion.mp4", "a": 0.0, "b": 55.0, "chapter_id": 1},
        {"asset": "cards/ev_doc.png", "a": 55.0, "b": 75.0, "chapter_id": 2},
    ]
    res_m = audit_storyboard_rhythm(pure_motion)
    assert res_m["static_holds_over_45s"] == []
    assert not any("static_hold_over_45s" in f for f in res_m["findings"])
    assert not any("overlong_holds" in f for f in res_m["findings"])


def test_rhythm_audit_exposes_motion_ratio_and_20_30s_pacing_metrics() -> None:
    # 4 clips totaling 100s -> avg 25.0s/card (within 20-30s), 1 motion clip (25s)
    items = [
        {"motion_clip": "motion/m_open.mp4", "a": 0.0, "b": 25.0, "chapter_id": 1},
        {"asset": "cards/ev_01.png", "a": 25.0, "b": 50.0, "chapter_id": 1},
        {"asset": "charts/chart_01.png", "a": 50.0, "b": 75.0, "chapter_id": 2},
        {"asset": "cards/ev_02.png", "a": 75.0, "b": 100.0, "chapter_id": 2},
    ]
    res = audit_storyboard_rhythm(items)
    assert res["total_clips"] == 4
    assert res["motion_clips"] == 1
    assert res["motion_ratio"] == pytest.approx(0.25, abs=1e-3)
    assert res["motion_duration_sec"] == 25.0
    assert res["motion_duration_ratio"] == pytest.approx(0.25, abs=1e-3)
    assert res["avg_sec_per_card"] == 25.0
    assert res["cards_per_minute"] == 2.4
    assert res["target_sec_per_card_range"] == [20.0, 30.0]
    assert res["pacing_in_target_range"] is True

    empty = audit_storyboard_rhythm([])
    assert empty["motion_ratio"] == 0.0
    assert empty["avg_sec_per_card"] == 0.0
    assert empty["static_holds_over_45s"] == []


def test_audit_storyboard_transitions_propagates_rhythm_warnings(tmp_path: Path) -> None:
    (tmp_path / "cards").mkdir()
    (tmp_path / "cards" / "c01.png").write_bytes(b"png")
    (tmp_path / "cards" / "c02.png").write_bytes(b"png")

    sb = {
        "chapters": [{"id": 1, "label": "开场", "turns": [1, 2]}],
        "shots": [
            {"from_s": 1, "to_s": 1, "asset": "cards/c01.png"},
            {"from_s": 2, "to_s": 2, "asset": "cards/c02.png"},
        ],
    }
    manifest = {
        "sentences": [
            {"tts_group": "S001", "turn_idx": 1, "speaker": "shenqing", "a": 0.0, "b": 48.0, "text": "开场"},
            {"tts_group": "S002", "turn_idx": 2, "speaker": "xiaoxia", "a": 48.0, "b": 70.0, "text": "追问"},
        ]
    }
    audit = audit_storyboard_transitions(sb, tmp_path, manifest=manifest)
    assert any("opening_static_over_30s" in w for w in audit["warnings"])
    assert any("static_hold_over_45s" in w for w in audit["warnings"])
    assert audit["rhythm_audit"]["motion_ratio"] == 0.0
    assert audit["rhythm_audit"]["avg_sec_per_card"] == 35.0
    assert audit["rhythm_audit"]["pacing_in_target_range"] is False


def test_fps_60_resolution_and_remotion_props_scaling(tmp_path: Path) -> None:
    # 1. Renderer _resolve_fps precedence
    assert _resolve_fps(None, {}, {}) == 30
    assert _resolve_fps(None, {}, {"render": {"fps": 60}}) == 60
    assert _resolve_fps(None, {"fps": 60}, {"render": {"fps": 30}}) == 60
    assert _resolve_fps(60, {"fps": 30}, {"render": {"fps": 30}}) == 60

    # 2. compile_storyboard_from_script forwards fps=60
    (tmp_path / "cards").mkdir()
    (tmp_path / "cards" / "c1.png").write_bytes(b"png")
    md = tmp_path / "script.md"
    md.write_text("<!-- CHAPTER: 01 测试 -->\n<!-- CARD: c1 -->\n**小夏**：测试六十帧。\n", encoding="utf-8")
    spec = {"fps": 60, "cards": [{"id": "c1", "type": "custom_png", "src": "cards/c1.png"}]}
    sb, _ = compile_storyboard_from_script(md, spec)
    assert sb["fps"] == 60

    # 3. sync_motion_props_with_vo respects props["fps"]=60 without clobbering to 30
    vo_manifest = {
        "sentences": [
            {"tts_group": "S001", "a": 10.0, "b": 20.0, "text": "我们先看第一项数据，再看第二项数据。"},
        ]
    }
    card_60 = {
        "id": "ledger_60",
        "type": "motion_clip",
        "props": {
            "fps": 60,
            "highlight_trigger": "第一项数据",
            "rows": [
                {"label": "A", "trigger_keyword": "第一项数据"},
                {"label": "B", "trigger_keyword": "第二项数据"},
            ],
        },
    }
    p60 = sync_motion_props_with_vo(card_60, vo_manifest, 1, 1)
    assert p60["fps"] == 60
    assert p60["durationInFrames"] == 600
    assert p60["rows"][0]["enterFrame"] < p60["rows"][1]["enterFrame"]
    assert p60["rows"][0]["blurFrame"] is not None

    # Compare against explicit fps=30: durationInFrames and enterFrames scale ~2x
    p30 = sync_motion_props_with_vo(card_60, vo_manifest, 1, 1, fps=30)
    assert p30["fps"] == 30
    assert p30["durationInFrames"] == 300
    assert p60["highlightStartFrame"] == pytest.approx(p30["highlightStartFrame"] * 2, abs=1)

    # 4. build_cards_from_spec passes fps=60 into Remotion props JSON
    fake_studio = tmp_path / "motion_studio"
    remotion_bin = fake_studio / "node_modules" / ".bin" / "remotion.cmd"
    remotion_bin.parent.mkdir(parents=True)
    remotion_bin.write_text("@echo off\n", encoding="utf-8")
    captured_props: dict = {}

    def _fake_run(cmd, cwd=None, **kwargs):
        for arg in cmd:
            if arg.startswith("--props="):
                pf = Path(arg.split("=", 1)[1])
                captured_props.update(json.loads(pf.read_text(encoding="utf-8")))
        out_file = Path(cmd[4])
        out_file.parent.mkdir(parents=True, exist_ok=True)
        out_file.write_bytes(b"mp4-bytes")

        class _R:
            returncode = 0
            stdout = "ok"

        return _R()

    spec_remotion = {
        "fps": 60,
        "cards": [
            {
                "id": "m60",
                "type": "layered_svg_scene",
                "src": "motion/m60.mp4",
                "remotion_composition": "LayeredSvgScene",
                "props": {"heading": "60fps测试"},
            }
        ],
    }
    with patch("citeline.commentary.spec_builder.os.name", "nt"), patch(
        "citeline.commentary.spec_builder.subprocess.run", side_effect=_fake_run
    ):
        res = build_cards_from_spec(
            spec_remotion,
            out_dir=tmp_path / "ep60",
            run_gate=False,
            motion_studio_dir=fake_studio,
        )
    assert res["ok"] is True
    assert captured_props["fps"] == 60
