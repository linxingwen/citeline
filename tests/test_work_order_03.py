"""Offline unit tests for Work Order #03 (announcement contain fit, transparent continuation floating cards, empty transition template, and isolated strict script_eval)."""

from __future__ import annotations

import base64
import io
from datetime import datetime, timezone
from pathlib import Path

from PIL import Image, ImageDraw

from citeline.produce.evidence_shot import (
    _classify_photo_fit_mode,
    build_clean_card_html,
    build_evidence_card_html,
    build_photo_card_html,
    capture_evidence_cards,
    is_png_transparent_floating,
    make_asset_key,
    make_clean_card_key,
)
from citeline.produce.jianying_export import _generate_framed_card_png
from citeline.produce.profiles import ShowProfile
from citeline.produce.renderer import build_player_html, build_render_manifest
from citeline.produce.script_eval import evaluate_episode_script
from citeline.produce.scriptwriter import (
    ChapterSpec,
    ScriptLine,
    VideoScript,
    build_episode_script,
    write_review_pack,
)
from citeline.schema.models import (
    ActorLevel,
    Channel,
    CitationSpan,
    FactClaim,
    InvestigationBrief,
    InvestigationDepth,
    UnifiedItem,
)
from citeline.storage.archive import ArchiveStore


def _png_data_uri(im: Image.Image) -> str:
    buf = io.BytesIO()
    im.save(buf, format="PNG")
    b64 = base64.b64encode(buf.getvalue()).decode("ascii")
    return f"data:image/png;base64,{b64}"


def test_photo_fit_mode_contain_for_announcement_and_cover_for_photo() -> None:
    # 1. Square white-background announcement with red headline at the very top
    notice = Image.new("RGB", (1046, 1042), (255, 255, 255))
    nd = ImageDraw.Draw(notice)
    nd.rectangle([(40, 18), (1006, 95)], fill=(205, 32, 39))
    nd.text((80, 140), "关于使用部分闲置募集资金进行现金管理的公告", fill=(20, 20, 20))
    notice_uri = _png_data_uri(notice)

    assert _classify_photo_fit_mode(notice_uri) == "contain"
    notice_html = build_photo_card_html(notice_uri, "第一财经", "2026-12-16")
    assert "object-fit: contain" in notice_html

    # 2. Classic 4:3 dark/colorful field photography
    photo = Image.new("RGB", (800, 600), (42, 68, 95))
    pd = ImageDraw.Draw(photo)
    pd.rectangle([(0, 360), (800, 600)], fill=(96, 78, 52))
    pd.ellipse([(260, 180), (540, 420)], fill=(180, 120, 75))
    photo_uri = _png_data_uri(photo)

    assert _classify_photo_fit_mode(photo_uri) == "cover"
    photo_html = build_photo_card_html(photo_uri, "中新网", "2026-12-16")
    assert "object-fit: cover" in photo_html


def test_continuation_transparent_cards_and_renderer_integration(tmp_path: Path) -> None:
    store = ArchiveStore(tmp_path / "archive")
    item_id = "abcdef0123456789abcdef0123456789"
    p1 = "第一财经获悉，财政部与应急管理部紧急调拨一点四亿元救灾资金用于甘肃会宁震区。"
    p2 = "甘肃省紧急医学救援队携二十一台救援车辆行车五小时抵达会宁县人民医院展开转运。"
    p3 = "当地应急局公布联系电话并提醒后续物资捐赠须提前电话核实确认需求。"
    raw_text = "\n\n".join([p1, p2, p3])
    item = UnifiedItem(
        item_id=item_id,
        channel=Channel.NEWS_APP,
        actor_level=ActorLevel.COMMERCIAL_MEDIA,
        source_type="rss",
        source_name="RSSHub-第一财经",
        url="https://example.com/news/1",
        title="会宁地震救灾进展",
        published_at=datetime(2026, 12, 16, 8, 0, tzinfo=timezone.utc),
        collected_at=datetime(2026, 12, 16, 9, 0, tzinfo=timezone.utc),
        raw_text=raw_text,
    )
    store.save(item)

    quote = "甘肃省紧急医学救援队携二十一台救援车辆行车五小时抵达会宁县人民医院展开转运"
    brief = InvestigationBrief(
        topic_id="t1",
        title="会宁地震救灾最新进展",
        claims=[
            FactClaim(
                claim_id="c1",
                statement=p2,
                depth_level=InvestigationDepth.L1_TIMELINE,
                citations=[CitationSpan(item_id=item_id, char_start=len(p1) + 2, char_end=len(p1) + 2 + len(quote), quote=quote)],
            ),
            FactClaim(
                claim_id="c2",
                statement=p3,
                depth_level=InvestigationDepth.L2_RULES,
                citations=[CitationSpan(item_id=item_id, char_start=len(p1) + len(p2) + 4, char_end=len(raw_text), quote=p3)],
            ),
        ],
    )

    script = VideoScript(
        topic_id="ep_trans",
        title="透明度集成测试",
        chapters=[ChapterSpec(chapter_id="ep_t1", label="会宁地震救灾", title=brief.title)],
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
                claim_id=None,
                display_text="财政部与应急管理部紧急拨付1.4亿元救灾资金。",
                spoken_text="财政部与应急管理部紧急拨付一点四亿元救灾资金。",
                evidence_item_id=item_id,
                source_name="第一财经",
                shot_type="context_clean",
                tts_group=1,
            ),
            ScriptLine(
                line_id=3,
                chapter_id="ep_t1",
                claim_id="c1",
                display_text="救援队携二十一台车辆行车五小时抵达会宁医院。",
                spoken_text="救援队携二十一台车辆行车五小时抵达会宁医院。",
                evidence_item_id=item_id,
                highlight_quote=quote,
                source_name="第一财经",
                shot_type="editorial_clipping",
                tts_group=2,
            ),
            ScriptLine(
                line_id=4,
                chapter_id="ep_t1",
                claim_id="c2",
                display_text="当地应急局提醒后续物资捐赠须提前电话核实确认需求。",
                spoken_text="当地应急局提醒后续物资捐赠须提前电话核实确认需求。",
                evidence_item_id=item_id,
                source_name="第一财经",
                shot_type="context_clean",
                tts_group=3,
            ),
        ],
    )

    # Verify HTML templates directly (first card has header; continuation removes header & turns bg transparent)
    first_html = build_clean_card_html(item, source_name="第一财经", continuation=False)
    assert "editorial-header" in first_html
    assert "outlet-badge" in first_html
    cont_red_html = build_evidence_card_html(item, quote, "L1_timeline", continuation=True)
    assert "editorial-header" not in cont_red_html
    assert "outlet-badge" not in cont_red_html
    assert "background: transparent !important" in cont_red_html
    assert "floating-card" in cont_red_html
    cont_clean_html = build_clean_card_html(item, source_name="第一财经", focus_paragraph=p3, continuation=True)
    assert "editorial-header" not in cont_clean_html
    assert "background: transparent !important" in cont_clean_html

    out_dir = tmp_path / "cards"
    assets = capture_evidence_cards(brief, store, out_dir, use_playwright=False, script=script)

    lead_key = make_clean_card_key(item_id)
    red_key = make_asset_key(item_id, quote)
    p3_clean_key = make_clean_card_key(item_id, p3)

    assert assets[lead_key].is_transparent is False
    assert not is_png_transparent_floating(Path(assets[lead_key].image_path))

    assert assets[red_key].is_transparent is True
    assert is_png_transparent_floating(Path(assets[red_key].image_path))
    assert assets[p3_clean_key].is_transparent is True
    assert is_png_transparent_floating(Path(assets[p3_clean_key].image_path))

    # Manifest & Canvas player integration
    timeline = {
        "duration": 12.0,
        "sentences": [
            {"i": 0, "a": 0.0, "b": 2.0, "text": "欢迎收看本期引线简报。"},
            {"i": 1, "a": 2.0, "b": 5.0, "text": "财政部与应急管理部紧急拨付1.4亿元救灾资金。"},
            {"i": 2, "a": 5.0, "b": 8.5, "text": "救援队携二十一台车辆行车五小时抵达会宁医院。"},
            {"i": 3, "a": 8.5, "b": 12.0, "text": "当地应急局提醒后续物资捐赠须提前电话核实确认需求。"},
        ],
    }
    manifest = build_render_manifest(script, timeline, assets)
    assert red_key in manifest["transparent_cards"]
    assert p3_clean_key in manifest["transparent_cards"]
    assert lead_key not in manifest["transparent_cards"]

    player_html = build_player_html(manifest)
    assert "TRANSPARENT_CARDS" in player_html
    assert "if (isTransparent)" in player_html

    # Jianying framed card helper preserves transparent corners for floating cards
    framed_p = _generate_framed_card_png(Path(assets[red_key].image_path), tmp_path / "framed_cont.png")
    with Image.open(framed_p) as fim:
        assert fim.mode == "RGBA"
        assert fim.getpixel((0, 0))[3] == 0
        assert fim.getpixel((fim.width - 1, fim.height - 1))[3] == 0


def test_empty_topic_transition_template_emits_no_blank_line(tmp_path: Path) -> None:
    store = ArchiveStore(tmp_path / "arch")
    it1 = UnifiedItem(
        item_id="11111111111111111111111111111111",
        channel=Channel.NEWS_APP,
        actor_level=ActorLevel.CENTRAL_MEDIA,
        source_type="rss",
        source_name="新华社",
        url="https://example.com/1",
        title="第一条测试新闻标题",
        published_at=datetime(2026, 12, 16, tzinfo=timezone.utc),
        collected_at=datetime(2026, 12, 16, tzinfo=timezone.utc),
        raw_text="2026年12月16日第一条核心测试新闻，涉及资金规模25亿元，同比增长12%。",
    )
    it2 = UnifiedItem(
        item_id="22222222222222222222222222222222",
        channel=Channel.NEWS_APP,
        actor_level=ActorLevel.CENTRAL_MEDIA,
        source_type="rss",
        source_name="央视新闻",
        url="https://example.com/2",
        title="第二条测试新闻标题",
        published_at=datetime(2026, 12, 16, tzinfo=timezone.utc),
        collected_at=datetime(2026, 12, 16, tzinfo=timezone.utc),
        raw_text="2026年12月16日第二条核心测试新闻，核查数量达320家。",
    )
    store.save(it1)
    store.save(it2)

    b1 = InvestigationBrief(
        topic_id="t1",
        title=it1.title,
        claims=[
            FactClaim(
                claim_id="c1",
                statement=it1.raw_text,
                depth_level=InvestigationDepth.L1_TIMELINE,
                citations=[CitationSpan(item_id=it1.item_id, char_start=0, char_end=20, quote=it1.raw_text[:20])],
            )
        ],
    )
    b2 = InvestigationBrief(
        topic_id="t2",
        title=it2.title,
        claims=[
            FactClaim(
                claim_id="c1",
                statement=it2.raw_text,
                depth_level=InvestigationDepth.L1_TIMELINE,
                citations=[CitationSpan(item_id=it2.item_id, char_start=0, char_end=20, quote=it2.raw_text[:20])],
            )
        ],
    )
    prof = ShowProfile(
        show_name="引线简报",
        episode_opening_template="欢迎收看本期{show_name}。",
        topic_transition_template="",
        closing_template="好的，本期{show_name}就是这些，我们下期再见。",
    )
    ep_script = build_episode_script([(b1, store), (b2, store)], profile=prof)
    assert all(ln.display_text.strip() for ln in ep_script.lines)
    assert not any("再来看下一条" in ln.display_text for ln in ep_script.lines)


def test_strict_editorial_eval_isolated_and_flags_defects(tmp_path: Path) -> None:
    id_a = "aaaa1111aaaa1111aaaa1111aaaa1111"
    id_b = "bbbb2222bbbb2222bbbb2222bbbb2222"
    brief = InvestigationBrief(
        topic_id="t_strict",
        title="2026年12月企业营收增长15%相关情况",
        claims=[
            FactClaim(
                claim_id="c1",
                statement="某企业2026年12月16日发布公告称全年营收增长15%，新产线正式投产。",
                depth_level=InvestigationDepth.L1_TIMELINE,
                event_time=datetime(2026, 12, 16, tzinfo=timezone.utc),
                citations=[CitationSpan(item_id=id_a, char_start=0, char_end=7, quote="某企业发布公告")],
            ),
            FactClaim(
                claim_id="c2",
                statement="公司早在2025年10月1日就在境外启动该项目测试，涉及投资2亿元。",
                depth_level=InvestigationDepth.L1_TIMELINE,
                event_time=datetime(2025, 10, 1, tzinfo=timezone.utc),
                citations=[CitationSpan(item_id=id_b, char_start=0, char_end=7, quote="启动该项目测试")],
            ),
        ],
    )
    stale_brief = InvestigationBrief(
        topic_id="t_stale",
        title="旧闻专题测试",
        claims=[
            FactClaim(
                claim_id="s1",
                statement="2025年10月1日该项目在境外城市上线测试，共投入2亿元。",
                depth_level=InvestigationDepth.L1_TIMELINE,
                event_time=datetime(2025, 10, 1, tzinfo=timezone.utc),
                citations=[CitationSpan(item_id=id_b, char_start=0, char_end=6, quote="项目上线测试")],
            )
        ],
    )

    script = VideoScript(
        topic_id="ep_strict_test",
        title="2026年12月16日测试简报",
        chapters=[
            ChapterSpec(chapter_id="ep_t1", label="营收增长测试", title=brief.title),
            ChapterSpec(chapter_id="ep_t2", label="旧闻测试", title=stale_brief.title),
        ],
        lines=[
            ScriptLine(
                line_id=1,
                chapter_id="ep_t1",
                claim_id=None,
                display_text="欢迎收看本期引线简报。",
                spoken_text="欢迎收看本期引线简报。",
                shot_type="host_center",
            ),
            ScriptLine(
                line_id=2,
                chapter_id="ep_t1",
                claim_id=None,
                display_text="产经市场关注某企业新规最新进展。",
                spoken_text="产经市场关注某企业新规最新进展。",
                evidence_item_id=id_a,
                source_name="第一财经",
                shot_type="news_photo",
            ),
            ScriptLine(
                line_id=3,
                chapter_id="ep_t1",
                claim_id="c1",
                display_text="该企业2026年12月营收增长15%，新产线投产顺利推动业务扩展。",
                spoken_text="该企业二零二六年十二月营收增长百分之十五，新产线投产顺利推动业务扩展。",
                evidence_item_id=id_a,
                source_name="第一财经",
                shot_type="editorial_clipping",
                event_time="2026-12-16",
            ),
            ScriptLine(
                line_id=4,
                chapter_id="ep_t2",
                claim_id="s1",
                display_text="先看旧闻情况，2025年10月1日该项目在境外城市上线测试，",
                spoken_text="先看旧闻情况，二零二五年十月一日该项目在境外城市上线测试，",
                evidence_item_id=id_b,
                source_name="BBC中文",
                shot_type="editorial_clipping",
                event_time="2025-10-01",
            ),
            ScriptLine(
                line_id=5,
                chapter_id="ep_t2",
                claim_id="s1",
                display_text="共投入2亿元并完成初步阶段调试，后续仍需观察进展。",
                spoken_text="共投入两亿元并完成初步阶段调试，后续仍需观察进展。",
                evidence_item_id=id_b,
                source_name="BBC中文",
                shot_type="context_clean",
                event_time="2025-10-01",
            ),
            ScriptLine(
                line_id=6,
                chapter_id="ep_t2",
                claim_id=None,
                display_text="好的，本期引线简报就是这些，我们下期再见。",
                spoken_text="好的，本期引线简报就是这些，我们下期再见。",
                shot_type="host_center",
            ),
        ],
    )

    relaxed_prof = ShowProfile(
        strict_editorial_eval=False,
        restricted_visual_sources=[],
    )
    relaxed_rep = evaluate_episode_script(script, [brief, stale_brief], profile=relaxed_prof)
    relaxed_issues = "\n".join(d_iss for d in relaxed_rep.dimensions for d_iss in d.issues)
    assert "低于 320 字基线" not in relaxed_issues
    assert "单边报喜" not in relaxed_issues
    assert "原话直引覆盖率" not in relaxed_issues
    assert "超过45天" not in relaxed_issues

    strict_prof = ShowProfile(
        strict_editorial_eval=True,
        story_target_chars_min=320,
        restricted_visual_sources=["BBC中文"],
    )
    strict_rep = evaluate_episode_script(script, [brief, stale_brief], profile=strict_prof)
    dim_map = {d.key: d for d in strict_rep.dimensions}

    assert any("删除过渡水句" in iss for iss in dim_map["hook_transition"].issues)
    assert any("低于 320 字基线" in iss for iss in dim_map["narrative_structure"].issues)
    assert any("单边报喜" in iss for iss in dim_map["salience_contrast"].issues)
    assert any("原话直引覆盖率" in iss for iss in dim_map["salience_contrast"].issues)
    assert any("超过45天" in iss for iss in dim_map["temporal_coherence"].issues)
    assert len(strict_rep.compliance_warnings) >= 1
    assert dim_map["broadcast_factuality"].score <= 7.0  # >= 8.0 episode-level penalty for BBC中文
    assert strict_rep.total_score < relaxed_rep.total_score

    store = ArchiveStore(tmp_path / "rp_arch")
    rp_path = write_review_pack(script, [(brief, store), (stale_brief, store)], tmp_path / "review_pack.md", eval_report=strict_rep)
    rp_text = rp_path.read_text(encoding="utf-8")
    assert "存在B站高敏展示信源，不建议直接投稿" in rp_text
