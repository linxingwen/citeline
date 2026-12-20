from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

import pytest

from citeline.produce.data_cards import (
    _compute_nice_y_ticks,
    _render_bar_chart_svg,
    _render_line_chart_svg,
    _theme_tokens,
    build_data_card_html,
)
from citeline.produce.evidence_shot import (
    _clean_editorial_text,
    _extract_editorial_focus_and_context,
    _short_context_excerpt,
    _split_article_paragraphs,
    build_evidence_card_html,
    capture_evidence_cards,
    is_png_transparent_floating,
    make_asset_key,
    make_clean_card_key,
    match_best_clean_paragraph,
)
from citeline.produce.renderer import audit_rendered_manifest, build_render_manifest
from citeline.produce.scriptwriter import ChapterSpec, ScriptLine, VideoScript, _normalize_spoken_text
from citeline.schema.models import (
    ActorLevel,
    Channel,
    CitationSpan,
    FactClaim,
    InvestigationBrief,
    InvestigationDepth,
    UnifiedItem,
    VisualDataCardSpec,
)
from citeline.storage.archive import ArchiveStore


def test_cross_chapter_card_isolation_and_audit_blocks(tmp_path: Path) -> None:
    store = ArchiveStore(tmp_path / "archive")
    item1 = UnifiedItem(
        item_id="aaaa1111bbbb2222cccc3333dddd4444",
        channel=Channel.NEWS_APP,
        source_name="界面新闻",
        url="https://example.com/wh",
        published_at=datetime(2026, 12, 16, 8, 0, tzinfo=timezone.utc),
        collected_at=datetime(2026, 12, 16, 12, 0, tzinfo=timezone.utc),
        actor_level=ActorLevel.LOCAL_MEDIA,
        title="武汉降雪刷新极值",
        raw_text="武汉降雪刷新极值\n武汉站积雪16厘米，打破1961年以来12月极值。今日停运85个车次，应急转移2097人。",
    )
    item2_stub = UnifiedItem(
        item_id="eeee5555ffff6666aaaa7777bbbb8888",
        channel=Channel.NEWS_APP,
        source_name="网易新闻",
        url="https://example.com/stub",
        published_at=datetime(2026, 12, 16, 9, 0, tzinfo=timezone.utc),
        collected_at=datetime(2026, 12, 16, 12, 0, tzinfo=timezone.utc),
        actor_level=ActorLevel.LOCAL_MEDIA,
        title="名创优品“分层社保”致歉",
        raw_text="名创优品门店被指存在分层社保 名创优品致歉",
    )
    item2_main = UnifiedItem(
        item_id="99990000aaaa1111bbbb2222cccc3333",
        channel=Channel.NEWS_APP,
        source_name="界面新闻",
        url="https://example.com/mc",
        published_at=datetime(2026, 12, 16, 10, 0, tzinfo=timezone.utc),
        collected_at=datetime(2026, 12, 16, 12, 0, tzinfo=timezone.utc),
        actor_level=ActorLevel.LOCAL_MEDIA,
        title="名创优品内卷不该卷掉员工的社保",
        raw_text=(
            "名创优品内卷不该卷掉员工的社保\n"
            "截至今年9月底，名创优品在中国内地拥有4726家门店，其中直营仅有13家，其余4686家均采用合伙人模式经营。\n"
            "12月16日名创优品发布致歉声明，严禁员工自费凑单，并对加盟商用工开展全面合规排查。"
        ),
    )
    for _it in (item1, item2_stub, item2_main):
        store.save(_it)

    q1 = "武汉站积雪16厘米，打破1961年以来12月极值"
    q2 = "名创优品在中国内地拥有4726家门店，其中直营仅有13家"
    b1 = InvestigationBrief(
        topic_id="yinxian6_t1",
        title="武汉暴雪",
        short_label="武汉暴雪",
        claims=[
            FactClaim(
                claim_id="c1",
                statement="武汉积雪16厘米。",
                depth_level=InvestigationDepth.L1_TIMELINE,
                citations=[CitationSpan(item_id=item1.item_id, char_start=0, char_end=len(q1), quote=q1)],
            )
        ],
    )
    b2 = InvestigationBrief(
        topic_id="yinxian6_t2",
        title="名创优品社保",
        short_label="名创优品",
        claims=[
            FactClaim(
                claim_id="c1",
                statement="门店4726家。",
                depth_level=InvestigationDepth.L1_TIMELINE,
                citations=[CitationSpan(item_id=item2_main.item_id, char_start=0, char_end=len(q2), quote=q2)],
            )
        ],
    )
    script = VideoScript(
        topic_id="ep_iso",
        title="隔离测试",
        chapters=[
            ChapterSpec(chapter_id="ep_t1", label="武汉暴雪", title="武汉暴雪"),
            ChapterSpec(chapter_id="ep_t2", label="名创优品", title="名创优品"),
        ],
        lines=[
            ScriptLine(
                line_id=1,
                chapter_id="ep_t1",
                claim_id=None,
                display_text="欢迎收看本期引线简报。",
                spoken_text="欢迎收看本期引线简报。",
                shot_type="host_center",
                tts_group=0,
            ),
            ScriptLine(
                line_id=2,
                chapter_id="ep_t1",
                claim_id="c1",
                display_text="武汉站积雪16厘米。",
                spoken_text="武汉站积雪16厘米。",
                evidence_item_id=item1.item_id,
                highlight_quote=q1,
                shot_type="editorial_clipping",
                tts_group=1,
            ),
            ScriptLine(
                line_id=3,
                chapter_id="ep_t2",
                claim_id=None,
                display_text="内地4726家门店中直营仅13家。",
                spoken_text="内地4726家门店中直营仅13家。",
                evidence_item_id=item2_stub.item_id,
                shot_type="news_photo",
                tts_group=2,
            ),
            ScriptLine(
                line_id=4,
                chapter_id="ep_t2",
                claim_id="c1",
                display_text="其中直营仅有13家。",
                spoken_text="其中直营仅有13家。",
                evidence_item_id=item2_main.item_id,
                highlight_quote=q2,
                shot_type="editorial_clipping",
                tts_group=3,
            ),
        ],
    )

    out_dir = tmp_path / "cards"
    assets: dict = {}
    for br in (b1, b2):
        assets.update(capture_evidence_cards(br, store, out_dir, use_playwright=False, script=script))

    timeline = {
        "duration": 20.0,
        "sentences": [
            {"i": 0, "a": 0.0, "b": 4.0, "text": "欢迎收看本期引线简报。"},
            {"i": 1, "a": 4.0, "b": 9.0, "text": "武汉站积雪16厘米。"},
            {"i": 2, "a": 9.0, "b": 14.5, "text": "内地4726家门店中直营仅13家。"},
            {"i": 3, "a": 14.5, "b": 20.0, "text": "其中直营仅有13家。"},
        ],
    }
    manifest = build_render_manifest(script, timeline, assets, embed_base64=False)
    sents = manifest["sentences"]

    # host_center carries no unrelated card; ep_t2 stub opener NEVER borrows ep_t1's Wuhan redline card
    assert sents[0]["asset_key"] == ""
    assert sents[2]["chapter_id"] == "ep_t2"
    assert not sents[2]["asset_key"].startswith(item1.item_id[:10])
    assert sents[2]["asset_key"] == make_clean_card_key(item2_main.item_id)

    audit_ok = audit_rendered_manifest(manifest, script=script, assets=assets, raise_on_critical=True)
    assert audit_ok["passed"] is True
    assert audit_ok["cross_chapter_violations"] == []

    # Inject cross-chapter leak manually and verify strict block
    bad_manifest = {"sentences": [dict(x) for x in sents]}
    bad_manifest["sentences"][2]["asset_key"] = sents[1]["asset_key"]
    with pytest.raises(ValueError, match="跨章节串卡"):
        audit_rendered_manifest(bad_manifest, script=script, assets=assets, raise_on_critical=True)


def test_single_block_body_sliding_window_split_and_redline_prefers_body() -> None:
    raw = (
        "17日起黄河以南再迎大范围雨雪冰冻天气\n"
        "21日之后，气温迎来阶段性回升。21日之后，气温迎来阶段性回升。 "
        "界面新闻记者 | 张旭 界面新闻编辑 | 刘海川 "
        "2026年12月16日下午，中国气象局举办线上通气会介绍雨雪冰冻天气情况。"
        "湖北前期降雪16日午后已经明显减弱，转入阶段性间歇期。"
        "本轮强雨雪冰冻影响区域与12日至15日高风险区高度重叠，覆盖湖北、湖南、安徽等地，前期崇阳站累计降雪已达52.5毫米。"
        "湖南省气象台首席预报员周慧表示，湖南近年每年均有低温雨雪，整体强度不及2008年，冻雨多为中低强度。"
        "中央气象台首席预报员张芳华指出，前期冰雪尚未消融，叠加效应需要高度警惕。"
        "张芳华进一步研判，“预计20日起，上述区域雨雪明显减弱，趋于结束。21日之后，气温迎来阶段性回升。”"
    )
    item = UnifiedItem(
        item_id="dcda274da11122223333444455556666",
        channel=Channel.NEWS_APP,
        source_name="RSSHub-界面新闻中国",
        url="https://example.com/snow",
        published_at=datetime(2026, 12, 16, 11, 0, tzinfo=timezone.utc),
        collected_at=datetime(2026, 12, 16, 12, 0, tzinfo=timezone.utc),
        actor_level=ActorLevel.LOCAL_MEDIA,
        title=None,
        raw_text=raw,
    )

    paras = _split_article_paragraphs(raw, "")
    assert len(paras) >= 3
    assert "17日起黄河以南" not in paras[0]

    p_tongqi = match_best_clean_paragraph(item, "中国气象局举办线上通气会介绍雨雪冰冻")
    p_zhouhui = match_best_clean_paragraph(item, "湖南省气象台周慧对照整体强度不及2008年")
    assert p_tongqi is not None and "通气会" in p_tongqi
    assert p_zhouhui is not None and "周慧" in p_zhouhui
    assert p_tongqi != p_zhouhui

    # Quote must highlight Zhang Fanghua's body paragraph rather than the duplicated top summary
    quote = "预计20日起，上述区域雨雪明显减弱，趋于结束。21日之后，气温迎来阶段性回升。"
    prev_c, bef, m, aft, next_c = _extract_editorial_focus_and_context(raw, quote, "")
    full_focus = f"{prev_c}{bef}{m}{aft}{next_c}"
    assert "张芳华" in full_focus
    assert "界面新闻记者" not in full_focus
    assert not full_focus.startswith("21日之后，气温迎来阶段性回升。21日之后")


def test_tts_normalization_integers_percentages_polyphones_and_ranges() -> None:
    dict_path = Path("config/tts_pronunciation.yaml")

    assert _normalize_spoken_text("全省紧急转移安置2097人", pronunciation_dict_path=dict_path) == "全省紧急转移安置两千零九十七人"
    assert _normalize_spoken_text("净利超8000万元的有213家", pronunciation_dict_path=dict_path) == "净利超八千万元的有两百一十三家"
    assert _normalize_spoken_text("影响湖北7市州5399人，内地4726家门店", pronunciation_dict_path=dict_path) == "影响湖北7市州五千三百九十九人，内地四千七百二十六家门店"
    assert _normalize_spoken_text("降幅高达94.63%，社零仅增长百分之1.0", pronunciation_dict_path=dict_path) == "降幅高达百分之九十四点六三，社零仅增长百分之一"
    assert _normalize_spoken_text("去年商品逆差超1.26万亿美元", pronunciation_dict_path=dict_path) == "去年商品逆差超一点二六万亿美元"

    # Year ranges
    yr_out = _normalize_spoken_text("2022到2025年，以及2022-2025年", pronunciation_dict_path=dict_path)
    assert "二零二二到二零二五年" in yr_out
    assert "二零二二至二零二五年" in yr_out

    # Polyphone safety: 冰火两重天 untouched, while “两重”“两新” -> 两众两新
    assert "冰火两重天" in _normalize_spoken_text("待审企业同样冰火两重天", pronunciation_dict_path=dict_path)
    assert "两众两新" in _normalize_spoken_text("优化实施“两重”“两新”政策", pronunciation_dict_path=dict_path)

    # Tech models & alphanumeric tokens preserved intact
    tech_out = _normalize_spoken_text("测试GPT-6.3 Astra消耗4K画质，G20峰会坚持3C标准", pronunciation_dict_path=dict_path)
    assert "GPT-6.3 Astra" in tech_out
    assert "4K" in tech_out
    assert "G20" in tech_out
    assert "3C" in tech_out


def test_editorial_card_cleaning_and_short_context_numeric_safety() -> None:
    dirty = (
        "今天武汉三大站共停运85个车次。今天武汉三大站共停运85个车次。 "
        "界面新闻记者 | 张旭 界面新闻编辑 | 刘海川 "
        "时代数字 股价 收盘下跌14.29%，GPT-6.3 Astra实测耗时20分钟。"
    )
    cleaned = _clean_editorial_text(dirty)
    assert cleaned.count("今天武汉三大站共停运85个车次。") == 1
    assert "界面新闻记者" not in cleaned
    assert "界面新闻编辑" not in cleaned
    assert "时代数字股价收盘" in cleaned
    assert "GPT-6.3 Astra" in cleaned

    # Context truncation must never split inside a 4-digit year like 2026 -> "20……"
    para = "前面有很长一段铺垫说明，紧接着公司计划在2026年四季度正式完成全部工程验收任务。"
    excerpt = _short_context_excerpt(para, from_end=False, max_chars=24)
    assert not excerpt.endswith("20……")
    assert not excerpt.endswith("202……")


def test_first_vs_continuation_per_chapter_item_and_photo_degradation(tmp_path: Path) -> None:
    store = ArchiveStore(tmp_path / "archive")
    item_a = UnifiedItem(
        item_id="aaaa1111222233334444555566667777",
        channel=Channel.NEWS_APP,
        source_name="界面新闻",
        url="https://example.com/a",
        published_at=datetime(2026, 12, 16, 8, 0, tzinfo=timezone.utc),
        collected_at=datetime(2026, 12, 16, 12, 0, tzinfo=timezone.utc),
        actor_level=ActorLevel.LOCAL_MEDIA,
        title="第一篇文章标题",
        raw_text="第一篇文章标题\n第一段导语介绍核心事实与数据。\n第二段提供关键引号与具体统计数字999元。",
    )
    item_b = UnifiedItem(
        item_id="bbbb1111222233334444555566667777",
        channel=Channel.NEWS_APP,
        source_name="界面新闻",
        url="https://example.com/b",
        published_at=datetime(2026, 12, 16, 9, 0, tzinfo=timezone.utc),
        collected_at=datetime(2026, 12, 16, 12, 0, tzinfo=timezone.utc),
        actor_level=ActorLevel.LOCAL_MEDIA,
        title="第二篇文章标题",
        raw_text="第二篇文章标题\n第二篇文章展开补充不同视角的数据123家。",
    )
    for _it in (item_a, item_b):
        store.save(_it)
    qa = "第二段提供关键引号与具体统计数字999元"
    qb = "第二篇文章展开补充不同视角的数据123家"
    brief = InvestigationBrief(
        topic_id="ep_t1",
        title="双文章切换",
        short_label="双文章",
        claims=[
            FactClaim(
                claim_id="c1",
                statement="数字999元，另一篇123家。",
                depth_level=InvestigationDepth.L1_TIMELINE,
                citations=[
                    CitationSpan(item_id=item_a.item_id, char_start=0, char_end=len(qa), quote=qa),
                    CitationSpan(item_id=item_b.item_id, char_start=0, char_end=len(qb), quote=qb),
                ],
            )
        ],
    )
    script = VideoScript(
        topic_id="ep_multi",
        title="同章换文章首卡测试",
        chapters=[ChapterSpec(chapter_id="ep_t1", label="测试章", title="测试章")],
        lines=[
            ScriptLine(
                line_id=1,
                chapter_id="ep_t1",
                claim_id=None,
                display_text="开场实景缺失降级为A文导语。",
                spoken_text="开场实景缺失降级为A文导语。",
                evidence_item_id=item_a.item_id,
                shot_type="news_photo",
                tts_group=0,
            ),
            ScriptLine(
                line_id=2,
                chapter_id="ep_t1",
                claim_id="c1",
                display_text="A文红线引语卡应作为续卡。",
                spoken_text="A文红线引语卡应作为续卡。",
                evidence_item_id=item_a.item_id,
                highlight_quote=qa,
                shot_type="editorial_clipping",
                tts_group=1,
            ),
            ScriptLine(
                line_id=3,
                chapter_id="ep_t1",
                claim_id="c1",
                display_text="同章切到同媒体B文时首卡必须带报头。",
                spoken_text="同章切到同媒体B文时首卡必须带报头。",
                evidence_item_id=item_b.item_id,
                highlight_quote=qb,
                shot_type="editorial_clipping",
                tts_group=2,
            ),
        ],
    )
    assets = capture_evidence_cards(brief, store, tmp_path / "cards", use_playwright=False, script=script)

    a_lead_k = make_clean_card_key(item_a.item_id)
    a_red_k = make_asset_key(item_a.item_id, qa)
    b_red_k = make_asset_key(item_b.item_id, qb)
    assert assets[a_lead_k].is_transparent is False
    assert assets[a_red_k].is_transparent is True
    assert is_png_transparent_floating(Path(assets[a_red_k].image_path))
    assert assets[b_red_k].is_transparent is False
    assert not is_png_transparent_floating(Path(assets[b_red_k].image_path))

    # Even if two different items exist, ensure HTML reflects first vs continuation
    b_first_html = build_evidence_card_html(item_b, qb, "L1_timeline", continuation=False)
    assert "editorial-header" in b_first_html


def test_data_cards_nice_ticks_and_manifest_audit_stuck_dirty() -> None:
    lo, hi, ticks = _compute_nice_y_ticks(0.0, 11.5, include_zero=True, target_intervals=4)
    assert ticks == [0.0, 3.0, 6.0, 9.0, 12.0]
    assert lo == 0.0 and hi == 12.0

    spec = VisualDataCardSpec(
        card_id="t6_us_tariff",
        card_type="bar_chart",
        title="美国平均实际进口关税税率走势（%）",
        source_attribution="WTO · 2026-12-16",
        series=[
            {"label": "2022-24", "value": 2.6, "unit": "%"},
            {"label": "2025.10", "value": 11.5, "unit": "%"},
            {"label": "2025.12", "value": 10.0, "unit": "%"},
            {"label": "2026.Q2", "value": 7.2, "unit": "%"},
        ],
    )
    svg = _render_bar_chart_svg(spec.series, _theme_tokens(None))
    for lbl in (">0%<", ">3%<", ">6%<", ">9%<", ">12%<"):
        assert lbl in svg
    assert "2.875" not in svg and "5.75" not in svg and "8.625" not in svg

    line_html = build_data_card_html(
        spec.model_copy(update={"card_type": "line_chart"}),
    )
    assert ">0%<" in line_html or ">3%<" in line_html

    # Stuck clean card (>= 3 consecutive tts_groups on same clean_* key) + dirty text warnings
    stuck_manifest = {
        "sentences": [
            {"chapter_id": "ep_t1", "tts_group": 1, "shot_type": "context_clean", "asset_key": "clean_abc1234567", "evidence_item_id": "abc1234567890"},
            {"chapter_id": "ep_t1", "tts_group": 2, "shot_type": "context_clean", "asset_key": "clean_abc1234567", "evidence_item_id": "abc1234567890"},
            {"chapter_id": "ep_t1", "tts_group": 3, "shot_type": "context_clean", "asset_key": "clean_abc1234567", "evidence_item_id": "abc1234567890"},
        ]
    }
    audit_res = audit_rendered_manifest(
        stuck_manifest,
        card_texts={
            "clean_abc1234567": "界面新闻记者 | 张旭 某正文。今天停运85个车次。今天停运85个车次。",
        },
        raise_on_critical=False,
    )
    assert audit_res["passed"] is False
    assert len(audit_res["stuck_card_warnings"]) == 1
    assert audit_res["stuck_card_warnings"][0]["consecutive_groups"] == 3
    assert len(audit_res["dirty_text_warnings"]) == 2
    assert {w["reason"] for w in audit_res["dirty_text_warnings"]} == {
        "duplicate_lead_sentence",
        "editorial_byline_leak",
    }
