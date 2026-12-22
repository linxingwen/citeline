"""Unit tests for visual_gate diagnostic upgrades & commentary_motion_spec craft guarantees."""
from __future__ import annotations

from pathlib import Path

from PIL import Image, ImageDraw

from citeline.commentary.cards import (
    render_dark_chapter_card,
    render_horizontal_bar_chart,
    render_two_col_contrast,
)
from citeline.commentary.visual_gate import audit_card, run_visual_gate, wcag_contrast


def _save_canvas(path: Path, bg: tuple[int, int, int], size: tuple[int, int] = (1920, 1080)) -> Image.Image:
    im = Image.new("RGB", size, bg)
    im.save(path)
    return im


def test_clean_editorial_cards_report_healthy_whitespace_and_zero_warnings(tmp_path: Path):
    cards_dir = tmp_path / "cards"
    charts_dir = tmp_path / "charts"
    cards_dir.mkdir()
    charts_dir.mkdir()

    c_dark = render_dark_chapter_card(
        num="01",
        kicker="CHAPTER 01 · 测试章节",
        headline="高数据墨水比测试",
        gold_lines=["核心对比清晰", "零图表垃圾"],
        sub_note="测试来源",
    )
    p_dark = cards_dir / "c01_dark.png"
    c_dark.save(p_dark)

    c_vs = render_two_col_contrast(
        kicker="01 · 双栏对比",
        headline="直接标注与留白边界检验",
        left=("左侧", "标准方案", ["要点一", "要点二"], "indigo"),
        right=("右侧", "现实缺口", ["缺口一", "缺口二"], "crimson"),
        source="公开统计数据",
    )
    p_vs = cards_dir / "c02_vs.png"
    c_vs.save(p_vs)

    c_bar = render_horizontal_bar_chart(
        kicker="02 · 柱状图",
        title="原生 1560x796 柱状图留白测试",
        items=[("甲类", "说明一", 72.0, "crimson"), ("乙类", "说明二", 45.0, "navy")],
        max_val=100.0,
        source="公开公报",
        anim_t=1.0,
    )
    p_bar = charts_dir / "chart01.png"
    c_bar.save(p_bar)

    for p, is_dense in [(p_dark, False), (p_vs, False), (p_bar, True)]:
        res = audit_card(p, is_dense_chart=is_dense)
        assert res["passed"] is True, res
        assert res["contrast_grade"] == "AAA"
        assert res["top_right_clear"] is True
        assert 1.0 <= res["ink_density_pct"] <= 40.0
        assert round(res["ink_density_pct"] + res["whitespace_pct"], 1) == 100.0
        assert res["warnings"] == [], res

    report = run_visual_gate(cards_dir=cards_dir, charts_dir=charts_dir)
    assert report["fail_count"] == 0
    assert report["warning_count"] == 0
    assert report["avg_ink_density_pct"] > 0.0
    assert report["avg_whitespace_pct"] > 60.0


def test_overcrowded_ink_emits_advisory_warning_without_breaking_passed(tmp_path: Path):
    p = tmp_path / "cluttered.png"
    im = Image.new("RGB", (1920, 1080), (233, 228, 220))  # #E9E4DC paper
    dr = ImageDraw.Draw(im)
    # Large high-contrast dark ink slab covering >70% of body (respecting safe margins & top-right)
    dr.rectangle((100, 120, 1820, 1000), fill=(29, 33, 41))  # #1D2129 ink
    im.save(p)

    res = audit_card(p, is_dense_chart=False)
    # Hard gate thresholds remain untouched (still passes occupancy, size, clip, contrast)
    assert res["passed"] is True, res
    assert res["ink_density_pct"] > 65.0
    assert res["whitespace_pct"] < 35.0
    assert any(w.startswith("high_ink_density=") for w in res["warnings"]), res


def test_sparse_corner_dots_emit_sparse_ink_advisory_warning(tmp_path: Path):
    p = tmp_path / "sparse.png"
    im = Image.new("RGB", (1920, 1080), (233, 228, 220))
    dr = ImageDraw.Draw(im)
    # Two small dark blocks in opposite corners create a huge bounding box (>75% occupancy)
    # while total pixel ink density stays well below 1%.
    dr.rectangle((100, 120, 150, 170), fill=(29, 33, 41))
    dr.rectangle((1760, 960, 1810, 1010), fill=(29, 33, 41))
    im.save(p)

    res = audit_card(p, is_dense_chart=False)
    assert res["passed"] is True, res
    assert res["occupancy_pct"] >= 68.0
    assert res["ink_density_pct"] < 1.0
    assert any(w.startswith("sparse_ink=") for w in res["warnings"]), res


def test_top_right_watermark_zone_intrusion_flagged_as_advisory_warning(tmp_path: Path):
    p = tmp_path / "tr_intrusion.png"
    im = Image.new("RGB", (1920, 1080), (233, 228, 220))
    dr = ImageDraw.Draw(im)
    # Main body content
    dr.rectangle((120, 180, 1760, 960), fill=(29, 33, 41))
    # Clear center so ink_density stays moderate
    dr.rectangle((180, 240, 1700, 900), fill=(233, 228, 220))
    # Intrude into top-right Bilibili watermark zone (x >= 88%, y < 8%) without hitting 10px edge clip
    dr.rectangle((1720, 20, 1880, 72), fill=(29, 33, 41))
    im.save(p)

    res = audit_card(p, is_dense_chart=False)
    assert res["passed"] is True, res
    assert res["top_right_clear"] is False
    assert any(w.startswith("top_right_watermark_zone_ink=") for w in res["warnings"]), res


def test_contrast_grade_classification_and_hard_gate_preserved(tmp_path: Path):
    # Low-contrast card (< 7.0:1) must still FAIL hard gate and report accurate WCAG grade
    p = tmp_path / "aa_only.png"
    im = Image.new("RGB", (1920, 1080), (45, 41, 56))  # #2D2938 brand_purple canvas
    dr = ImageDraw.Draw(im)
    # #B08AE8 on #2D2938 has contrast ~5.15:1 -> WCAG AA, fails 7.0:1 broadcast gold standard
    dr.rectangle((140, 140, 1780, 940), outline=(176, 138, 232), width=24)
    im.save(p)

    res = audit_card(p, is_dense_chart=False)
    assert res["passed"] is False
    assert res["contrast_grade"] == "AA"
    assert any(i.startswith("low_contrast=") for i in res["issues"])

    # Sanity-check brand_purple primary ink pairs documented in docs/commentary_motion_spec.md
    assert wcag_contrast((29, 33, 41), (233, 228, 220)) >= 12.0
    assert wcag_contrast((244, 242, 248), (56, 51, 70)) >= 10.0
