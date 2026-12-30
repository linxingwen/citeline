"""HTTP-based 01_collect adapters: DailyHotApi, wewe-rss, and RSSHub."""

from __future__ import annotations

import html
import json
import re
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from typing import Any
from urllib.parse import urljoin, urlparse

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
        req_headers: dict[str, str] | None = None
        host = (urlparse(self.base_url).hostname or "").lower()
        if host.endswith("sec.gov"):
            req_headers = {"User-Agent": "CitelineResearch/2.1 (contact@citeline.local)"}
        with httpx.Client(
            timeout=self._timeout,
            follow_redirects=False,
            trust_env=not _is_loopback(self.base_url),
            headers=req_headers,
        ) as client:
            from citeline.shared.url_safety import get_with_safe_redirects

            last_exc: Exception | None = None
            for attempt in range(2):
                try:
                    resp = get_with_safe_redirects(
                        client,
                        url,
                        allow_initial_loopback=_is_loopback(self.base_url),
                    )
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
                        title=title or None,
                        raw_text=raw_text,
                    )
                )

        # Atom fallback: <feed><entry>...
        ns = {"atom": "http://www.w3.org/2005/Atom"}
        for entry in root.findall("./atom:entry", ns) + root.findall("./entry"):
            title = (entry.findtext("atom:title", namespaces=ns) or entry.findtext("title") or "").strip()
            link_el = entry.find("atom:link", ns)
            if link_el is None:
                link_el = entry.find("link")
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
                        title=title or None,
                        raw_text=raw_text,
                    )
                )

        return items


_DIRECT_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
)
_LIST_BLOCK_RE = re.compile(r"<(?:li|tr|dd)\b[^>]*>(.*?)</(?:li|tr|dd)>", re.IGNORECASE | re.DOTALL)
_ANCHOR_RE = re.compile(
    r"""<a\b[^>]*\bhref\s*=\s*["']([^"']+)["'][^>]*>(.*?)</a>""",
    re.IGNORECASE | re.DOTALL,
)
_ATTR_TITLE_RE = re.compile(r"""\btitle\s*=\s*["']([^"']{6,})["']""", re.IGNORECASE)
_INLINE_DATE_RE = re.compile(r"(20\d{2})[-/.年](\d{1,2})[-/.月](\d{1,2})")
_SKIP_TITLE_WORDS = frozenset({"首页", "下一页", "上一页", "尾页", "更多", "查看详情", "点击查看", "返回顶部"})


def _is_direct_domestic_or_loopback(url: str) -> bool:
    host = (urlparse(url).hostname or "").lower()
    return host in ("localhost", "127.0.0.1", "::1") or host.endswith(".cn") or host.endswith(".banyuetan.org")


class DirectListAdapter(_BaseHttpAdapter):
    """Generic direct JSON/HTML news-list collector for official bulletins & magazines without RSSHub."""

    def __init__(self, *args: Any, max_items: int = 40, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.max_items = max_items

    def _get(self) -> httpx.Response:
        url = f"{self.base_url}{self.endpoint}"
        if self._external_client is not None:
            resp = self._external_client.get(url)
            resp.raise_for_status()
            return resp
        with httpx.Client(
            timeout=self._timeout,
            follow_redirects=False,
            trust_env=not _is_direct_domestic_or_loopback(self.base_url),
            headers={"User-Agent": _DIRECT_UA},
        ) as client:
            from citeline.shared.url_safety import get_with_safe_redirects

            last_exc: Exception | None = None
            for attempt in range(2):
                try:
                    resp = get_with_safe_redirects(client, url)
                    if resp.status_code in (502, 503, 504) and attempt == 0:
                        continue
                    resp.raise_for_status()
                    return resp
                except httpx.TransportError as exc:
                    last_exc = exc
            assert last_exc is not None
            raise last_exc

    @staticmethod
    def _parse_date_token(text: str, fallback: datetime) -> datetime:
        m = _INLINE_DATE_RE.search(text or "")
        if not m:
            return parse_timestamp(text, fallback)
        try:
            return datetime(int(m.group(1)), int(m.group(2)), int(m.group(3)), tzinfo=timezone.utc)
        except ValueError:
            return fallback

    def _parse_json_list(self, payload: Any, page_url: str, now: datetime) -> list[UnifiedItem]:
        rows: list[dict[str, Any]] = []
        if isinstance(payload, list):
            rows = [r for r in payload if isinstance(r, dict)]
        elif isinstance(payload, dict):
            for key in ("data", "results", "rows", "list", "items", "articles", "records"):
                val = payload.get(key)
                if isinstance(val, list):
                    rows = [r for r in val if isinstance(r, dict)]
                    break
                if isinstance(val, dict):
                    for sub_key in ("results", "rows", "list", "items", "articles", "records"):
                        sub_val = val.get(sub_key)
                        if isinstance(sub_val, list):
                            rows = [r for r in sub_val if isinstance(r, dict)]
                            break
                    if rows:
                        break
            if not rows and isinstance(payload.get("documents"), dict):
                rows = [v for v in payload["documents"].values() if isinstance(v, dict)]
        def _unwrap_text(v: Any) -> str:
            if isinstance(v, dict):
                return str(v.get("cdata!") or v.get("text") or v.get("#text") or "")
            return "" if v is None else str(v)

        items: list[UnifiedItem] = []
        seen_urls: set[str] = set()
        page_host = (urlparse(page_url).hostname or "").lower()
        for row in rows:
            title = strip_html(
                _unwrap_text(
                    row.get("TITLE")
                    or row.get("title")
                    or row.get("display_title")
                    or row.get("docTitle")
                    or row.get("docSubtitle")
                    or row.get("name")
                )
            )
            href = str(
                row.get("URL")
                or row.get("url")
                or row.get("link")
                or row.get("titleLink")
                or ""
            ).strip()
            if not href and row.get("docId") and page_host.endswith("nfra.gov.cn"):
                item_id = row.get("itemId") or "915"
                href = f"/cn/view/pages/ItemDetail.html?docId={row['docId']}&itemId={item_id}"
            if len(title) < 6 or not href:
                continue
            full_url = urljoin(page_url, href)
            if full_url in seen_urls or not full_url.startswith(("http://", "https://")):
                continue
            seen_urls.add(full_url)
            desc = strip_html(
                _unwrap_text(
                    row.get("SUB_TITLE")
                    or row.get("memo")
                    or row.get("summary")
                    or row.get("descr")
                    or row.get("docSummary")
                    or row.get("abstract")
                    or row.get("desc")
                    or row.get("content")
                )
            )
            if desc.lower() == "none":
                desc = ""
            if len(desc) > 1200:
                desc = desc[:1200]
            raw_date = (
                row.get("DOCRELPUBTIME")
                or row.get("PUBDATE")
                or row.get("publishedTimeStr")
                or row.get("publishDate")
                or row.get("pubDate")
                or row.get("publishTime")
                or row.get("publishedTime")
                or row.get("lnchdt")
                or row.get("date")
                or row.get("time")
            )
            pub = self._parse_date_token(str(raw_date or ""), now)
            raw_text = f"{title}\n{desc}".strip() if desc and desc != title else title
            items.append(
                UnifiedItem.create(
                    channel=self.channel,
                    actor_level=self.actor_level,
                    source_name=self.name,
                    published_at=pub,
                    collected_at=now,
                    url=full_url,
                    location_hint=self.location_hint,
                    raw_text=raw_text,
                )
            )
            if len(items) >= self.max_items:
                break
        return items

    def _parse_html_list(self, html_text: str, page_url: str, now: datetime) -> list[UnifiedItem]:
        items: list[UnifiedItem] = []
        seen_urls: set[str] = set()

        def _try_add(anchor_html: str, href: str, inner: str, context_text: str) -> None:
            href_clean = href.strip()
            if not href_clean or href_clean.startswith(("#", "javascript:", "mailto:")):
                return
            full_url = urljoin(page_url, href_clean)
            if full_url in seen_urls or not full_url.startswith(("http://", "https://")):
                return
            low_path = urlparse(full_url).path.lower()
            low_host = (urlparse(full_url).hostname or "").lower()
            is_numeric_article_index = bool(re.search(r"/\d{10,}/index\.(?:s?html?|htm)$", low_path))
            if low_host.endswith("beian.gov.cn") or (
                not is_numeric_article_index
                and low_path.endswith(("/", "/index.html", "/index.htm", "/index.shtml"))
            ):
                return
            tm = _ATTR_TITLE_RE.search(anchor_html)
            title = strip_html(tm.group(1) if tm else inner)
            title = re.sub(r"\s*20\d{2}[-/.]\d{1,2}(?:[-/.]\d{1,2})?\s*$", "", title).strip()
            if len(title) < 8 or title in _SKIP_TITLE_WORDS or "京公网安备" in title or "ICP备" in title:
                return
            pub = self._parse_date_token(context_text, now)
            seen_urls.add(full_url)
            items.append(
                UnifiedItem.create(
                    channel=self.channel,
                    actor_level=self.actor_level,
                    source_name=self.name,
                    published_at=pub,
                    collected_at=now,
                    url=full_url,
                    location_hint=self.location_hint,
                    raw_text=title,
                )
            )

        try:
            from bs4 import BeautifulSoup  # type: ignore[import-not-found]

            try:
                soup = BeautifulSoup(html_text, "lxml")
            except Exception:
                soup = BeautifulSoup(html_text, "html.parser")
        except ImportError:
            soup = None

        if soup is not None:
            for container in soup.find_all(["li", "tr", "dd", "article"]):
                if len(items) >= self.max_items:
                    break
                ctx_text = container.get_text(" ", strip=True)
                if not _INLINE_DATE_RE.search(ctx_text):
                    continue
                for a_tag in container.find_all("a", href=True):
                    href_val = str(a_tag.get("href") or "")
                    title_attr = str(a_tag.get("title") or "").strip()
                    import html as _html

                    anchor_html = f'<a title="{_html.escape(title_attr, quote=True)}">' if len(title_attr) >= 6 else "<a>"
                    _try_add(anchor_html, href_val, a_tag.get_text(" ", strip=True), ctx_text)
                    if len(items) >= self.max_items:
                        break
            if len(items) < 5:
                for a_tag in soup.find_all("a", href=True):
                    if len(items) >= self.max_items:
                        break
                    href_val = str(a_tag.get("href") or "")
                    title_attr = str(a_tag.get("title") or "").strip()
                    import html as _html

                    anchor_html = f'<a title="{_html.escape(title_attr, quote=True)}">' if len(title_attr) >= 6 else "<a>"
                    parent_ctx = a_tag.parent.get_text(" ", strip=True) if a_tag.parent else ""
                    _try_add(anchor_html, href_val, a_tag.get_text(" ", strip=True), parent_ctx)
            return items

        for blk in _LIST_BLOCK_RE.findall(html_text):
            if len(items) >= self.max_items:
                break
            if not _INLINE_DATE_RE.search(blk):
                continue
            for m in _ANCHOR_RE.finditer(blk):
                _try_add(m.group(0), m.group(1), m.group(2), blk)
                if len(items) >= self.max_items:
                    break

        if len(items) < 5:
            for m in _ANCHOR_RE.finditer(html_text):
                if len(items) >= self.max_items:
                    break
                win_start = max(0, m.start() - 120)
                win_end = min(len(html_text), m.end() + 160)
                window = html_text[win_start:win_end]
                _try_add(m.group(0), m.group(1), m.group(2), window)

        return items

    def fetch(self) -> list[UnifiedItem]:
        now = datetime.now(timezone.utc)
        resp = self._get()
        page_url = str(resp.url)
        ctype = (resp.headers.get("content-type") or "").lower()
        raw_bytes = resp.content
        decoded = resp.text
        if (
            "gbk" in ctype
            or "gb2312" in ctype
            or "gb18030" in ctype
            or "\ufffd" in decoded
            or re.search(rb"charset\s*=\s*['\"]?gb(?:k|2312|18030)", raw_bytes[:2048], re.IGNORECASE)
        ):
            decoded = raw_bytes.decode("gb18030", errors="replace")
        text = decoded.lstrip()
        if "json" in ctype or text.startswith(("[", "{")):
            try:
                return self._parse_json_list(json.loads(decoded), page_url, now)
            except Exception:
                pass
        return self._parse_html_list(decoded, page_url, now)
