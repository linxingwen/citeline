"""Tests for 8-dimension Editorial Judge, non-linear scoring, routine-meeting penalty, and golden benchmark."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from citeline.config import load_sources_config
from citeline.investigate.benchmark import (
    BenchmarkDataset,
    BenchmarkTopic,
    evaluate_shortlist_against_benchmark,
    parse_archive_frontmatter,
)
from citeline.investigate.funnel import ShortlistCandidate, build_event_shortlist, render_shortlist_markdown
from citeline.schema.models import ActorLevel, Channel, UnifiedItem


def _item(title: str, raw_text: str, *, level: ActorLevel = ActorLevel.LOCAL_MEDIA, ch: Channel = Channel.NEWS_APP) -> UnifiedItem:
    now = datetime(2026, 12, 7, 8, 0, tzinfo=timezone.utc)
    return UnifiedItem.create(
        channel=ch,
        actor_level=level,
        source_name="测试源",
        published_at=now,
        collected_at=now,
        url=f"https://example.com/{abs(hash(title))}",
        title=title,
        raw_text=raw_text,
    )




def test_stage1_demotes_routine_seminars_without_killing_real_policy() -> None:
    seminar = _item(
        "国家发展改革委举办第十六届中青年干部经济研讨会",
        "国家发展改革委举办第十六届中青年干部经济研讨会，围绕高质量发展开展交流发言。",
        level=ActorLevel.CENTRAL_GOV,
        ch=Channel.GOV,
    )
    real_policy = _item(
        "国家发展改革委印发新能源汽车充电设施补贴标准",
        "国家发展改革委印发新能源汽车充电设施补贴标准，明确2026年补贴增长15%。",
        level=ActorLevel.CENTRAL_GOV,
        ch=Channel.GOV,
    )
    breaking = _item(
        "天问二号探测器首次成功开展小行星采样",
        "天问二号探测器首次成功开展小行星采样，取得深空探测重大突破。",
        level=ActorLevel.CENTRAL_MEDIA,
        ch=Channel.NEWS_APP,
    )
    cands = build_event_shortlist([seminar, real_policy, breaking], top_k=5)
    titles = [c.title for c in cands]
    assert titles.index(real_policy.title) < titles.index(seminar.title)
    assert titles.index(breaking.title) < titles.index(seminar.title)


def test_parse_archive_frontmatter_and_benchmark_eval() -> None:
    md = """---
title: 【参考信息682】零元面馆关停；极高发展水平
description: 南京“零元面馆”殷巷店暂停营业，街道办称没有要求过。五部门动员退休医生中70岁以下下基层。34米宽的人行道，绿灯只有12秒，成都残疾男子被撞身亡。
date: 2026-12-05T13:03:33.976Z
---
# Tabs
"""
    topics = parse_archive_frontmatter(md, show_type="reference", episode_num=682)
    assert len(topics) == 3
    assert "零元面馆" in topics[0].summary
    assert topics[0].date == "2026-12-05"

    ds = BenchmarkDataset(synced_at="2026-12-07T00:00:00Z", reference_episodes=1, topics=topics)
    negs = [
        _item("某部门举办第十六届青年研讨会", "某部门举办第十六届青年研讨会并开展交流发言。", level=ActorLevel.CENTRAL_GOV, ch=Channel.GOV),
        _item("大家午饭吃什么随便聊聊", "大家午饭吃什么随便聊聊日常感想，无任何新闻事实。", level=ActorLevel.INDIVIDUAL),
    ]
    report = evaluate_shortlist_against_benchmark(
        ds,
        negs,
        rank_fn=lambda mixed, k: build_event_shortlist(mixed, top_k=k),
        sample_positives=3,
        sample_negatives=2,
        top_k=3,
    )
    assert report["top_k_precision"] >= 0.66






def test_deep_dive_track_window_retains_30_day_structural_topic() -> None:
    now = datetime(2026, 12, 7, 8, 0, tzinfo=timezone.utc)
    recent_brief = UnifiedItem.create(
        channel=Channel.NEWS_APP,
        actor_level=ActorLevel.LOCAL_MEDIA,
        source_name="测试源A",
        published_at=now,
        collected_at=now,
        url="https://example.com/recent",
        title="某景区周末客流创今年新高",
        raw_text="某景区周末客流创今年新高，周边酒店入住率达到九成以上。",
    )
    older_structural = UnifiedItem.create(
        channel=Channel.GOV,
        actor_level=ActorLevel.CENTRAL_GOV,
        source_name="国家统计局",
        published_at=now - timedelta(days=30),
        collected_at=now,
        url="https://example.com/older-structural",
        title="全国地方财政预算与人口老龄化十年对比公报发布",
        raw_text="国家统计局发布地方财政预算与人口老龄化十年对比研究报告，揭示跨区域转移支付结构性变化。",
    )

    ref_cands = build_event_shortlist([recent_brief, older_structural], track="reference", top_k=5)
    deep_cands = build_event_shortlist([recent_brief, older_structural], track="deep_dive", top_k=5)

    assert all("老龄化" not in c.title for c in ref_cands)
    assert any("老龄化" in c.title for c in deep_cands)
    assert deep_cands[0].title == older_structural.title
    assert deep_cands[0].track == "deep_dive"




def test_benchmark_eval_show_filter_isolates_main_topics() -> None:
    ds = BenchmarkDataset(
        synced_at="2026-12-07T00:00:00Z",
        reference_episodes=1,
        main_episodes=1,
        topics=[
            BenchmarkTopic(
                topic_key="reference_682_1",
                show_type="reference",
                episode_num=682,
                episode_title="【参考信息682】",
                summary="南京零元面馆停业引发社区公益讨论。",
            ),
            BenchmarkTopic(
                topic_key="main_999_1",
                show_type="main",
                episode_num=999,
                episode_title="【睡前消息999】",
                summary="广东与越南广宁跨境产业协作与地方财政对比分析。",
            ),
        ],
    )
    negs = [
        _item("某部门举办青年研讨会", "某部门举办青年研讨会并开展交流发言。", level=ActorLevel.CENTRAL_GOV, ch=Channel.GOV),
    ]
    report = evaluate_shortlist_against_benchmark(
        ds,
        negs,
        rank_fn=lambda mixed, k: build_event_shortlist(mixed, track="deep_dive", top_k=k),
        show_filter="main",
        sample_positives=5,
        sample_negatives=1,
        top_k=1,
    )
    assert report["show_filter"] == "main"
    assert report["positives_tested"] == 1
    assert report["top_k_precision"] == 1.0


def test_deep_dive_sources_template_loads_cleanly() -> None:
    cfg_path = Path("config/sources.deep_dive.example.yaml")
    assert cfg_path.is_file()
    sources = load_sources_config(cfg_path)
    assert len(sources) >= 20
    assert any(s.adapter == "rss" for s in sources)
    assert any(s.adapter == "rsshub" for s in sources)


def test_deep_dive_fair_starting_line_html_cleanup_and_no_cross_topic_merge() -> None:
    now = datetime(2026, 12, 7, 8, 0, tzinfo=timezone.utc)
    gov_symposium = UnifiedItem.create(
        channel=Channel.GOV,
        actor_level=ActorLevel.CENTRAL_GOV,
        source_name="某部委",
        published_at=now,
        collected_at=now,
        url="https://example.gov.cn/symposium",
        title="某主任主持召开民营企业座谈会听取意见",
        raw_text="某主任主持召开民营企业座谈会，围绕抓好经济工作落实听取与会代表意见建议。",
    )
    deep_commercial = UnifiedItem.create(
        channel=Channel.NEWS_APP,
        actor_level=ActorLevel.COMMERCIAL_MEDIA,
        source_name="联合早报",
        published_at=now,
        collected_at=now,
        url="https://example.com/cross-border",
        title="<b>跨国产业链与外资变化深度观察 |</b> 详细正文",
        raw_text="跨国产业链与外资变化深度观察，涵盖日本、越南与东南亚关税及十年对比。" + "详实分析内容。" * 100,
    )
    unrelated_a = UnifiedItem.create(
        channel=Channel.NEWS_APP,
        actor_level=ActorLevel.LOCAL_MEDIA,
        source_name="媒体A",
        published_at=now,
        collected_at=now,
        url="https://example.com/korea",
        title="韩国紧急戒严风波两年后仍零终审",
        raw_text="韩国紧急戒严风波两年后仍零终审，引发社会对宪政制度的持续讨论。",
    )
    unrelated_b = UnifiedItem.create(
        channel=Channel.NEWS_APP,
        actor_level=ActorLevel.COMMERCIAL_MEDIA,
        source_name="媒体B",
        published_at=now,
        collected_at=now,
        url="https://example.com/us",
        title="获任美国白宫新闻秘书并发表强硬表态",
        raw_text="美国白宫宣布新任新闻秘书人选，就对外政策发表强硬表态。",
    )

    cands = build_event_shortlist(
        [gov_symposium, deep_commercial, unrelated_a, unrelated_b],
        track="deep_dive",
        top_k=5,
    )
    titles = [c.title for c in cands]
    # HTML tags & wire body suffix stripped
    assert "跨国产业链与外资变化深度观察" in titles
    assert all("<b>" not in t for t in titles)
    # Deep commercial long-form outranks routine gov symposium
    assert titles.index("跨国产业链与外资变化深度观察") < titles.index(gov_symposium.title)
    # Unrelated Korea & US stories must stay separate clusters
    assert len(cands) == 4


