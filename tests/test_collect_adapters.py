"""Offline unit tests for 01_collect adapters and CollectRunner using httpx.MockTransport."""

import json
from pathlib import Path

import httpx

from citeline.collect.http_adapters import DailyHotApiAdapter, RssHubAdapter, WeweRssAdapter
from citeline.collect.playwright_inspector import parse_xhr_records
from citeline.collect.runner import CollectRunner
from citeline.collect.video_adapter import BiliNoteTranscriptAdapter
from citeline.config import load_keyword_pools, load_sources_config
from citeline.schema.models import ActorLevel, Channel
from citeline.storage.archive import ArchiveStore


def test_http_adapters_and_runner(tmp_path: Path) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/weibo":
            return httpx.Response(
                200,
                json={
                    "data": [
                        {
                            "title": "某地通报公费师范生引才政策核查进展",
                            "url": "https://example.com/hot/1",
                            "timestamp": "2026-12-01T08:00:00Z",
                        }
                    ]
                },
            )
        if request.url.path == "/feeds/demo.json":
            return httpx.Response(
                200,
                json={
                    "items": [
                        {
                            "title": "深度调查：基层引才合同争议",
                            "url": "https://mp.weixin.qq.com/s/demo",
                            "content_html": "<p>正文第一段。</p><p>正文第二段。</p>",
                            "date_published": "2026-12-02T09:00:00+08:00",
                        }
                    ]
                },
            )
        if request.url.path == "/gov/notice":
            xml = """<?xml version="1.0" encoding="UTF-8"?>
            <rss version="2.0"><channel><title>政务公开</title>
            <item>
              <title>县财政局2025年决算公开说明</title>
              <link>https://www.example.gov.cn/budget/2025</link>
              <description><![CDATA[<p>一般公共预算支出情况说明。</p>]]></description>
              <pubDate>Tue, 03 Dec 2026 10:00:00 GMT</pubDate>
            </item></channel></rss>"""
            return httpx.Response(200, text=xml)
        return httpx.Response(404)

    client = httpx.Client(transport=httpx.MockTransport(handler))
    adapters = [
        DailyHotApiAdapter(name="热榜", base_url="http://mock", endpoint="/weibo", client=client),
        WeweRssAdapter(name="公众号", base_url="http://mock", endpoint="/feeds/demo.json", client=client),
        RssHubAdapter(
            name="政务公开",
            base_url="http://mock",
            endpoint="/gov/notice",
            channel=Channel.GOV,
            actor_level=ActorLevel.LOCAL_GOV,
            client=client,
        ),
    ]

    store = ArchiveStore(tmp_path)
    runner = CollectRunner(store)
    stats = runner.run(adapters)
    assert stats.fetched == 3
    assert stats.saved == 3
    assert stats.skipped_duplicates == 0
    assert stats.errors == []

    # Second run should be idempotent
    stats_again = runner.run(adapters)
    assert stats_again.saved == 0
    assert stats_again.skipped_duplicates == 3


def test_bilinote_adapter_and_xhr_parser() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "markdown": "## AI总结应该被彻底忽略",
                "transcript": {"full_text": "受访者表示签约时明确告知纳入事业编制。"},
                "segments_path": "data/media/seg_01.json",
            },
        )

    client = httpx.Client(transport=httpx.MockTransport(handler))
    adapter = BiliNoteTranscriptAdapter(base_url="http://mock", client=client)
    item = adapter.collect_item(
        media_url="https://www.douyin.com/video/1001",
        source_name="抖音现场",
    )
    assert item.channel == Channel.SHORT_VIDEO
    assert item.raw_text == "受访者表示签约时明确告知纳入事业编制。"
    assert "AI总结" not in item.raw_text
    assert item.media_refs == ["data/media/seg_01.json"]

    xhr_items = parse_xhr_records(
        [{"text": "现场补充说明文本", "url": "https://weibo.com/123", "author": "当事方"}],
        channel=Channel.WEIBO,
        source_name="weibo",
    )
    assert len(xhr_items) == 1
    assert xhr_items[0].source_name == "当事方"


def test_load_example_yaml_configs() -> None:
    root = Path(__file__).resolve().parents[1]
    sources = load_sources_config(root / "config" / "sources.example.yaml")
    assert len(sources) == 3
    assert all(src.enabled is False for src in sources)

    pools = load_keyword_pools(root / "config" / "keywords.example.yaml")
    assert "引才" in pools["livelihood_and_governance"]


def test_collect_runner_isolates_502_failure(tmp_path: Path) -> None:
    from citeline.collect.http_adapters import DailyHotApiAdapter, WeweRssAdapter
    from citeline.collect.runner import CollectRunner
    from citeline.storage.archive import ArchiveStore

    def _fail_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(502, json={"error": "bad gateway"})

    def _ok_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={"code": 200, "data": [{"title": "正常热榜条目", "url": "https://example.com/1"}]},
        )

    bad_adapter = WeweRssAdapter(
        name="broken_wewe",
        base_url="http://mock-wewe",
        endpoint="/feeds/all.json",
        client=httpx.Client(transport=httpx.MockTransport(_fail_handler)),
    )
    ok_adapter = DailyHotApiAdapter(
        name="ok_dailyhot",
        base_url="http://mock-hot",
        endpoint="/baidu",
        client=httpx.Client(transport=httpx.MockTransport(_ok_handler)),
    )

    store = ArchiveStore(tmp_path / "archive")
    stats = CollectRunner(store).run([bad_adapter, ok_adapter])
    assert stats.fetched == 1
    assert stats.saved == 1
    assert len(stats.errors) == 1
    assert "broken_wewe" in stats.errors[0]
