"""Regression tests for research-visuals card types in commentary spec_builder & visual_gate."""

from __future__ import annotations

from pathlib import Path

import pytest

from citeline.commentary.spec_builder import build_cards_from_spec, compile_storyboard_from_script
from citeline.commentary.visual_gate import audit_storyboard_rhythm


def test_spec_builder_supports_cutout_layered_and_html_svg(tmp_path: Path) -> None:
    visuals_dir = tmp_path / "visuals"
    motion_dir = tmp_path / "motion"
    visuals_dir.mkdir(parents=True)
    motion_dir.mkdir(parents=True)

    (visuals_dir / "chip.png").write_bytes(b"png")
    (visuals_dir / "chart.png").write_bytes(b"png")
    (motion_dir / "mech.mp4").write_bytes(b"mp4")

    script_md = tmp_path / "script.md"
    script_md.write_text(
        "\n".join(
            [
                "<!-- CHAPTER: 01 拆解 -->",
                "<!-- CARD: chip_cutout -->",
                "**大维**：我们来看芯片先进封装的内部结构。",
                "<!-- CARD: mech_flow -->",
                "**大维**：接着看专项资金如何传导到基层。",
                "<!-- CARD: burden_chart -->",
                "**小夏**：那具体分担比例差多少？",
            ]
        ),
        encoding="utf-8",
    )

    spec = {
        "cards": [
            {"id": "chip_cutout", "type": "cutout_annotated", "src": "visuals/chip.png"},
            {"id": "mech_flow", "type": "layered_svg_scene", "src": "motion/mech.mp4"},
            {"id": "burden_chart", "type": "html_svg", "src": "visuals/chart.png"},
        ]
    }

    sb, warnings = compile_storyboard_from_script(script_md, spec)
    assert warnings == []
    assert len(sb["shots"]) == 3

    s0, s1, s2 = sb["shots"]
    assert s0["asset"] == "visuals/chip.png"
    assert s0["illustrative"] is True
    assert s0["diagram_badge"] == "示意图"

    assert s1["motion_clip"] == "motion/mech.mp4"
    assert s1["illustrative"] is True
    assert s1["diagram_badge"] == "分层示意图"
    assert s1["motion_kind"] == "layered_svg_scene"

    assert s2["asset"] == "visuals/chart.png"
    assert s2["render_engine"] == "html_svg_2x"

    res = build_cards_from_spec(spec, out_dir=tmp_path, run_gate=False)
    assert res["ok"] is True
    assert len(res["custom_checked"]) == 3


def test_spec_builder_fails_on_missing_cutout_asset(tmp_path: Path) -> None:
    spec = {
        "cards": [
            {"id": "missing_cutout", "type": "cutout_annotated", "src": "visuals/missing.png"},
        ]
    }
    with pytest.raises(FileNotFoundError):
        build_cards_from_spec(spec, out_dir=tmp_path, run_gate=False)


def test_slideshow_risk_recognizes_research_visuals_assets() -> None:
    timeline = [
        {"asset": "visuals/chip_cutout.png", "start": 0.0, "end": 10.0, "chapter_id": 1},
        {"asset": "visuals/policy_map_01.png", "start": 10.0, "end": 20.0, "chapter_id": 1},
        {"asset": "visuals/mechanism_diagram.png", "start": 20.0, "end": 30.0, "chapter_id": 2},
        {"asset": "visuals/visual_compare.png", "start": 30.0, "end": 40.0, "chapter_id": 2},
    ]
    report = audit_storyboard_rhythm(timeline)
    assert not any("text_card_overreliance" in f for f in report["findings"])
