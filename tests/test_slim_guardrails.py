"""Regression tests for Phase A context-engineering & deterministic script_eval guardrails."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

from citeline.produce.script_eval import evaluate_episode_script
from citeline.produce.scriptwriter import ChapterSpec, ScriptLine, VideoScript, write_review_pack
from citeline.schema.models import CitationSpan, FactClaim, InvestigationBrief, UnifiedItem
from citeline.storage.archive import ArchiveStore


def test_minimal_script_example_validates_against_video_script_schema() -> None:
    example_path = Path("docs/script_example.json")
    assert example_path.exists()
    data = json.loads(example_path.read_text(encoding="utf-8"))
    script = VideoScript.model_validate(data)
    shots = {ln.shot_type for ln in script.lines}
    assert {"host_center", "news_photo", "context_clean", "editorial_clipping"}.issubset(shots)
    assert any(ln.visual_card_id for ln in script.lines)


def test_news_photo_min_chars_guardrail_and_high_risk_pronunciations_in_review_pack(tmp_path: Path) -> None:
    store = ArchiveStore(tmp_path / "archive")
    short_item = UnifiedItem(
        item_id="short111111111111111111111111111",
        channel="news_app",
        actor_level="commercial_media",
        source_name="某快讯",
        url="https://example.com/short",
        title="快讯摘要",
        published_at=datetime(2026, 12, 16, 10, 0, tzinfo=timezone.utc),
        collected_at=datetime(2026, 12, 16, 10, 30, tzinfo=timezone.utc),
        raw_text="这是一条只有二十几个字的短讯聚合。",
    )
    rich_item = UnifiedItem(
        item_id="rich2222222222222222222222222222",
        channel="news_app",
        actor_level="commercial_media",
        source_name="第一财经",
        url="https://example.com/rich",
        title="深度报道主源",
        published_at=datetime(2026, 12, 16, 10, 0, tzinfo=timezone.utc),
        collected_at=datetime(2026, 12, 16, 10, 30, tzinfo=timezone.utc),
        raw_text="这是一篇包含完整数据与多方采访细节的财经主报道正文内容。" * 20,
    )
    store.save(short_item)
    store.save(rich_item)

    script = VideoScript(
        topic_id="demo_guardrails",
        title="引线简报 测试",
        chapters=[
            ChapterSpec(chapter_id="ep_t1", label="短讯测试", title="短讯开场"),
            ChapterSpec(chapter_id="ep_t2", label="主源测试", title="主源开场"),
        ],
        lines=[
            ScriptLine(
                line_id=1,
                chapter_id="ep_t1",
                tts_group=1,
                shot_type="news_photo",
                evidence_item_id=short_item.item_id,
                source_name="某快讯",
                display_text="海外博主喂给GPT-6.3模型2097张照片，降幅94.63%。",
                spoken_text="海外博主喂给GPT-6.3模型2097张照片，降幅94.63%。",
            ),
            ScriptLine(
                line_id=2,
                chapter_id="ep_t2",
                tts_group=2,
                shot_type="news_photo",
                evidence_item_id=rich_item.item_id,
                source_name="第一财经",
                display_text="上半年IPO受理骤降，4K画质与两重政策引关注。",
                spoken_text="上半年IPO受理骤降，4K画质与两重政策引关注。",
            ),
        ],
    )
    c1 = FactClaim(
        claim_id="c1",
        statement="短讯测试事实",
        depth_level="L1_timeline",
        citations=[CitationSpan(item_id=short_item.item_id, quote="这是一条只有二十几个字的短讯聚合", char_start=0, char_end=16)],
    )
    c2 = FactClaim(
        claim_id="c2",
        statement="主源测试事实",
        depth_level="L1_timeline",
        citations=[CitationSpan(item_id=rich_item.item_id, quote="这是一篇包含完整数据与多方采访细节的财经主报道正文内容", char_start=0, char_end=27)],
    )
    brief1 = InvestigationBrief(topic_id="ep_t1", title="短讯开场", summary="测试", claims=[c1])
    brief2 = InvestigationBrief(topic_id="ep_t2", title="主源开场", summary="测试", claims=[c2])

    report = evaluate_episode_script(script, [brief1, brief2], stores=[store])

    # Only short_item (<300 chars) should trigger news_photo warning
    assert len(report.news_photo_warnings) == 1
    assert "ep_t1" in report.news_photo_warnings[0]
    assert "ep_t2" not in report.news_photo_warnings[0]

    # High-risk pronunciation scanner should catch GPT-6.3, 2097, 94.63, IPO, 4K, 两重
    joined_pron = "\n".join(report.high_risk_pronunciations)
    assert "GPT-6.3" in joined_pron
    assert "2097" in joined_pron
    assert "94.63" in joined_pron
    assert "IPO" in joined_pron
    assert "4K" in joined_pron
    assert "两重" in joined_pron

    # review_pack.md should automatically render both sections
    rp_path = tmp_path / "review_pack.md"
    write_review_pack(script, [(brief1, store), (brief2, store)], rp_path, eval_report=report)
    rp_txt = rp_path.read_text(encoding="utf-8")
    assert "开场实景图选源告警" in rp_txt
    assert "高危读音抽听清单" in rp_txt
    assert "[PHOTO]" in rp_txt
