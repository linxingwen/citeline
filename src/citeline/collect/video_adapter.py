"""Channel E: Short-video verbatim transcript adapter (BiliNote HTTP bridge)."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

import httpx

from citeline.collect.adapters import TranscriptResult, normalize_bilinote_payload
from citeline.schema.models import ActorLevel, UnifiedItem


class BiliNoteTranscriptAdapter:
    """Fetches verbatim ASR transcript from local BiliNote, ignoring AI summaries."""

    def __init__(
        self,
        *,
        base_url: str = "http://localhost:8000",
        endpoint: str = "/api/generate_note",
        client: httpx.Client | None = None,
        timeout: float = 120.0,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.endpoint = endpoint if endpoint.startswith("/") else f"/{endpoint}"
        self._external_client = client
        self._timeout = timeout

    def fetch_raw_payload(self, media_url: str) -> dict[str, Any]:
        url = f"{self.base_url}{self.endpoint}"
        body = {"video_url": media_url}
        if self._external_client is not None:
            resp = self._external_client.post(url, json=body)
            resp.raise_for_status()
            return dict(resp.json())
        with httpx.Client(timeout=self._timeout) as client:
            resp = client.post(url, json=body)
            resp.raise_for_status()
            return dict(resp.json())

    def transcribe(self, media_url: str) -> TranscriptResult:
        """Implement TranscriptAdapter protocol returning verbatim full_text only."""
        payload = self.fetch_raw_payload(media_url)
        transcript = payload.get("transcript") or {}
        full_text = str(transcript.get("full_text") or "").strip()
        if not full_text:
            raise ValueError("BiliNote response missing transcript.full_text")
        segments_path = payload.get("segments_path")
        return TranscriptResult(full_text=full_text, segments_path=segments_path)

    def collect_item(
        self,
        *,
        media_url: str,
        source_name: str,
        published_at: datetime | None = None,
        actor_level: ActorLevel = ActorLevel.INDIVIDUAL,
        location_hint: str | None = None,
    ) -> UnifiedItem:
        now = datetime.now(timezone.utc)
        payload = self.fetch_raw_payload(media_url)
        return normalize_bilinote_payload(
            payload,
            source_name=source_name,
            published_at=published_at or now,
            collected_at=now,
            url=media_url,
            actor_level=actor_level,
            location_hint=location_hint,
            segments_ref=payload.get("segments_path"),
        )
