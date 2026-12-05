"""Unit tests for Zhiwei-style event clustering, Channel x ActorLevel matrix, and silence-gap detection."""

from datetime import datetime, timedelta, timezone

from citeline.investigate.events import cluster_events, detect_silence_gaps
from citeline.schema.models import ActorLevel, Channel, UnifiedItem


def _item(
    *,
    channel: Channel,
    actor_level: ActorLevel,
    url: str,
    raw_text: str,
    location_hint: str | None = None,
    days_offset: int = 0,
) -> UnifiedItem:
    dt = datetime(2026, 11, 20, 9, 0, tzinfo=timezone.utc) + timedelta(days=days_offset)
    return UnifiedItem.create(
        channel=channel,
        actor_level=actor_level,
        source_name="测试源",
        published_at=dt,
        collected_at=dt,
        url=url,
        location_hint=location_hint,
        raw_text=raw_text,
    )


def test_cluster_events_merges_multi_source_and_builds_matrix() -> None:
    items = [
        _item(
            channel=Channel.WEIBO,
            actor_level=ActorLevel.INDIVIDUAL,
            url="https://weibo.com/1",
            location_hint="贵州省/安顺市/紫云县",
            raw_text="紫云县引才入职三个月后，十二名本科生被口头告知无法办理事业编制。",
            days_offset=0,
        ),
        _item(
            channel=Channel.NEWS_APP,
            actor_level=ActorLevel.LOCAL_MEDIA,
            url="https://thepaper.cn/1",
            location_hint="贵州省/安顺市/紫云县",
            raw_text="安顺市紫云县教育系统引才风波持续发酵，12名毕业生等待编制结果。",
            days_offset=2,
        ),
        _item(
            channel=Channel.SHORT_VIDEO,
            actor_level=ActorLevel.INDIVIDUAL,
            url="https://bilibili.com/1",
            location_hint="贵州省/安顺市/紫云县",
            raw_text="紫云县引才风波现场采访：毕业生晒出三方协议与事业编制公告。",
            days_offset=3,
        ),
        _item(
            channel=Channel.GOV,
            actor_level=ActorLevel.CENTRAL_GOV,
            url="https://www.gov.cn/1",
            raw_text="国务院公布《政务数据共享条例》，明确政务数据共享工作列入本级预算。",
            days_offset=1,
        ),
    ]

    clusters = cluster_events(items)
    assert len(clusters) == 2

    ziyun = clusters[0]
    assert len(ziyun.items) == 3
    assert ziyun.matrix["weibo"]["individual"] == 1
    assert ziyun.matrix["news_app"]["local_media"] == 1
    assert ziyun.matrix["short_video"]["individual"] == 1
    assert any("跨层级错位" in g for g in ziyun.silence_gaps)
    assert ziyun.total_score > clusters[1].total_score


def test_detect_silence_gaps_flags_official_only() -> None:
    official_only = [
        _item(
            channel=Channel.GOV,
            actor_level=ActorLevel.CENTRAL_GOV,
            url="https://www.gov.cn/2",
            raw_text="国务院发布《政务数据共享条例》全文。",
        )
    ]
    gaps = detect_silence_gaps(official_only)
    assert any("缺少一线现场" in g for g in gaps)


def test_extract_event_tokens_ignores_false_department_suffixes() -> None:
    from citeline.investigate.events import extract_event_tokens

    item = _item(
        channel=Channel.NEWS_APP,
        actor_level=ActorLevel.CENTRAL_MEDIA,
        url="https://news.cn/1",
        location_hint="贵州省/安顺市/紫云县",
        raw_text="一直有相关部门推动东西部协作，紫云县教育局发布引才公告。",
    )
    tokens = extract_event_tokens(item)
    assert "一直有相关部" not in tokens
    assert "东西部" not in tokens
    assert "紫云县" in tokens
    assert "紫云县教育局" in tokens

