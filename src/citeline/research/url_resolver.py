"""Batch article-level redirect URL resolver for Citeline research & fact_gate compliance.

Converts temporary search-grounding redirect links (e.g.
`https://vertexaisearch.cloud.google.com/grounding-api-redirect/...`) into permanent,
direct article URLs by reading HTTP 3xx `Location` headers without downloading page bodies.
"""
from __future__ import annotations

import json
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Callable


class _NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _build_opener(proxy: str | None = None) -> urllib.request.OpenerDirector:
    handlers: list[Any] = [_NoRedirectHandler()]
    if proxy:
        handlers.insert(0, urllib.request.ProxyHandler({"http": proxy, "https": proxy}))
    return urllib.request.build_opener(*handlers)


def is_redirect_wrapper_url(url: str) -> bool:
    """Return True if a URL is a known temporary search/grounding redirect wrapper."""
    low = (url or "").strip().lower()
    return (
        "vertexaisearch.cloud.google.com/grounding-api-redirect/" in low
        or "news.google.com/rss/articles/" in low
        or "google.com/url?" in low
    )


def resolve_redirect_url(
    url: str,
    *,
    proxy: str | None = None,
    timeout: float = 10.0,
    max_hops: int = 5,
    opener: Any | None = None,
) -> dict[str, Any]:
    """Follow HTTP 3xx Location headers up to `max_hops` without downloading full HTML."""
    current = (url or "").strip()
    if not current:
        return {"original_url": url, "resolved_url": "", "status": "empty", "hops": 0}

    op = opener or _build_opener(proxy=proxy)
    hops = 0
    last_code: int | None = None

    for _ in range(max_hops):
        req = urllib.request.Request(
            current,
            headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) Citeline/1.0"},
        )
        try:
            resp = op.open(req, timeout=timeout)
            try:
                last_code = getattr(resp, "status", None) or getattr(resp, "code", 200)
            finally:
                resp.close()
            return {
                "original_url": url,
                "resolved_url": current,
                "status": "resolved" if hops > 0 else "direct",
                "http_code": last_code,
                "hops": hops,
            }
        except urllib.error.HTTPError as exc:
            last_code = exc.code
            loc = exc.headers.get("Location") if exc.headers else None
            if exc.code in (301, 302, 303, 307, 308) and loc:
                current = urllib.parse.urljoin(current, loc.strip())
                hops += 1
                continue
            return {
                "original_url": url,
                "resolved_url": current,
                "status": "resolved" if hops > 0 else "http_error",
                "http_code": exc.code,
                "hops": hops,
                "error": str(exc),
            }
        except Exception as exc:
            return {
                "original_url": url,
                "resolved_url": current,
                "status": "error",
                "http_code": last_code,
                "hops": hops,
                "error": str(exc),
            }

    return {
        "original_url": url,
        "resolved_url": current,
        "status": "max_hops",
        "http_code": last_code,
        "hops": hops,
    }


def resolve_urls_batch(
    urls: dict[str, str] | list[str],
    *,
    proxy: str | None = None,
    timeout: float = 10.0,
    max_hops: int = 5,
    max_workers: int = 8,
    resolver: Callable[[str], dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """Resolve a mapping `{key: url}` or list of URLs concurrently."""
    pairs = list(urls.items()) if isinstance(urls, dict) else [(f"url_{i + 1}", u) for i, u in enumerate(urls)]
    if not pairs:
        return []

    fn = resolver or (lambda u: resolve_redirect_url(u, proxy=proxy, timeout=timeout, max_hops=max_hops))

    def _run(item: tuple[str, str]) -> dict[str, Any]:
        k, u = item
        res = fn(u)
        return {"key": k, **res}

    with ThreadPoolExecutor(max_workers=min(max_workers, len(pairs))) as pool:
        return list(pool.map(_run, pairs))


def resolve_urls_in_json(
    in_path: Path,
    out_path: Path | None = None,
    *,
    proxy: str | None = None,
    timeout: float = 10.0,
    only_wrappers: bool = True,
    resolver: Callable[[str], dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Scan a JSON file (e.g. `verified_facts.json` or `{key: url}` dict) and replace redirect URLs."""
    data = json.loads(in_path.read_text(encoding="utf-8-sig"))
    found: set[str] = set()

    def _collect(obj: Any) -> None:
        if isinstance(obj, str) and obj.startswith(("http://", "https://")):
            if not only_wrappers or is_redirect_wrapper_url(obj):
                found.add(obj)
        elif isinstance(obj, list):
            for x in obj:
                _collect(x)
        elif isinstance(obj, dict):
            for v in obj.values():
                _collect(v)

    _collect(data)
    results = resolve_urls_batch(sorted(found), proxy=proxy, timeout=timeout, resolver=resolver)
    mapping = {
        r["original_url"]: r["resolved_url"]
        for r in results
        if r.get("resolved_url") and r["resolved_url"] != r["original_url"]
    }

    def _replace(obj: Any) -> Any:
        if isinstance(obj, str):
            return mapping.get(obj, obj)
        if isinstance(obj, list):
            return [_replace(x) for x in obj]
        if isinstance(obj, dict):
            return {k: _replace(v) for k, v in obj.items()}
        return obj

    updated = _replace(data)
    if out_path is not None:
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(json.dumps(updated, ensure_ascii=False, indent=2), encoding="utf-8")

    return {
        "ok": True,
        "scanned_urls": len(found),
        "resolved_count": len(mapping),
        "out_path": str(out_path) if out_path else None,
        "results": results,
    }
