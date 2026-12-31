"""Regression tests proving visual profile extraction SSOT across handoff and memory ingest."""

from __future__ import annotations

import json
from pathlib import Path

import yaml

from citeline.commentary.handoff import _build_visual_profile_from_cards_spec
from citeline.memory.ingest import extract_visual_profile
from citeline.shared.visual_profile import (
    REAL_MEDIA_CARD_TYPES,
    SVG_CARD_TYPES,
    empty_visual_profile,
    extract_visual_profile_from_cards,
    extract_visual_profile_from_spec,
)


def test_mixed_cards_spec_produces_identical_profile_across_call_sites(tmp_path: Path) -> None:
    assert SVG_CARD_TYPES == {"html_svg", "custom_svg"}
    assert REAL_MEDIA_CARD_TYPES == {
        "news_photo",
        "real_photo",
        "photo",
        "map",
        "map_anchor",
        "cutout_annotated",
    }

    spec = {
        "visual_treatment": {
            "hero_motif": "双轨证据账本",
        },
        "cards": [
            {"type": "motion_clip", "remotion_composition": "MicroBillLedger"},
            {"card_type": "html_svg"},
            {"kind": "custom_svg"},
            {"type": "news_photo"},
            {"type": "REAL_PHOTO"},
            {"type": "photo"},
            {"type": "map"},
            {"type": "map_anchor"},
            {"type": "cutout_annotated"},
            {"composition": "DocScrollHighlight"},
            {"component": "TrendRibbon"},
            {"comp": "SplitCompare"},
            {"type": "webpage_evidence"},
        ],
    }

    ep_dir = tmp_path / "ep_mixed"
    ep_dir.mkdir()
    (ep_dir / "cards_spec.yaml").write_text(
        yaml.safe_dump(spec, allow_unicode=True, sort_keys=False),
        encoding="utf-8",
    )

    from_handoff = _build_visual_profile_from_cards_spec(spec)
    from_ingest = extract_visual_profile(ep_dir)
    from_shared = extract_visual_profile_from_spec(spec)

    assert from_handoff == from_ingest == from_shared
    assert from_shared["opening_style"] == "motion_clip:MicroBillLedger"
    assert from_shared["hero_motif"] == "双轨证据账本"
    assert from_shared["custom_svg_count"] == 2
    assert from_shared["real_media_count"] == 6
    assert from_shared["remotion_mix"] == {
        "MicroBillLedger": 1,
        "DocScrollHighlight": 1,
        "TrendRibbon": 1,
        "SplitCompare": 1,
    }
    assert from_shared["card_type_mix"] == {
        "motion_clip": 4,
        "html_svg": 1,
        "custom_svg": 1,
        "news_photo": 1,
        "real_photo": 1,
        "photo": 1,
        "map": 1,
        "map_anchor": 1,
        "cutout_annotated": 1,
        "webpage_evidence": 1,
    }


def test_storyboard_fallback_uses_shared_ssot_rules(tmp_path: Path) -> None:
    ep_dir = tmp_path / "ep_sb"
    ep_dir.mkdir()
    sb = {
        "opening_style": "editorial_cover",
        "hero_motif": "地图锚点回退",
        "chapters": [
            {
                "cards": [
                    {"type": "map_anchor"},
                    {"kind": "cutout_annotated"},
                    {"card_type": "custom_svg"},
                    {"comp": "EvidenceZoom"},
                ]
            }
        ],
    }
    (ep_dir / "storyboard.json").write_text(json.dumps(sb, ensure_ascii=False), encoding="utf-8")

    vp = extract_visual_profile(ep_dir)
    assert vp["opening_style"] == "editorial_cover"
    assert vp["hero_motif"] == "地图锚点回退"
    assert vp["custom_svg_count"] == 1
    assert vp["real_media_count"] == 2
    assert vp["remotion_mix"] == {"EvidenceZoom": 1}
    assert vp["card_type_mix"] == {
        "map_anchor": 1,
        "cutout_annotated": 1,
        "custom_svg": 1,
        "motion_clip": 1,
    }


def test_empty_and_dict_cards_helpers() -> None:
    assert empty_visual_profile() == {
        "opening_style": "",
        "hero_motif": "",
        "remotion_mix": {},
        "card_type_mix": {},
        "custom_svg_count": 0,
        "real_media_count": 0,
    }
    assert extract_visual_profile_from_spec(None) == empty_visual_profile()
    vp = extract_visual_profile_from_cards(
        {
            "c1": {"type": "motion_clip", "composition": "IntroClip"},
            "c2": {"type": "map_anchor"},
            "c3": {},
        },
        hero_motif="映射卡测试",
    )
    assert vp["opening_style"] == "motion_clip:IntroClip"
    assert vp["hero_motif"] == "映射卡测试"
    assert vp["real_media_count"] == 1
    assert vp["custom_svg_count"] == 0
    assert vp["card_type_mix"] == {"motion_clip": 1, "map_anchor": 1}
    assert vp["remotion_mix"] == {"IntroClip": 1}
