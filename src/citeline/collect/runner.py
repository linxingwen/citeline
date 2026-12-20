"""Orchestration runner for 01_collect adapters -> ArchiveStore."""

from __future__ import annotations

from dataclasses import dataclass, field
import time
from typing import Optional

from citeline.collect.adapters import CollectorAdapter
from citeline.schema.models import UnifiedItem
from citeline.storage.archive import ArchiveStore, ImmutableArchiveError
from citeline.storage.snapshots import SnapshotStore


@dataclass
class CollectStats:
    """Summary counts from a collection run."""

    total_sources: int = 0
    ok_sources: int = 0
    fetched: int = 0
    saved: int = 0
    skipped_duplicates: int = 0
    snapshots_saved: int = 0
    snapshot_errors: int = 0
    errors: list[str] = field(default_factory=list)


class CollectRunner:
    """Runs configured CollectorAdapters and persists items into ArchiveStore (with optional anti-deletion snapshots)."""

    def __init__(
        self,
        store: ArchiveStore,
        *,
        snapshot_store: Optional[SnapshotStore] = None,
        save_snapshots: bool = False,
        snapshot_use_playwright: bool = True,
        retries: int = 1,
        retry_delay_s: float = 0.5,
    ) -> None:
        self.store = store
        self.snapshot_store = snapshot_store or (SnapshotStore(store.root_dir) if save_snapshots else None)
        self.save_snapshots = save_snapshots
        self.snapshot_use_playwright = snapshot_use_playwright
        self.retries = max(0, retries)
        self.retry_delay_s = max(0.0, retry_delay_s)

    def run(self, adapters: list[CollectorAdapter]) -> CollectStats:
        stats = CollectStats(total_sources=len(adapters))
        newly_saved: list[UnifiedItem] = []
        for adapter in adapters:
            items: list[UnifiedItem] | None = None
            last_exc: Optional[Exception] = None
            for attempt in range(self.retries + 1):
                try:
                    items = adapter.fetch()
                    last_exc = None
                    break
                except Exception as exc:  # noqa: BLE001 - isolate failing source adapter
                    last_exc = exc
                    if attempt < self.retries and self.retry_delay_s > 0:
                        time.sleep(self.retry_delay_s)
            if last_exc is not None or items is None:
                stats.errors.append(f"{adapter.name}: {last_exc}")
                continue
            stats.ok_sources += 1
            stats.fetched += len(items)
            for item in items:
                try:
                    saved = self.store.save(item)
                except ImmutableArchiveError:
                    # Preserve append-only immutability when upstream edits an already-archived article
                    stats.skipped_duplicates += 1
                    continue
                if saved:
                    stats.saved += 1
                    newly_saved.append(item)
                else:
                    stats.skipped_duplicates += 1
        if self.save_snapshots and self.snapshot_store is not None and newly_saved:
            snap_res = self.snapshot_store.capture_batch(
                newly_saved,
                use_playwright=self.snapshot_use_playwright,
            )
            stats.snapshots_saved = int(snap_res.get("saved", 0))
            stats.snapshot_errors = int(snap_res.get("failed", 0))
        return stats
