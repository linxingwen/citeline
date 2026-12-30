"""Regression tests for yinxian12 evidence_shot quality fixes."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path

import numpy as np
from PIL import Image

from citeline.produce.evidence_shot import (
    _DOM_AUDIT_JS,
    _clean_editorial_headline,
    _clean_editorial_text,
    _derive_editorial_headline,
    _is_flattened_table_wall,
    _render_clean_card_pillow,
    _render_html_2x_png,
    _short_context_excerpt,
    _strip_dangling_section_leadin,
    build_clean_card_html,
    build_evidence_card_html,
    is_png_transparent_floating,
    match_best_clean_paragraph,
)
from citeline.schema.models import UnifiedItem


def _make_item(
    *,
    title: str = "测试标题",
    raw_text: str = "这是第一段正常新闻正文内容，用来验证证据卡排版效果。",
    source_name: str = "中国新闻网",
    url: str = "https://www.chinanews.com.cn/gn/2026/04-01/123456.shtml",
) -> UnifiedItem:
    return UnifiedItem.model_construct(
        item_id="yinxian12_ev_test_0001",
        source_name=source_name,
        url=url,
        title=title,
        raw_text=raw_text,
        published_at=datetime(2026, 4, 1, 10, 0, 0),
    )


class TestTitleAndBodyCleaning:
    """P0/P1 title prefix/suffix cleaning and body (完) / dangling lead-in cleaning."""

    def test_strip_leading_markdown_weibo_prefixes(self) -> None:
        assert _clean_editorial_headline("# 关于育儿补贴制度实施方案的解读") == "关于育儿补贴制度实施方案的解读"
        assert _clean_editorial_headline("## 教育部公布教师法修订草案征求意见") == "教育部公布教师法修订草案征求意见"
        assert _clean_editorial_headline("### 三部门联合部署专项治理行动") == "三部门联合部署专项治理行动"

    def test_strip_trailing_media_suffixes(self) -> None:
        assert _clean_editorial_headline("育儿补贴细则落地多地明确发放标准-中新网") == "育儿补贴细则落地多地明确发放标准"
        assert _clean_editorial_headline("教师法修订草案明确教育惩戒权 — 新京报") == "教师法修订草案明确教育惩戒权"
        assert _clean_editorial_headline("全国旅游及相关产业增加值公布|界面新闻 · 快讯") == "全国旅游及相关产业增加值公布"
        assert _clean_editorial_headline("智能网联汽车准入监管升级-澎湃新闻") == "智能网联汽车准入监管升级"
        assert (
            _clean_editorial_headline(
                "# 关于育儿补贴制度的权威解读 -中新网",
                clean_source="中国新闻网",
            )
            == "关于育儿补贴制度的权威解读"
        )

    def test_preserve_core_headline_with_ranges_and_numbers(self) -> None:
        headline = "2025-2026年全国旅游业发展报告发布"
        assert _clean_editorial_headline(headline) == headline
        item = _make_item(title="# 2025-2026年全国旅游业发展报告发布 | 界面新闻 · 快讯")
        assert _derive_editorial_headline(item, clean_source="界面新闻") == headline

    def test_strip_wire_agency_end_markers(self) -> None:
        for marker in ("(完)", "（完）", "(完）", "（完)"):
            cleaned = _clean_editorial_text(f"国家统计局发布最新核算结果，旅游及相关产业稳步增长。{marker}")
            assert "完" not in cleaned
            assert cleaned.endswith("稳步增长。")

        multiline = "国家统计局发布最新核算结果，旅游及相关产业稳步增长。(完)\n责任编辑：张三"
        cleaned_multi = _clean_editorial_text(multiline)
        assert "(完)" not in cleaned_multi
        assert "责任编辑" not in cleaned_multi
        assert cleaned_multi.endswith("稳步增长。")

    def test_strip_dangling_next_section_leadins(self) -> None:
        assert (
            _strip_dangling_section_leadin("一是明确了育儿补贴发放标准与适用对象。二是关于……")
            == "一是明确了育儿补贴发放标准与适用对象。"
        )
        assert (
            _strip_dangling_section_leadin("进一步完善分级分类监管机制。（二）关于……")
            == "进一步完善分级分类监管机制。"
        )
        assert _strip_dangling_section_leadin("二是关于……") == ""

        # Complete second sentence must NOT be stripped
        complete = "一是明确了发放标准。二是关于补贴申领流程的具体规定已经公布。"
        assert _strip_dangling_section_leadin(complete) == complete

        # Truncated excerpt must not leave a dangling next-section lead-in
        long_para = "一是明确了育儿补贴的发放标准与覆盖人群，各地财政按比例分担。二是关于后续跨省申领衔接机制及信息核验流程的详细安排将在年底前陆续印发。"
        excerpt = _short_context_excerpt(long_para, from_end=False, max_chars=44)
        assert not excerpt.endswith("二是关于……")
        assert "二是关于" not in excerpt


class TestSemiTransparentContinuationCards:
    """P1 semi-transparent continuation floating cards must not render opaque white."""

    def test_continuation_html_has_transparent_body_and_translucent_card(self) -> None:
        item = _make_item(
            raw_text="第一段正文内容用于测试。\n第二段重点内容包含核心数据12345亿元，用来验证半透明浮层卡片。"
        )
        ev_html = build_evidence_card_html(item, "核心数据12345亿元", "L1_timeline", continuation=True)
        cl_html = build_clean_card_html(item, focus_paragraph="第二段重点内容包含核心数据12345亿元。", continuation=True)
        for html_str in (ev_html, cl_html):
            assert "background: transparent !important;" in html_str
            assert "rgba(255, 255, 255, 0.96)" in html_str
            assert "rgba(255, 255, 255, 0.72)" not in html_str

    def test_pillow_continuation_card_has_semitransparent_interior_alpha(self, tmp_path: Path) -> None:
        item = _make_item(raw_text="第二段重点内容包含核心数据12345亿元，用来验证半透明浮层卡片。")
        out_png = tmp_path / "cont_pillow.png"
        _render_clean_card_pillow(item, out_png, continuation=True)
        assert is_png_transparent_floating(out_png)
        with Image.open(out_png) as im:
            assert im.mode == "RGBA"
            arr = np.asarray(im)
            # Outer corner is fully transparent
            assert int(arr[0, 0, 3]) == 0
            # Card interior background pixels are semi-transparent (not opaque 255)
            h, w = arr.shape[:2]
            interior_alpha = arr[h // 2 - 40 : h // 2 + 40, w // 2 + 120 : w // 2 + 260, 3]
            median_alpha = float(np.median(interior_alpha))
            assert 238 <= median_alpha <= 250, f"Expected crisp bright-white translucent card alpha (~245), got {median_alpha}"

    def test_playwright_continuation_card_renders_true_semitransparent_png(self, tmp_path: Path) -> None:
        from playwright.sync_api import sync_playwright

        item = _make_item(
            raw_text="第一段正文内容用于测试。\n第二段重点内容包含核心数据12345亿元，用来验证半透明浮层卡片。"
        )
        html_str = build_evidence_card_html(item, "核心数据12345亿元", "L1_timeline", continuation=True)
        out_png = tmp_path / "cont_pw.png"
        with sync_playwright() as pw:
            browser = pw.chromium.launch(channel="msedge", headless=True)
            ctx = browser.new_context(viewport={"width": 1320, "height": 660}, device_scale_factor=2)
            page = ctx.new_page()
            _render_html_2x_png(page, html_str, out_png, transparent=True, expect_highlight=True)
            browser.close()

        assert is_png_transparent_floating(out_png)
        with Image.open(out_png) as im:
            assert im.mode == "RGBA"
            arr = np.asarray(im)
            h, w = arr.shape[:2]
            assert int(arr[0, 0, 3]) == 0
            # Sample inside the floating card white area (below text / right margin inside card)
            center_alpha = arr[h // 3 : 2 * h // 3, w // 4 : 3 * w // 4, 3]
            # Background pixels of the floating card should dominate around alpha ~245 (0.96 * 255)
            translucent_ratio = float(np.mean((center_alpha >= 235) & (center_alpha <= 252)))
            assert translucent_ratio >= 0.55, f"Card interior is not bright-white (~245 alpha) (ratio={translucent_ratio:.2f})"


class TestFlatTableAvoidanceAndOrphanPolish:
    """P1 flattened raw statistics table avoidance and 2-char + punctuation orphan detection."""

    def test_flattened_table_wall_detection(self) -> None:
        table_dump = (
            "分类名称 增加值（亿元） 构成（%） 旅游及相关产业 62714 100.0 "
            "旅游业 56128 89.5 旅游出行 15810 25.2 旅游住宿 4820 7.7 旅游餐饮 9340 14.9"
        )
        normal_prose = (
            "国家统计局核算数据显示，2024年全国旅游及相关产业增加值为62714亿元，"
            "占国内生产总值（GDP）的比重为4.65%，比上年提高0.18个百分点。"
        )
        assert _is_flattened_table_wall(table_dump) is True
        assert _is_flattened_table_wall(normal_prose) is False

    def test_match_best_clean_paragraph_skips_raw_table_wall(self) -> None:
        table_dump = (
            "分类名称 增加值（亿元） 构成（%） 旅游及相关产业 62714 100.0 "
            "旅游业 56128 89.5 旅游出行 15810 25.2 旅游住宿 4820 7.7 旅游餐饮 9340 14.9"
        )
        prose_para = (
            "经核算，2024年全国旅游及相关产业增加值为62714亿元，占国内生产总值的比重为4.65%，"
            "旅游业继续发挥支柱拉动作用。"
        )
        item = _make_item(
            title="2024年全国旅游及相关产业增加值占GDP比重为4.65%",
            raw_text=f"{table_dump}\n{prose_para}",
            source_name="国家统计局",
        )
        picked = match_best_clean_paragraph(item, "全国旅游及相关产业增加值62714亿元，构成100.0%")
        assert picked is not None
        assert "经核算" in picked
        assert "分类名称" not in picked

        # Clean card without focus_paragraph must also skip leading table wall
        clean_html = build_clean_card_html(item, focus_paragraph=None)
        assert "经核算" in clean_html
        assert "分类名称" not in clean_html

    def test_dom_orphan_check_catches_two_char_plus_period_tail(self, tmp_path: Path) -> None:
        from playwright.sync_api import sync_playwright

        # Deterministically render a 2-char + '。' orphan last line ("工况。") and verify _DOM_AUDIT_JS flags it
        html_orphan = """<!DOCTYPE html>
<html lang="zh-CN"><head><meta charset="utf-8" /><style>
  body { width: 1320px; height: 660px; margin: 0; padding: 38px 64px; box-sizing: border-box;
         font-family: "Microsoft YaHei", "PingFang SC", sans-serif; }
  .clipping-text { font-size: 33px; line-height: 1.72; letter-spacing: 0.4px; }
</style></head><body>
  <div class="clipping-text">智能网联汽车测试标准要求企业必须完整披露辅助驾驶边界<br/>工况。</div>
</body></html>"""
        html_clean = """<!DOCTYPE html>
<html lang="zh-CN"><head><meta charset="utf-8" /><style>
  body { width: 1320px; height: 660px; margin: 0; padding: 38px 64px; box-sizing: border-box;
         font-family: "Microsoft YaHei", "PingFang SC", sans-serif; }
  .clipping-text { font-size: 33px; line-height: 1.72; letter-spacing: 0.4px; }
</style></head><body>
  <div class="clipping-text">智能网联汽车测试标准要求企业必须完整披露<br/>辅助驾驶边界工况。</div>
</body></html>"""
        with sync_playwright() as pw:
            browser = pw.chromium.launch(channel="msedge", headless=True)
            ctx = browser.new_context(viewport={"width": 1320, "height": 660}, device_scale_factor=2)
            page = ctx.new_page()
            page.set_content(html_orphan, wait_until="load")
            audit_orphan = page.evaluate(_DOM_AUDIT_JS)
            assert audit_orphan["orphan_last_line"] is True

            page.set_content(html_clean, wait_until="load")
            audit_clean = page.evaluate(_DOM_AUDIT_JS)
            assert audit_clean["orphan_last_line"] is False
            browser.close()
