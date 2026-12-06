"""Topic selection funnel: zero-cost prefilter, cross-channel resonance, and scoring."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import timedelta
from typing import Iterable, Protocol

from citeline.schema.models import ActorLevel, Channel, UnifiedItem


DEFAULT_NOISE_KEYWORDS = ("抽奖转发", "明星八卦", "粉丝控评", "带货秒杀")
DEFAULT_PRIORITY_KEYWORDS = ("公告", "通报", "引才", "违约", "抽检", "预决算", "条例", "国标", "问政")


@dataclass(frozen=True)
class ResonanceCluster:
    """Group of items pointing to the same topic across channels/actor levels."""

    keyword: str
    items: list[UnifiedItem]
    distinct_channels: set[Channel]
    distinct_actor_levels: set[ActorLevel]
    resonance_score: float


class TopicScorer(Protocol):
    """Pluggable scorer interface (can be backed by rules or an LLM adapter)."""

    def score(self, cluster: ResonanceCluster) -> float: ...


def prefilter_items(
    items: Iterable[UnifiedItem],
    *,
    min_length: int = 30,
    noise_keywords: tuple[str, ...] = DEFAULT_NOISE_KEYWORDS,
) -> list[UnifiedItem]:
    """Zero-cost rule filter dropping short, empty, or obvious noise items."""
    kept: list[UnifiedItem] = []
    for item in items:
        text = item.raw_text.strip()
        if len(text) < min_length:
            continue
        if any(noise in text for noise in noise_keywords):
            continue
        kept.append(item)
    return kept


def detect_resonance(
    items: list[UnifiedItem],
    *,
    keywords: tuple[str, ...] = DEFAULT_PRIORITY_KEYWORDS,
    window_hours: int = 72,
) -> list[ResonanceCluster]:
    """Detect cross-channel and cross-actor-level resonance within a time window."""
    clusters: list[ResonanceCluster] = []
    window = timedelta(hours=window_hours)

    for kw in keywords:
        matched = [item for item in items if kw in item.raw_text]
        if not matched:
            continue
        matched.sort(key=lambda x: x.published_at)
        # Anchor window on the latest matched item so stale archives do not displace breaking news
        latest_time = matched[-1].published_at
        in_window = [item for item in matched if (latest_time - item.published_at) <= window]
        channels = {item.channel for item in in_window}
        levels = {item.actor_level for item in in_window}
        # Reward cross-channel + cross-level convergence even when off hot-search lists
        score = len(channels) * 2.0 + len(levels) * 1.5 + min(len(in_window), 10) * 0.2
        clusters.append(
            ResonanceCluster(
                keyword=kw,
                items=in_window,
                distinct_channels=channels,
                distinct_actor_levels=levels,
                resonance_score=round(score, 2),
            )
        )

    clusters.sort(key=lambda c: c.resonance_score, reverse=True)
    return clusters


_DOMESTIC_PRIMARY_DOMAINS = (
    "gov.cn",
    "news.cn",
    "xinhuanet.com",
    "people.com.cn",
    "cctv.com",
    "thepaper.cn",
    "caixin.com",
    "chinanews.com.cn",
)


class RuleBasedTopicScorer:
    """Deterministic fallback scorer prioritizing livelihood, governance, and domestic primary sources."""

    def score(self, cluster: ResonanceCluster) -> float:
        bonus = 0.0
        if Channel.GOV in cluster.distinct_channels:
            bonus += 2.0
        if ActorLevel.CENTRAL_GOV in cluster.distinct_actor_levels or ActorLevel.LOCAL_GOV in cluster.distinct_actor_levels:
            bonus += 1.5
        if any(any(dom in (it.url or "").lower() for dom in _DOMESTIC_PRIMARY_DOMAINS) for it in cluster.items):
            bonus += 1.0
        return round(cluster.resonance_score + bonus, 2)
