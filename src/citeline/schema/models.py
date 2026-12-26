"""Core data contracts for Citeline (UnifiedItem, CitationSpan, FactClaim, InvestigationBrief)."""

from __future__ import annotations

import hashlib
from datetime import datetime, timezone
from enum import Enum
from typing import Any, Literal, Optional

from pydantic import BaseModel, Field, field_validator, model_validator


class Channel(str, Enum):
    """Horizontal axis: information distribution channel."""

    GOV = "gov"
    NEWS_APP = "news_app"
    WECHAT = "wechat"
    WEIBO = "weibo"
    SHORT_VIDEO = "short_video"


class ActorLevel(str, Enum):
    """Vertical axis: authority and identity tier of the speaker."""

    CENTRAL_GOV = "central_gov"
    LOCAL_GOV = "local_gov"
    CENTRAL_MEDIA = "central_media"
    LOCAL_MEDIA = "local_media"
    COMMERCIAL_MEDIA = "commercial_media"
    INDIVIDUAL = "individual"


def compute_item_id(url: str, published_at: datetime, raw_text: str) -> str:
    """Compute a deterministic SHA-256 identifier for an archived source item."""
    iso_ts = published_at.astimezone(timezone.utc).isoformat() if published_at.tzinfo else published_at.isoformat()
    payload = f"{url}\n{iso_ts}\n{raw_text}".encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


class UnifiedItem(BaseModel):
    """Immutable archived item collected from any 01_collect channel."""

    item_id: str = Field(..., min_length=16, description="Deterministic SHA-256 hash of the item.")
    channel: Channel
    actor_level: ActorLevel
    source_name: str = Field(..., min_length=1)
    published_at: datetime
    collected_at: datetime
    url: str = Field(..., min_length=1)
    title: Optional[str] = Field(default=None, description="Optional article headline for publish attribution.")
    location_hint: Optional[str] = Field(default=None, description="Optional province/city/district hint.")
    raw_text: str = Field(..., description="Verbatim body text or ASR transcript, never summarized.")
    media_refs: list[str] = Field(default_factory=list, description="Local paths to media or timestamp segments.")

    @classmethod
    def create(
        cls,
        *,
        channel: Channel,
        actor_level: ActorLevel,
        source_name: str,
        published_at: datetime,
        collected_at: datetime,
        url: str,
        raw_text: str,
        title: Optional[str] = None,
        location_hint: Optional[str] = None,
        media_refs: Optional[list[str]] = None,
    ) -> "UnifiedItem":
        """Factory that automatically computes the deterministic SHA-256 item_id."""
        return cls(
            item_id=compute_item_id(url=url, published_at=published_at, raw_text=raw_text),
            channel=channel,
            actor_level=actor_level,
            source_name=source_name,
            published_at=published_at,
            collected_at=collected_at,
            url=url,
            title=title,
            location_hint=location_hint,
            raw_text=raw_text,
            media_refs=media_refs or [],
        )

    def slice_quote(self, char_start: int, char_end: int) -> str:
        """Return exact substring from raw_text for citation verification."""
        if char_start < 0 or char_end > len(self.raw_text) or char_start >= char_end:
            raise ValueError(f"Invalid slice [{char_start}:{char_end}] for raw_text of length {len(self.raw_text)}")
        return self.raw_text[char_start:char_end]


class InvestigationDepth(str, Enum):
    """L1-L3 sweet-spot investigation depth levels."""

    L1_TIMELINE = "L1_timeline"
    L2_RULES = "L2_rules"
    L3_PUBLIC_DATA = "L3_public_data"


class CitationSpan(BaseModel):
    """Exact character-range citation pointing into an archived UnifiedItem."""

    item_id: str = Field(..., min_length=16)
    char_start: int = Field(..., ge=0)
    char_end: int = Field(..., gt=0)
    quote: str = Field(..., min_length=1)

    @model_validator(mode="after")
    def validate_offsets(self) -> "CitationSpan":
        if self.char_end <= self.char_start:
            raise ValueError("char_end must be strictly greater than char_start")
        expected_len = self.char_end - self.char_start
        if len(self.quote) != expected_len:
            raise ValueError(
                f"quote length ({len(self.quote)}) must match char_end - char_start ({expected_len})"
            )
        return self


class FactClaim(BaseModel):
    """A single factual statement backed by one or more verbatim citations."""

    claim_id: str = Field(..., min_length=1)
    statement: str = Field(..., min_length=1)
    depth_level: InvestigationDepth
    citations: list[CitationSpan] = Field(..., min_length=1)
    event_time: Optional[datetime] = None
    actor: Optional[str] = None
    evidence_role: Optional[
        Literal[
            "core_fact",
            "rule_regulation",
            "historical_parallel",
            "media_commentary",
            "micro_account",
            "official_response",
        ]
    ] = Field(
        default=None,
        description="Structured editorial role for depth-ammo tracking in reference briefs.",
    )

    @field_validator("statement")
    @classmethod
    def statement_not_blank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("statement must not be blank")
        return value


class StanceShift(BaseModel):
    """Explicit comparison between an earlier stance/promise and a later response/shift."""

    shift_id: str = Field(..., min_length=1)
    actor: str = Field(..., min_length=1)
    early_claim_id: str = Field(..., min_length=1)
    later_claim_id: str = Field(..., min_length=1)
    shift_summary: str = Field(..., min_length=1)


class DeepInquiryPoint(BaseModel):
    """One structured deep-dive inquiry axis (historical / comparative / fiscal_incentive)."""

    axis: Literal["historical", "comparative", "fiscal_incentive"]
    question: str = Field(..., min_length=1)
    query_hints: list[str] = Field(default_factory=list)
    supporting_claim_ids: list[str] = Field(default_factory=list)
    status: Literal["covered", "gap"] = "gap"


class VisualDataCardSpec(BaseModel):
    """Fact-grounded structured chart or comparison table card specification for 03_produce."""

    card_id: str = Field(..., min_length=1)
    card_type: Literal["comparison_table", "bar_chart", "line_chart"]
    title: str = Field(..., min_length=1)
    subtitle: str = Field(default="")
    source_attribution: str = Field(..., min_length=1)
    supporting_claim_ids: list[str] = Field(default_factory=list)
    columns: list[str] = Field(default_factory=list)
    rows: list[list[str]] = Field(default_factory=list)
    series: list[dict[str, Any]] = Field(default_factory=list)
    note: str = Field(default="")
    motion_composition: Optional[Literal["auto", "SubtractiveBarChart", "ProgressiveLedger", "none"]] = Field(
        default=None,
        description="Optional Remotion composition for key data climax clips (default None = static PNG unless enabled).",
    )


class InvestigationBrief(BaseModel):
    """Structured investigation output before human review (02_investigate -> human gate)."""

    topic_id: str = Field(..., min_length=1)
    title: str = Field(..., min_length=1)
    claims: list[FactClaim] = Field(..., min_length=1)
    stance_shifts: list[StanceShift] = Field(default_factory=list)
    evidence_gaps: list[str] = Field(default_factory=list)
    depth_ammo_summary: list[str] = Field(
        default_factory=list,
        description="Verified depth dimensions captured (e.g. 制度/法规条款, 历史/同类对照, 权威媒体评论切片, 微观当事人/算账).",
    )
    inquiry_points: list[DeepInquiryPoint] = Field(default_factory=list)
    visual_cards: list[VisualDataCardSpec] = Field(default_factory=list)
    short_label: Optional[str] = Field(
        default=None,
        description="Complete 4-7 char editorial label for progress bar (no mid-word truncation).",
    )
    core_question: Optional[str] = Field(
        default=None,
        description="Core journalistic question driving deep_dive/feature narration.",
    )
    editorial_role: Literal["feature", "brief"] = Field(
        default="feature",
        description="Topic weight in multi-topic episodes: 'feature' (deep L1-L3) or 'brief' (compact news).",
    )
    opening_hook: Optional[str] = Field(
        default=None,
        description="Optional broadcast-style opening hook grounded in the verified case.",
    )
    closing_synthesis: Optional[str] = Field(
        default=None,
        description="Optional closing synthesis tying L3 background data back to the core dispute.",
    )
    stop_reason: str = Field(
        default="L1-L3 fact loop closed with primary public rules/data",
        description="Why deeper investigation stopped (never enters L5 non-public probing).",
    )
    continuity_status: Optional[Literal["new", "followup", "distinct_same_entity"]] = Field(
        default=None,
        description="Optional continuity declaration against channel_memory.db ('new' | 'followup' | 'distinct_same_entity').",
    )
    continuity_ref: Optional[str] = Field(
        default=None,
        description="Referenced prior episode_id in channel_memory.db when continuity_status='followup'.",
    )
    delta_fact: Optional[str] = Field(
        default=None,
        description="Substantive new fact/progress since prior coverage (or explanation of distinct entity).",
    )
