"""Regression tests for line_chart anti-overlap / reference line and cover duration-badge safe zone."""

from __future__ import annotations

import re
from pathlib import Path
from types import SimpleNamespace

from PIL import Image

from citeline.produce.cover import (
    COVER_DURATION_SAFE_ZONE_PCT,
    COVER_STICKER_LAYOUT,
    RATIO_DIMENSIONS,
    build_cover_html,
)
from citeline.produce.data_cards import (
    DATA_CARD_RENDER_VERSION,
    _render_line_chart_svg,
    _theme_tokens,
    build_data_card_html,
    render_data_card_png,
)
from citeline.produce.profiles import DEEP_DIVE_PROFILE, REFERENCE_PROFILE
from citeline.schema.models import VisualDataCardSpec


def test_data_card_render_version_incremented() -> None:
    assert DATA_CARD_RENDER_VERSION >= 6


def test_line_chart_pmi_reference_line_and_dynamic_label_placement(tmp_path: Path) -> None:
    spec = VisualDataCardSpec(
        card_id="pmi_line_test",
        card_type="line_chart",
        title="制造业 PMI 走势",
        subtitle="50为荣枯线（2026年10-12月）",
        source_attribution="信源：国家统计局",
        series=[
            {"label": "10月", "value": 49.2, "unit": "%"},
            {"label": "11月", "value": 49.8, "unit": "%"},
            {"label": "12月", "value": 49.3, "unit": "%"},
        ],
    )
    html_out = build_data_card_html(spec, profile=REFERENCE_PROFILE)

    # Dashed horizontal reference line + label
    assert 'class="ref-line"' in html_out
    assert 'stroke-dasharray="7 5"' in html_out
    assert "50% 荣枯线" in html_out

    # Extract dot coordinates and data label positions
    dots = re.findall(r'<circle cx="([\d.]+)" cy="([\d.]+)" r="([\d.]+)"', html_out)
    labels = re.findall(
        r'<text class="line-val-label" data-pos="(above|below)" x="([\d.]+)" y="([\d.]+)"[^>]*>([^<]+)</text>',
        html_out,
    )
    assert len(dots) == 3
    assert len(labels) == 3

    # Middle point (49.8%) is a local peak -> above; endpoints are lower -> below
    assert labels[0][0] == "below"
    assert labels[1][0] == "above"
    assert labels[2][0] == "below"
    assert [lbl[3] for lbl in labels] == ["49.2%", "49.8%", "49.3%"]

    # Every label must stay well clear of its circle dot (zero overlap) and inside SVG bounds
    for (cx_s, cy_s, r_s), (pos, lx_s, ly_s, _txt) in zip(dots, labels):
        cy, r, ly = float(cy_s), float(r_s), float(ly_s)
        assert abs(float(cx_s) - float(lx_s)) < 0.2
        assert 16.0 <= ly <= 350.0
        if pos == "above":
            assert ly <= cy - r - 10.0
        else:
            assert ly >= cy + r + 18.0

    # Background pills behind labels protect against diagonal polyline crossings
    assert html_out.count('class="line-val-bg"') == 3

    # Pillow fallback PNG renders cleanly with fresh sha1 sidecar
    png_out = tmp_path / "pmi.png"
    render_data_card_png(spec, png_out, profile=REFERENCE_PROFILE)
    assert png_out.is_file() and png_out.stat().st_size > 1024
    assert png_out.with_suffix(".png.sha1").is_file()


def test_line_chart_explicit_reference_line_and_out_of_range_ignored() -> None:
    # Explicit reference_line dict via duck-typed spec
    spec_like = SimpleNamespace(
        card_id="explicit_ref",
        card_type="line_chart",
        title="显式参考线测试",
        subtitle="",
        source_attribution="测试信源",
        series=[
            {"label": "A", "value": 98.5, "unit": ""},
            {"label": "B", "value": 101.2, "unit": ""},
            {"label": "C", "value": 99.4, "unit": ""},
        ],
        note="",
        reference_line={"value": 100, "label": "100 基准线"},
    )
    html_out = build_data_card_html(spec_like, profile=DEEP_DIVE_PROFILE, strict=False)
    assert 'class="ref-line"' in html_out
    assert "100 基准线" in html_out

    # Subtitle mentioning 荣枯线 when values are nowhere near 50 must NOT draw a misleading line
    svg_far = _render_line_chart_svg(
        [
            {"label": "2024", "value": 4.8, "unit": "%"},
            {"label": "2025", "value": 5.2, "unit": "%"},
            {"label": "2026", "value": 5.0, "unit": "%"},
        ],
        _theme_tokens(DEEP_DIVE_PROFILE),
        subtitle="50为荣枯线",
    )
    assert 'class="ref-line"' not in svg_far
    assert "荣枯线" not in svg_far


def test_cover_host_sticker_reserves_bilibili_duration_safe_zone(tmp_path: Path) -> None:
    # Create a tiny valid PNG sticker so build_cover_html embeds .host-sticker
    sticker = tmp_path / "sticker.png"
    Image.new("RGBA", (320, 400), (255, 255, 255, 255)).save(sticker, format="PNG")

    safe_w_pct, safe_h_pct = COVER_DURATION_SAFE_ZONE_PCT
    assert (safe_w_pct, safe_h_pct) == (0.15, 0.12)

    for ratio in ("16:9", "4:3"):
        width, height = RATIO_DIMENSIONS[ratio]
        html_out = build_cover_html(
            "主标题测试",
            "副标题测试",
            host_sticker_path=sticker,
            aspect_ratio=ratio,
        )
        m = re.search(
            r"\.host-sticker\s*\{[^}]*right:\s*(\d+)px;[^}]*bottom:\s*(\d+)px;[^}]*height:\s*(\d+)px;",
            html_out,
            re.DOTALL,
        )
        assert m, f"Missing .host-sticker CSS geometry for {ratio}"
        stk_right, stk_bottom, stk_h = int(m.group(1)), int(m.group(2)), int(m.group(3))

        # CSS matches exported layout constant
        assert stk_right == COVER_STICKER_LAYOUT[ratio]["right"]
        assert stk_bottom == COVER_STICKER_LAYOUT[ratio]["bottom"]
        assert stk_h == COVER_STICKER_LAYOUT[ratio]["height"]

        # Safe zone height is 12% from bottom; sticker bottom edge (incl. 4px white outline) must stay strictly above it
        safe_zone_h = height * safe_h_pct
        outline_px = 4
        assert (stk_bottom - outline_px) >= safe_zone_h, (
            f"{ratio}: sticker bottom ({stk_bottom}px - {outline_px}px outline) overlaps "
            f"12% bottom safe zone ({safe_zone_h:.1f}px)"
        )

        # Sticker must also stay inside canvas top edge and left of extreme right edge
        sticker_top = height - stk_bottom - stk_h
        assert sticker_top >= 80
        assert stk_right >= 80
