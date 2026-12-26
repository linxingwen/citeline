"""Health probe utility for verifying 01_collect source routes against live local services."""

from __future__ import annotations

import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Optional

import httpx

from citeline.collect.http_adapters import (
    DailyHotApiAdapter,
    DirectListAdapter,
    RssHubAdapter,
    WeweRssAdapter,
)
from citeline.config import CitelineConfig, SourceConfig, load_sources_config


@dataclass
class SourceProbeResult:
    """Result of probing a single configured 01_collect source."""

    name: str
    adapter: str
    channel: str
    actor_level: str
    url: str
    enabled: bool
    ok: bool
    item_count: int
    elapsed_ms: int
    error: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "adapter": self.adapter,
            "channel": self.channel,
            "actor_level": self.actor_level,
            "url": self.url,
            "enabled": self.enabled,
            "ok": self.ok,
            "item_count": self.item_count,
            "elapsed_ms": self.elapsed_ms,
            "error": self.error,
        }


def _build_single_adapter(
    src: SourceConfig,
    cfg: CitelineConfig,
    *,
    client: Optional[httpx.Client] = None,
) -> tuple[Any, str]:
    if src.adapter == "dailyhot":
        base = (src.base_url or cfg.dailyhot_url).rstrip("/")
        ad = DailyHotApiAdapter(
            name=src.name,
            base_url=base,
            endpoint=src.endpoint,
            channel=src.channel,
            actor_level=src.actor_level,
            location_hint=src.location_hint,
            client=client,
        )
    elif src.adapter == "wewe_rss":
        base = (src.base_url or cfg.wewerss_url).rstrip("/")
        ad = WeweRssAdapter(
            name=src.name,
            base_url=base,
            endpoint=src.endpoint,
            actor_level=src.actor_level,
            location_hint=src.location_hint,
            client=client,
        )
    elif src.adapter == "html_list":
        base = (src.base_url or "").rstrip("/")
        ad = DirectListAdapter(
            name=src.name,
            base_url=base,
            endpoint=src.endpoint,
            channel=src.channel,
            actor_level=src.actor_level,
            location_hint=src.location_hint,
            client=client,
        )
    else:
        base = (src.base_url or cfg.rsshub_url).rstrip("/")
        ad = RssHubAdapter(
            name=src.name,
            base_url=base,
            endpoint=src.endpoint,
            channel=src.channel,
            actor_level=src.actor_level,
            location_hint=src.location_hint,
            client=client,
        )
    ep = src.endpoint if src.endpoint.startswith("/") else f"/{src.endpoint}"
    return ad, f"{base}{ep}"


def probe_sources_config(
    config_path: Path | str,
    cfg: CitelineConfig,
    *,
    include_disabled: bool = False,
    client: Optional[httpx.Client] = None,
    max_workers: int = 8,
) -> list[SourceProbeResult]:
    """Probe each configured source route and return reachability + parsed item count."""
    sources = load_sources_config(config_path)
    active_sources = [s for s in sources if include_disabled or s.enabled]

    def _probe_one(src: SourceConfig) -> SourceProbeResult:
        adapter, full_url = _build_single_adapter(src, cfg, client=client)
        t0 = time.monotonic()
        try:
            items = adapter.fetch()
            elapsed = int(round((time.monotonic() - t0) * 1000))
            return SourceProbeResult(
                name=src.name,
                adapter=src.adapter,
                channel=src.channel.value,
                actor_level=src.actor_level.value,
                url=full_url,
                enabled=src.enabled,
                ok=len(items) > 0,
                item_count=len(items),
                elapsed_ms=elapsed,
                error="" if items else "empty feed (0 items)",
            )
        except Exception as exc:  # noqa: BLE001
            elapsed = int(round((time.monotonic() - t0) * 1000))
            return SourceProbeResult(
                name=src.name,
                adapter=src.adapter,
                channel=src.channel.value,
                actor_level=src.actor_level.value,
                url=full_url,
                enabled=src.enabled,
                ok=False,
                item_count=0,
                elapsed_ms=elapsed,
                error=str(exc)[:180],
            )

    if client is None and max_workers > 1 and len(active_sources) > 1:
        ordered: list[Optional[SourceProbeResult]] = [None] * len(active_sources)
        with ThreadPoolExecutor(max_workers=min(max_workers, len(active_sources))) as pool:
            fut_map = {pool.submit(_probe_one, src): idx for idx, src in enumerate(active_sources)}
            for fut in as_completed(fut_map):
                ordered[fut_map[fut]] = fut.result()
        return [r for r in ordered if r is not None]

    return [_probe_one(src) for src in active_sources]
