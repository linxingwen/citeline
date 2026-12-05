"""Deterministic citation verification gate (FactGate) and source authority weighting."""

from __future__ import annotations

from dataclasses import dataclass, field
import re
from datetime import datetime, timedelta, timezone
from typing import Optional
from urllib.parse import urlparse

from citeline.schema.models import (
    ActorLevel,
    CitationSpan,
    FactClaim,
    InvestigationBrief,
    InvestigationDepth,
    UnifiedItem,
)
from citeline.storage.archive import ArchiveStore


def score_source_authority(url: str, actor_level: ActorLevel) -> float:
    """Assign deterministic authority weight [0.0, 1.0] favoring .gov.cn and official tiers."""
    host = (urlparse(url).hostname or "").lower()
    if host.endswith(".gov.cn") or host == "gov.cn":
        return 1.0
    if actor_level == ActorLevel.CENTRAL_GOV:
        return 0.95
    if actor_level == ActorLevel.LOCAL_GOV:
        return 0.90
    if actor_level == ActorLevel.CENTRAL_MEDIA:
        return 0.80
    if actor_level == ActorLevel.LOCAL_MEDIA:
        return 0.70
    if actor_level == ActorLevel.COMMERCIAL_MEDIA:
        return 0.55
    return 0.30


@dataclass(frozen=True)
class GateViolation:
    """Single deterministic verification failure blocking brief promotion."""

    claim_id: str
    reason: str
    item_id: str | None = None


@dataclass
class GateResult:
    """Result of running FactGate over an InvestigationBrief."""

    passed: bool
    violations: list[GateViolation] = field(default_factory=list)
    verified_claims: int = 0
    average_authority: float = 0.0


class FactGate:
    """Deterministic verifier ensuring every claim is verbatim-grounded in ArchiveStore."""

    def __init__(self, store: ArchiveStore) -> None:
        self.store = store

    def verify_citation(self, citation: CitationSpan) -> tuple[bool, UnifiedItem | None, str | None]:
        """Verify a single CitationSpan against archived raw_text."""
        item = self.store.get(citation.item_id)
        if item is None:
            return False, None, f"Archived item not found: {citation.item_id}"
        try:
            actual_quote = item.slice_quote(citation.char_start, citation.char_end)
        except ValueError as exc:
            return False, item, str(exc)
        if actual_quote != citation.quote:
            return (
                False,
                item,
                f"Quote mismatch at [{citation.char_start}:{citation.char_end}]: "
                f"expected {citation.quote!r}, got {actual_quote!r}",
            )
        return True, item, None

    def verify_brief(self, brief: InvestigationBrief) -> GateResult:
        """Verify all claims in a brief. Fails immediately if any citation fails verbatim check."""
        violations: list[GateViolation] = []
        authority_scores: list[float] = []
        verified_claims = 0

        for claim in brief.claims:
            claim_ok = True
            claim_authorities: list[float] = []

            for citation in claim.citations:
                ok, item, err = self.verify_citation(citation)
                if not ok or item is None:
                    claim_ok = False
                    violations.append(
                        GateViolation(
                            claim_id=claim.claim_id,
                            item_id=citation.item_id,
                            reason=err or "Unknown citation error",
                        )
                    )
                    continue
                claim_authorities.append(score_source_authority(item.url, item.actor_level))

            if claim_ok and claim_authorities:
                # Deterministic year-hallucination check: any YYYY年 in statement must appear in cited items
                stmt_years = set(re.findall(r"(?<!\d)(19\d{2}|20\d{2})年", claim.statement))
                if stmt_years:
                    allowed_years: set[str] = set()
                    for cit in claim.citations:
                        src_item = self.store.get(cit.item_id)
                        if src_item is not None:
                            allowed_years.add(str(src_item.published_at.year))
                            allowed_years.update(
                                re.findall(r"(?<!\d)(19\d{2}|20\d{2})(?:年|[-/.])", src_item.raw_text)
                            )
                    bad_years = sorted(stmt_years - allowed_years)
                    if bad_years:
                        claim_ok = False
                        violations.append(
                            GateViolation(
                                claim_id=claim.claim_id,
                                reason=(
                                    f"Year hallucination: statement mentions {bad_years}年, "
                                    f"absent from cited source(s)"
                                ),
                            )
                        )

            if claim_ok and claim_authorities:
                # L2 (official rules) and L3 (public structural data) cannot rely solely on individual accounts
                if claim.depth_level in (InvestigationDepth.L2_RULES, InvestigationDepth.L3_PUBLIC_DATA):
                    if max(claim_authorities) < 0.50:
                        claim_ok = False
                        violations.append(
                            GateViolation(
                                claim_id=claim.claim_id,
                                reason=(
                                    f"{claim.depth_level.value} claim requires authoritative public/media "
                                    f"source (max authority={max(claim_authorities):.2f} < 0.50)"
                                ),
                            )
                        )

            if claim_ok:
                verified_claims += 1
                authority_scores.append(max(claim_authorities))

        claim_ids = {c.claim_id for c in brief.claims}
        for shift in brief.stance_shifts:
            if shift.early_claim_id not in claim_ids or shift.later_claim_id not in claim_ids:
                violations.append(
                    GateViolation(
                        claim_id=shift.shift_id,
                        reason=(
                            f"StanceShift references unknown claim_id(s): "
                            f"{shift.early_claim_id!r} -> {shift.later_claim_id!r}"
                        ),
                    )
                )
            elif shift.early_claim_id == shift.later_claim_id:
                violations.append(
                    GateViolation(
                        claim_id=shift.shift_id,
                        reason="StanceShift must compare two distinct claims",
                    )
                )

        avg_auth = sum(authority_scores) / len(authority_scores) if authority_scores else 0.0
        return GateResult(
            passed=(len(violations) == 0 and verified_claims == len(brief.claims)),
            violations=violations,
            verified_claims=verified_claims,
            average_authority=round(avg_auth, 4),
        )


def validate_news_worthiness(
    brief: InvestigationBrief,
    store: ArchiveStore,
    *,
    max_age_days: int = 90,
    reference_time: Optional[datetime] = None,
) -> tuple[bool, list[str]]:
    """Structural gate ensuring a brief represents a recent news event, not a stale rule/test doc."""
    reasons: list[str] = []
    l1_claims = [c for c in brief.claims if c.depth_level == InvestigationDepth.L1_TIMELINE]
    if not l1_claims:
        reasons.append(
            f"选题 {brief.topic_id!r} 缺少 L1_timeline 新闻事件事实（纯法规或统计数据不能单独作为新闻条目）。"
        )
        return (False, reasons)

    now = reference_time or datetime.now(timezone.utc)
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)

    candidate_times: list[datetime] = []
    for c in l1_claims:
        if c.event_time is not None:
            dt = c.event_time if c.event_time.tzinfo else c.event_time.replace(tzinfo=timezone.utc)
            candidate_times.append(dt)
        else:
            for cit in c.citations:
                item = store.get(cit.item_id)
                if item is not None:
                    dt = item.published_at if item.published_at.tzinfo else item.published_at.replace(tzinfo=timezone.utc)
                    candidate_times.append(dt)

    if not candidate_times:
        reasons.append(f"选题 {brief.topic_id!r} 的 L1 新闻事件缺少可核验的时间戳。")
        return (False, reasons)

    latest_dt = max(candidate_times)
    if now - latest_dt > timedelta(days=max_age_days):
        reasons.append(
            f"选题 {brief.topic_id!r} 最新事件时间（{latest_dt.strftime('%Y-%m-%d')}）"
            f"已超过 {max_age_days} 天时效阈值，禁止将陈旧归档或历史条例充当当期新闻。"
        )
        return (False, reasons)

    return (True, [])
