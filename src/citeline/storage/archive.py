"""Append-only local archive store for UnifiedItem records."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Optional

from citeline.schema.models import UnifiedItem


class ImmutableArchiveError(RuntimeError):
    """Raised when attempting to overwrite an existing item_id with different content."""


class ArchiveStore:
    """Append-only JSON file store keyed by item_id."""

    def __init__(self, root_dir: Path | str) -> None:
        self.root_dir = Path(root_dir)
        self.items_dir = self.root_dir / "items"
        self.items_dir.mkdir(parents=True, exist_ok=True)

    def _item_path(self, item_id: str) -> Path:
        safe_id = Path(item_id).name
        if safe_id != item_id or not safe_id:
            raise ValueError(f"Invalid item_id: {item_id!r}")
        return self.items_dir / f"{safe_id}.json"

    def exists(self, item_id: str) -> bool:
        return self._item_path(item_id).exists()

    def save(self, item: UnifiedItem) -> bool:
        """Persist item if new; return True if written, False if identical item already exists."""
        path = self._item_path(item.item_id)
        serialized = item.model_dump_json(indent=2)
        if path.exists():
            existing_raw = path.read_text(encoding="utf-8")
            existing_item = UnifiedItem.model_validate_json(existing_raw)
            # Re-collecting the exact same source content at a later collected_at is idempotent.
            if existing_item.model_copy(update={"collected_at": item.collected_at}) == item:
                return False
            raise ImmutableArchiveError(
                f"Refusing to mutate existing archived item {item.item_id}"
            )
        path.write_text(serialized, encoding="utf-8")
        return True

    def get(self, item_id: str) -> Optional[UnifiedItem]:
        """Load an archived item by item_id, or return None if missing."""
        path = self._item_path(item_id)
        if not path.exists():
            return None
        return UnifiedItem.model_validate_json(path.read_text(encoding="utf-8"))

    def list_all(self) -> list[UnifiedItem]:
        """Return all archived items sorted by published_at ascending."""
        items: list[UnifiedItem] = []
        for file_path in sorted(self.items_dir.glob("*.json")):
            items.append(UnifiedItem.model_validate_json(file_path.read_text(encoding="utf-8")))
        items.sort(key=lambda x: x.published_at)
        return items
