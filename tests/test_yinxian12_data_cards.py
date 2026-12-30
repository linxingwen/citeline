"""Regression tests for yinxian12 data_cards fixes: comparison_table series fallback, validation, and decimal consistency."""

from __future__ import annotations

import pytest

from citeline.produce.data_cards import (
    DATA_CARD_RENDER_VERSION,
    _render_bar_chart_svg,
    _render_line_chart_svg,
    _theme_tokens,
    build_data_card_html,
    validate_visual_card_spec,
)
from citeline.produce.profiles import DEEP_DIVE_PROFILE, REFERENCE_PROFILE
from citeline.schema.models import VisualDataCardSpec


def test_comparison_table_renders_structured_rows_from_series_when_rows_absent() -> None:
    spec = VisualDataCardSpec(
        card_id="tbl_series_fallback",
        card_type="comparison_table",
        title="关键指标结构对照",
        subtitle="按公开年报口径",
        source_attribution="信源：公开财报 · 2026-12",
        series=[
            {"label": "核心业务占比", "value": 11.0, "unit": "%", "style": "highlight"},
            {"label": "行业龙头占比", "value": 14.98, "unit": "%", "style": "primary"},
            {"label": "其余样本均值", "value": 4.75, "unit": "%", "style": "muted"},
        ],
    )
    assert validate_visual_card_spec(spec) == []

    for profile in (DEEP_DIVE_PROFILE, REFERENCE_PROFILE):
        html_out = build_data_card_html(spec, profile=profile)
        assert '<table class="booktabs series-table">' in html_out
        assert "<thead><tr><th>对比项目</th><th class=\"val-col\">关键指标</th></tr></thead>" in html_out
        assert '<tr class="row-highlight">' in html_out
        assert '<tr class="row-muted">' in html_out
        assert "核心业务占比" in html_out
        assert ">11.00%<" in html_out
        assert ">14.98%<" in html_out
        assert ">4.75%<" in html_out
        assert ">11%<" not in html_out


def test_comparison_table_series_supports_custom_columns_and_notes() -> None:
    spec = VisualDataCardSpec(
        card_id="tbl_series_cols_note",
        card_type="comparison_table",
        title="多口径对比表",
        source_attribution="信源：统计公报",
        columns=["指标口径", "最新读数", "口径说明"],
        series=[
            {"label": "同比增速", "value": 11.0, "unit": "%", "style": "highlight", "note": "年内高点"},
            {"label": "上年同期", "value": 8.5, "unit": "%", "note": "基数偏低"},
            {"label": "总规模", "value": 500, "unit": "亿元", "note": "整数保持"},
        ],
    )
    assert validate_visual_card_spec(spec) == []
    html_out = build_data_card_html(spec, profile=REFERENCE_PROFILE)
    assert "<th>指标口径</th>" in html_out
    assert '<th class="val-col">最新读数</th>' in html_out
    assert "<th>口径说明</th>" in html_out
    assert ">11.0%<" in html_out
    assert ">8.5%<" in html_out
    assert ">500亿元<" in html_out
    assert "年内高点" in html_out


def test_validate_comparison_table_rejects_empty_blank_and_all_zero() -> None:
    # 1) Both rows and series empty
    empty_tbl = VisualDataCardSpec(
        card_id="tbl_empty",
        card_type="comparison_table",
        title="空白表",
        source_attribution="测试",
    )
    errs = validate_visual_card_spec(empty_tbl)
    assert errs and any("rows" in e and "series" in e for e in errs)
    with pytest.raises(ValueError, match="VisualDataCardSpec 校验失败"):
        build_data_card_html(empty_tbl)

    # 2) Rows present but all cells blank
    blank_rows = VisualDataCardSpec(
        card_id="tbl_blank_rows",
        card_type="comparison_table",
        title="全空白行",
        source_attribution="测试",
        columns=["项目", "数值"],
        rows=[["", "  "], ["\t", ""]],
    )
    assert validate_visual_card_spec(blank_rows)

    # 3) Rows present but all value columns are zero/blank
    zero_rows = VisualDataCardSpec(
        card_id="tbl_zero_rows",
        card_type="comparison_table",
        title="全零行",
        source_attribution="测试",
        columns=["项目", "数值"],
        rows=[["项目A", "0"], ["项目B", "0.0%"]],
    )
    assert validate_visual_card_spec(zero_rows)

    # 4) Series present but all numeric values are zero
    zero_series = VisualDataCardSpec(
        card_id="tbl_zero_series",
        card_type="comparison_table",
        title="全零序列",
        source_attribution="测试",
        series=[
            {"label": "A", "value": 0, "unit": "%"},
            {"label": "B", "value": 0.0, "unit": "%"},
        ],
    )
    errs_zero_series = validate_visual_card_spec(zero_series)
    assert errs_zero_series and any("全零" in e for e in errs_zero_series)

    # 5) Series with illegal nested labels/values format
    nested_series = VisualDataCardSpec(
        card_id="tbl_nested_series",
        card_type="comparison_table",
        title="嵌套错误表",
        source_attribution="测试",
        series=[{"labels": ["A", "B"], "values": [1, 2]}],
    )
    errs_nested = validate_visual_card_spec(nested_series)
    assert errs_nested and any("嵌套" in e for e in errs_nested)

    # 6) Valid text rows table still passes
    valid_rows = VisualDataCardSpec(
        card_id="tbl_valid_rows",
        card_type="comparison_table",
        title="正常文本对照",
        source_attribution="测试",
        columns=["维度", "旧规", "新规"],
        rows=[["计税环节", "生产端", "零售端"]],
    )
    assert validate_visual_card_spec(valid_rows) == []


def test_bar_chart_preserves_consistent_decimal_precision_without_polluting_integers() -> None:
    # yinxian12 exact scenario: 11.0 alongside 14.98, 4.75, 4.48
    mixed_pct = [
        {"label": "样本A", "value": 11.0, "unit": "%", "style": "highlight"},
        {"label": "样本B", "value": 14.98, "unit": "%"},
        {"label": "样本C", "value": 4.75, "unit": "%"},
        {"label": "样本D", "value": 4.48, "unit": "%"},
    ]
    svg_mixed = _render_bar_chart_svg(mixed_pct, _theme_tokens(REFERENCE_PROFILE))
    assert ">11.00%<" in svg_mixed
    assert ">14.98%<" in svg_mixed
    assert ">4.75%<" in svg_mixed
    assert ">4.48%<" in svg_mixed
    assert ">11%<" not in svg_mixed
    # Y-axis ticks remain clean compact integers
    assert ">0%<" in svg_mixed

    # 1-decimal sibling series keeps .0
    one_dec = [
        {"label": "2024", "value": 11, "unit": "%"},
        {"label": "2025", "value": 14.5, "unit": "%"},
    ]
    svg_one = _render_bar_chart_svg(one_dec, _theme_tokens(REFERENCE_PROFILE))
    assert ">11.0%<" in svg_one
    assert ">14.5%<" in svg_one

    # Pure integer series stays integer (never turned into floats)
    int_series = [
        {"label": "A", "value": 10, "unit": "%"},
        {"label": "B", "value": 20, "unit": "%"},
        {"label": "C", "value": 30, "unit": "%"},
    ]
    svg_int = _render_bar_chart_svg(int_series, _theme_tokens(REFERENCE_PROFILE))
    assert ">10%<" in svg_int
    assert ">20%<" in svg_int
    assert ">30%<" in svg_int
    assert "10.0%" not in svg_int
    assert "20.0%" not in svg_int


def test_line_chart_decimal_consistency_and_render_version_bump() -> None:
    mixed_line = [
        {"label": "Q1", "value": 10.0, "unit": "%"},
        {"label": "Q2", "value": 12.5, "unit": "%"},
        {"label": "Q3", "value": 15.25, "unit": "%"},
    ]
    svg_line = _render_line_chart_svg(mixed_line, _theme_tokens(DEEP_DIVE_PROFILE))
    assert ">10.00%<" in svg_line
    assert ">12.50%<" in svg_line
    assert ">15.25%<" in svg_line

    int_line = [
        {"label": "2024", "value": 10, "unit": "家"},
        {"label": "2025", "value": 20, "unit": "家"},
        {"label": "2026", "value": 30, "unit": "家"},
    ]
    svg_int_line = _render_line_chart_svg(int_line, _theme_tokens(DEEP_DIVE_PROFILE))
    assert ">10家<" in svg_int_line
    assert ">20家<" in svg_int_line
    assert ">30家<" in svg_int_line
    assert "10.0家" not in svg_int_line

    # Negative zero does not render as -0.0
    neg_zero_line = [
        {"label": "2025", "value": -0.0, "unit": "%"},
        {"label": "2026", "value": 1.5, "unit": "%"},
    ]
    svg_nz = _render_line_chart_svg(neg_zero_line, _theme_tokens(DEEP_DIVE_PROFILE))
    assert "-0.0%" not in svg_nz
    assert ">0.0%<" in svg_nz
    assert ">1.5%<" in svg_nz

    assert DATA_CARD_RENDER_VERSION >= 5
