"""Unit tests for FactGate deterministic verification and topic selection funnel."""

from datetime import datetime, timedelta, timezone
from pathlib import Path

from citeline.investigate.factgate import FactGate, score_source_authority
from citeline.investigate.funnel import RuleBasedTopicScorer, detect_resonance, prefilter_items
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


def _make_item(
    *,
    channel: Channel,
    actor_level: ActorLevel,
    url: str,
    raw_text: str,
    hours_offset: int = 0,
) -> UnifiedItem:
    base = datetime(2026, 12, 1, 8, 0, tzinfo=timezone.utc) + timedelta(hours=hours_offset)
    return UnifiedItem.create(
        channel=channel,
        actor_level=actor_level,
        source_name="测试信源",
        published_at=base,
        collected_at=base,
        url=url,
        raw_text=raw_text,
    )


def test_factgate_passes_exact_citation_and_blocks_mismatch(tmp_path: Path) -> None:
    store = ArchiveStore(tmp_path)
    gov_text = "根据《事业单位人事管理条例》第十条规定，聘用合同期限一般不低于3年。"
    gov_item = _make_item(
        channel=Channel.GOV,
        actor_level=ActorLevel.CENTRAL_GOV,
        url="https://www.gov.cn/zhengce/123.htm",
        raw_text=gov_text,
    )
    store.save(gov_item)

    quote = "聘用合同期限一般不低于3年"
    start = gov_text.index(quote)
    end = start + len(quote)

    gate = FactGate(store)
    brief_ok = InvestigationBrief(
        topic_id="ziyun-case",
        title="引才合同期限核查",
        claims=[
            FactClaim(
                claim_id="c1",
                statement="条例明确聘用合同期限一般不低于3年。",
                depth_level=InvestigationDepth.L2_RULES,
                citations=[CitationSpan(item_id=gov_item.item_id, char_start=start, char_end=end, quote=quote)],
            )
        ],
    )
    result_ok = gate.verify_brief(brief_ok)
    assert result_ok.passed is True
    assert result_ok.verified_claims == 1
    assert result_ok.average_authority == 1.0

    # Tamper one character in quote -> must be blocked
    bad_quote = "聘用合同期限一般不低于5年"
    brief_bad = InvestigationBrief(
        topic_id="ziyun-case",
        title="引才合同期限核查",
        claims=[
            FactClaim(
                claim_id="c1",
                statement="条例明确聘用合同期限一般不低于5年。",
                depth_level=InvestigationDepth.L2_RULES,
                citations=[CitationSpan(item_id=gov_item.item_id, char_start=start, char_end=end, quote=bad_quote)],
            )
        ],
    )
    result_bad = gate.verify_brief(brief_bad)
    assert result_bad.passed is False
    assert len(result_bad.violations) == 1
    assert "Quote mismatch" in result_bad.violations[0].reason


def test_factgate_blocks_l2_rule_backed_only_by_individual(tmp_path: Path) -> None:
    store = ArchiveStore(tmp_path)
    ind_text = "某网友称当地规定服务期必须满五年，否则算违约。"
    ind_item = _make_item(
        channel=Channel.WEIBO,
        actor_level=ActorLevel.INDIVIDUAL,
        url="https://weibo.com/u/123456",
        raw_text=ind_text,
    )
    store.save(ind_item)

    quote = "当地规定服务期必须满五年"
    start = ind_text.index(quote)
    end = start + len(quote)

    gate = FactGate(store)
    brief = InvestigationBrief(
        topic_id="ziyun-case",
        title="规则信源权威度测试",
        claims=[
            FactClaim(
                claim_id="c1",
                statement="当地规定服务期必须满五年。",
                depth_level=InvestigationDepth.L2_RULES,
                citations=[CitationSpan(item_id=ind_item.item_id, char_start=start, char_end=end, quote=quote)],
            )
        ],
    )
    result = gate.verify_brief(brief)
    assert result.passed is False
    assert "requires authoritative public/media source" in result.violations[0].reason
    assert score_source_authority("https://www.gov.cn/a", ActorLevel.CENTRAL_GOV) == 1.0


def test_funnel_prefilter_and_cross_channel_resonance() -> None:
    items = [
        _make_item(
            channel=Channel.WEIBO,
            actor_level=ActorLevel.INDIVIDUAL,
            url="https://weibo.com/1",
            raw_text="抽奖转发即可领取精美礼品，快来参加明星八卦讨论吧！",
        ),
        _make_item(
            channel=Channel.GOV,
            actor_level=ActorLevel.LOCAL_GOV,
            url="https://www.ziyun.gov.cn/1",
            raw_text="紫云县关于2023年部属公费师范生引才政策调整的情况通报与官方说明正文。",
            hours_offset=0,
        ),
        _make_item(
            channel=Channel.SHORT_VIDEO,
            actor_level=ActorLevel.INDIVIDUAL,
            url="https://www.douyin.com/1",
            raw_text="多名受访者反映紫云县引才协议履行过程中存在编制落实争议现场记录。",
            hours_offset=12,
        ),
        _make_item(
            channel=Channel.WECHAT,
            actor_level=ActorLevel.COMMERCIAL_MEDIA,
            url="https://mp.weixin.qq.com/s/1",
            raw_text="深度梳理：西部县域引才契约履行与地方财政预决算公开数据对照分析。",
            hours_offset=24,
        ),
    ]

    filtered = prefilter_items(items)
    assert len(filtered) == 3

    clusters = detect_resonance(filtered, keywords=("引才", "预决算"))
    assert clusters[0].keyword == "引才"
    assert len(clusters[0].distinct_channels) == 3
    assert len(clusters[0].distinct_actor_levels) == 3

    scorer = RuleBasedTopicScorer()
    assert scorer.score(clusters[0]) > scorer.score(clusters[1])
