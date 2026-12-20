"""Offline unit tests for 01_collect adapters and CollectRunner using httpx.MockTransport."""

import json
from pathlib import Path

import httpx

from citeline.collect.http_adapters import DailyHotApiAdapter, RssHubAdapter, WeweRssAdapter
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


def test_direct_list_adapter_json_and_html_gbk() -> None:
    from citeline.collect.http_adapters import DirectListAdapter

    def _json_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json=[
                {
                    "TITLE": "国务院关于防洪规划的批复文件",
                    "URL": "/zhengce/content/202612/content_1.htm",
                    "DOCRELPUBTIME": "2026-12-15",
                }
            ],
        )

    gbk_html = (
        '<html><head><meta charset="gb2312"></head><body><ul>'
        '<li><a href="/art/20261214/1001.html">财政部发布消费税征收环节调整公告 2026-12-14</a><span>2026-12-14</span></li>'
        '<li><a href="http://www.beian.gov.cn/portal/registerSystemInfo?recordcode=110">京公网安备11010202000001号</a><span>2026-12-14</span></li>'
        "</ul></body></html>"
    ).encode("gb18030")

    def _html_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=gbk_html, headers={"content-type": "text/html; charset=gb2312"})

    ad_json = DirectListAdapter(
        name="gov_json",
        base_url="https://www.gov.cn",
        endpoint="/zhengce/zuixin/ZUIXINZHENGCE.json",
        channel=Channel.GOV,
        actor_level=ActorLevel.CENTRAL_GOV,
        client=httpx.Client(transport=httpx.MockTransport(_json_handler)),
    )
    items_j = ad_json.fetch()
    assert len(items_j) == 1
    assert items_j[0].url == "https://www.gov.cn/zhengce/content/202612/content_1.htm"
    assert items_j[0].published_at.date().isoformat() == "2026-12-15"

    ad_html = DirectListAdapter(
        name="mof_html",
        base_url="https://www.mof.gov.cn",
        endpoint="/zhengwuxinxi/index.htm",
        channel=Channel.GOV,
        actor_level=ActorLevel.CENTRAL_GOV,
        client=httpx.Client(transport=httpx.MockTransport(_html_handler)),
    )
    items_h = ad_html.fetch()
    assert len(items_h) == 1
    assert items_h[0].raw_text == "财政部发布消费税征收环节调整公告"
    assert items_h[0].url == "https://www.mof.gov.cn/art/20261214/1001.html"
    assert items_h[0].published_at.date().isoformat() == "2026-12-14"


def test_collect_runner_retries_transient_failure_once(tmp_path: Path) -> None:
    from datetime import datetime, timezone

    from citeline.collect.runner import CollectRunner
    from citeline.schema.models import UnifiedItem
    from citeline.storage.archive import ArchiveStore

    class _FlakyAdapter:
        name = "flaky_rss"

        def __init__(self) -> None:
            self.calls = 0

        def fetch(self) -> list[UnifiedItem]:
            self.calls += 1
            if self.calls == 1:
                raise RuntimeError("transient timeout")
            return [
                UnifiedItem.create(
                    channel=Channel.NEWS_APP,
                    actor_level=ActorLevel.LOCAL_MEDIA,
                    source_name=self.name,
                    published_at=datetime(2026, 12, 20, 1, 0, tzinfo=timezone.utc),
                    collected_at=datetime(2026, 12, 20, 1, 0, tzinfo=timezone.utc),
                    url="https://example.com/flaky-1",
                    title="重试后成功抓取",
                    raw_text="重试后成功抓取的新闻正文。",
                )
            ]

    flaky = _FlakyAdapter()
    store = ArchiveStore(tmp_path / "archive_retry")
    stats = CollectRunner(store, retries=1, retry_delay_s=0.0).run([flaky])
    assert flaky.calls == 2
    assert stats.total_sources == 1
    assert stats.ok_sources == 1
    assert stats.fetched == 1
    assert stats.saved == 1
    assert stats.errors == []
