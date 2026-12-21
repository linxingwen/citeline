"""Offline regression tests for Batch 2 quality/gate upgrades and Studio caching."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest
from PIL import Image, ImageDraw

from citeline.produce.cover import select_cover_background
from citeline.produce.data_cards import build_data_card_html, validate_visual_card_spec
from citeline.produce.handoff import _compute_round_diff_summary, _script_snapshot
from citeline.produce.renderer import audit_rendered_manifest, inspect_news_photo_quality
from citeline.produce.script_eval import _extract_core_numbers, _number_present_in_text
from citeline.schema.models import VisualDataCardSpec


def test_validate_visual_card_spec_blocks_nested_all_zero_and_flat_line() -> None:
    nested = VisualDataCardSpec(
        card_id="bad_nested",
        card_type="bar_chart",
        title="嵌套错误",
        source_attribution="测试",
        series=[{"name": "A", "labels": ["9月", "11月"], "values": [10, 20]}],
    )
    errs = validate_visual_card_spec(nested)
    assert errs and any("嵌套" in e for e in errs)
    with pytest.raises(ValueError, match="VisualDataCardSpec 校验失败"):
        build_data_card_html(nested)

    all_zero = VisualDataCardSpec(
        card_id="bad_zero",
        card_type="bar_chart",
        title="全零错误",
        source_attribution="测试",
        series=[{"label": "A", "value": 0}, {"label": "B", "value": 0.0}],
    )
    assert any("全零" in e for e in validate_visual_card_spec(all_zero))

    flat_line = VisualDataCardSpec(
        card_id="bad_flat",
        card_type="line_chart",
        title="零跨度折线",
        source_attribution="测试",
        series=[{"label": "2026", "value": 4.5}, {"label": "2027", "value": 4.5}],
    )
    assert any("零跨度" in e for e in validate_visual_card_spec(flat_line))

    valid = VisualDataCardSpec(
        card_id="ok_bar",
        card_type="bar_chart",
        title="合法柱图",
        source_attribution="测试",
        series=[
            {"label": "2026年9月", "value": 2304.8, "unit": "亿元", "style": "muted"},
            {"label": "2026年11月", "value": 3132.1, "unit": "亿元", "style": "highlight"},
        ],
    )
    assert validate_visual_card_spec(valid) == []
    html_out = build_data_card_html(valid)
    assert "3132.1亿元" in html_out


def test_inspect_news_photo_quality_flags_white_logo_and_tiny_table_allows_real_photo(tmp_path: Path) -> None:
    # 1) White-bg logo placeholder
    logo = tmp_path / "photo_logo.png"
    im = Image.new("RGB", (600, 340), (255, 255, 255))
    d = ImageDraw.Draw(im)
    d.rectangle((240, 140, 360, 200), fill=(180, 20, 20))
    im.save(logo)
    res_logo = inspect_news_photo_quality(logo)
    assert res_logo is not None and "white_bg_logo_placeholder" in res_logo

    # 2) Tiny centered graphic with huge uniform beige margin
    tiny = tmp_path / "photo_tiny.png"
    im2 = Image.new("RGB", (600, 340), (242, 238, 228))
    d2 = ImageDraw.Draw(im2)
    for y in range(120, 210, 12):
        for x in range(210, 390, 15):
            d2.rectangle((x, y, x + 10, y + 8), fill=((x * 3) % 200, (y * 5) % 200, 90))
    im2.save(tiny)
    res_tiny = inspect_news_photo_quality(tiny)
    assert res_tiny is not None and ("tiny_bordered_graphic" in res_tiny or "solid_banner_placeholder" in res_tiny)

    # 3) Rich natural-like gradient + texture photo should pass
    real = tmp_path / "photo_real.png"
    im3 = Image.new("RGB", (400, 240))
    px = im3.load()
    for y in range(240):
        for x in range(400):
            px[x, y] = ((x * 2 + y) % 256, (y * 3 + (x // 3)) % 256, ((x ^ y) * 2) % 256)
    im3.save(real)
    assert inspect_news_photo_quality(real) is None

    # audit_rendered_manifest fails when bad photo or invalid chart exists
    report = audit_rendered_manifest(
        {"sentences": []},
        assets={"photo_logo": SimpleNamespace(image_path=str(logo))},
    )
    assert report["passed"] is False
    assert len(report["bad_photo_warnings"]) == 1


def test_select_cover_background_prefers_primary_chapter_and_warns_on_cross_chapter(tmp_path: Path) -> None:
    def _make_rich_photo(path: Path, size: tuple[int, int]) -> None:
        im = Image.new("RGB", size)
        px = im.load()
        for y in range(size[1]):
            for x in range(size[0]):
                px[x, y] = ((x * 5 + y) % 256, (y * 3 + x) % 256, ((x + y) * 7) % 256)
        im.save(path)

    ev_dir = tmp_path / "evidence_cards"
    ev_dir.mkdir()
    p_ch1 = ev_dir / "photo_ch1.png"
    p_ch3 = ev_dir / "photo_ch3.png"
    _make_rich_photo(p_ch1, (320, 180))  # smaller file
    _make_rich_photo(p_ch3, (800, 450))  # larger file in ch3

    chapters = [
        SimpleNamespace(chapter_id="ep_t1", label="基层整治两百多万起", title="集中整治查处257万起"),
        SimpleNamespace(chapter_id="ep_t3", label="世行上调今年增速", title="世界银行上调增速至4.5%"),
    ]
    sentences = [
        {"chapter_id": "ep_t1", "asset_key": "photo_ch1"},
        {"chapter_id": "ep_t3", "asset_key": "photo_ch3"},
    ]
    assets = {
        "photo_ch1": SimpleNamespace(image_path=str(p_ch1)),
        "photo_ch3": SimpleNamespace(image_path=str(p_ch3)),
    }

    # Even though photo_ch3 is larger, primary headline matches ep_t1 -> must pick photo_ch1 with no warning
    bg1, warn1 = select_cover_background("基层整治两百多万起", chapters=chapters, sentences=sentences, assets=assets, evidence_dir=ev_dir)
    assert bg1 == p_ch1
    assert warn1 is None

    # If ep_t1 has no photo, fallback to photo_ch3 WITH explicit cross-chapter warning
    bg2, warn2 = select_cover_background(
        "基层整治两百多万起",
        chapters=chapters,
        sentences=[{"chapter_id": "ep_t3", "asset_key": "photo_ch3"}],
        assets={"photo_ch3": SimpleNamespace(image_path=str(p_ch3))},
        evidence_dir=ev_dir,
    )
    assert bg2 == p_ch3
    assert warn2 is not None and "跨章借图" in warn2


def test_script_eval_title_numbers_chinese_and_quoted_years() -> None:
    assert "2026" not in _extract_core_numbers("“汉语盘点2026”揭晓年度字词")
    assert "257" in _extract_core_numbers("全国查处问题257万起")
    assert "4.5%" in _extract_core_numbers("世界银行上调2026年中国经济增速预期至4.5%")
    assert _number_present_in_text("257", "全国已查处两百五十七万起。")
    assert _number_present_in_text("4.5%", "上调至百分之四点五。")


def test_handoff_difflib_round_diff_shows_old_to_new_on_display_text() -> None:
    s1 = SimpleNamespace(
        title="引线简报 第8期",
        lines=[
            SimpleNamespace(chapter_id="ep_t1", display_text="基层风腐集中整治查处257万起。", spoken_text="a"),
            SimpleNamespace(chapter_id="ep_t2", display_text="保持不变的一句。", spoken_text="b"),
        ],
    )
    s2 = SimpleNamespace(
        title="引线简报 第8期",
        lines=[
            SimpleNamespace(chapter_id="ep_t1", display_text="集中整治以来全国查处257万起。", spoken_text="a2"),
            SimpleNamespace(chapter_id="ep_t2", display_text="保持不变的一句。", spoken_text="b"),
        ],
    )
    diff_md = _compute_round_diff_summary(_script_snapshot(s1), _script_snapshot(s2))
    assert "基层风腐集中整治" in diff_md
    assert "集中整治以来全国查处" in diff_md
    assert "→" in diff_md


def test_pronunciation_dict_bank_replacements_do_not_harm_xing_words() -> None:
    import yaml

    data = yaml.safe_load(Path("config/tts_pronunciation.yaml").read_text(encoding="utf-8"))
    repls = data["replacements"]
    # Apply longest-first just like _normalize_spoken_text
    def _apply(s: str) -> str:
        for k in sorted(repls.keys(), key=len, reverse=True):
            s = s.replace(k, repls[k])
        return s

    assert _apply("世界银行与人民银行和世行央行") == "世界银航与人民银航和世航央航"
    assert _apply("绿色出行与稳定运行和重点行业") == "绿色出行与稳定运行和重点行业"
