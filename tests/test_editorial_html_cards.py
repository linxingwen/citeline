"""Unit tests for editorial HTML newspaper clipping cards & paragraph-anchored context_clean."""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

from citeline.produce.evidence_shot import (
    build_clean_card_html,
    build_evidence_card_html,
    capture_evidence_cards,
    make_clean_card_key,
)
from citeline.produce.profiles import ShowProfile, load_show_profile
from citeline.produce.renderer import build_render_manifest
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


def test_show_profile_card_render_mode_defaults() -> None:
    prof = ShowProfile()
    assert prof.card_render_mode == "editorial_html"
    assert prof.normalize_card_to_simplified is True

    yb = load_show_profile(Path("profiles/yinxian_brief.yaml"))
    assert yb.card_render_mode == "editorial_html"
    assert yb.normalize_card_to_simplified is True


def test_editorial_html_redline_and_simplified_isolation(tmp_path: Path) -> None:
    store = ArchiveStore(tmp_path / "archive")
    now = datetime(2026, 12, 16, tzinfo=timezone.utc)
    trad_raw = (
        "圖像來源，Getty Images\n"
        "歐盟各成員國政府近期批准特斯拉在歐洲全境擴大部署駕駛輔助系統。\n"
        "今年4月起，該系統獲荷蘭當局批准後，目前已在12個歐洲國家上路使用。\n"
        "歐盟交通安全委員會專家表示，目前沒有獨立發表的證據顯示免握方向盤輔助駕駛能改善安全性。"
    )
    item = UnifiedItem(
        item_id="bbc_trad_0123456789abcdef",
        channel=Channel.NEWS_APP,
        actor_level=ActorLevel.COMMERCIAL_MEDIA,
        source_name="BBC中文RSS",
        url="https://www.bbc.com/zhongwen/articles/demo/trad",
        published_at=now,
        collected_at=now,
        title="特斯拉自動駕駛系統獲准在歐盟全境使用",
        raw_text=trad_raw,
    )
    store.save(item)

    # Relaxed cross-script & cross-punctuation highlight match + clutter cleanup + Traditional->Simplified
    quote_relaxed = "目前没有独立发表的证据显示免握方向盘辅助驾驶能改善安全性"
    card_html = build_evidence_card_html(
        item,
        quote_relaxed,
        "L1_timeline",
        normalize_to_simplified=True,
    )
    assert '<mark class="hl">' in card_html
    assert "目前没有独立发表的证据显示免握方向盘辅助驾驶能改善安全性" in card_html
    assert "border-bottom: 6px solid #e11d48" in card_html
    assert "信源：BBC中文 · 2026-12-16" in card_html
    assert "特斯拉自动驾驶系统获准在欧盟全境使用" in card_html
    # Clutter stripped and Traditional chars converted on consumer side only
    assert "Getty Images" not in card_html
    assert "自動駕駛" not in card_html

    # Hard check: ArchiveStore immutable record on disk MUST retain original Traditional Chinese
    stored_item = store.get(item.item_id)
    assert stored_item is not None
    assert stored_item.raw_text == trad_raw
    assert "獨立發表" in stored_item.raw_text


def test_context_clean_paragraph_anchoring_distinct_keys(tmp_path: Path) -> None:
    store = ArchiveStore(tmp_path / "archive")
    now = datetime(2026, 12, 16, tzinfo=timezone.utc)
    raw_text = (
        "甘肃白银市会宁县14日发生5.8级地震后，各方救援力量迅速集结展开救治。\n"
        "震后降雪导致山路结冰，甘肃省紧急医学救援队顶着风雪驱车赶赴现场，路上耗时5小时赶到会宁县人民医院。\n"
        "此外，省级医院抽调的18人多学科医疗团队20分钟集结完毕，当天完成首批7名危重病人的评估与转运工作。"
    )
    item = UnifiedItem(
        item_id="huining_medical_0123456789",
        channel=Channel.NEWS_APP,
        actor_level=ActorLevel.CENTRAL_MEDIA,
        source_name="中新网社会RSS",
        url="https://www.chinanews.com.cn/sh/2026/12-16/demo.shtml",
        published_at=now,
        collected_at=now,
        title="甘肃会宁地震救治一线：风雪中的生命接力",
        raw_text=raw_text,
    )
    store.save(item)

    q_lead = "14日发生5.8级地震后，各方救援力量迅速集结展开救治"
    brief = InvestigationBrief(
        topic_id="t_huining",
        title="会宁地震医疗救援",
        claims=[
            FactClaim(
                claim_id="c1",
                statement="各方力量展开救治。",
                depth_level=InvestigationDepth.L1_TIMELINE,
                citations=[
                    CitationSpan(
                        item_id=item.item_id,
                        quote=q_lead,
                        char_start=raw_text.index(q_lead),
                        char_end=raw_text.index(q_lead) + len(q_lead),
                    )
                ],
            )
        ],
    )

    ch = SimpleNamespace(chapter_id="ep_t1", label="会宁救灾", model_dump=lambda: {"chapter_id": "ep_t1", "label": "会宁救灾"})
    script = SimpleNamespace(
        topic_id="ep_demo",
        title="测试期",
        chapters=[ch],
        lines=[
            SimpleNamespace(
                line_id=0,
                chapter_id="ep_t1",
                claim_id="c1",
                display_text="震后降雪导致山路结冰，",
                spoken_text="震后降雪导致山路结冰，",
                evidence_item_id=item.item_id,
                highlight_quote=None,
                shot_type="context_clean",
                depth_level="L1_timeline",
                actor=None,
                event_time="2026-12-16",
                source_name="中新网",
                tts_group=0,
                visual_card_id=None,
            ),
            SimpleNamespace(
                line_id=1,
                chapter_id="ep_t1",
                claim_id="c1",
                display_text="甘肃紧急医学救援队路上耗时五小时赶到会宁医院。",
                spoken_text="甘肃紧急医学救援队路上耗时五小时赶到会宁医院。",
                evidence_item_id=item.item_id,
                highlight_quote=None,
                shot_type="context_clean",
                depth_level="L1_timeline",
                actor=None,
                event_time="2026-12-16",
                source_name="中新网",
                tts_group=0,
                visual_card_id=None,
            ),
            SimpleNamespace(
                line_id=2,
                chapter_id="ep_t1",
                claim_id="c2",
                display_text="另有18人多学科团队20分钟集结，",
                spoken_text="另有十八人多学科团队二十分钟集结，",
                evidence_item_id=item.item_id,
                highlight_quote=None,
                shot_type="context_clean",
                depth_level="L1_timeline",
                actor=None,
                event_time="2026-12-16",
                source_name="中新网",
                tts_group=1,
                visual_card_id=None,
            ),
            SimpleNamespace(
                line_id=3,
                chapter_id="ep_t1",
                claim_id="c2",
                display_text="当天完成首批7名危重病人评估转运。",
                spoken_text="当天完成首批七名危重病人评估转运。",
                evidence_item_id=item.item_id,
                highlight_quote=None,
                shot_type="context_clean",
                depth_level="L1_timeline",
                actor=None,
                event_time="2026-12-16",
                source_name="中新网",
                tts_group=1,
                visual_card_id=None,
            ),
        ],
    )

    assets = capture_evidence_cards(brief, store, tmp_path / "cards", use_playwright=False, script=script)
    clean_keys = [k for k in assets if k.startswith(f"clean_{item.item_id[:10]}_")]
    assert len(clean_keys) == 2
    assert len(set(clean_keys)) == 2

    # Clean card HTML with focus_paragraph renders targeted body section without red underline
    focused_html = build_clean_card_html(item, focus_paragraph=assets[clean_keys[0]].quote)
    assert "<mark" not in focused_html
    assert "border-bottom" not in focused_html

    timeline = {
        "duration": 14.0,
        "sentences": [
            {"i": 0, "a": 0.0, "b": 7.0, "text": "震后降雪导致山路结冰，甘肃紧急医学救援队路上耗时五小时赶到会宁医院。"},
            {"i": 1, "a": 7.0, "b": 14.0, "text": "另有18人多学科团队20分钟集结，当天完成首批7名危重病人评估转运。"},
        ],
    }
    manifest = build_render_manifest(script, timeline, assets, embed_base64=False)
    ak_g0 = manifest["sentences"][0]["asset_key"]
    ak_g1 = manifest["sentences"][2]["asset_key"]
    assert ak_g0 != make_clean_card_key(item.item_id)
    assert ak_g1 != make_clean_card_key(item.item_id)
    assert ak_g0 != ak_g1
    assert "五小时" in assets[ak_g0].quote or "5小时" in assets[ak_g0].quote
    assert "18人" in assets[ak_g1].quote and "7名" in assets[ak_g1].quote
