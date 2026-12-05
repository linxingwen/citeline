"""Orchestration runner for 01_collect adapters -> ArchiveStore."""

from __future__ import annotations

from dataclasses import dataclass, field

from citeline.collect.adapters import CollectorAdapter
from citeline.storage.archive import ArchiveStore


@dataclass
class CollectStats:
    """Summary counts from a collection run."""

    fetched: int = 0
    saved: int = 0
    skipped_duplicates: int = 0
    errors: list[str] = field(default_factory=list)


class CollectRunner:
    """Runs configured CollectorAdapters and persists items into ArchiveStore."""

    def __init__(self, store: ArchiveStore) -> None:
        self.store = store

    def run(self, adapters: list[CollectorAdapter]) -> CollectStats:
        stats = CollectStats()
        for adapter in adapters:
            try:
                items = adapter.fetch()
            except Exception as exc:  # noqa: BLE001 - isolate failing source adapter
                stats.errors.append(f"{adapter.name}: {exc}")
                continue
            stats.fetched += len(items)
            for item in items:
                if self.store.save(item):
                    stats.saved += 1
                else:
                    stats.skipped_duplicates += 1
        return stats
