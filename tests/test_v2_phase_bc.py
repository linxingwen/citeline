"""Regression tests for Citeline 2.0 Phase B (collection/sourcing) and Phase C (cards/cache/Remotion)."""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

from citeline.collect.http_adapters import DirectListAdapter
from citeline.collect.runner import CollectRunner
from citeline.commentary.cards import (
    build_dark_chapter_card_html,
    build_horizontal_bar_chart_html,
    build_two_col_contrast_html,
    render_dark_chapter_card,
    render_horizontal_bar_chart,
    render_two_col_contrast,
)
from citeline.config import CitelineConfig, SourceConfig
from citeline.investigate.funnel import ShortlistCandidate, render_shortlist_markdown
from citeline.schema.models import ActorLevel, Channel, UnifiedItem
from citeline.storage.archive import ArchiveStore


class _FakeAdapter:
    def __init__(self, name: str, items: list[UnifiedItem] | None = None, exc: Exception | None = None) -> None:
        self.name = name
        self._items = items or []
        self._exc = exc

    def fetch(self) -> list[UnifiedItem]:
        if self._exc is not None:
            raise self._exc
        return list(self._items)


def test_collect_runner_concurrent_isolates_errors_and_persists_all(tmp_path: Path) -> None:
    now = datetime.now(timezone.utc)
    store = ArchiveStore(tmp_path / "archive")
    a1 = _FakeAdapter(
        "src1",
        [
            UnifiedItem.create(
                channel=Channel.GOV,
                actor_level=ActorLevel.CENTRAL_GOV,
                source_name="src1",
                published_at=now,
                collected_at=now,
                url="https://example.gov.cn/1",
                raw_text="财政部发布预算公开数据说明。",
            )
        ],
    )
    a2 = _FakeAdapter("src_fail", exc=RuntimeError("timeout"))
    a3 = _FakeAdapter(
        "src3",
        [
            UnifiedItem.create(
                channel=Channel.NEWS_APP,
                actor_level=ActorLevel.COMMERCIAL_MEDIA,
                source_name="src3",
                published_at=now,
                collected_at=now,
                url="https://example.com/3",
                raw_text="权威媒体跟进核实调查结果。",
            )
        ],
    )
    runner = CollectRunner(store, retries=0, max_workers=3)
    stats = runner.run([a1, a2, a3])
    assert stats.total_sources == 3
    assert stats.ok_sources == 2
    assert stats.saved == 2
    assert len(stats.errors) == 1
    assert "src_fail" in stats.errors[0]


def test_config_wewerss_default_and_source_metadata_fields() -> None:
    cfg = CitelineConfig()
    assert ":8001" in cfg.wewerss_url
    src = SourceConfig(
        name="IMF",
        channel=Channel.GOV,
        actor_level=ActorLevel.CENTRAL_GOV,
        adapter="rss",
        endpoint="/en/News/RSS",
        base_url="https://www.imf.org",
        source_tier="primary_record",
        visual_compliance="allow",
        seat="primary_vertical",
    )
    assert src.source_tier == "primary_record"
    assert src.seat == "primary_vertical"


def test_direct_list_adapter_uses_bs4_html_parsing() -> None:
    ad = DirectListAdapter(
        name="测试部委",
        base_url="https://www.example.gov.cn",
        endpoint="/news/",
        channel=Channel.GOV,
        actor_level=ActorLevel.CENTRAL_GOV,
    )
    html = """
    <html><body><ul>
      <li><a href="/news/a1.html" title="财政部关于2026年财政收支情况的正式通报">财政部通报</a><span>2026-12-25</span></li>
      <li><a href="/news/a2.html">应急管理部发布冬季化工安全生产排查指引</a><span>2026-12-26</span></li>
    </ul></body></html>
    """
    items = ad._parse_html_list(html, "https://www.example.gov.cn/news/", datetime.now(timezone.utc))
    assert len(items) == 2
    assert "财政收支" in items[0].raw_text
    assert items[1].url == "https://www.example.gov.cn/news/a2.html"


def test_shortlist_markdown_includes_dual_seat_overview() -> None:
    c_main = ShortlistCandidate(
        event_id="e1",
        title="某省会城市地铁新线开通试运营",
        score=78.0,
        item_count=3,
        distinct_channels=[Channel.NEWS_APP],
        distinct_actor_levels=[ActorLevel.COMMERCIAL_MEDIA],
        distinct_sources=["澎湃新闻", "界面新闻"],
        has_free_authoritative=True,
        recommended_format="reference",
        sample_links=[{"source_name": "澎湃新闻", "published_at": "2026-12-26", "title": "地铁开通", "url": "https://www.thepaper.cn/1"}],
    )
    c_pv = ShortlistCandidate(
        event_id="e2",
        title="财政部公布2026年预算执行明细公告",
        score=82.0,
        item_count=1,
        distinct_channels=[Channel.GOV],
        distinct_actor_levels=[ActorLevel.CENTRAL_GOV],
        distinct_sources=["财政部"],
        has_free_authoritative=True,
        recommended_format="reference",
        sample_links=[{"source_name": "财政部", "published_at": "2026-12-26", "title": "预算明细", "url": "https://www.mof.gov.cn/1"}],
    )
    md = render_shortlist_markdown([c_main, c_pv], track="reference")
    assert "双席位速览" in md
    assert "主流公共/政经硬新闻席位" in md
    assert "一手公开记录/垂类实务席位" in md


def test_commentary_cards_html_builders_and_pillow_fallback() -> None:
    h1 = build_dark_chapter_card_html(num="01", kicker="TEST", headline="章节标题", gold_lines=["金句一"])
    assert "章节标题" in h1 and "金句一" in h1
    im1 = render_dark_chapter_card(num="01", kicker="TEST", headline="章节标题", gold_lines=["金句一"], use_playwright=False)
    assert im1.size == (1920, 1080)

    h2 = build_two_col_contrast_html(
        kicker="K",
        headline="对比标题",
        left=("左", "方案A", ["要点1"], "indigo"),
        right=("右", "方案B", ["要点2"], "crimson"),
        source="公开资料",
    )
    assert "对比标题" in h2 and "VS" in h2
    im2 = render_two_col_contrast(
        kicker="K",
        headline="对比标题",
        left=("左", "方案A", ["要点1"], "indigo"),
        right=("右", "方案B", ["要点2"], "crimson"),
        source="公开资料",
        use_playwright=False,
    )
    assert im2.size == (1920, 1080)

    h3 = build_horizontal_bar_chart_html(
        kicker="K",
        title="柱图",
        items=[("甲", "说明", 45.2, "indigo"), ("乙", "", 22.8, "teal")],
        max_val=60.0,
        source="统计局",
    )
    assert "45.2%" in h3
    im3 = render_horizontal_bar_chart(
        kicker="K",
        title="柱图",
        items=[("甲", "说明", 45.2, "indigo")],
        max_val=60.0,
        source="统计局",
        use_playwright=False,
    )
    assert im3.size == (1560, 796)


def test_commentary_renderer_has_subtitle_layer_cache_and_remotion_dynamic_meta() -> None:
    ren_src = Path("src/citeline/commentary/renderer.py").read_text(encoding="utf-8")
    assert "sub_layer_cache" in ren_src
    assert "canvas.alpha_composite(layer)" in ren_src

    root_src = Path("motion_studio/src/Root.tsx").read_text(encoding="utf-8")
    assert "calculateMetadata" in root_src
    for scene in (
        "DocScrollHighlight",
        "ProgressiveLedger",
        "TimelineProgression",
        "FlowDiagram",
        "ResearchVisualsDemo",
    ):
        txt = Path(f"motion_studio/src/scenes/{scene}.tsx").read_text(encoding="utf-8")
        assert f"export interface {scene}Props" in txt
