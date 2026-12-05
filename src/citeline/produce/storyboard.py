"""Storyboard export contract bridging 02_investigate -> 03_produce (Remotion)."""

from __future__ import annotations

from typing import Optional

from pydantic import BaseModel, Field

from citeline.investigate.factgate import score_source_authority
from citeline.schema.models import InvestigationBrief, InvestigationDepth
from citeline.storage.archive import ArchiveStore


class StoryboardScene(BaseModel):
    """Single evidence-card or timeline scene rendered by 03_produce."""

    scene_id: str
    depth_level: InvestigationDepth
    event_time: Optional[str] = None
    actor: Optional[str] = None
    headline: str
    verbatim_quote: str
    char_start: int
    char_end: int
    source_name: str
    source_url: str
    authority_score: float
    duration_sec: float = Field(default=6.0, gt=0)
    audio_path: Optional[str] = None


class VideoStoryboard(BaseModel):
    """Deterministic storyboard JSON consumed by Remotion / video renderer."""

    topic_id: str
    title: str
    total_duration_sec: float
    scenes: list[StoryboardScene]


def build_storyboard(
    brief: InvestigationBrief,
    store: ArchiveStore,
    *,
    chars_per_sec: float = 5.5,
    min_scene_sec: float = 4.5,
) -> VideoStoryboard:
    """Convert a FactGate-verified InvestigationBrief into a VideoStoryboard."""
    scenes: list[StoryboardScene] = []
    for idx, claim in enumerate(brief.claims, start=1):
        cit = claim.citations[0]
        item = store.get(cit.item_id)
        source_name = item.source_name if item else "未知信源"
        source_url = item.url if item else ""
        authority = score_source_authority(source_url, item.actor_level) if item else 0.0
        est_sec = max(min_scene_sec, round(len(claim.statement) / chars_per_sec + 1.5, 1))
        scenes.append(
            StoryboardScene(
                scene_id=f"scene_{idx:02d}",
                depth_level=claim.depth_level,
                event_time=claim.event_time.isoformat() if claim.event_time else None,
                actor=claim.actor,
                headline=claim.statement,
                verbatim_quote=cit.quote,
                char_start=cit.char_start,
                char_end=cit.char_end,
                source_name=source_name,
                source_url=source_url,
                authority_score=authority,
                duration_sec=est_sec,
            )
        )

    total_sec = round(sum(s.duration_sec for s in scenes), 1)
    return VideoStoryboard(
        topic_id=brief.topic_id,
        title=brief.title,
        total_duration_sec=total_sec,
        scenes=scenes,
    )
