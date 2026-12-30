"""Health probe utility for verifying 01_collect source routes against live local services."""

from __future__ import annotations

import json
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

import httpx

DEFAULT_HEALTH_STATE_FILENAME = "source_health.json"
DEGRADE_AFTER_CONSECUTIVE_FAILURES = 3


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def resolve_source_health_path(data_dir: Path | str | None = None) -> Path:
    """Return path to the persisted source health state JSON file."""
    base = Path(data_dir) if data_dir is not None else Path("data")
    return base / DEFAULT_HEALTH_STATE_FILENAME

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


def update_source_health_state(
    results: list[SourceProbeResult] | list[dict[str, Any]],
    *,
    state_path: Path,
    degrade_threshold: int = DEGRADE_AFTER_CONSECUTIVE_FAILURES,
    available_sources: list[SourceConfig] | None = None,
) -> dict[str, Any]:
    """Persist per-source probe results, track consecutive failures, and flag degraded sources.

    For degraded sources, records healthy same-channel alternatives as `suggested_alternatives`.
    """
    now = _utc_now_iso()
    state: dict[str, Any] = {"updated_at": now, "degrade_threshold": int(degrade_threshold), "sources": {}}
    if state_path.is_file():
        try:
            loaded = json.loads(state_path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict) and isinstance(loaded.get("sources"), dict):
                state["sources"] = loaded["sources"]
        except Exception:
            pass

    sources_map: dict[str, dict[str, Any]] = state["sources"]
    for raw in results:
        row = raw.to_dict() if isinstance(raw, SourceProbeResult) else dict(raw)
        name = str(row.get("name") or "").strip()
        if not name:
            continue
        ok = bool(row.get("ok"))
        prev = sources_map.get(name) if isinstance(sources_map.get(name), dict) else {}
        consec_fail = 0 if ok else int(prev.get("consecutive_failures", 0) or 0) + 1
        degraded = (not ok) and consec_fail >= int(degrade_threshold)
        entry: dict[str, Any] = {
            "name": name,
            "adapter": str(row.get("adapter") or prev.get("adapter") or ""),
            "channel": str(row.get("channel") or prev.get("channel") or ""),
            "enabled": bool(row.get("enabled", prev.get("enabled", True))),
            "ok": ok,
            "consecutive_failures": consec_fail,
            "degraded": degraded,
            "last_item_count": int(row.get("item_count", 0) or 0),
            "last_elapsed_ms": int(row.get("elapsed_ms", 0) or 0),
            "last_error": "" if ok else str(row.get("error") or "")[:180],
            "last_ok_at": now if ok else str(prev.get("last_ok_at") or ""),
            "last_fail_at": str(prev.get("last_fail_at") or "") if ok else now,
            "updated_at": now,
            "suggested_alternatives": [],
        }
        sources_map[name] = entry

    # Build healthy same-channel alternatives lookup
    healthy_by_channel: dict[str, list[str]] = {}
    for s_name, s_entry in sources_map.items():
        ch = str(s_entry.get("channel") or "")
        if ch and s_entry.get("enabled", True) and not s_entry.get("degraded") and s_entry.get("ok"):
            healthy_by_channel.setdefault(ch, []).append(s_name)
    if available_sources:
        for cfg_src in available_sources:
            if not cfg_src.enabled:
                continue
            ch = cfg_src.channel.value
            existing = sources_map.get(cfg_src.name)
            if existing is not None and existing.get("degraded"):
                continue
            if cfg_src.name not in healthy_by_channel.setdefault(ch, []):
                healthy_by_channel[ch].append(cfg_src.name)

    for s_name, s_entry in sources_map.items():
        if s_entry.get("degraded"):
            ch = str(s_entry.get("channel") or "")
            alts = [a for a in sorted(healthy_by_channel.get(ch, [])) if a != s_name][:3]
            s_entry["suggested_alternatives"] = alts
        else:
            s_entry["suggested_alternatives"] = []

    state["updated_at"] = now
    state["degrade_threshold"] = int(degrade_threshold)
    state_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = state_path.with_suffix(".tmp")
    tmp_path.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp_path.replace(state_path)
    return state


def summarize_source_health(
    state_path: Path,
    *,
    max_degraded_display: int = 5,
) -> dict[str, Any]:
    """Read-only lightweight summary of persisted source health state for collect startup."""
    if not state_path.is_file():
        return {
            "exists": False,
            "total": 0,
            "healthy": 0,
            "warning": 0,
            "degraded": 0,
            "degraded_sources": [],
            "summary_line": "",
        }
    try:
        data = json.loads(state_path.read_text(encoding="utf-8"))
        sources_map = data.get("sources") if isinstance(data, dict) else {}
        if not isinstance(sources_map, dict):
            sources_map = {}
    except Exception:
        return {
            "exists": True,
            "total": 0,
            "healthy": 0,
            "warning": 0,
            "degraded": 0,
            "degraded_sources": [],
            "summary_line": "[source-health] 状态文件读取失败，跳过摘要",
        }

    total = len(sources_map)
    degraded_list: list[dict[str, Any]] = []
    healthy = 0
    warning = 0
    for name, entry in sources_map.items():
        if not isinstance(entry, dict):
            continue
        if entry.get("degraded"):
            degraded_list.append(
                {
                    "name": str(entry.get("name") or name),
                    "channel": str(entry.get("channel") or ""),
                    "consecutive_failures": int(entry.get("consecutive_failures", 0) or 0),
                    "last_error": str(entry.get("last_error") or ""),
                    "suggested_alternatives": list(entry.get("suggested_alternatives") or []),
                }
            )
        elif int(entry.get("consecutive_failures", 0) or 0) > 0:
            warning += 1
        else:
            healthy += 1

    degraded_list.sort(key=lambda x: (-x["consecutive_failures"], x["name"]))
    parts = [f"信源健康摘要: {healthy}/{total} 正常"]
    if warning:
        parts.append(f"{warning} 告警")
    if degraded_list:
        parts.append(f"{len(degraded_list)} 已降级")
        desc_items: list[str] = []
        for item in degraded_list[:max_degraded_display]:
            alt_str = f"→替代:{'/'.join(item['suggested_alternatives'])}" if item["suggested_alternatives"] else "→无同频道替代源"
            desc_items.append(f"{item['name']}(连败{item['consecutive_failures']}次{alt_str})")
        line = "，".join(parts) + " | " + "; ".join(desc_items)
    else:
        line = "，".join(parts)
    return {
        "exists": True,
        "updated_at": str(data.get("updated_at") or ""),
        "total": total,
        "healthy": healthy,
        "warning": warning,
        "degraded": len(degraded_list),
        "degraded_sources": degraded_list,
        "summary_line": line,
    }


def probe_sources_config(
    config_path: Path | str,
    cfg: CitelineConfig,
    *,
    include_disabled: bool = False,
    client: Optional[httpx.Client] = None,
    max_workers: int = 8,
    health_state_path: Optional[Path] = None,
    degrade_threshold: int = DEGRADE_AFTER_CONSECUTIVE_FAILURES,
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
        results = [r for r in ordered if r is not None]
    else:
        results = [_probe_one(src) for src in active_sources]

    if health_state_path is not None:
        update_source_health_state(
            results,
            state_path=health_state_path,
            degrade_threshold=degrade_threshold,
            available_sources=sources,
        )
    return results
