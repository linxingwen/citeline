"""Channel E: Short-video verbatim transcript adapter (BiliNote HTTP bridge)."""

from __future__ import annotations

import time
from datetime import datetime, timezone
from typing import Any
from urllib.parse import urlparse

import httpx

from citeline.collect.adapters import TranscriptResult, normalize_bilinote_payload
from citeline.schema.models import ActorLevel, UnifiedItem


def canonicalize_video_url(media_url: str) -> str:
    """Strip tracking query parameters from Bilibili/short-video URLs for clean archival."""
    parsed = urlparse(media_url.strip())
    host = (parsed.hostname or "").lower()
    if "bilibili.com" in host and "/video/" in parsed.path:
        path = parsed.path if parsed.path.endswith("/") else f"{parsed.path}/"
        return f"https://www.bilibili.com{path}"
    return media_url.strip()


def _infer_platform(media_url: str) -> str:
    host = (urlparse(media_url).hostname or "").lower()
    if "douyin" in host:
        return "douyin"
    if "kuaishou" in host:
        return "kuaishou"
    return "bilibili"


def _is_loopback(url: str) -> bool:
    host = (urlparse(url).hostname or "").lower()
    return host in ("localhost", "127.0.0.1", "::1")


class BiliNoteTranscriptAdapter:
    """Fetches verbatim ASR transcript from local BiliNote, ignoring AI summaries."""

    def __init__(
        self,
        *,
        base_url: str = "http://127.0.0.1:8483",
        endpoint: str = "/api/generate_note",
        model_name: str | None = None,
        provider_id: str | None = None,
        quality: str = "fast",
        poll_interval_sec: float = 2.0,
        poll_timeout_sec: float = 180.0,
        client: httpx.Client | None = None,
        timeout: float = 120.0,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.endpoint = endpoint if endpoint.startswith("/") else f"/{endpoint}"
        self.model_name = model_name
        self.provider_id = provider_id
        self.quality = quality
        self.poll_interval_sec = poll_interval_sec
        self.poll_timeout_sec = poll_timeout_sec
        self._external_client = client
        self._timeout = timeout

    def _new_client(self) -> httpx.Client:
        return httpx.Client(
            timeout=self._timeout,
            trust_env=not _is_loopback(self.base_url),
        )

    def _resolve_model(self, client: httpx.Client) -> tuple[str, str]:
        if self.model_name and self.provider_id:
            return self.model_name, self.provider_id
        try:
            resp = client.get(f"{self.base_url}/api/model_list")
            if resp.status_code == 200:
                models = (resp.json().get("data") or [])
                if models:
                    return str(models[0]["model_name"]), str(models[0]["provider_id"])
        except Exception:  # noqa: BLE001 - allow sync mock endpoints without /api/model_list
            pass
        return self.model_name or "default", self.provider_id or "default"

    def fetch_raw_payload(self, media_url: str) -> dict[str, Any]:
        url = f"{self.base_url}{self.endpoint}"
        owns_client = self._external_client is None
        client = self._external_client or self._new_client()
        try:
            model_name, provider_id = self._resolve_model(client)
            body = {
                "video_url": media_url,
                "platform": _infer_platform(media_url),
                "quality": self.quality,
                "model_name": model_name,
                "provider_id": provider_id,
            }
            resp = client.post(url, json=body)
            resp.raise_for_status()
            data = dict(resp.json())

            # Synchronous / direct transcript payload (used by tests & simple bridges)
            if "transcript" in data:
                return data

            # Async BiliNote v2.4.4 task flow: poll /api/task_status/{task_id}
            task_id = (data.get("data") or {}).get("task_id") or data.get("task_id")
            if not task_id:
                return data

            deadline = time.monotonic() + self.poll_timeout_sec
            while time.monotonic() < deadline:
                status_resp = client.get(f"{self.base_url}/api/task_status/{task_id}")
                status_resp.raise_for_status()
                status_body = dict(status_resp.json())
                if status_body.get("code") not in (None, 0):
                    raise RuntimeError(
                        f"BiliNote task {task_id} failed: {status_body.get('msg') or status_body}"
                    )
                inner = status_body.get("data") or status_body
                state = str(inner.get("status") or "").upper()
                if state == "SUCCESS":
                    result = inner.get("result") or {}
                    return dict(result) if isinstance(result, dict) else inner
                if state in ("FAILED", "ERROR"):
                    raise RuntimeError(f"BiliNote task {task_id} failed: {inner.get('message') or inner}")
                time.sleep(self.poll_interval_sec)

            raise TimeoutError(f"BiliNote task {task_id} timed out after {self.poll_timeout_sec}s")
        finally:
            if owns_client:
                client.close()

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
        clean_url = canonicalize_video_url(media_url)
        payload = self.fetch_raw_payload(clean_url)
        return normalize_bilinote_payload(
            payload,
            source_name=source_name,
            published_at=published_at or now,
            collected_at=now,
            url=clean_url,
            actor_level=actor_level,
            location_hint=location_hint,
            segments_ref=payload.get("segments_path"),
        )
