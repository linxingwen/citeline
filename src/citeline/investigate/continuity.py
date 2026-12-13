"""Lightweight local channel episode memory for anti-duplicate warnings and restrained callbacks."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal, Optional

from citeline.schema.models import InvestigationBrief

_CLEAN_RE = re.compile(r"[【\[][^】\]]{1,10}[】\]]|[\s，。；：、！？《》“”‘’\"'|｜\-—–:：/\\]+")
_GENERIC_STOP = {
    "中国",
    "全国",
    "国家",
    "发布",
    "通报",
    "回应",
    "消息",
    "最新",
    "表示",
    "显示",
    "开展",
    "同比",
    "环比",
    "上涨",
    "下降",
    "增长",
    "亿元",
    "万元",
    "今年",
    "目前",
    "相关",
    "部门",
    "调查",
    "规定",
    "办法",
    "政策",
}


def _clean_text(text: str) -> str:
    return _CLEAN_RE.sub("", text or "").strip()


def _bigrams(text: str) -> set[str]:
    s = _clean_text(text)
    if len(s) < 2:
        return set()
    return {s[i : i + 2] for i in range(len(s) - 1)}


def _salient_bigrams(text: str) -> set[str]:
    return {bg for bg in _bigrams(text) if bg not in _GENERIC_STOP and not bg.isdigit()}


def _jaccard(a: set[str], b: set[str]) -> float:
    if not a or not b:
        return 0.0
    return len(a & b) / max(1, len(a | b))


def _parse_iso_dt(raw: str) -> Optional[datetime]:
    s = (raw or "").strip()
    if not s:
        return None
    try:
        dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt
    except Exception:
        return None


@dataclass(frozen=True)
class HistoricalTopicEntry:
    """One previously produced topic in a local Studio episode."""

    episode_id: str
    episode_title: str
    created_at: Optional[datetime]
    topic_title: str
    short_label: str
    produced: bool


@dataclass(frozen=True)
class ContinuityMatch:
    """Match between a new candidate/brief and a previously covered channel episode."""

    relation: Literal["duplicate_recent", "followup_callback"]
    episode_id: str
    episode_title: str
    prior_topic_title: str
    similarity: float
    badge_text: str
    prompt_hint: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "relation": self.relation,
            "episode_id": self.episode_id,
            "episode_title": self.episode_title,
            "prior_topic_title": self.prior_topic_title,
            "similarity": round(self.similarity, 3),
            "badge_text": self.badge_text,
            "prompt_hint": self.prompt_hint,
        }


class ChannelHistoryIndex:
    """Read-only index over local Studio episodes to detect duplicates & restrained follow-ups."""

    def __init__(self, entries: list[HistoricalTopicEntry]) -> None:
        self.entries = entries

    @classmethod
    def from_episodes_root(
        cls,
        episodes_root: Path,
        *,
        exclude_episode_id: str = "",
        produced_only: bool = False,
    ) -> "ChannelHistoryIndex":
        entries: list[HistoricalTopicEntry] = []
        root = Path(episodes_root)
        if not root.is_dir():
            return cls(entries)

        for ep_dir in sorted(root.iterdir()):
            if not ep_dir.is_dir():
                continue
            ep_id = ep_dir.name
            if exclude_episode_id and ep_id == exclude_episode_id:
                continue
            meta_path = ep_dir / "episode.json"
            if not meta_path.is_file():
                meta_path = ep_dir / "meta.json"
            if not meta_path.is_file():
                continue
            try:
                meta = json.loads(meta_path.read_text(encoding="utf-8"))
            except Exception:
                continue
            video_dir = ep_dir / "video"
            has_mp4 = video_dir.is_dir() and any(video_dir.glob("*.mp4"))
            if produced_only and not has_mp4:
                continue
            ep_title = str(meta.get("title") or ep_id).strip()
            created_at = _parse_iso_dt(str(meta.get("created_at") or ""))

            briefs_dir = ep_dir / "briefs"
            if not briefs_dir.is_dir():
                continue
            for bp in sorted(briefs_dir.glob("*_brief.json")):
                try:
                    raw = json.loads(bp.read_text(encoding="utf-8"))
                except Exception:
                    continue
                t_title = str(raw.get("title") or "").strip()
                if not t_title:
                    continue
                s_label = str(raw.get("short_label") or t_title[:12]).strip()
                entries.append(
                    HistoricalTopicEntry(
                        episode_id=ep_id,
                        episode_title=ep_title,
                        created_at=created_at,
                        topic_title=t_title,
                        short_label=s_label,
                        produced=has_mp4,
                    )
                )
        return cls(entries)

    def match_topic(
        self,
        title: str,
        *,
        now: Optional[datetime] = None,
        recent_days: int = 3,
    ) -> Optional[ContinuityMatch]:
        """Match a candidate or brief title against channel history."""
        if not title or not self.entries:
            return None
        ref_now = now or datetime.now(timezone.utc)
        q_all = _bigrams(title)
        q_sal = _salient_bigrams(title)
        if len(q_sal) < 2:
            return None

        best_dup: Optional[ContinuityMatch] = None
        best_followup: Optional[ContinuityMatch] = None

        for entry in self.entries:
            e_all = _bigrams(entry.topic_title)
            e_sal = _salient_bigrams(entry.topic_title)
            if not e_sal:
                continue
            sim_all = _jaccard(q_all, e_all)
            shared_sal = q_sal & e_sal
            sal_overlap = len(shared_sal) / max(1, min(len(q_sal), len(e_sal)))

            age_days = (
                abs((ref_now - entry.created_at).total_seconds()) / 86400.0
                if entry.created_at is not None
                else 999.0
            )

            # High overlap within recent window -> duplicate warning
            if (sim_all >= 0.35 or (len(shared_sal) >= 4 and sal_overlap >= 0.55)) and age_days <= recent_days:
                cand = ContinuityMatch(
                    relation="duplicate_recent",
                    episode_id=entry.episode_id,
                    episode_title=entry.episode_title,
                    prior_topic_title=entry.topic_title,
                    similarity=max(sim_all, sal_overlap),
                    badge_text=f"已播 · {entry.episode_title}",
                    prompt_hint="",
                )
                if best_dup is None or cand.similarity > best_dup.similarity:
                    best_dup = cand
            # Moderate entity/topic continuity across older episodes (or clear new-phase follow-up)
            elif len(shared_sal) >= 3 and sal_overlap >= 0.32 and (age_days > recent_days or sim_all < 0.35):
                cand = ContinuityMatch(
                    relation="followup_callback",
                    episode_id=entry.episode_id,
                    episode_title=entry.episode_title,
                    prior_topic_title=entry.topic_title,
                    similarity=sal_overlap,
                    badge_text=f"可接续 · 曾播于{entry.episode_title}",
                    prompt_hint=f"本频道曾在《{entry.episode_title}》报道过相关议题「{entry.topic_title[:24]}」",
                )
                if best_followup is None or cand.similarity > best_followup.similarity:
                    best_followup = cand

        return best_dup or best_followup


def build_prior_coverage_map(
    briefs: list[InvestigationBrief],
    *,
    episodes_root: Path,
    exclude_episode_id: str = "",
) -> dict[str, str]:
    """Return {brief.topic_id: restrained prior_coverage hint} for genuine follow-up stories only."""
    idx = ChannelHistoryIndex.from_episodes_root(
        episodes_root,
        exclude_episode_id=exclude_episode_id,
        produced_only=True,
    )
    out: dict[str, str] = {}
    for b in briefs:
        m = idx.match_topic(b.title)
        if m is not None and m.relation == "followup_callback" and m.prompt_hint:
            out[b.topic_id] = m.prompt_hint
    return out


def collect_related_prior_episodes(
    briefs: list[InvestigationBrief],
    *,
    episodes_root: Path,
    exclude_episode_id: str = "",
) -> list[dict[str, str]]:
    """Return deduplicated prior episodes for restrained Bilibili description callbacks."""
    idx = ChannelHistoryIndex.from_episodes_root(
        episodes_root,
        exclude_episode_id=exclude_episode_id,
        produced_only=True,
    )
    seen_ep: set[str] = set()
    refs: list[dict[str, str]] = []
    for b in briefs:
        m = idx.match_topic(b.title)
        if m is not None and m.relation == "followup_callback" and m.episode_id not in seen_ep:
            seen_ep.add(m.episode_id)
            refs.append(
                {
                    "episode_id": m.episode_id,
                    "episode_title": m.episode_title,
                    "prior_topic_title": m.prior_topic_title,
                }
            )
    return refs[:3]
