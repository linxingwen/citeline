"""Unit tests for UnifiedItem, ArchiveStore immutability, and BiliNote adapter."""

from datetime import datetime, timezone
from pathlib import Path

import pytest

from citeline.collect.adapters import normalize_bilinote_payload
from citeline.schema.models import ActorLevel, Channel, UnifiedItem
from citeline.storage.archive import ArchiveStore, ImmutableArchiveError


def test_archive_store_append_only_and_idempotent(tmp_path: Path) -> None:
    store = ArchiveStore(tmp_path)
    now = datetime(2026, 12, 5, 10, 0, tzinfo=timezone.utc)
    item = UnifiedItem.create(
        channel=Channel.GOV,
        actor_level=ActorLevel.LOCAL_GOV,
        source_name="紫云县人民政府网",
        published_at=now,
        collected_at=now,
        url="https://www.ziyun.gov.cn/notice/123",
        raw_text="紫云县2023年公开引进部属公费师范生公告正文内容。",
    )

    assert store.save(item) is True
    assert store.save(item) is False  # Idempotent repeat write

    loaded = store.get(item.item_id)
    assert loaded == item

    mutated = item.model_copy(update={"raw_text": "被篡改的正文"})
    with pytest.raises(ImmutableArchiveError):
        store.save(mutated)


def test_normalize_bilinote_payload_ignores_markdown_summary() -> None:
    now = datetime(2026, 12, 5, 12, 0, tzinfo=timezone.utc)
    payload = {
        "markdown": "## AI 总结：这是被跳过的总结文本",
        "transcript": {
            "full_text": "各位网友大家好，这里是现场采访的逐字稿原文。",
        },
    }
    item = normalize_bilinote_payload(
        payload,
        source_name="抖音现场账号",
        published_at=now,
        collected_at=now,
        url="https://www.douyin.com/video/999",
        segments_ref="data/media/999_segments.json",
    )

    assert item.channel == Channel.SHORT_VIDEO
    assert item.raw_text == "各位网友大家好，这里是现场采访的逐字稿原文。"
    assert "AI 总结" not in item.raw_text
    assert item.media_refs == ["data/media/999_segments.json"]
