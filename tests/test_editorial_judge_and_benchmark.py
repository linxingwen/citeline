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
from citeline.investigate.editorial_judge import (
    DeepDiveScorecard,
    EditorialScorecard,
    compute_deep_dive_score,
    compute_editorial_score,
    pick_diverse_episode_pack,
    rerank_shortlist_with_llm,
    synthesize_deep_dive_proposals,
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


def test_nonlinear_peak_strength_editorial_scoring() -> None:
    # Strong single/double-peak topic (like "34m crosswalk 12s green light") must score high despite macro_industry=0
    sharp_topic = EditorialScorecard(
        event_id="e1",
        livelihood_scale=7.5,
        institutional_friction=9.5,
        quantifiable_anomaly=8.5,
        accountability=7.0,
        structural_signal=5.0,
        macro_industry=0.0,
        fact_delta=8.5,
        verifiability=8.0,
        topic_bucket="制度张力",
        is_routine_fluff=False,
        editor_note="基础设施设计与责任划分存在强烈现实张力",
    )
    routine_fluff = EditorialScorecard(
        event_id="e2",
        livelihood_scale=3.0,
        institutional_friction=0.0,
        quantifiable_anomaly=0.0,
        accountability=0.0,
        structural_signal=1.0,
        macro_industry=4.0,
        fact_delta=1.0,
        verifiability=9.0,
        topic_bucket="例行通稿/噪音",
        is_routine_fluff=True,
        editor_note="无实质政策落地的例行研讨会通稿",
    )
    s_sharp = compute_editorial_score(sharp_topic)
    s_fluff = compute_editorial_score(routine_fluff)
    assert s_sharp >= 8.5
    assert s_fluff <= 1.5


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


def test_llm_rerank_and_diverse_pack_and_fallback() -> None:
    class _FakeLLM:
        def complete_json(self, *, system_prompt: str, user_prompt: str) -> dict[str, Any]:
            return {
                "scores": [
                    {
                        "event_id": "a",
                        "livelihood_scale": 9,
                        "institutional_friction": 8,
                        "quantifiable_anomaly": 7,
                        "accountability": 8,
                        "structural_signal": 6,
                        "macro_industry": 1,
                        "fact_delta": 9,
                        "verifiability": 9,
                        "topic_bucket": "民生政策",
                        "is_routine_fluff": False,
                        "editor_note": "直接影响全国业主物业费权益",
                    },
                    {
                        "event_id": "b",
                        "livelihood_scale": 2,
                        "institutional_friction": 0,
                        "quantifiable_anomaly": 0,
                        "accountability": 0,
                        "structural_signal": 1,
                        "macro_industry": 2,
                        "fact_delta": 1,
                        "verifiability": 8,
                        "topic_bucket": "例行通稿/噪音",
                        "is_routine_fluff": True,
                        "editor_note": "例行会议通稿无实质增量",
                    },
                ]
            }

    c1 = ShortlistCandidate(
        event_id="b",
        title="某部委召开研讨会",
        score=6.0,
        recommended_format="reference",
        item_count=1,
        distinct_sources=["某部委"],
        distinct_channels=["gov"],
        distinct_actor_levels=["central_gov"],
        has_free_authoritative=True,
    )
    c2 = ShortlistCandidate(
        event_id="a",
        title="最高法发布物业费典型案例",
        score=5.0,
        recommended_format="reference",
        item_count=1,
        distinct_sources=["澎湃新闻"],
        distinct_channels=["news_app"],
        distinct_actor_levels=["local_media"],
        has_free_authoritative=True,
    )
    reranked = rerank_shortlist_with_llm([c1, c2], _FakeLLM(), top_k=2)
    assert reranked[0].event_id == "a"
    assert reranked[0].editor_note == "直接影响全国业主物业费权益"

    pack = pick_diverse_episode_pack(reranked, count=4)
    assert len(pack) == 1 and pack[0].event_id == "a"  # fluff excluded
    md = render_shortlist_markdown(reranked, recommended_pack=pack)
    assert "本期推荐跨题材拼盘" in md
    assert "总编点评" in md


def test_deep_dive_scoring_and_penalties() -> None:
    strong = DeepDiveScorecard(
        event_id="d1",
        explanatory_chain=9.0,
        comparative_horizon=9.5,
        thesis_contestability=8.5,
        structural_impact=8.5,
        data_richness=8.0,
        institutional_friction=7.5,
        verifiability=8.5,
        topic_bucket="国际与跨国对比",
        is_routine_fluff=False,
        editor_note="具备跨国与财政双维度纵深",
        editor_angle="跨境口岸效率如何重塑珠三角与越南产业链分工？",
    )
    weak_single = DeepDiveScorecard(
        event_id="d2",
        explanatory_chain=7.0,
        comparative_horizon=1.0,
        thesis_contestability=1.0,
        structural_impact=2.0,
        data_richness=1.0,
        institutional_friction=2.0,
        verifiability=7.0,
    )
    fluff = DeepDiveScorecard(
        event_id="d3",
        explanatory_chain=2.0,
        comparative_horizon=1.0,
        thesis_contestability=1.0,
        structural_impact=2.0,
        data_richness=1.0,
        institutional_friction=1.0,
        verifiability=8.0,
        topic_bucket="例行通稿/噪音",
        is_routine_fluff=True,
    )
    assert compute_deep_dive_score(strong) >= 8.8
    assert compute_deep_dive_score(weak_single) < 5.5
    assert compute_deep_dive_score(fluff) <= 1.0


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


def test_deep_dive_llm_rerank_pack_and_markdown() -> None:
    class _FakeDeepLLM:
        def complete_json(self, *, system_prompt: str, user_prompt: str) -> dict[str, Any]:
            assert "explanatory_chain" in system_prompt
            return {
                "scores": [
                    {
                        "event_id": "dd1",
                        "explanatory_chain": 9.0,
                        "comparative_horizon": 9.5,
                        "thesis_contestability": 8.5,
                        "structural_impact": 9.0,
                        "data_richness": 8.5,
                        "institutional_friction": 8.0,
                        "verifiability": 9.0,
                        "topic_bucket": "国际与跨国对比",
                        "is_routine_fluff": False,
                        "editor_note": "高薪与延退并行的财政治理范本",
                        "editor_angle": "新加坡为何敢在延退同时给公务员加薪？",
                    },
                    {
                        "event_id": "dd2",
                        "explanatory_chain": 1.0,
                        "comparative_horizon": 0.0,
                        "thesis_contestability": 0.0,
                        "structural_impact": 1.0,
                        "data_richness": 0.0,
                        "institutional_friction": 0.0,
                        "verifiability": 8.0,
                        "topic_bucket": "例行通稿/噪音",
                        "is_routine_fluff": True,
                        "editor_note": "例行会议无纵深",
                        "editor_angle": "",
                    },
                ]
            }

    c1 = ShortlistCandidate(
        event_id="dd2",
        title="某部委召开年度交流会",
        score=5.5,
        recommended_format="deep_dive",
        item_count=1,
        distinct_sources=["某部委"],
        distinct_channels=["gov"],
        distinct_actor_levels=["central_gov"],
        has_free_authoritative=True,
        track="deep_dive",
    )
    c2 = ShortlistCandidate(
        event_id="dd1",
        title="新加坡公务员加薪并宣布延退",
        score=5.0,
        recommended_format="deep_dive",
        item_count=2,
        distinct_sources=["联合早报", "财新网"],
        distinct_channels=["news_app"],
        distinct_actor_levels=["commercial_media"],
        has_free_authoritative=False,
        track="deep_dive",
    )
    ranked = rerank_shortlist_with_llm([c1, c2], _FakeDeepLLM(), track="deep_dive", top_k=2)
    assert ranked[0].event_id == "dd1"
    assert ranked[0].editor_angle == "新加坡为何敢在延退同时给公务员加薪？"
    assert ranked[0].topic_bucket == "国际与跨国对比"

    pack = pick_diverse_episode_pack(ranked, track="deep_dive")
    assert len(pack) == 1 and pack[0].event_id == "dd1"
    md = render_shortlist_markdown(ranked, recommended_pack=pack, track="deep_dive")
    assert "引线深度" in md
    assert "本期主推与备选周末专题" in md
    assert "建议切入论点" in md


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


def test_stage3_cross_story_synthesis_maps_short_refs_and_drops_hallucinated_ids() -> None:
    c1 = ShortlistCandidate(
        event_id="real_eid_1",
        title="2026年1-10月规模以上工业企业利润增长16.0%",
        score=8.0,
        recommended_format="deep_dive",
        item_count=1,
        distinct_sources=["国家统计局"],
        distinct_channels=["gov"],
        distinct_actor_levels=["central_gov"],
        has_free_authoritative=True,
        track="deep_dive",
    )
    c2 = ShortlistCandidate(
        event_id="real_eid_2",
        title="2026年1-10月社零总额增长1.0%",
        score=7.8,
        recommended_format="deep_dive",
        item_count=1,
        distinct_sources=["国家统计局"],
        distinct_channels=["gov"],
        distinct_actor_levels=["central_gov"],
        has_free_authoritative=True,
        track="deep_dive",
    )

    class _FakeSynthLLM:
        def complete_json(self, *, system_prompt: str, user_prompt: str) -> dict[str, Any]:
            return {
                "proposals": [
                    {
                        "proposal_id": "P1",
                        "title": "利润涨16%而消费仅涨1%：谁在赚这轮周期的钱？",
                        "thesis": "工业利润高增与终端消费低迷并存，说明利润增长主要来自上游成本回落与出口而非内需扩张",
                        "source_event_ids": ["E1", "E2", "E999_FAKE"],
                        "why_deep_dive": "两组国家统计局同日数据构成强烈结构反差",
                        "three_angles": ["历史问：过去五年利润与社零剪刀差", "对照问：日韩出口型复苏期", "财政问：税收结构变化"],
                        "topic_bucket": "财政与治理",
                        "score": 8.9,
                    }
                ]
            }

    props = synthesize_deep_dive_proposals([c1, c2], _FakeSynthLLM(), max_proposals=3)
    assert len(props) == 1
    assert props[0].source_event_ids == ["real_eid_1", "real_eid_2"]
    assert props[0].score == 8.9
    md = render_shortlist_markdown([c1, c2], track="deep_dive", synthesized_proposals=props)
    assert "Stage 3 跨条深度提案" in md
    assert "可证伪核心论点" in md
