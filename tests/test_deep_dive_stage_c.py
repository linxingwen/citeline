"""Tests for Stage C: deep_dive 3-question inquiry loop, zero-hallucination data card extractor, and card rendering."""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from PIL import Image

from citeline.investigate.deep_inquiry import (
    extract_visual_data_cards,
    plan_three_questions,
)
from citeline.investigate.investigator import ArchiveRuleRetriever, Investigator
from citeline.investigate.renderer import render_brief_markdown
from citeline.produce.data_cards import (
    build_data_card_html,
    make_visual_card_asset_key,
    render_data_card_png,
)
from citeline.produce.evidence_shot import capture_evidence_cards
from citeline.produce.profiles import DEEP_DIVE_PROFILE, REFERENCE_PROFILE
from citeline.produce.renderer import build_render_manifest
from citeline.produce.scriptwriter import build_video_script
from citeline.schema.models import (
    ActorLevel,
    Channel,
    CitationSpan,
    FactClaim,
    InvestigationDepth,
    UnifiedItem,
    VisualDataCardSpec,
)
from citeline.storage.archive import ArchiveStore


def _make_item(
    *,
    source_name: str,
    url: str,
    title: str,
    raw_text: str,
    level: ActorLevel = ActorLevel.CENTRAL_GOV,
    channel: Channel = Channel.GOV,
) -> UnifiedItem:
    dt = datetime(2026, 11, 16, 8, 0, tzinfo=timezone.utc)
    return UnifiedItem.create(
        channel=channel,
        actor_level=level,
        source_name=source_name,
        published_at=dt,
        collected_at=dt,
        url=url,
        title=title,
        raw_text=raw_text,
    )


def test_plan_three_questions_fallback_and_llm() -> None:
    pts = plan_three_questions("全国房地产与地方财政结构分析", [], llm=None)
    assert [p.axis for p in pts] == ["historical", "comparative", "fiscal_incentive"]
    assert all(p.query_hints for p in pts)

    class _FakeQLLM:
        def complete_json(self, *, system_prompt: str, user_prompt: str) -> dict[str, Any]:
            return {
                "questions": [
                    {
                        "axis": "historical",
                        "question": "过去五年房地产开发投资增速如何演变？",
                        "query_hints": ["房地产", "同比", "五年"],
                    },
                    {
                        "axis": "comparative",
                        "question": "日韩城镇化后期住房投资占比如何变化？",
                        "query_hints": ["日本", "韩国", "住房投资"],
                    },
                    {
                        "axis": "fiscal_incentive",
                        "question": "土地出让金变化对地方一般公共预算影响多大？",
                        "query_hints": ["土地出让金", "地方财政", "预算"],
                    },
                ]
            }

    pts_llm = plan_three_questions("全国房地产与地方财政结构分析", [], llm=_FakeQLLM())
    assert pts_llm[0].question.startswith("过去五年")
    assert "土地出让金" in pts_llm[2].query_hints


def test_visual_data_card_zero_hallucination_numeric_guard(tmp_path: Path) -> None:
    store = ArchiveStore(tmp_path)
    raw = "国家统计局公布，2026年1至10月社会消费品零售总额增长1.0%，全国固定资产投资下降3.2%，房地产开发投资下降9.8%。"
    item = _make_item(
        source_name="国家统计局",
        url="http://www.stats.gov.cn/sj/zxfb/demo.html",
        title="2026年1-10月宏观经济数据",
        raw_text=raw,
    )
    store.save(item)
    claim = FactClaim(
        claim_id="C1",
        statement="2026年1-10月社零增长1.0%，固定资产投资下降3.2%，房地产投资下降9.8%。",
        depth_level=InvestigationDepth.L3_PUBLIC_DATA,
        citations=[CitationSpan(item_id=item.item_id, char_start=0, char_end=len(raw), quote=raw)],
    )

    class _HallucinatingLLM:
        def complete_json(self, *, system_prompt: str, user_prompt: str) -> dict[str, Any]:
            return {
                "cards": [
                    {
                        "card_id": "bad_chart",
                        "card_type": "bar_chart",
                        "title": "包含捏造数字的图",
                        "supporting_claim_ids": ["C1"],
                        "series": [
                            {"label": "编造指标A", "value": 42.7, "unit": "%"},
                            {"label": "编造指标B", "value": 88.9, "unit": "%"},
                        ],
                    },
                    {
                        "card_id": "good_chart",
                        "card_type": "bar_chart",
                        "title": "2026年1-10月核心指标增速",
                        "subtitle": "同比变化（%）",
                        "supporting_claim_ids": ["C1"],
                        "series": [
                            {"label": "社零总额", "value": 1.0, "unit": "%"},
                            {"label": "固定资产投资", "value": 3.2, "unit": "%"},
                            {"label": "编造项", "value": 99.9, "unit": "%"},
                        ],
                    },
                ]
            }

    cards = extract_visual_data_cards("宏观经济数据", [claim], store, llm=_HallucinatingLLM())
    assert len(cards) == 1
    assert cards[0].card_id == "good_chart"
    # Hallucinated 99.9 point must be stripped while grounded 1.0 and 3.2 remain
    assert [pt["value"] for pt in cards[0].series] == [1.0, 3.2]
    assert "信源：国家统计局" in cards[0].source_attribution


def test_render_data_cards_html_and_pillow_png_dimensions(tmp_path: Path) -> None:
    specs = [
        VisualDataCardSpec(
            card_id="bar_01",
            card_type="bar_chart",
            title="核心宏观指标对比",
            subtitle="单位：%",
            source_attribution="信源：国家统计局 · 2026-11-16",
            supporting_claim_ids=["C1"],
            series=[
                {"label": "社零总额", "value": 1.0, "unit": "%"},
                {"label": "制造业投资", "value": 6.4, "unit": "%"},
                {"label": "高技术产业", "value": 9.2, "unit": "%"},
            ],
        ),
        VisualDataCardSpec(
            card_id="line_01",
            card_type="line_chart",
            title="财政自给率五年走势",
            subtitle="单位：%",
            source_attribution="信源：地方财政局 · 2026-11-16",
            supporting_claim_ids=["C2"],
            series=[
                {"label": "2022", "value": 41.2, "unit": "%"},
                {"label": "2023", "value": 38.5, "unit": "%"},
                {"label": "2024", "value": 36.1, "unit": "%"},
            ],
        ),
        VisualDataCardSpec(
            card_id="tbl_01",
            card_type="comparison_table",
            title="跨区域治理方案对照",
            subtitle="公开政策文本对比",
            source_attribution="信源：联合早报 · 2026-11-16",
            supporting_claim_ids=["C3"],
            columns=["维度", "方案A", "方案B"],
            rows=[
                ["财政分摊", "市级统筹70%", "区县自筹为主"],
                ["执行效果", "覆盖率92%", "覆盖率61%"],
            ],
        ),
    ]
    for sp in specs:
        html_night = build_data_card_html(sp, profile=DEEP_DIVE_PROFILE)
        html_paper = build_data_card_html(sp, profile=REFERENCE_PROFILE)
        assert sp.title in html_night
        assert sp.source_attribution in html_night
        assert "#141619" in html_night
        assert "#f7f4ee" in html_paper

        png = render_data_card_png(sp, tmp_path / f"{sp.card_id}.png", profile=DEEP_DIVE_PROFILE, card_page=None)
        assert png.is_file()
        with Image.open(png) as im:
            assert im.size == (1320, 660)


def test_deep_dive_end_to_end_inquiry_script_and_manifest_binding(tmp_path: Path) -> None:
    store = ArchiveStore(tmp_path)
    base_text = "国家统计局公布2026年1至10月全国固定资产投资为42.5万亿元，社会消费品零售总额增长1.0%。"
    extra_fiscal_text = "财政部2026年预算报告显示，一般公共预算支出达28.5万亿元，转移支付占比达到35.2%。"

    base_item = _make_item(
        source_name="国家统计局",
        url="http://www.stats.gov.cn/base.html",
        title="宏观运行数据",
        raw_text=base_text,
    )
    extra_item = _make_item(
        source_name="财政部",
        url="http://www.mof.gov.cn/fiscal.html",
        title="2026年财政预算执行报告",
        raw_text=extra_fiscal_text,
    )
    store.save(base_item)
    store.save(extra_item)

    class _FakeDeepInvestigateLLM:
        def complete_json(self, *, system_prompt: str, user_prompt: str, json_schema: Any = None) -> dict[str, Any]:
            if "3 个结构性追问" in system_prompt:
                return {
                    "questions": [
                        {"axis": "historical", "question": "历史五年走势如何？", "query_hints": ["五年", "历史"]},
                        {"axis": "comparative", "question": "海外同期对比如何？", "query_hints": ["海外", "跨国"]},
                        {"axis": "fiscal_incentive", "question": "财政预算与转移支付如何支撑？", "query_hints": ["财政", "预算", "转移支付"]},
                    ]
                }
            if "数据编辑" in system_prompt:
                return {
                    "cards": [
                        {
                            "card_id": "macro_01",
                            "card_type": "bar_chart",
                            "title": "宏观与财政规模对比",
                            "subtitle": "单位：万亿元",
                            "supporting_claim_ids": ["C1", "C2"],
                            "series": [
                                {"label": "固定资产投资", "value": 42.5, "unit": "万亿元"},
                                {"label": "一般公共预算", "value": 28.5, "unit": "万亿元"},
                            ],
                        }
                    ]
                }
            if "stance_shifts" in system_prompt:
                return {"stance_shifts": []}
            if "财政部" in user_prompt or "28.5万亿元" in user_prompt:
                return {
                    "topic_id": "macro-deep",
                    "title": "宏观与财政深挖",
                    "claims": [
                        {
                            "claim_id": "C1",
                            "statement": "财政部预算报告显示一般公共预算支出达28.5万亿元，转移支付占比35.2%。",
                            "depth_level": "L3_public_data",
                            "citations": [{"item_id": "S1", "quote": extra_fiscal_text}],
                        }
                    ],
                    "stop_reason": "财政数据核验完成",
                }
            return {
                "topic_id": "macro-deep",
                "title": "宏观与财政深挖",
                "claims": [
                    {
                        "claim_id": "C1",
                        "statement": "国家统计局公布2026年1-10月固定资产投资42.5万亿元，社零增长1.0%。",
                        "depth_level": "L3_public_data",
                        "citations": [{"item_id": "S1", "quote": base_text}],
                    }
                ],
                "stop_reason": "基础数据核验完成",
            }

    inv = Investigator(store=store, llm=_FakeDeepInvestigateLLM(), max_retries=1)
    out = inv.investigate(
        topic_id="macro-deep",
        title="宏观与财政深挖",
        items=[base_item],
        retriever=ArchiveRuleRetriever(store),
        mode="deep_dive",
    )
    assert out.passed is True
    assert out.brief is not None
    assert len(out.brief.claims) == 2
    assert len(out.brief.inquiry_points) == 3
    by_axis = {p.axis: p for p in out.brief.inquiry_points}
    assert by_axis["fiscal_incentive"].status == "covered"
    assert by_axis["comparative"].status == "gap"  # Honestly marked gap!
    assert len(out.brief.visual_cards) == 1
    assert out.brief.visual_cards[0].card_id == "macro_01"

    md = render_brief_markdown(out.brief, store, out.gate_result)
    assert "深度三问核查进度" in md
    assert "可视化图表与对比表规格" in md

    # Produce pipeline wiring: evidence cards + script + manifest
    assets = capture_evidence_cards(
        out.brief,
        store,
        tmp_path / "cards",
        use_playwright=False,
        profile=DEEP_DIVE_PROFILE,
    )
    vkey = make_visual_card_asset_key("macro_01")
    assert vkey in assets
    script = build_video_script(out.brief, store, profile=DEEP_DIVE_PROFILE)
    assert any(ln.visual_card_id == "macro_01" for ln in script.lines)

    fake_timeline = {
        "duration": float(len(script.lines) * 2),
        "sentences": [
            {"i": ln.line_id, "a": ln.line_id * 2.0, "b": (ln.line_id + 1) * 2.0, "text": ln.display_text}
            for ln in script.lines
        ],
    }
    manifest = build_render_manifest(script, fake_timeline, assets, profile=DEEP_DIVE_PROFILE)
    assert vkey in manifest["images"]
    assert any(s["asset_key"] == vkey for s in manifest["sentences"])


def test_visual_card_sha1_sidecar_invalidates_stale_cache(tmp_path: Path) -> None:
    from citeline.produce.data_cards import (
        compute_visual_card_spec_hash,
        is_visual_card_cache_fresh,
    )

    spec = VisualDataCardSpec(
        card_id="tariff_refund",
        card_type="bar_chart",
        title="美国关税退款账本",
        subtitle="单位：亿美元（不含利息）",
        source_attribution="信源：联合早报",
        supporting_claim_ids=["C1"],
        series=[
            {"label": "总征收", "value": 1660.0, "unit": "亿美元"},
            {"label": "已退还", "value": 1380.0, "unit": "亿美元"},
        ],
    )
    key = make_visual_card_asset_key(spec.card_id)
    assert key == "vcard_tariff_refund"
    png = tmp_path / f"{key}.png"
    sidecar = png.with_suffix(".png.sha1")

    assert not is_visual_card_cache_fresh(png, spec, profile=REFERENCE_PROFILE)
    render_data_card_png(spec, png, profile=REFERENCE_PROFILE, card_page=None)
    assert png.is_file()
    assert sidecar.is_file()
    assert sidecar.read_text(encoding="utf-8").strip() == compute_visual_card_spec_hash(spec, profile=REFERENCE_PROFILE)
    assert is_visual_card_cache_fresh(png, spec, profile=REFERENCE_PROFILE)

    # Theme change invalidates cache
    assert not is_visual_card_cache_fresh(png, spec, profile=DEEP_DIVE_PROFILE)

    # Subtitle edit invalidates cache
    spec_sub = spec.model_copy(update={"subtitle": "单位：亿美元（是否含息待明确）"})
    assert not is_visual_card_cache_fresh(png, spec_sub, profile=REFERENCE_PROFILE)

    # Series value edit invalidates cache
    spec_val = spec.model_copy(
        update={
            "series": [
                {"label": "总征收", "value": 1660.0, "unit": "亿美元"},
                {"label": "已退还", "value": 1400.0, "unit": "亿美元"},
            ]
        }
    )
    assert not is_visual_card_cache_fresh(png, spec_val, profile=REFERENCE_PROFILE)

    # Re-render refreshes sidecar
    render_data_card_png(spec_sub, png, profile=REFERENCE_PROFILE, card_page=None)
    assert is_visual_card_cache_fresh(png, spec_sub, profile=REFERENCE_PROFILE)

    # Missing sidecar (legacy PNG) invalidates cache
    sidecar.unlink()
    assert not is_visual_card_cache_fresh(png, spec_sub, profile=REFERENCE_PROFILE)


def test_render_version_constants_invalidate_data_and_editorial_caches(tmp_path: Path, monkeypatch) -> None:
    import citeline.produce.data_cards as dc_mod
    import citeline.produce.evidence_shot as es_mod

    spec = VisualDataCardSpec(
        card_id="ver_card",
        card_type="bar_chart",
        title="版本校验",
        subtitle="单位：%",
        source_attribution="信源：国家统计局",
        supporting_claim_ids=["C1"],
        series=[{"label": "A", "value": 10.0, "unit": "%"}],
    )
    h_v1 = dc_mod.compute_visual_card_spec_hash(spec, profile=REFERENCE_PROFILE)
    monkeypatch.setattr(dc_mod, "DATA_CARD_RENDER_VERSION", dc_mod.DATA_CARD_RENDER_VERSION + 1)
    h_v2 = dc_mod.compute_visual_card_spec_hash(spec, profile=REFERENCE_PROFILE)
    assert h_v1 != h_v2

    # Editorial HTML cache sidecar check (fake PNG > 1024 bytes, non-transparent RGB)
    ed_png = tmp_path / "ed_card.png"
    img = Image.new("RGB", (64, 64), (255, 255, 255))
    img.save(ed_png, format="PNG")
    # Pad PNG comment bytes? Just create 128x128 noisy RGB PNG > 1024 bytes
    ed_png.write_bytes(ed_png.read_bytes() + b"\x00" * 1200)
    html_v1 = "<html><style>.x{font-size:24px}</style><body>hi</body></html>"
    html_v2 = "<html><style>.x{font-size:22px}</style><body>hi</body></html>"
    eh1 = es_mod.compute_editorial_card_hash(html_v1, transparent=False)
    ed_png.with_suffix(".png.sha1").write_text(eh1, encoding="utf-8")
    assert es_mod.is_editorial_card_cache_fresh(ed_png, html_v1, transparent=False) is True
    assert es_mod.is_editorial_card_cache_fresh(ed_png, html_v2, transparent=False) is False
    monkeypatch.setattr(es_mod, "EDITORIAL_CARD_RENDER_VERSION", es_mod.EDITORIAL_CARD_RENDER_VERSION + 1)
    assert es_mod.is_editorial_card_cache_fresh(ed_png, html_v1, transparent=False) is False


def test_p2_1_data_cards_note_styles_wrapping_empty_and_theme_sizing(tmp_path: Path) -> None:
    import io
    from citeline.produce.data_cards import (
        _render_bar_chart_svg,
        _render_line_chart_svg,
        _target_png_size_for_theme,
        _theme_tokens,
    )

    # 1. Empty series protection
    tok = _theme_tokens(REFERENCE_PROFILE)
    assert "暂无结构化数据" in _render_bar_chart_svg([], tok)
    assert "暂无结构化数据" in _render_line_chart_svg([], tok)

    # 2. Per-bar styles (lead / muted / dashed) + note footnote + 7-bar X-label 2-line wrap + CJK Y unit padding
    spec = VisualDataCardSpec(
        card_id="t5_style",
        card_type="bar_chart",
        title="七柱反倾销与虚线样式测试",
        subtitle="单位：亿美元",
        source_attribution="信源：商务部公告",
        note="注：已退金额据称含息，潜在上限待官方细则明确。",
        series=[
            {"label": "陶氏/其他美企", "value": 222.0, "unit": "%", "style": "lead"},
            {"label": "阿朗新科(美)", "value": 219.8, "unit": "%", "style": "lead"},
            {"label": "埃克森美孚(美)", "value": 214.9, "unit": "%", "style": "lead"},
            {"label": "其他欧盟公司", "value": 31.7, "unit": "%", "style": "muted"},
            {"label": "其他韩国公司", "value": 24.5, "unit": "%", "style": "muted"},
            {"label": "埃克森美孚(法)", "value": 14.7, "unit": "%", "style": "muted"},
            {"label": "锦湖POLYCHEM株式会社", "value": 12.5, "unit": "%", "style": "dashed"},
        ],
    )
    html_out = build_data_card_html(spec, profile=REFERENCE_PROFILE)
    assert "card-note" in html_out and "已退金额据称含息" in html_out
    assert "stroke-dasharray=\"8 5\"" in html_out
    assert "<tspan" in html_out  # long 7-bar label wrapped onto 2 lines

    # 3. Line chart draws zero line when spanning negative to positive (not hardcoded step_idx==0)
    line_svg = _render_line_chart_svg(
        [{"label": "Q1", "value": -10.0, "unit": "亿元"}, {"label": "Q2", "value": 20.0, "unit": "亿元"}],
        tok,
    )
    assert tok["zero"] in line_svg

    # 4. Theme-aware Playwright downsampling sizes match 1080p Canvas display slots
    assert _target_png_size_for_theme(REFERENCE_PROFILE) == (1320, 660)
    assert _target_png_size_for_theme(DEEP_DIVE_PROFILE) == (1660, 830)

    class _FakePage:
        def set_content(self, html_str, wait_until="load"):
            pass

        def screenshot(self, type="png"):
            buf = io.BytesIO()
            Image.new("RGB", (2640, 1320), (247, 244, 238)).save(buf, format="PNG")
            return buf.getvalue()

    p_paper = render_data_card_png(spec, tmp_path / "paper.png", profile=REFERENCE_PROFILE, card_page=_FakePage())
    assert Image.open(p_paper).size == (1320, 660)
    p_night = render_data_card_png(spec, tmp_path / "night.png", profile=DEEP_DIVE_PROFILE, card_page=_FakePage())
    assert Image.open(p_night).size == (1660, 830)


