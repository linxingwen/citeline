from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path

from citeline.investigate.editorial_judge import EditorialScorecard, compute_editorial_score
from citeline.investigate.funnel import build_event_shortlist
from citeline.investigate.recall_eval import (
    ReferenceStory,
    audit_dead_sources,
    evaluate_reference_recall,
    extract_story_signature_tokens,
    split_episode_description_to_stories,
)
from citeline.schema.models import ActorLevel, Channel, UnifiedItem


def _make_item(
    idx: int,
    *,
    title: str,
    raw_text: str,
    source_name: str = "RSSHub-界面新闻中国",
    actor_level: ActorLevel = ActorLevel.LOCAL_MEDIA,
    channel: Channel = Channel.NEWS_APP,
    hours_ago: float = 2.0,
) -> UnifiedItem:
    ts = datetime.now(timezone.utc) - timedelta(hours=hours_ago)
    return UnifiedItem(
        item_id=f"item_{idx:012d}",
        channel=channel,
        actor_level=actor_level,
        source_name=source_name,
        published_at=ts,
        collected_at=ts,
        url=f"https://example.com/news/{idx}",
        title=title,
        raw_text=raw_text,
    )


def test_roundup_digest_articles_are_filtered_even_when_title_is_none() -> None:
    items = [
        _make_item(
            1,
            title="",
            raw_text="地方新闻精选\n第一条：某地出台政策；第二条：另一地发布通报，涉及金额30亿元。",
        ),
        _make_item(
            2,
            title="商业头条No.155 | 百万元抗癌针叩开医保大门",
            raw_text="商业头条No.155 | 多家企业财报汇总，同比增长25%，营收100亿元。",
        ),
        _make_item(
            3,
            title="能源早报｜多家电力企业发布季度报告",
            raw_text="能源早报｜今日能源行业多条快讯汇总，涉及金额50亿元。",
        ),
        _make_item(
            4,
            title="某县10万居民被延误供暖20天，监管部门通报整改",
            raw_text="公开通报称，该县因工程审批拖延导致10万居民延误供暖20天，监管部门已介入调查并责令整改。",
        ),
    ]
    cands = build_event_shortlist(items, track="reference", top_k=10)
    titles = [c.title for c in cands]
    assert len(titles) == 1
    assert "延误供暖20天" in titles[0]


def test_hotlist_fuse_and_concrete_friction_boost_surface_grassroots_story() -> None:
    items = [
        _make_item(
            1,
            title="某地中学规定学生不得多盛一碗米饭被指违纪，当地教育局回应已调查整改",
            raw_text="多名家长投诉该中学规定学生一次盛两碗米饭即算重大违纪，引发质疑；教育局回应已介入调查整改。",
            source_name="DailyHot-知乎热榜",
            actor_level=ActorLevel.INDIVIDUAL,
            hours_ago=6.0,
        ),
        _make_item(
            2,
            title="某部门召开年度工作交流座谈会",
            raw_text="某部门召开年度工作交流座谈会，强调继续推进高质量发展。",
            source_name="RSSHub-中国新闻网",
            actor_level=ActorLevel.CENTRAL_MEDIA,
            hours_ago=1.0,
        ),
    ]
    cands = build_event_shortlist(items, track="reference", top_k=10)
    assert cands[0].title.startswith("某地中学规定")
    assert any("热榜引信" in g for g in cands[0].silence_gaps)


def test_editorial_score_rewards_concrete_institutional_friction() -> None:
    friction_card = EditorialScorecard(
        event_id="e1",
        livelihood_scale=8.0,
        institutional_friction=8.5,
        quantifiable_anomaly=8.0,
        accountability=7.5,
        fact_delta=8.5,
        verifiability=8.0,
        topic_bucket="制度张力",
    )
    bland_card = EditorialScorecard(
        event_id="e2",
        livelihood_scale=8.0,
        institutional_friction=3.0,
        quantifiable_anomaly=8.5,
        accountability=3.0,
        fact_delta=8.5,
        verifiability=8.0,
        topic_bucket="宏观产业",
    )
    assert compute_editorial_score(friction_card) > compute_editorial_score(bland_card)


def test_recall_eval_splits_stories_and_audits_dead_sources(tmp_path: Path) -> None:
    desc = (
        "国家电网校招笔试撞题部分重考，武汉警方立案调查泄题。"
        "围绕国网考试有一个庞大的培训市场。"
        "我国鳗苗捕捞首度实行配额管理，福建鳗鱼协会对配额分配不满。"
    )
    stories_text = split_episode_description_to_stories(desc)
    assert len(stories_text) == 2
    assert "培训市场" in stories_text[0]

    stories = [
        ReferenceStory(
            episode_num=685,
            episode_date="2026-12-12",
            story_index=i + 1,
            summary=s,
            match_tokens=extract_story_signature_tokens(s),
        )
        for i, s in enumerate(stories_text)
    ]
    items = [
        _make_item(
            1,
            title="国家电网校招笔试被指涉嫌泄题撞题，武汉警方已立案调查",
            raw_text="财新网报道，国家电网校招笔试出现撞题泄题争议，武汉警方已立案调查，部分考场安排重考。",
            source_name="RSSHub-财新网",
            actor_level=ActorLevel.COMMERCIAL_MEDIA,
        )
    ]
    cands = build_event_shortlist(items, track="reference", top_k=10)

    src_yaml = tmp_path / "sources.yaml"
    src_yaml.write_text(
        "sources:\n"
        "  - name: RSSHub-财新网\n    enabled: true\n"
        "  - name: RSSHub-最高人民法院\n    enabled: true\n"
        "  - name: 禁用源\n    enabled: false\n",
        encoding="utf-8",
    )
    report = evaluate_reference_recall(stories, items, cands, sources_yaml=src_yaml)
    assert report["total_stories"] == 2
    assert report["in_archive"] == 1
    assert report["in_shortlist"] == 1
    assert report["archive_recall"] == 0.5
    assert report["shortlist_recall_given_archive"] == 1.0
    assert report["source_health"]["dead_sources"] == ["RSSHub-最高人民法院"]

    dead_only = audit_dead_sources(src_yaml, items)
    assert dead_only["configured_enabled"] == 2
    assert dead_only["active_count"] == 1


def test_two_pass_clustering_merges_multi_angle_same_event_without_false_merge() -> None:
    items = [
        _make_item(
            1,
            title="塞尔维亚爆炸已致一千多人死伤，涉事军工厂卷入俄乌战局",
            raw_text="外媒报道，塞尔维亚一处军工厂发生剧烈爆炸，已致一千多人死伤。",
            source_name="RSSHub-联合早报国际",
            actor_level=ActorLevel.COMMERCIAL_MEDIA,
            hours_ago=3.0,
        ),
        _make_item(
            2,
            title="塞尔维亚军工厂爆炸事故已致11人死亡 超1600人就医",
            raw_text="最新通报显示，塞尔维亚军工厂爆炸事故已致11人死亡，超1600人就医。",
            source_name="RSSHub-中国新闻网",
            actor_level=ActorLevel.CENTRAL_MEDIA,
            hours_ago=2.0,
        ),
        _make_item(
            3,
            title="塞尔维亚军工厂爆炸波及邻近中企 20余名中方员工受伤",
            raw_text="塞尔维亚军工厂爆炸波及邻近中企，20余名中方员工受伤。",
            source_name="DailyHot-澎湃新闻",
            actor_level=ActorLevel.LOCAL_MEDIA,
            hours_ago=1.0,
        ),
        _make_item(
            4,
            title="国家电网通报“招考撞题”：已报案 将重新组织电工类招考",
            raw_text="国家电网发布通报，针对招考撞题质疑已报案，将重新组织电工类招考。",
            source_name="RSSHub-中国新闻网",
            actor_level=ActorLevel.CENTRAL_MEDIA,
            hours_ago=2.0,
        ),
        _make_item(
            5,
            title="武汉警方通报国家电网招聘考试试题疑似泄题",
            raw_text="武汉警方通报称，针对国家电网招聘考试试题疑似泄题情况已立案调查。",
            source_name="DailyHot-澎湃新闻",
            actor_level=ActorLevel.LOCAL_MEDIA,
            hours_ago=1.0,
        ),
        _make_item(
            6,
            title="中国民航局征求意见：不得在机上使用充电宝",
            raw_text="中国民航局发布公开征求意见稿，拟规定旅客不得在机上使用充电宝。",
            source_name="RSSHub-中国新闻网",
            actor_level=ActorLevel.CENTRAL_MEDIA,
            hours_ago=1.0,
        ),
    ]
    cands = build_event_shortlist(items, track="reference", top_k=10)
    # 6 items across 3 distinct real-world events must collapse cleanly into exactly 3 clusters!
    assert len(cands) == 3
    counts = sorted(c.item_count for c in cands)
    assert counts == [1, 2, 3]
