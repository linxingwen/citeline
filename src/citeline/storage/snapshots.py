"""Anti-deletion local webpage snapshot store (MHTML via Playwright CDP, with raw HTML fallback)."""

from __future__ import annotations

import hashlib
import html as html_mod
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal, Optional

import httpx
from pydantic import BaseModel, Field

from citeline.schema.models import UnifiedItem

_PAYWALL_RE = re.compile(
    r"(订阅后继续阅读|本文共计\s*\d+\s*字|开通.{0,8}会员|登录.{0,8}继续阅读|付费阅读|仅限会员|订阅财新|加入会员)"
)
_HTML_TITLE_RE = re.compile(r"<title[^>]*>(.*?)</title>", re.IGNORECASE | re.DOTALL)


def detect_paywall_text(text: str) -> bool:
    """Return True if page body or HTML contains common paywall/subscription gate prompts."""
    return bool(_PAYWALL_RE.search(text or ""))


def _decode_html_bytes(raw: bytes) -> str:
    """Decode HTML bytes cleanly, handling legacy GBK/GB18030 Chinese government/news pages."""
    sample_ascii = raw[:4096].decode("ascii", errors="ignore").lower()
    if any(enc in sample_ascii for enc in ("charset=gb2312", "charset=gbk", "charset=gb18030", 'charset="gb')):
        return raw.decode("gb18030", errors="replace")
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        return raw.decode("gb18030", errors="replace")


def _extract_html_title(html_text: str) -> str:
    m = _HTML_TITLE_RE.search(html_text or "")
    if not m:
        return ""
    title = html_mod.unescape(re.sub(r"\s+", " ", m.group(1))).strip()
    return title[:180]


class SnapshotRecord(BaseModel):
    """Sidecar metadata for an archived webpage snapshot stored alongside ArchiveStore."""

    item_id: str = Field(..., min_length=16)
    url: str = Field(..., min_length=1)
    final_url: str = ""
    page_title: str = ""
    captured_at: datetime
    format: Literal["mhtml", "html"]
    snapshot_file: str
    sha256: str
    http_status: Optional[int] = None
    paywalled: bool = False


class SnapshotStore:
    """Manages immutable-friendly webpage snapshots under `<root_dir>/snapshots/`."""

    def __init__(self, root_dir: Path | str) -> None:
        self.root_dir = Path(root_dir)
        self.snapshots_dir = self.root_dir / "snapshots"
        self.snapshots_dir.mkdir(parents=True, exist_ok=True)

    def _safe_id(self, item_id: str) -> str:
        safe = Path(item_id).name
        if safe != item_id or not safe:
            raise ValueError(f"Invalid item_id: {item_id!r}")
        return safe

    def _meta_path(self, item_id: str) -> Path:
        return self.snapshots_dir / f"{self._safe_id(item_id)}.meta.json"

    def get_snapshot(self, item_id: str) -> Optional[SnapshotRecord]:
        """Load SnapshotRecord for item_id if its snapshot file exists on disk."""
        meta_path = self._meta_path(item_id)
        if not meta_path.is_file():
            return None
        try:
            rec = SnapshotRecord.model_validate_json(meta_path.read_text(encoding="utf-8"))
        except Exception:
            return None
        if not (self.snapshots_dir / rec.snapshot_file).is_file():
            return None
        return rec

    def snapshot_path(self, item_id: str) -> Optional[Path]:
        """Return absolute path to the saved .mhtml or .html snapshot if present."""
        rec = self.get_snapshot(item_id)
        if rec is None:
            return None
        p = self.snapshots_dir / rec.snapshot_file
        return p if p.is_file() else None

    def resolve_snapshot_uri(self, item_id: str) -> Optional[str]:
        """Return a `file:///` URI pointing to the saved snapshot, suitable for Playwright navigation."""
        p = self.snapshot_path(item_id)
        return p.resolve().as_uri() if p is not None else None

    def save_bytes(
        self,
        *,
        item_id: str,
        url: str,
        payload: bytes,
        fmt: Literal["mhtml", "html"],
        final_url: str = "",
        page_title: str = "",
        http_status: Optional[int] = None,
        paywalled: bool = False,
        captured_at: Optional[datetime] = None,
    ) -> SnapshotRecord:
        """Persist raw snapshot bytes and write sidecar `.meta.json` with SHA-256 digest."""
        safe = self._safe_id(item_id)
        filename = f"{safe}.{fmt}"
        snap_path = self.snapshots_dir / filename
        snap_path.write_bytes(payload)
        digest = hashlib.sha256(payload).hexdigest()
        rec = SnapshotRecord(
            item_id=safe,
            url=url,
            final_url=final_url or url,
            page_title=page_title.strip()[:180],
            captured_at=captured_at or datetime.now(timezone.utc),
            format=fmt,
            snapshot_file=filename,
            sha256=digest,
            http_status=http_status,
            paywalled=paywalled,
        )
        self._meta_path(safe).write_text(rec.model_dump_json(indent=2), encoding="utf-8")
        return rec

    def _capture_via_httpx(self, item: UnifiedItem, *, timeout_s: float = 15.0) -> Optional[SnapshotRecord]:
        from citeline.shared.url_safety import get_with_safe_redirects

        try:
            with httpx.Client(
                timeout=timeout_s,
                follow_redirects=False,
                headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) Citeline/1.0"},
            ) as client:
                resp = get_with_safe_redirects(client, item.url)
            if resp.status_code >= 400 or not resp.content:
                return None
            text_sample = _decode_html_bytes(resp.content)[:40000]
            return self.save_bytes(
                item_id=item.item_id,
                url=item.url,
                payload=resp.content,
                fmt="html",
                final_url=str(resp.url),
                page_title=_extract_html_title(text_sample),
                http_status=resp.status_code,
                paywalled=detect_paywall_text(text_sample) or detect_paywall_text(item.raw_text),
            )
        except Exception:
            return None

    def _capture_on_page(
        self,
        page: Any,
        cdp: Any,
        item: UnifiedItem,
        *,
        timeout_ms: int = 15000,
    ) -> Optional[SnapshotRecord]:
        try:
            resp = page.goto(item.url, wait_until="domcontentloaded", timeout=timeout_ms)
            page.wait_for_timeout(1200)
            status = resp.status if resp is not None else None
            if status is not None and status >= 400:
                return None
            title = ""
            body_text = ""
            try:
                title = (page.title() or "").strip()
                body_text = (page.inner_text("body") or "")[:30000]
            except Exception:
                pass
            paywalled = detect_paywall_text(body_text) or detect_paywall_text(item.raw_text)
            final_url = page.url or item.url
            try:
                snap = cdp.send("Page.captureSnapshot", {"format": "mhtml"})
                mhtml_data = (snap or {}).get("data", "")
                if mhtml_data and len(mhtml_data) >= 256:
                    return self.save_bytes(
                        item_id=item.item_id,
                        url=item.url,
                        payload=mhtml_data.encode("utf-8"),
                        fmt="mhtml",
                        final_url=final_url,
                        page_title=title,
                        http_status=status,
                        paywalled=paywalled,
                    )
            except Exception:
                pass
            html_content = page.content()
            if html_content:
                return self.save_bytes(
                    item_id=item.item_id,
                    url=item.url,
                    payload=html_content.encode("utf-8"),
                    fmt="html",
                    final_url=final_url,
                    page_title=title or _extract_html_title(html_content),
                    http_status=status,
                    paywalled=paywalled,
                )
        except Exception:
            return None
        return None

    def save_snapshot_for_item(
        self,
        item: UnifiedItem,
        *,
        use_playwright: bool = True,
        timeout_ms: int = 15000,
        force: bool = False,
    ) -> Optional[SnapshotRecord]:
        """Capture and save a local snapshot for a single UnifiedItem (idempotent unless force=True)."""
        if not item.url or not item.url.startswith("http"):
            return None
        from citeline.shared.url_safety import UnsafeURLError, validate_public_http_url

        try:
            validate_public_http_url(item.url)
        except UnsafeURLError:
            return None
        if not force:
            existing = self.get_snapshot(item.item_id)
            if existing is not None:
                return existing
        if use_playwright:
            try:
                from playwright.sync_api import sync_playwright

                with sync_playwright() as pw:
                    browser = pw.chromium.launch(channel="msedge", headless=True)
                    ctx = None
                    try:
                        ctx = browser.new_context(viewport={"width": 1280, "height": 900})
                        page = ctx.new_page()
                        cdp = ctx.new_cdp_session(page)
                        rec = self._capture_on_page(page, cdp, item, timeout_ms=timeout_ms)
                        if rec is not None:
                            return rec
                    finally:
                        if ctx is not None:
                            try:
                                ctx.close()
                            except Exception:
                                pass
                        try:
                            browser.close()
                        except Exception:
                            pass
            except Exception:
                pass
        return self._capture_via_httpx(item, timeout_s=max(5.0, timeout_ms / 1000.0))

    def capture_batch(
        self,
        items: list[UnifiedItem],
        *,
        use_playwright: bool = True,
        timeout_ms: int = 15000,
        force: bool = False,
    ) -> dict[str, Any]:
        """Archive snapshots for a list of UnifiedItems using one shared browser session."""
        saved = 0
        skipped = 0
        failed = 0
        paywalled_count = 0
        pending: list[UnifiedItem] = []

        from citeline.shared.url_safety import UnsafeURLError, validate_public_http_url

        for item in items:
            if not item.url or not item.url.startswith("http"):
                skipped += 1
                continue
            try:
                validate_public_http_url(item.url)
            except UnsafeURLError:
                skipped += 1
                continue
            if not force and self.get_snapshot(item.item_id) is not None:
                skipped += 1
                continue
            pending.append(item)

        if not pending:
            return {"saved": 0, "skipped": skipped, "failed": 0, "paywalled": 0}

        if use_playwright:
            try:
                from playwright.sync_api import sync_playwright

                with sync_playwright() as pw:
                    browser = pw.chromium.launch(channel="msedge", headless=True)
                    ctx = browser.new_context(viewport={"width": 1280, "height": 900})
                    page = ctx.new_page()
                    cdp = ctx.new_cdp_session(page)
                    for item in pending:
                        rec = self._capture_on_page(page, cdp, item, timeout_ms=timeout_ms)
                        if rec is None:
                            rec = self._capture_via_httpx(item, timeout_s=max(5.0, timeout_ms / 1000.0))
                        if rec is not None:
                            saved += 1
                            if rec.paywalled:
                                paywalled_count += 1
                        else:
                            failed += 1
                    browser.close()
                    return {
                        "saved": saved,
                        "skipped": skipped,
                        "failed": failed,
                        "paywalled": paywalled_count,
                    }
            except Exception:
                pass

        for item in pending:
            rec = self._capture_via_httpx(item, timeout_s=max(5.0, timeout_ms / 1000.0))
            if rec is not None:
                saved += 1
                if rec.paywalled:
                    paywalled_count += 1
            else:
                failed += 1
        return {"saved": saved, "skipped": skipped, "failed": failed, "paywalled": paywalled_count}
