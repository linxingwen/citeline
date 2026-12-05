"""Collector and transcript adapter contracts for 01_collect."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any, Protocol

from citeline.schema.models import ActorLevel, Channel, UnifiedItem


class CollectorAdapter(Protocol):
    """Unified interface for all 01_collect channels (DailyHotApi, wewe-rss, RSSHub, Playwright)."""

    name: str

    def fetch(self) -> list[UnifiedItem]: ...


@dataclass(frozen=True)
class TranscriptResult:
    """Verbatim ASR output without any AI-generated summary."""

    full_text: str
    segments_path: str | None = None


class TranscriptAdapter(Protocol):
    """Pluggable ASR interface (BiliNote / SenseVoice / FunASR / faster-whisper)."""

    def transcribe(self, media_url: str) -> TranscriptResult: ...


def normalize_bilinote_payload(
    payload: dict[str, Any],
    *,
    source_name: str,
    published_at: datetime,
    collected_at: datetime,
    url: str,
    actor_level: ActorLevel = ActorLevel.INDIVIDUAL,
    location_hint: str | None = None,
    segments_ref: str | None = None,
) -> UnifiedItem:
    """Extract ONLY verbatim transcript.full_text from a BiliNote response, ignoring markdown summaries."""
    transcript = payload.get("transcript") or {}
    full_text = transcript.get("full_text", "")
    if not isinstance(full_text, str) or not full_text.strip():
        raise ValueError("BiliNote payload missing non-empty transcript.full_text")

    media_refs = [segments_ref] if segments_ref else []
    return UnifiedItem.create(
        channel=Channel.SHORT_VIDEO,
        actor_level=actor_level,
        source_name=source_name,
        published_at=published_at,
        collected_at=collected_at,
        url=url,
        location_hint=location_hint,
        raw_text=full_text,
        media_refs=media_refs,
    )
