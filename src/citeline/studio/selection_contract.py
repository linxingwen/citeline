"""Versioned JSON selection export contract between Citeline Studio and conversational Agents.

Solidifies ``<episode_dir>/selected_topics.json`` so web-selected topics can be consumed
deterministically by downstream drafting & verification workflows while preserving 100%
backward compatibility with existing Studio API payloads (``topics`` + ``confirmed_at``).
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

from pydantic import BaseModel, Field

SELECTION_CONTRACT_FILENAME = "selected_topics.json"
SELECTION_CONTRACT_VERSION = "1.0"
PROTECTED_READONLY_EPISODES: frozenset[str] = frozenset(
    {"yinxian7", "ep01_consumption_tax"}
)


class StudioSelectedItem(BaseModel):
    """One user-selected topic item exported from Studio."""

    order: int
    title: str
    keyword: str = ""
    urls: list[str] = Field(default_factory=list)
    sources: list[str] = Field(default_factory=list)
    topic_bucket: str = ""
    score: Any = None
    note: str = ""
    summary: str = ""
    compliance_warning: str = ""
    history_match: Any = None


class StudioSelectionContract(BaseModel):
    """Standardized Studio -> Agent topic selection handoff JSON contract."""

    schema_version: str = SELECTION_CONTRACT_VERSION
    episode_id: str
    title: str = ""
    track: str = "reference"
    archive_dir: str = ""
    exported_at: str = ""
    confirmed_at: str = ""
    count: int = 0
    note: str = ""
    handoff_command: str = ""
    selected_items: list[StudioSelectedItem] = Field(default_factory=list)
    topics: list[dict[str, Any]] = Field(default_factory=list)


def normalize_selected_items(raw_items: list[dict[str, Any]]) -> list[StudioSelectedItem]:
    """Clean and 1-index raw topic dictionaries from Studio UI or legacy payloads."""
    cleaned: list[StudioSelectedItem] = []
    for item in raw_items:
        if not isinstance(item, dict):
            continue
        title = str(item.get("title") or "").strip()
        if not title:
            continue
        cleaned.append(
            StudioSelectedItem(
                order=len(cleaned) + 1,
                title=title,
                keyword=str(item.get("keyword") or "").strip(),
                urls=[str(u).strip() for u in (item.get("urls") or []) if str(u).strip()],
                sources=[str(s).strip() for s in (item.get("sources") or []) if str(s).strip()],
                topic_bucket=str(item.get("topic_bucket") or "").strip(),
                score=item.get("score"),
                note=str(item.get("note") or "").strip(),
                summary=str(item.get("summary") or "").strip(),
                compliance_warning=str(item.get("compliance_warning") or "").strip(),
                history_match=item.get("history_match"),
            )
        )
    return cleaned


def write_selection_contract(
    ep_dir: Path,
    *,
    episode_id: str,
    title: str = "",
    track: str = "reference",
    archive_dir: str = "",
    raw_items: list[dict[str, Any]],
    note: str = "",
) -> tuple[Path, StudioSelectionContract]:
    """Validate, serialize, and persist ``selected_topics.json`` inside ``ep_dir``."""
    items = normalize_selected_items(raw_items)
    if not items:
        raise ValueError("请至少勾选 1 条选题后再保存。")
    now_iso = datetime.now(timezone.utc).isoformat()
    handoff_command = f"{episode_id} 选好了，共 {len(items)} 条"
    topics_dicts = [it.model_dump() for it in items]
    contract = StudioSelectionContract(
        schema_version=SELECTION_CONTRACT_VERSION,
        episode_id=episode_id,
        title=title or episode_id,
        track=track or "reference",
        archive_dir=archive_dir,
        exported_at=now_iso,
        confirmed_at=now_iso,
        count=len(items),
        note=(note or "").strip(),
        handoff_command=handoff_command,
        selected_items=items,
        topics=topics_dicts,
    )
    out_path = ep_dir / SELECTION_CONTRACT_FILENAME
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(
        json.dumps(contract.model_dump(), ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    return out_path, contract


def read_selection_contract(ep_dir: Path, *, fallback_episode_id: str = "") -> Optional[StudioSelectionContract]:
    """Read ``selected_topics.json`` (supports both v1.0 ``selected_items`` and legacy ``topics`` files)."""
    path = ep_dir / SELECTION_CONTRACT_FILENAME
    if not path.is_file():
        return None
    raw = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raise ValueError("selected_topics.json must be a JSON object")
    raw_items = raw.get("selected_items") if isinstance(raw.get("selected_items"), list) else (raw.get("topics") or [])
    items = normalize_selected_items(raw_items)
    topics_dicts = [it.model_dump() for it in items]
    ep_id = str(raw.get("episode_id") or fallback_episode_id or ep_dir.name)
    exported_at = str(raw.get("exported_at") or raw.get("confirmed_at") or "")
    confirmed_at = str(raw.get("confirmed_at") or exported_at)
    return StudioSelectionContract(
        schema_version=str(raw.get("schema_version") or SELECTION_CONTRACT_VERSION),
        episode_id=ep_id,
        title=str(raw.get("title") or ep_id),
        track=str(raw.get("track") or "reference"),
        archive_dir=str(raw.get("archive_dir") or ""),
        exported_at=exported_at,
        confirmed_at=confirmed_at,
        count=len(items),
        note=str(raw.get("note") or ""),
        handoff_command=str(raw.get("handoff_command") or f"{ep_id} 选好了，共 {len(items)} 条"),
        selected_items=items,
        topics=topics_dicts,
    )
