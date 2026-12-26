"""Offline unit tests for Reference-Info golden benchmark, taste analysis, and 100-point shortlist rubric."""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

from citeline.investigate.benchmark import (
    REFERENCE_BUCKETS,
    BenchmarkDataset,
    BenchmarkTopic,
    analyze_reference_taste,
    evaluate_reference_shortlist,
    load_reference_golden_examples,
)
from citeline.investigate.funnel import ShortlistCandidate
from citeline.schema.models import ActorLevel, Channel, UnifiedItem


def _sample_dataset() -> BenchmarkDataset:
    topics = [
        # Episode 700: 5 stories across diverse buckets
        BenchmarkTopic(
            topic_key="reference_700_1",
            show_type="reference",
            episode_num=700,
            episode_title="【参考信息700】",
            date="2026-12-01",
            summary="美国宣布对部分半导体与芯片设备加征25%关税，多家跨国企业回应称供应链成本上升",
        ),
        BenchmarkTopic(
            topic_key="reference_700_2",
            show_type="reference",
            episode_num=700,
            episode_title="【参考信息700】",
            date="2026-12-01",
            summary="五部门联合印发医保门诊报销新规，退休人员年度补贴提高150元",
        ),
        BenchmarkTopic(
            topic_key="reference_700_3",
            show_type="reference",
            episode_num=700,
            episode_title="【参考信息700】",
            date="2026-12-01",
            summary="某市34米宽人行道绿灯仅有12秒，当地交警部门回应称将整改配时标准",
        ),
        BenchmarkTopic(
            topic_key="reference_700_4",
            show_type="reference",
            episode_num=700,
            episode_title="【参考信息700】",
            date="2026-12-01",
            summary="最高法发布物业纠纷典型判例，法院判决物业公司退还违规多收费用12万元",
        ),
        BenchmarkTopic(
            topic_key="reference_700_5",
            show_type="reference",
            episode_num=700,
            episode_title="【参考信息700】",
            date="2026-12-01",
            summary="多地社区老人食堂推行一元早餐后暂停营业，商户称客流不足难以维持",
        ),
        # Episode 701: 7 stories
        BenchmarkTopic(
            topic_key="reference_701_1",
            show_type="reference",
            episode_num=701,
            episode_title="【参考信息701】",
            date="2026-12-02",
            summary="全国规模以上工业企业利润同比增长8.4%，但终端消费增速低于市场预期",
        ),
        BenchmarkTopic(
            topic_key="reference_701_2",
            show_type="reference",
            episode_num=701,
            episode_title="【参考信息701】",
            date="2026-12-02",
            summary="某隧道发生火灾事故致3人受伤，应急与消防部门通报已启动调查问责",
        ),
        BenchmarkTopic(
            topic_key="reference_701_3",
            show_type="reference",
            episode_num=701,
            episode_title="【参考信息701】",
            date="2026-12-02",
            summary="欧盟发布人工智能监管细则，海外科技巨头面临最高6%营收罚款",
        ),
        BenchmarkTopic(
            topic_key="reference_701_4",
            show_type="reference",
            episode_num=701,
            episode_title="【参考信息701】",
            date="2026-12-02",
            summary="教育部要求严控中小学作业时长，家长质疑课后延时服务收费不透明",
        ),
        BenchmarkTopic(
            topic_key="reference_701_5",
            show_type="reference",
            episode_num=701,
            episode_title="【参考信息701】",
            date="2026-12-02",
            summary="某区城管执法一刀切引发商户质疑，街道办撤销原处罚决定并致歉",
        ),
        BenchmarkTopic(
            topic_key="reference_701_6",
            show_type="reference",
            episode_num=701,
            episode_title="【参考信息701】",
            date="2026-12-02",
            summary="多地县城青年返乡创业潮出现分化，短视频与外卖骑手成为主要就业入口",
        ),
        BenchmarkTopic(
            topic_key="reference_701_7",
            show_type="reference",
            episode_num=701,
            episode_title="【参考信息701】",
            date="2026-12-02",
            summary="监管部门对财务造假上市公司开出2000万元罚单，涉事高管被立案调查",
        ),
        # Main show topic that MUST be excluded from reference analysis/examples
        BenchmarkTopic(
            topic_key="main_999_1",
            show_type="main",
            episode_num=999,
            episode_title="【睡前消息999】",
            date="2026-12-03",
            summary="跨国财政与能源基础设施十年对比深度专题分析",
        ),
    ]
    return BenchmarkDataset(
        synced_at="2026-12-05T00:00:00+00:00",
        reference_episodes=2,
        main_episodes=1,
        topics=topics,
    )


def _make_candidate(
    event_id: str,
    title: str,
    raw_text: str,
    *,
    topic_bucket: str,
    sources: list[str],
    actor_levels: list[str],
    has_free_authoritative: bool,
    url: str = "https://www.thepaper.cn/newsDetail_forward_1001",
) -> ShortlistCandidate:
    now = datetime(2026, 12, 7, 8, 0, tzinfo=timezone.utc)
    items = [
        UnifiedItem.create(
            channel=Channel.NEWS_APP,
            actor_level=ActorLevel.LOCAL_MEDIA if has_free_authoritative else ActorLevel.INDIVIDUAL,
            source_name=src,
            published_at=now,
            collected_at=now,
            url=f"{url}/{idx}",
            title=title,
            raw_text=raw_text,
        )
        for idx, src in enumerate(sources)
    ]
    return ShortlistCandidate(
        event_id=event_id,
        title=title,
        score=8.0,
        recommended_format="reference",
        item_count=len(items),
        distinct_sources=sources,
        distinct_channels=["news_app"],
        distinct_actor_levels=actor_levels,
        has_free_authoritative=has_free_authoritative,
        items=items,
        topic_bucket=topic_bucket,
    )


def test_analyze_reference_taste_stats_and_filtering() -> None:
    ds = _sample_dataset()
    taste = analyze_reference_taste(ds)

    assert taste["episodes_count"] == 2
    assert taste["topics_count"] == 12  # main_999_1 excluded
    assert taste["stories_per_episode"]["min"] == 5
    assert taste["stories_per_episode"]["median"] == 6.0
    assert taste["stories_per_episode"]["mean"] == 6.0
    assert taste["stories_per_episode"]["max"] == 7
    assert taste["stories_per_episode"]["histogram"] == {"5": 1, "7": 1}

    for bucket in REFERENCE_BUCKETS:
        assert bucket in taste["bucket_shares"]
        assert taste["bucket_counts"][bucket] >= 1

    assert abs(sum(taste["bucket_shares"].values()) - 1.0) < 0.01
    assert taste["numeric_signal_ratio"] >= 0.5
    assert taste["contrast_signal_ratio"] >= 0.5
    assert taste["avg_summary_length"] > 20.0
    assert taste["episode_range"] == {"min": 700, "max": 701}
    assert taste["date_range"] == {"earliest": "2026-12-01", "latest": "2026-12-02"}


def test_analyze_reference_taste_handles_empty_dataset() -> None:
    empty = BenchmarkDataset(synced_at="2026-12-05T00:00:00+00:00", topics=[])
    taste = analyze_reference_taste(empty)
    assert taste["episodes_count"] == 0
    assert taste["topics_count"] == 0
    assert taste["stories_per_episode"]["mean"] == 0.0
    assert taste["numeric_signal_ratio"] == 0.0


def test_load_reference_golden_examples_missing_and_valid(tmp_path: Path) -> None:
    # Missing file returns [] gracefully
    missing = tmp_path / "nonexistent.json"
    assert load_reference_golden_examples(missing, max_examples=8) == []

    # Invalid JSON returns [] gracefully
    bad = tmp_path / "bad.json"
    bad.write_text("{not valid json", encoding="utf-8")
    assert load_reference_golden_examples(bad, max_examples=8) == []

    # Valid dataset returns diverse reference-only summaries
    valid = tmp_path / "reference_golden_topics.json"
    ds = _sample_dataset()
    valid.write_text(ds.model_dump_json(indent=2), encoding="utf-8")

    examples = load_reference_golden_examples(valid, max_examples=6)
    assert len(examples) == 6
    assert all("跨国财政与能源基础设施" not in ex for ex in examples)
    assert load_reference_golden_examples(valid, max_examples=0) == []


def test_evaluate_reference_shortlist_high_quality_vs_thin_homogeneous() -> None:
    ds = _sample_dataset()

    high_quality_pack = [
        _make_candidate(
            "hq1",
            "五部门明确基层医疗补贴标准，退休医生下基层月补提高30%",
            "国家卫健委等五部门联合印发通知，明确动员70岁以下具备中级及以上职称的退休医生下沉县乡医疗机构，财政补助标准较上年提高30%，并要求各地在60日内公布实施细则。多家县级医院回应称短期可缓解门诊缺口，但长期留人仍需配套职称与绩效改革。",
            topic_bucket="民生政策",
            sources=["新华社", "澎湃新闻"],
            actor_levels=["central_gov", "local_media"],
            has_free_authoritative=True,
        ),
        _make_candidate(
            "hq2",
            "34米宽人行道绿灯仅12秒，交管部门回应将整改配时标准",
            "某市主干道34米宽人行横道绿灯配时仅有12秒，导致行动不便行人难以在单次信号周期内通过并引发交通事故。法院判决涉事各方分担责任后，当地交管部门回应称已启动主干道过街配时排查，将把行人二次过街安全岛与最小绿灯时长纳入强制整改清单。",
            topic_bucket="制度张力",
            sources=["澎湃新闻", "中国新闻网"],
            actor_levels=["local_media", "central_media"],
            has_free_authoritative=True,
        ),
        _make_candidate(
            "hq3",
            "最高法发布物业纠纷典型判例，多收12万元物业费被判全额退还",
            "最高人民法院公布年度物业服务合同纠纷典型案例，明确未经业主大会法定程序不得单方面上调收费标准。涉事小区物业在未履行公示程序的情况下连续三年提价，法院终审判决退还违规收取费用12万元，并向监管部门发出司法建议督促行业整改。",
            topic_bucket="司法问责",
            sources=["新华社", "光明网"],
            actor_levels=["central_media", "central_gov"],
            has_free_authoritative=True,
        ),
        _make_candidate(
            "hq4",
            "欧盟人工智能监管细则落地，跨国芯片与大模型企业面临6%营收罚款",
            "欧盟委员会正式公布通用人工智能模型合规细则，规定高风险算法须公开训练数据来源并接受第三方审计，违规跨国科技企业最高将面临全球年营收6%的行政处罚。多家美国与欧洲半导体及云服务厂商表示合规成本将显著上升，产业链正评估区域化部署方案。",
            topic_bucket="国际与跨国科技",
            sources=["中国新闻网", "澎湃新闻"],
            actor_levels=["central_media", "local_media"],
            has_free_authoritative=True,
        ),
        _make_candidate(
            "hq5",
            "前十月规模以上工业企业利润增8.4%，终端消费增速低于预期",
            "国家统计局公布最新工业与消费数据，前十个月全国规模以上工业企业实现利润同比增长8.4%，其中装备制造业贡献超过六成增量；但同期社会消费品零售总额增速仅为2.1%，上游利润回暖与终端需求偏弱的剪刀差引发市场对内需政策力度的广泛讨论。",
            topic_bucket="宏观产业",
            sources=["国家统计局", "新华社"],
            actor_levels=["central_gov", "central_media"],
            has_free_authoritative=True,
        ),
        _make_candidate(
            "hq6",
            "多地一元公益面馆因续租受阻停业，街道办与物业各执一词",
            "运营三年的社区公益面馆因周边片区商业调整宣布暂停营业，此前每日以一元价格向百余名环卫工人和独居老人供餐。街道办回应称从未要求门店关停，物业方面则表示该片区20余家商户均未续租，如何平衡公益小店与商业租金成本成为基层治理新考题。",
            topic_bucket="社会切面",
            sources=["澎湃新闻", "南方日报"],
            actor_levels=["local_media"],
            has_free_authoritative=True,
        ),
    ]

    thin_homogeneous_pack = [
        _make_candidate(
            "th1",
            "某地举办春季交流活动",
            "某地举办交流活动，气氛热烈。",
            topic_bucket="社会切面",
            sources=["个人自媒体A"],
            actor_levels=["individual"],
            has_free_authoritative=False,
            url="https://blog.example.com/1",
        ),
        _make_candidate(
            "th2",
            "社区开展周末志愿服务",
            "周末志愿者走进社区开展日常便民活动。",
            topic_bucket="社会切面",
            sources=["个人自媒体B"],
            actor_levels=["individual"],
            has_free_authoritative=False,
            url="https://blog.example.com/2",
        ),
        _make_candidate(
            "th3",
            "某商圈举办周末市集",
            "商圈推出周末市集，吸引市民打卡。",
            topic_bucket="社会切面",
            sources=["个人自媒体C"],
            actor_levels=["individual"],
            has_free_authoritative=False,
            url="https://blog.example.com/3",
        ),
    ]

    hq_res = evaluate_reference_shortlist(high_quality_pack, golden_topics=ds.topics)
    hq_res_repeat = evaluate_reference_shortlist(high_quality_pack, golden_topics=ds.topics)
    thin_res = evaluate_reference_shortlist(thin_homogeneous_pack, golden_topics=ds.topics)

    # Determinism
    assert hq_res == hq_res_repeat

    # High-quality 6-item diverse pack must score >= 85
    assert hq_res["total_score"] >= 85.0
    assert hq_res["grade"] == "A"
    assert hq_res["passed"] is True
    assert hq_res["dimension_scores"]["capacity"] == 20.0
    assert hq_res["dimension_scores"]["bucket_diversity"] == 25.0
    assert hq_res["dimension_scores"]["source_authority"] == 15.0
    assert hq_res["dimensions"]["reference_alignment"]["used_golden_topics"] is True

    # Thin 3-item homogeneous pack must score < 65
    assert thin_res["total_score"] < 65.0
    assert thin_res["grade"] == "D"
    assert thin_res["passed"] is False
    assert thin_res["dimension_scores"]["capacity"] < 20.0
    assert thin_res["dimension_scores"]["bucket_diversity"] < 10.0
    assert thin_res["diagnostics"]["recommendations"]


def test_evaluate_reference_shortlist_overcapacity_noise_and_dict_items() -> None:
    # Plain dict inputs without golden_topics (uses default empirical profile)
    dict_pack = [
        {
            "title": f"某部委举办第{i}届青年干部研讨会",
            "snippet": "会议围绕高质量发展开展交流发言。",
            "topic_bucket": "例行通稿/噪音",
            "distinct_sources": ["某部委"],
            "has_free_authoritative": True,
        }
        for i in range(1, 10)
    ]
    res = evaluate_reference_shortlist(dict_pack)
    assert res["pack_size"] == 9
    assert res["dimension_scores"]["capacity"] < 20.0  # 9 > max_count(7)
    assert res["dimension_scores"]["bucket_diversity"] == 0.0
    assert res["dimensions"]["bucket_diversity"]["noise_count"] == 9
    assert res["dimensions"]["reference_alignment"]["used_golden_topics"] is False
    assert res["total_score"] < 40.0






def test_enrich_claims_depth_ammo_tags_roles_deterministically(tmp_path) -> None:
    from citeline.investigate.investigator import enrich_claims_depth_ammo
    from citeline.schema.models import CitationSpan, FactClaim, InvestigationDepth
    from citeline.storage.archive import ArchiveStore

    store = ArchiveStore(tmp_path)
    claims = [
        FactClaim(
            claim_id="C1",
            statement="按现行《生猪屠宰管理条例》，生猪入场须静养不少于12小时。",
            depth_level=InvestigationDepth.L2_RULES,
            citations=[CitationSpan(item_id="0123456789abcdef0123456789abcdef", char_start=0, char_end=10, quote="按现行《生猪屠宰管理")],
        ),
        FactClaim(
            claim_id="C2",
            statement="潮新闻评论指出，政务号关闭评论区等于人为堵塞沟通渠道。",
            depth_level=InvestigationDepth.L1_TIMELINE,
            citations=[CitationSpan(item_id="0123456789abcdef0123456789abcdef", char_start=0, char_end=10, quote="潮新闻评论指出，政务")],
        ),
        FactClaim(
            claim_id="C3",
            statement="受访骑手算账称，严守25码时速送餐每天收入从200元降到100多元。",
            depth_level=InvestigationDepth.L1_TIMELINE,
            citations=[CitationSpan(item_id="0123456789abcdef0123456789abcdef", char_start=0, char_end=10, quote="受访骑手算账称，严守")],
        ),
    ]
    enriched, summary = enrich_claims_depth_ammo(claims, store)
    assert [c.evidence_role for c in enriched] == ["rule_regulation", "media_commentary", "micro_account"]
    assert "制度/法规条款" in summary
    assert "权威媒体评论切片" in summary
    assert "微观当事人/算账" in summary
