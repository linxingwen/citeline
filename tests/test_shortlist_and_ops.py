"""Tests for source route probing, event-level shortlist funnel, and publish_pack recommended tags."""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import httpx

from citeline.collect.source_probe import probe_sources_config
from citeline.config import CitelineConfig
from citeline.investigate.funnel import build_event_shortlist, render_shortlist_markdown
from citeline.produce.publish_pack import generate_publish_pack
from citeline.produce.scriptwriter import ScriptLine, VideoScript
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


def _mk(
    *,
    url: str,
    source_name: str,
    raw_text: str,
    title: str | None = None,
    channel: Channel = Channel.NEWS_APP,
    actor_level: ActorLevel = ActorLevel.LOCAL_MEDIA,
    hours_ago: int = 1,
) -> UnifiedItem:
    now = datetime(2026, 12, 7, 8, 0, tzinfo=timezone.utc) - timedelta(hours=hours_ago)
    return UnifiedItem.create(
        channel=channel,
        actor_level=actor_level,
        source_name=source_name,
        published_at=now,
        collected_at=now,
        url=url,
        title=title,
        raw_text=raw_text,
    )


def test_event_shortlist_clusters_breaking_news_without_fixed_keywords(tmp_path: Path) -> None:
    store = ArchiveStore(tmp_path)
    items = [
        # Event A: Breaking tunnel fire across central_gov + local_media (not in old 9-keyword list!)
        _mk(
            url="https://www.mem.gov.cn/tunnel-1",
            source_name="应急管理部",
            title="福建沈海高速隧道车辆起火事故国务院安委会挂牌督办",
            raw_text="国务院安委会决定对福建沈海高速隧道车辆起火事故查处挂牌督办，要求彻查原因。",
            channel=Channel.GOV,
            actor_level=ActorLevel.CENTRAL_GOV,
            hours_ago=2,
        ),
        _mk(
            url="https://www.thepaper.cn/tunnel-2",
            source_name="RSSHub-澎湃新闻",
            title="福建沈海高速隧道车辆起火事故致多人遇难，调查组已成立",
            raw_text="福建省政府成立事故调查组，对福建沈海高速隧道车辆起火事故开展全面调查。",
            channel=Channel.NEWS_APP,
            actor_level=ActorLevel.LOCAL_MEDIA,
            hours_ago=1,
        ),
        # Event B: Pure individual community chatter (must be demoted!)
        _mk(
            url="https://tieba.baidu.com/p/1",
            source_name="DailyHot-百度贴吧",
            title="大家觉得今天午饭吃什么比较好啊随便聊聊",
            raw_text="大家觉得今天午饭吃什么比较好啊，随便聊聊日常感想，没有任何新闻事实。",
            channel=Channel.NEWS_APP,
            actor_level=ActorLevel.INDIVIDUAL,
            hours_ago=1,
        ),
        # Noise: celebrity gossip (must be dropped!)
        _mk(
            url="https://weibo.com/gossip",
            source_name="微博",
            title="某明星恋情曝光引发粉丝控评热议",
            raw_text="某明星恋情曝光引发粉丝控评热议，话题冲上热搜第一。",
            channel=Channel.WEIBO,
            actor_level=ActorLevel.INDIVIDUAL,
            hours_ago=1,
        ),
    ]
    for it in items:
        store.save(it)

    cands = build_event_shortlist(items, store=store, top_k=5)
    assert len(cands) == 2  # gossip dropped; 2 tunnel items merged into 1 cluster
    top = cands[0]
    assert "隧道" in top.title
    assert top.item_count == 2
    assert top.has_free_authoritative is True
    assert top.score > cands[1].score + 5.0

    md = render_shortlist_markdown(cands)
    assert "# Citeline 备选选题推荐单" in md
    assert "应急管理部" in md
    assert "澎湃新闻" in md


def test_probe_sources_config_reports_ok_and_failed(tmp_path: Path) -> None:
    yaml_path = tmp_path / "sources.yaml"
    yaml_path.write_text(
        """sources:
  - name: "OK-澎湃"
    channel: "news_app"
    actor_level: "local_media"
    adapter: "rsshub"
    endpoint: "/thepaper/ok"
    enabled: true
  - name: "FAIL-404源"
    channel: "gov"
    actor_level: "central_gov"
    adapter: "rsshub"
    endpoint: "/gov/missing"
    enabled: true
""",
        encoding="utf-8",
    )

    rss_xml = """<?xml version="1.0" encoding="UTF-8"?>
    <rss version="2.0"><channel><title>Demo</title>
    <item><title>测试新闻一</title><link>https://example.com/1</link><description>正文内容一</description></item>
    <item><title>测试新闻二</title><link>https://example.com/2</link><description>正文内容二</description></item>
    </channel></rss>"""

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/thepaper/ok"):
            return httpx.Response(200, text=rss_xml)
        return httpx.Response(404, text="Not Found")

    cfg = CitelineConfig(rsshub_url="http://localhost:1200")
    client = httpx.Client(transport=httpx.MockTransport(handler))
    res = probe_sources_config(yaml_path, cfg, client=client)
    assert len(res) == 2
    assert res[0].ok is True and res[0].item_count == 2
    assert res[1].ok is False and "404" in res[1].error


def test_publish_pack_generates_clean_recommended_tags(tmp_path: Path) -> None:
    store = ArchiveStore(tmp_path)
    it = _mk(
        url="https://www.thepaper.cn/news/1",
        source_name="澎湃新闻",
        title="最高法发布物业纠纷典型案例",
        raw_text="最高法发布物业纠纷典型案例，明确物业费调整须由业主共同决定。",
    )
    store.save(it)
    brief = InvestigationBrief(
        topic_id="t1",
        title="最高法物业案例",
        claims=[
            FactClaim(
                claim_id="C1",
                statement="最高法发布物业纠纷典型案例",
                depth_level=InvestigationDepth.L1_TIMELINE,
                citations=[CitationSpan(item_id=it.item_id, char_start=0, char_end=12, quote=it.raw_text[:12])],
            )
        ],
    )
    script = VideoScript(
        topic_id="ep_tag",
        title="引线简报 第2期",
        chapters=[
            {"chapter_id": "ep_t1", "label": "一·最高法物业案例", "title": "最高法物业案例"},
            {"chapter_id": "ep_t2", "label": "二·福建隧道火灾", "title": "福建隧道火灾"},
        ],
        lines=[
            ScriptLine(
                line_id=0,
                chapter_id="ep_t1",
                claim_id="C1",
                display_text="最高法发布物业纠纷典型案例",
                spoken_text="最高法发布物业纠纷典型案例",
                evidence_item_id=it.item_id,
                highlight_quote=it.raw_text[:12],
                source_name="澎湃新闻",
            )
        ],
    )
    manifest = {
        "show_name": "引线简报",
        "title": "引线简报 第2期",
        "duration": 90.0,
        "chapters": [
            {"chapter_id": "ep_t1", "label": "一·最高法物业案例", "title": "最高法物业案例"},
            {"chapter_id": "ep_t2", "label": "二·福建隧道火灾", "title": "福建隧道火灾"},
        ],
        "sentences": [{"i": 0, "chapter_id": "ep_t1", "a": 0.0, "b": 90.0}],
    }
    pack = generate_publish_pack(
        script=script,
        manifest=manifest,
        briefs_and_stores=[(brief, store)],
        out_dir=tmp_path / "out",
    )
    assert "引线简报" in pack.recommended_tags
    assert "资讯" in pack.recommended_tags
    assert "最高法物业案例" in pack.recommended_tags
    assert "福建隧道火灾" in pack.recommended_tags
    assert len(pack.recommended_tags) <= 10
    meta = json.loads(Path(pack.meta_path).read_text(encoding="utf-8"))
    assert meta["recommended_zone"] == "资讯"
    assert meta["recommended_tags"] == pack.recommended_tags
