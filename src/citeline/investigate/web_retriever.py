"""Proactive public-web retriever for missing L2 rules and L3 public structural data."""

from __future__ import annotations

import html
import re
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Protocol
from urllib.parse import quote_plus, urlparse

import httpx

from citeline.investigate.factgate import score_source_authority
from citeline.schema.models import ActorLevel, Channel, UnifiedItem

_AUTHORITATIVE_HOST_SUFFIXES = (
    ".gov.cn",
    "gov.cn",
    ".news.cn",
    "news.cn",
    ".people.com.cn",
    ".xinhuanet.com",
    ".cctv.com",
    ".chinanews.com.cn",
    ".thepaper.cn",
    ".caixin.com",
)


@dataclass(frozen=True)
class SearchResult:
    """Single public search hit."""

    title: str
    url: str
    snippet: str = ""


class SearchProvider(Protocol):
    """Pluggable search backend (public web search or test mock)."""

    def search(self, query: str, *, limit: int = 5) -> list[SearchResult]: ...


def infer_actor_level(url: str) -> tuple[Channel, ActorLevel]:
    """Infer Channel and ActorLevel deterministically from public URL domain."""
    host = (urlparse(url).hostname or "").lower()
    if host.endswith(".gov.cn") or host == "gov.cn":
        if host.startswith("www.gov.cn") or host.count(".") <= 2:
            return Channel.GOV, ActorLevel.CENTRAL_GOV
        return Channel.GOV, ActorLevel.LOCAL_GOV
    if host.endswith(("news.cn", "people.com.cn", "xinhuanet.com", "cctv.com", "chinanews.com.cn")):
        return Channel.NEWS_APP, ActorLevel.CENTRAL_MEDIA
    if host.endswith(("thepaper.cn", "caixin.com")):
        return Channel.NEWS_APP, ActorLevel.LOCAL_MEDIA
    return Channel.NEWS_APP, ActorLevel.COMMERCIAL_MEDIA


def is_authoritative_public_url(url: str) -> bool:
    """Only accept .gov.cn and recognized public/official media domains."""
    host = (urlparse(url).hostname or "").lower()
    return any(host == suf.lstrip(".") or host.endswith(suf) for suf in _AUTHORITATIVE_HOST_SUFFIXES)


def _decode_html_bytes(raw_bytes: bytes, *, content_type: str | None = None) -> str:
    """Decode UTF-8/GB18030 HTML bytes safely."""
    encoding = "utf-8"
    if content_type and "charset=" in content_type.lower():
        encoding = content_type.lower().split("charset=", 1)[1].split(";")[0].strip()
    else:
        head = raw_bytes[:1024].decode("ascii", errors="ignore").lower()
        if "gbk" in head or "gb2312" in head or "gb18030" in head:
            encoding = "gb18030"

    try:
        return raw_bytes.decode(encoding)
    except UnicodeDecodeError:
        return raw_bytes.decode("gb18030", errors="replace")


def _extract_regex_fallback(html_text: str) -> str:
    """Deterministic regex extractor for <p|td|th|li> blocks when Defuddle is unavailable or too short."""
    body = re.sub(r"<script[^>]*>.*?</script>", " ", html_text, flags=re.S | re.I)
    body = re.sub(r"<style[^>]*>.*?</style>", " ", body, flags=re.S | re.I)
    blocks = re.findall(r"<(?:p|td|th|li)[^>]*>(.*?)</(?:p|td|th|li)>", body, flags=re.S | re.I)
    cleaned: list[str] = []
    for blk in blocks:
        text = html.unescape(re.sub(r"<[^>]+>", " ", blk))
        text = re.sub(r"\s+", " ", text).strip()
        if len(text) >= 12:
            cleaned.append(text)
    return "\n".join(cleaned)


def _strip_markdown_noise(md_text: str) -> str:
    """Normalize Defuddle markdown output into clean newline-separated prose for FactGate."""
    lines: list[str] = []
    for raw_line in (md_text or "").splitlines():
        line = re.sub(r"!\[[^\]]*\]\([^)]+\)", "", raw_line)
        line = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", line)
        line = re.sub(r"^\s{0,3}#{1,6}\s+", "", line)
        line = re.sub(r"\s+", " ", line).strip()
        if line:
            lines.append(line)
    return "\n".join(lines)


def _parse_published_iso(raw_published: str | None) -> datetime | None:
    if not raw_published:
        return None
    s = str(raw_published).strip()
    if not s:
        return None
    try:
        dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
        return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
    except ValueError:
        pass
    m = re.search(r"(\d{4})[-/.年](\d{1,2})[-/.月](\d{1,2})", s)
    if m:
        try:
            return datetime(int(m.group(1)), int(m.group(2)), int(m.group(3)), tzinfo=timezone.utc)
        except ValueError:
            return None
    return None


def extract_clean_document(
    raw_bytes: bytes,
    *,
    content_type: str | None = None,
    url: str = "",
    prefer_defuddle: bool = True,
) -> dict[str, object]:
    """Decode HTML and extract clean main-body text plus structured metadata.

    Uses `pydefuddle` when installed to strip navigation/sidebars/ads/footers and falls back
    deterministically to regex extraction if unavailable or if extracted text is too short.
    """
    html_text = _decode_html_bytes(raw_bytes, content_type=content_type)
    regex_text = _extract_regex_fallback(html_text)
    meta: dict[str, object] = {
        "text": regex_text,
        "title": "",
        "author": "",
        "published": "",
        "published_dt": None,
        "extractor": "regex_fallback",
    }

    if not prefer_defuddle:
        return meta

    try:
        import pydefuddle  # type: ignore[import-not-found]

        res = pydefuddle.defuddle(html_text, url=url, markdown=True)
        md_raw = (getattr(res, "markdown", None) or "").strip()
        if not md_raw:
            content_html = (getattr(res, "content", None) or "").strip()
            md_raw = _extract_regex_fallback(content_html) if content_html else ""
        cleaned_md = _strip_markdown_noise(md_raw)
        meta["title"] = str(getattr(res, "title", None) or "").strip()
        meta["author"] = str(getattr(res, "author", None) or "").strip()
        published_str = str(getattr(res, "published", None) or "").strip()
        meta["published"] = published_str
        meta["published_dt"] = _parse_published_iso(published_str)

        # Accept Defuddle output when it yields substantive prose (prevents empty/stub drops on simple tables)
        if len(cleaned_md) >= 40 or (len(cleaned_md) >= 12 and len(cleaned_md) >= len(regex_text)):
            meta["text"] = cleaned_md
            meta["extractor"] = "pydefuddle"
    except Exception:  # noqa: BLE001 - optional extractor must never break retrieval
        pass

    return meta


def extract_clean_text(
    raw_bytes: bytes,
    *,
    content_type: str | None = None,
    url: str = "",
    prefer_defuddle: bool = True,
) -> str:
    """Decode UTF-8/GB18030 HTML safely and extract readable main-body text (Defuddle-first with regex fallback)."""
    doc = extract_clean_document(
        raw_bytes,
        content_type=content_type,
        url=url,
        prefer_defuddle=prefer_defuddle,
    )
    return str(doc["text"] or "")


class BingHtmlSearchProvider:
    """Lightweight public Bing HTML search provider (no API key required)."""

    def __init__(self, *, client: httpx.Client | None = None, timeout: float = 10.0) -> None:
        self._external_client = client
        self._timeout = timeout

    def search(self, query: str, *, limit: int = 5) -> list[SearchResult]:
        url = f"https://cn.bing.com/search?q={quote_plus(query)}"
        owns = self._external_client is None
        client = self._external_client or httpx.Client(
            timeout=self._timeout,
            follow_redirects=False,
            headers={"User-Agent": "Mozilla/5.0"},
        )
        try:
            from citeline.shared.url_safety import get_with_safe_redirects

            resp = get_with_safe_redirects(client, url)
            resp.raise_for_status()
            matches = re.findall(
                r'<li class="b_algo"[^>]*>.*?<h2[^>]*><a[^>]*href="(https?://[^"]+)"[^>]*>(.*?)</a>',
                resp.text,
                flags=re.S | re.I,
            )
            results: list[SearchResult] = []
            for href, raw_title in matches[:limit]:
                title = html.unescape(re.sub(r"<[^>]+>", "", raw_title)).strip()
                results.append(SearchResult(title=title, url=href))
            return results
        except Exception:  # noqa: BLE001 - search failures must not crash investigation
            return []
        finally:
            if owns:
                client.close()


class GovWebRetriever:
    """Retrieves authoritative public L2/L3 pages from the web when local archive has gaps."""

    def __init__(
        self,
        *,
        search_provider: SearchProvider | None = None,
        client: httpx.Client | None = None,
        max_results: int = 2,
        timeout: float = 12.0,
    ) -> None:
        self.search_provider = search_provider or BingHtmlSearchProvider(client=client)
        self._external_client = client
        self.max_results = max_results
        self._timeout = timeout

    def retrieve(self, *, query_hints: list[str], exclude_ids: set[str]) -> list[UnifiedItem]:
        query = " ".join(h for h in query_hints if h).strip()
        if not query:
            return []

        hits = self.search_provider.search(query, limit=6)
        # Prioritize authoritative domains (.gov.cn / official media)
        auth_hits = [h for h in hits if is_authoritative_public_url(h.url)]
        auth_hits.sort(
            key=lambda h: score_source_authority(h.url, infer_actor_level(h.url)[1]),
            reverse=True,
        )

        owns = self._external_client is None
        client = self._external_client or httpx.Client(
            timeout=self._timeout,
            follow_redirects=False,
            headers={"User-Agent": "Mozilla/5.0"},
        )
        items: list[UnifiedItem] = []
        try:
            from citeline.shared.url_safety import get_with_safe_redirects

            for hit in auth_hits:
                if len(items) >= self.max_results:
                    break
                try:
                    resp = get_with_safe_redirects(client, hit.url)
                    resp.raise_for_status()
                    final_url = str(resp.url)
                    doc = extract_clean_document(
                        resp.content,
                        content_type=resp.headers.get("content-type"),
                        url=final_url,
                    )
                    text = str(doc["text"] or "")
                    if len(text) < 20:
                        continue
                    channel, actor_level = infer_actor_level(final_url)
                    now = datetime.now(timezone.utc)
                    pub_dt = doc.get("published_dt")
                    published_at = pub_dt if isinstance(pub_dt, datetime) else now
                    source_title = str(doc.get("title") or "").strip() or hit.title
                    item = UnifiedItem.create(
                        channel=channel,
                        actor_level=actor_level,
                        source_name=source_title or (urlparse(final_url).hostname or "公开政务信源"),
                        published_at=published_at,
                        collected_at=now,
                        url=final_url,
                        raw_text=text,
                    )
                    if item.item_id not in exclude_ids:
                        items.append(item)
                except Exception:  # noqa: BLE001 - isolate single-page fetch failure
                    continue
            return items
        finally:
            if owns:
                client.close()


class CompositeRetriever:
    """Chains multiple EvidenceRetrievers (e.g. local ArchiveRuleRetriever -> GovWebRetriever)."""

    def __init__(self, retrievers: list) -> None:
        self.retrievers = retrievers

    def retrieve(self, *, query_hints: list[str], exclude_ids: set[str]) -> list[UnifiedItem]:
        collected: list[UnifiedItem] = []
        seen = set(exclude_ids)
        for retriever in self.retrievers:
            found = retriever.retrieve(query_hints=query_hints, exclude_ids=seen)
            for item in found:
                if item.item_id not in seen:
                    seen.add(item.item_id)
                    collected.append(item)
        return collected
