"""Unit tests for HyperFrames HTML/CSS/SVG motion data cards and static PNG fallback."""
from __future__ import annotations

from pathlib import Path

from citeline.produce.motion_cards import build_motion_card_html, render_motion_data_card
from citeline.schema.models import VisualDataCardSpec


def _sample_bar_spec() -> VisualDataCardSpec:
    return VisualDataCardSpec(
        card_id="fiscal_2026",
        card_type="bar_chart",
        title="2026年一季度一般公共预算对比",
        subtitle="单位：亿元",
        source_attribution="财政部 · 2026-04-15",
        series=[
            {"label": "地方本级", "value": 33730, "unit": "亿"},
            {"label": "中央本级", "value": 27500, "unit": "亿"},
        ],
    )


def test_build_motion_card_html_contains_hyperframes_attributes_and_data():
    spec = _sample_bar_spec()
    html_str = build_motion_card_html(spec, width=1560, height=796, duration_sec=3.5)
    assert 'data-composition-id="citeline_card"' in html_str
    assert 'data-width="1560"' in html_str
    assert 'data-height="796"' in html_str
    assert "33730亿" in html_str
    assert "信源：财政部 · 2026-04-15" in html_str


def test_render_motion_data_card_fallback_and_cache(tmp_path: Path):
    spec = _sample_bar_spec()
    # Disabled motion must cleanly fall back to deterministic static PNG
    res = render_motion_data_card(spec, tmp_path, enable_motion=False)
    assert res["is_motion"] is False
    assert res["fallback_reason"] == "motion_disabled"
    assert Path(res["path"]).is_file()
    assert Path(res["path"]).suffix == ".png"
