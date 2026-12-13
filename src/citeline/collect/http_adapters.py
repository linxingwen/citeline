"""HTTP-based 01_collect adapters: DailyHotApi, wewe-rss, and RSSHub."""

from __future__ import annotations

import html
import re
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from typing import Any
from urllib.parse import urlparse

import httpx

from citeline.schema.models import ActorLevel, Channel, UnifiedItem

_TAG_RE = re.compile(r"<[^>]+>")


def strip_html(raw: str) -> str:
    """Strip HTML tags and unescape entities while preserving readable text."""
    text = _TAG_RE.sub(" ", raw)
    text = html.unescape(text)
    return re.sub(r"\s+", " ", text).strip()


def parse_timestamp(value: Any, fallback: datetime) -> datetime:
    """Parse ISO8601, RFC2822, or epoch (s/ms) timestamps safely within 2001..2100."""
    def _from_epoch(num: float) -> datetime | None:
        try:
            ts = num / 1000.0 if num > 1e11 else float(num)
            if 1_000_000_000.0 <= ts <= 4_102_444_800.0:
                return datetime.fromtimestamp(ts, tz=timezone.utc)
        except (OSError, OverflowError, ValueError):
            pass
        return None

    if isinstance(value, (int, float)):
        dt = _from_epoch(float(value))
        return dt if dt is not None else fallback
    if isinstance(value, str) and value.strip():
        s = value.strip()
        if s.isdigit():
            dt = _from_epoch(float(s))
            if dt is not None:
                return dt
        try:
            dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
            return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
        except ValueError:
            pass
        try:
            dt = parsedate_to_datetime(s)
            return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
        except (TypeError, ValueError):
            pass
    return fallback


def _is_loopback(url: str) -> bool:
    host = (urlparse(url).hostname or "").lower()
    return host in ("localhost", "127.0.0.1", "::1")


class _BaseHttpAdapter:
    """Shared HTTP client lifecycle helper for mockable HTTP adapters."""

    def __init__(
        self,
        *,
        name: str,
        base_url: str,
        endpoint: str,
        channel: Channel,
        actor_level: ActorLevel,
        location_hint: str | None = None,
        client: httpx.Client | None = None,
        timeout: float = 15.0,
    ) -> None:
        self.name = name
        self.base_url = base_url.rstrip("/")
        self.endpoint = endpoint if endpoint.startswith("/") else f"/{endpoint}"
        self.channel = channel
        self.actor_level = actor_level
        self.location_hint = location_hint
        self._external_client = client
        self._timeout = timeout

    def _get(self) -> httpx.Response:
        url = f"{self.base_url}{self.endpoint}"
        if self._external_client is not None:
            resp = self._external_client.get(url)
            resp.raise_for_status()
            return resp
        with httpx.Client(
            timeout=self._timeout,
            follow_redirects=True,
            trust_env=not _is_loopback(self.base_url),
        ) as client:
            last_exc: Exception | None = None
            for attempt in range(2):
                try:
                    resp = client.get(url)
                    if resp.status_code in (502, 503, 504) and attempt == 0:
                        continue
                    resp.raise_for_status()
                    return resp
                except httpx.TransportError as exc:
                    last_exc = exc
            assert last_exc is not None
            raise last_exc


class DailyHotApiAdapter(_BaseHttpAdapter):
    """Channel A: Hot-search baseline radar (title + url only)."""

    def __init__(
        self,
        *,
        name: str,
        base_url: str,
        endpoint: str,
        channel: Channel = Channel.NEWS_APP,
        actor_level: ActorLevel = ActorLevel.COMMERCIAL_MEDIA,
        location_hint: str | None = None,
        client: httpx.Client | None = None,
    ) -> None:
        super().__init__(
            name=name,
            base_url=base_url,
            endpoint=endpoint,
            channel=channel,
            actor_level=actor_level,
            location_hint=location_hint,
            client=client,
        )

    def fetch(self) -> list[UnifiedItem]:
        now = datetime.now(timezone.utc)
        payload = self._get().json()
        entries = payload.get("data") or []
        items: list[UnifiedItem] = []
        for entry in entries:
            title = str(entry.get("title") or "").strip()
            url = str(entry.get("url") or entry.get("mobileUrl") or "").strip()
            if not title or not url:
                continue
            pub = parse_timestamp(entry.get("timestamp"), now)
            desc = str(entry.get("desc") or "").strip()
            raw_text = f"{title}\n{desc}" if (desc and desc != title) else title
            items.append(
                UnifiedItem.create(
                    channel=self.channel,
                    actor_level=self.actor_level,
                    source_name=self.name,
                    published_at=pub,
                    collected_at=now,
                    url=url,
                    location_hint=self.location_hint,
                    raw_text=raw_text,
                )
            )
        return items


class WeweRssAdapter(_BaseHttpAdapter):
    """Channel B: WeChat Official Account full-text JSON feed via wewe-rss."""

    def __init__(
        self,
        *,
        name: str,
        base_url: str,
        endpoint: str,
        actor_level: ActorLevel = ActorLevel.COMMERCIAL_MEDIA,
        location_hint: str | None = None,
        client: httpx.Client | None = None,
    ) -> None:
        super().__init__(
            name=name,
            base_url=base_url,
            endpoint=endpoint,
            channel=Channel.WECHAT,
            actor_level=actor_level,
            location_hint=location_hint,
            client=client,
        )

    def fetch(self) -> list[UnifiedItem]:
        now = datetime.now(timezone.utc)
        payload = self._get().json()
        entries = payload.get("items") or []
        items: list[UnifiedItem] = []
        for entry in entries:
            url = str(entry.get("url") or entry.get("id") or "").strip()
            body = entry.get("content_text") or strip_html(str(entry.get("content_html") or ""))
            title = str(entry.get("title") or "").strip()
            raw_text = f"{title}\n{body}".strip() if title and body and not body.startswith(title) else (body or title)
            if not raw_text or not url:
                continue
            pub = parse_timestamp(entry.get("date_published"), now)
            items.append(
                UnifiedItem.create(
                    channel=Channel.WECHAT,
                    actor_level=self.actor_level,
                    source_name=self.name,
                    published_at=pub,
                    collected_at=now,
                    url=url,
                    location_hint=self.location_hint,
                    raw_text=raw_text,
                )
            )
        return items


class RssHubAdapter(_BaseHttpAdapter):
    """Channel C: Public government bulletins & long-tail web feeds via RSSHub."""

    def fetch(self) -> list[UnifiedItem]:
        now = datetime.now(timezone.utc)
        xml_text = self._get().text
        root = ET.fromstring(xml_text)
        items: list[UnifiedItem] = []

        # RSS 2.0: <rss><channel><item>...
        for node in root.findall("./channel/item"):
            title = (node.findtext("title") or "").strip()
            link = (node.findtext("link") or "").strip()
            desc = strip_html(node.findtext("description") or "")
            pub = parse_timestamp(node.findtext("pubDate"), now)
            raw_text = f"{title}\n{desc}".strip() if title and desc else (desc or title)
            if raw_text and link:
                items.append(
                    UnifiedItem.create(
                        channel=self.channel,
                        actor_level=self.actor_level,
                        source_name=self.name,
                        published_at=pub,
                        collected_at=now,
                        url=link,
                        location_hint=self.location_hint,
                        raw_text=raw_text,
                    )
                )

        # Atom fallback: <feed><entry>...
        ns = {"atom": "http://www.w3.org/2005/Atom"}
        for entry in root.findall("./atom:entry", ns) + root.findall("./entry"):
            title = (entry.findtext("atom:title", namespaces=ns) or entry.findtext("title") or "").strip()
            link_el = entry.find("atom:link", ns) or entry.find("link")
            link = (link_el.attrib.get("href", "") if link_el is not None else "").strip()
            content = strip_html(
                entry.findtext("atom:content", namespaces=ns)
                or entry.findtext("content")
                or entry.findtext("atom:summary", namespaces=ns)
                or entry.findtext("summary")
                or ""
            )
            pub_str = (
                entry.findtext("atom:published", namespaces=ns)
                or entry.findtext("published")
                or entry.findtext("atom:updated", namespaces=ns)
                or entry.findtext("updated")
            )
            pub = parse_timestamp(pub_str, now)
            raw_text = f"{title}\n{content}".strip() if title and content else (content or title)
            if raw_text and link:
                items.append(
                    UnifiedItem.create(
                        channel=self.channel,
                        actor_level=self.actor_level,
                        source_name=self.name,
                        published_at=pub,
                        collected_at=now,
                        url=link,
                        location_hint=self.location_hint,
                        raw_text=raw_text,
                    )
                )

        return items
