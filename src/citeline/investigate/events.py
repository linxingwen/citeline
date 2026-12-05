"""Zhiwei-style multi-source event clustering, Channel x ActorLevel matrix, and conflict radar."""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from citeline.schema.models import ActorLevel, Channel, UnifiedItem

GOVERNANCE_SIGNALS = (
    "引才",
    "编制",
    "聘用",
    "决算",
    "预算",
    "通报",
    "调查组",
    "条例",
    "处罚",
    "违约",
    "抽检",
    "问政",
    "赔偿",
    "公开",
)

_BOOK_TITLE_RE = re.compile(r"《([^》]{2,24})》")
_GOV_ORG_RE = re.compile(
    r"([\u4e00-\u9fa5]{2,6}(?:自治县|县|市|区|省|教育局|财政局|人社局|市场监管局|公安局|国务院|教育部|司法部|人社部|财政部|应急管理部))"
)
_NOISE_TOKENS = frozenset(
    {"人民政府", "主管部门", "有关部门", "相关部门", "工作人员", "教育部", "自治区", "省市区"}
)
_BAD_PREFIX_RE = re.compile(r"^(?:一直|有关|相关|东西|南北|部分|其他|该|本|各)")


def extract_event_tokens(item: UnifiedItem) -> set[str]:
    """Extract deterministic anchor tokens (location, book titles, orgs, governance terms)."""
    tokens: set[str] = set()
    if item.location_hint:
        for part in item.location_hint.split("/"):
            p = part.strip()
            if len(p) >= 2:
                tokens.add(p)

    text = item.raw_text[:1500]
    for title in _BOOK_TITLE_RE.findall(text):
        tokens.add(f"《{title}》")

    for org in _GOV_ORG_RE.findall(text):
        if org in _NOISE_TOKENS or _BAD_PREFIX_RE.match(org):
            continue
        tokens.add(org)

    for kw in GOVERNANCE_SIGNALS:
        if kw in text:
            tokens.add(kw)

    return tokens


@dataclass
class EventCluster:
    """An aggregated real-world event across channels and actor levels."""

    event_id: str
    title: str
    anchor_tokens: list[str]
    items: list[UnifiedItem]
    earliest_at: datetime
    latest_at: datetime
    matrix: dict[str, dict[str, int]]
    silence_gaps: list[str]
    conflict_score: float
    governance_score: float
    total_score: float


def build_propagation_matrix(items: list[UnifiedItem]) -> dict[str, dict[str, int]]:
    """Build a Channel x ActorLevel count matrix."""
    matrix: dict[str, dict[str, int]] = {
        ch.value: {lv.value: 0 for lv in ActorLevel}
        for ch in Channel
    }
    for item in items:
        matrix[item.channel.value][item.actor_level.value] += 1
    return matrix


def detect_silence_gaps(items: list[UnifiedItem]) -> list[str]:
    """Identify cross-level voice asymmetries (e.g. grass-roots/media buzz vs official silence)."""
    levels = {it.actor_level for it in items}
    channels = {it.channel for it in items}
    gaps: list[str] = []

    has_public_buzz = bool(
        levels & {ActorLevel.INDIVIDUAL, ActorLevel.COMMERCIAL_MEDIA, ActorLevel.LOCAL_MEDIA}
    )
    has_official = bool(levels & {ActorLevel.LOCAL_GOV, ActorLevel.CENTRAL_GOV})

    if has_public_buzz and not has_official:
        gaps.append("民间/媒体发声但官方尚未公开回应（跨层级错位）")
    if has_official and not has_public_buzz:
        gaps.append("仅有官方/央媒通稿，缺少一线现场或当事方视角")
    if len(channels) == 1:
        gaps.append(f"目前仅单一渠道（{next(iter(channels)).value}）覆盖")
    return gaps


def _pick_cluster_title(tokens: set[str], items: list[UnifiedItem]) -> str:
    # Count token frequency across items so shared locations/subjects rank first
    freq: dict[str, int] = {}
    loc_tokens: set[str] = set()
    for it in items:
        if it.location_hint:
            for part in it.location_hint.split("/"):
                if len(part.strip()) >= 2:
                    loc_tokens.add(part.strip())
        for t in extract_event_tokens(it):
            freq[t] = freq.get(t, 0) + 1

    ranked = sorted(
        tokens,
        key=lambda t: (
            1 if t in loc_tokens else 0,
            1 if t not in GOVERNANCE_SIGNALS else 0,
            freq.get(t, 0),
        ),
        reverse=True,
    )
    if ranked:
        return " · ".join(ranked[:3])
    first_line = items[0].raw_text.splitlines()[0].strip()
    return first_line[:36] + ("..." if len(first_line) > 36 else "")


def cluster_events(
    items: list[UnifiedItem],
    *,
    window_days: int = 30,
    min_shared_tokens: int = 2,
) -> list[EventCluster]:
    """Cluster archived items into independent events ranked by conflict & governance value."""
    if not items:
        return []

    ordered = sorted(items, key=lambda x: x.published_at)
    groups: list[tuple[set[str], list[UnifiedItem]]] = []
    window = timedelta(days=window_days)

    for item in ordered:
        tokens = extract_event_tokens(item)
        best_idx = -1
        best_overlap = 0

        for idx, (grp_tokens, grp_items) in enumerate(groups):
            if abs(item.published_at - grp_items[-1].published_at) > window:
                continue
            overlap_tokens = tokens & grp_tokens
            # Specific entity overlap counts stronger than generic governance signals
            specific_overlap = [t for t in overlap_tokens if t not in GOVERNANCE_SIGNALS]
            score = len(overlap_tokens) + len(specific_overlap)
            if len(overlap_tokens) >= min_shared_tokens and score > best_overlap:
                best_overlap = score
                best_idx = idx

        if best_idx >= 0:
            groups[best_idx][0].update(tokens)
            groups[best_idx][1].append(item)
        else:
            groups.append((set(tokens), [item]))

    clusters: list[EventCluster] = []
    for grp_tokens, grp_items in groups:
        channels = {it.channel for it in grp_items}
        levels = {it.actor_level for it in grp_items}
        gov_hits = sum(1 for kw in GOVERNANCE_SIGNALS if kw in grp_tokens)
        silence_gaps = detect_silence_gaps(grp_items)

        # Reward cross-level asymmetry (official silence during media buzz) and multi-day evolution
        span_hours = (grp_items[-1].published_at - grp_items[0].published_at).total_seconds() / 3600.0
        has_mismatch = any("跨层级错位" in g for g in silence_gaps)
        conflict_score = round(
            len(channels) * 1.8
            + len(levels) * 1.5
            + (2.5 if has_mismatch else 0.0)
            + (1.5 if span_hours >= 24 else 0.0),
            2,
        )
        governance_score = round(min(gov_hits, 6) * 1.2 + min(len(grp_items), 8) * 0.3, 2)
        total_score = round(conflict_score + governance_score, 2)

        title = _pick_cluster_title(grp_tokens, grp_items)
        event_id = "evt_" + hashlib.sha256(
            f"{title}|{grp_items[0].item_id}".encode("utf-8")
        ).hexdigest()[:10]

        clusters.append(
            EventCluster(
                event_id=event_id,
                title=title,
                anchor_tokens=sorted(grp_tokens)[:8],
                items=grp_items,
                earliest_at=grp_items[0].published_at,
                latest_at=grp_items[-1].published_at,
                matrix=build_propagation_matrix(grp_items),
                silence_gaps=silence_gaps,
                conflict_score=conflict_score,
                governance_score=governance_score,
                total_score=total_score,
            )
        )

    clusters.sort(key=lambda c: c.total_score, reverse=True)
    return clusters
