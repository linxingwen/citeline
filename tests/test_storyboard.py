"""Unit tests for 03_produce storyboard export contract."""

from datetime import datetime, timezone
from pathlib import Path

from citeline.produce.storyboard import build_storyboard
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


def test_build_storyboard_from_verified_brief(tmp_path: Path) -> None:
    store = ArchiveStore(tmp_path)
    now = datetime(2026, 12, 5, 10, 0, tzinfo=timezone.utc)
    text = "紫云县2023年引才公告明确纳入全额拨款事业编制管理。"
    item = UnifiedItem.create(
        channel=Channel.GOV,
        actor_level=ActorLevel.LOCAL_GOV,
        source_name="紫云县人民政府网",
        published_at=now,
        collected_at=now,
        url="https://www.ziyun.gov.cn/notice/1",
        raw_text=text,
    )
    store.save(item)

    quote = "纳入全额拨款事业编制管理"
    brief = InvestigationBrief(
        topic_id="ziyun-demo",
        title="紫云县引才核查",
        claims=[
            FactClaim(
                claim_id="C1",
                statement="2023年公告明确纳入全额拨款事业编制管理。",
                depth_level=InvestigationDepth.L1_TIMELINE,
                event_time=now,
                actor="紫云县人民政府",
                citations=[
                    CitationSpan(
                        item_id=item.item_id,
                        char_start=text.index(quote),
                        char_end=text.index(quote) + len(quote),
                        quote=quote,
                    )
                ],
            )
        ],
    )

    board = build_storyboard(brief, store)
    assert board.topic_id == "ziyun-demo"
    assert len(board.scenes) == 1
    scene = board.scenes[0]
    assert scene.scene_id == "scene_01"
    assert scene.verbatim_quote == quote
    assert scene.authority_score == 1.0
    assert board.total_duration_sec == scene.duration_sec
