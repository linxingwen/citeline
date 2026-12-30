"""Tests for cross-episode visual variety gate & handoff review rendering."""
from __future__ import annotations

from pathlib import Path

import pytest

from citeline.commentary.handoff import write_commentary_script_handoff
from citeline.commentary.visual_gate import audit_visual_variety


def test_no_custom_svg_blocks() -> None:
    curr = {
        "opening_style": "webpage_evidence",
        "hero_motif": "双轨账本",
        "remotion_mix": {"DocScrollHighlight": 1},
        "card_type_mix": {"webpage_evidence": 4},
        "custom_svg_count": 0,
        "real_media_count": 1,
    }
    res = audit_visual_variety(curr, recent_profiles=None)
    assert res["passed"] is False
    assert any("no_custom_svg" in b for b in res["blocking_issues"])
    assert res["similarity_score"] == 0.0
    assert res["opening_streak"] == 1


def test_similarity_formula_and_high_warning_non_blocking() -> None:
    curr = {
        "opening_style": "dark_chapter",
        "hero_motif": "财政天平",
        "remotion_mix": {"ProgressiveLedger": 1, "DocScrollHighlight": 1},
        "card_type_mix": {"webpage_evidence": 3, "html_svg": 1},
        "custom_svg_count": 1,
        "real_media_count": 1,
    }
    prev = {
        "opening_style": "dark_chapter",
        "hero_motif": "财政天平",
        "remotion_mix": {"ProgressiveLedger": 1, "DocScrollHighlight": 1},
        "card_type_mix": {"webpage_evidence": 3, "html_svg": 1},
        "custom_svg_count": 1,
        "real_media_count": 0,
    }
    res = audit_visual_variety(curr, recent_profiles=[prev], similarity_threshold=0.75)
    assert res["passed"] is True
    assert res["similarity_score"] == pytest.approx(1.0, abs=1e-4)
    assert res["opening_match"] is True
    assert res["card_type_cosine"] == pytest.approx(1.0, abs=1e-4)
    assert res["remotion_jaccard"] == pytest.approx(1.0, abs=1e-4)
    assert res["opening_streak"] == 2
    assert any("high_cross_episode_similarity" in w for w in res["warnings"])
    assert any("opening_style=dark_chapter" in c for c in res["colliding_items"])
    assert any("remotion_mix=" in c for c in res["colliding_items"])
    assert any("hero_motif=财政天平" in c for c in res["colliding_items"])


def test_similarity_exact_weights_and_threshold_boundary() -> None:
    # opening_match = 1 (0.35), card_type_cosine = 1.0 (0.35), remotion_jaccard = 0.0 (0.0) => 0.70
    curr = {
        "opening_style": "webpage_evidence",
        "hero_motif": "A",
        "remotion_mix": {"MicroBillLedger": 1},
        "card_type_mix": {"webpage_evidence": 2, "html_svg": 2},
        "custom_svg_count": 2,
        "real_media_count": 1,
    }
    prev = {
        "opening_style": "webpage_evidence",
        "hero_motif": "B",
        "remotion_mix": {"ProgressiveLedger": 1},
        "card_type_mix": {"webpage_evidence": 2, "html_svg": 2},
        "custom_svg_count": 1,
        "real_media_count": 1,
    }
    res = audit_visual_variety(curr, recent_profiles=[prev], similarity_threshold=0.70)
    assert res["similarity_score"] == pytest.approx(0.70, abs=1e-4)
    assert res["passed"] is True
    assert res["warnings"] == []


def test_opening_streak_counts_consecutive_matches_only() -> None:
    curr = {
        "opening_style": "html_svg",
        "hero_motif": "M",
        "remotion_mix": {},
        "card_type_mix": {"html_svg": 2},
        "custom_svg_count": 2,
        "real_media_count": 0,
    }
    recents = [
        {"opening_style": "html_svg"},
        {"opening_style": "HTML_SVG"},
        {"opening_style": "dark_chapter"},
        {"opening_style": "html_svg"},
    ]
    res = audit_visual_variety(curr, recent_profiles=recents)
    assert res["opening_streak"] == 3
    assert res["passed"] is True


def test_low_similarity_passes_cleanly() -> None:
    curr = {
        "opening_style": "real_photo",
        "hero_motif": "县域地图锚点",
        "remotion_mix": {"MicroBillLedger": 1},
        "card_type_mix": {"real_photo": 2, "html_svg": 2},
        "custom_svg_count": 2,
        "real_media_count": 2,
    }
    prev = {
        "opening_style": "dark_chapter",
        "hero_motif": "时间轴",
        "remotion_mix": {"DocScrollHighlight": 1},
        "card_type_mix": {"webpage_evidence": 5},
        "custom_svg_count": 1,
        "real_media_count": 0,
    }
    res = audit_visual_variety(curr, recent_profiles=[prev])
    assert res["passed"] is True
    assert res["similarity_score"] == 0.0
    assert res["warnings"] == []
    assert res["blocking_issues"] == []


def test_handoff_renders_visual_variety_section_explicit_and_autodetect(tmp_path: Path) -> None:
    ep = tmp_path / "ep_test"
    ep.mkdir()
    (ep / "script_final.md").write_text("**沈清**：各位观众好，欢迎收看《引线观察》。\n", encoding="utf-8")

    # 1. Without cards_spec.yaml or explicit audit -> section omitted
    out_none, _ = write_commentary_script_handoff(episode_dir=ep, handoff_dir=ep / "h0")
    assert "跨期视觉防同质化自检" not in out_none.read_text(encoding="utf-8")

    # 2. Explicit visual_variety_audit parameter
    audit = audit_visual_variety(
        {
            "opening_style": "webpage_evidence",
            "hero_motif": "双轨账本",
            "remotion_mix": {"DocScrollHighlight": 1},
            "card_type_mix": {"webpage_evidence": 3, "html_svg": 1},
            "custom_svg_count": 1,
            "real_media_count": 1,
        },
        recent_profiles=[
            {
                "opening_style": "webpage_evidence",
                "hero_motif": "双轨账本",
                "remotion_mix": {"DocScrollHighlight": 1},
                "card_type_mix": {"webpage_evidence": 3, "html_svg": 1},
                "custom_svg_count": 1,
                "real_media_count": 0,
            }
        ],
    )
    out_exp, _ = write_commentary_script_handoff(
        episode_dir=ep, handoff_dir=ep / "h1", visual_variety_audit=audit
    )
    txt_exp = out_exp.read_text(encoding="utf-8")
    assert "## 跨期视觉防同质化自检" in txt_exp
    assert "100.0%" in txt_exp
    assert "双轨账本" in txt_exp
    assert "high_cross_episode_similarity" in txt_exp

    # 3. Auto-detect episode_dir/cards_spec.yaml with 0 custom svg -> blocking shown
    (ep / "cards_spec.yaml").write_text(
        "visual_treatment:\n"
        "  opening_style: dark_chapter\n"
        "  hero_motif: 缺口漏斗\n"
        "cards:\n"
        "  - id: c1\n"
        "    type: webpage_evidence\n",
        encoding="utf-8",
    )
    out_auto, _ = write_commentary_script_handoff(episode_dir=ep, handoff_dir=ep / "h2")
    txt_auto = out_auto.read_text(encoding="utf-8")
    assert "## 跨期视觉防同质化自检" in txt_auto
    assert "缺口漏斗" in txt_auto
    assert "no_custom_svg" in txt_auto
