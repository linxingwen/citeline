"""Lightweight local channel episode memory for anti-duplicate warnings and restrained callbacks."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from datetime import datetime, timezone
from difflib import SequenceMatcher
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
    "典型",
    "型案",
    "案例",
    "事件",
    "回应",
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


def is_temp_episode_dir(name: str) -> bool:
    """Return True for temporary/regression/test episode directories."""
    low = (name or "").strip().lower()
    return any(tok in low for tok in ("_reg_", "_tmp", "_test"))


def _resolve_publish_status(meta: dict[str, Any], ep_dir: Path) -> str:
    """Determine restrained publication status badge from local episode metadata only."""
    bvid = str(meta.get("bvid") or "").strip()
    pub_flag = bool(meta.get("published")) or str(meta.get("status") or "").strip().lower() in (
        "published",
        "done",
    )
    if not bvid and not pub_flag:
        pm_path = ep_dir / "video" / "publish_pack" / "publish_meta.json"
        if pm_path.is_file():
            try:
                pm = json.loads(pm_path.read_text(encoding="utf-8-sig"))
                bvid = str(pm.get("bvid") or "").strip()
                pub_flag = bool(pm.get("published")) or str(pm.get("status") or "").strip().lower() in (
                    "published",
                    "done",
                )
            except Exception:
                pass
    if bvid or pub_flag:
        return "[已发布]"
    return "[本地存档·待核实是否已发]"


_TRANSITION_PREFIXES = (
    "欢迎收看本期",
    "接下来关注",
    "最后看一条",
    "再来看",
    "与此同时",
    "转到",
    "回到国内",
    "另外一条",
    "另一边",
    "汽车供应链另一头",
    "消费文化方面",
    "同样指向",
)


def _is_transition_line(txt: str) -> bool:
    s = (txt or "").strip()
    if len(s) <= 22 and any(s.startswith(p) for p in _TRANSITION_PREFIXES):
        return True
    # Short bridge line ending with comma (often references previous chapter)
    if len(s) <= 18 and s.endswith(("，", ",")):
        return True
    return False


def _clean_key_line(text: str, max_len: int = 48) -> str:
    s = re.sub(r"\s+", " ", (text or "")).strip()
    if len(s) > max_len:
        return s[:max_len].rstrip("，、；： ") + "…"
    return s


@dataclass(frozen=True)
class HistoricalTopicEntry:
    """One previously produced topic in a local Studio episode."""

    episode_id: str
    episode_title: str
    created_at: Optional[datetime]
    topic_title: str
    short_label: str
    produced: bool
    published_status: str = "[本地存档·待核实是否已发]"
    key_line: str = ""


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
    published_status: str = "[本地存档·待核实是否已发]"
    key_line: str = ""
    shared_terms: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "relation": self.relation,
            "episode_id": self.episode_id,
            "episode_title": self.episode_title,
            "prior_topic_title": self.prior_topic_title,
            "similarity": round(self.similarity, 3),
            "badge_text": self.badge_text,
            "prompt_hint": self.prompt_hint,
            "published_status": self.published_status,
            "key_line": self.key_line,
            "shared_terms": list(self.shared_terms),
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
        exclude_episode_ids: Optional[set[str]] = None,
        produced_only: bool = False,
    ) -> "ChannelHistoryIndex":
        entries: list[HistoricalTopicEntry] = []
        root = Path(episodes_root)
        if not root.is_dir():
            return cls(entries)

        excluded = {e.strip() for e in (exclude_episode_ids or set()) if e and e.strip()}
        if exclude_episode_id and exclude_episode_id.strip():
            excluded.add(exclude_episode_id.strip())

        for ep_dir in sorted(root.iterdir()):
            if not ep_dir.is_dir():
                continue
            ep_id = ep_dir.name
            if ep_id in excluded or is_temp_episode_dir(ep_id):
                continue

            meta: dict[str, Any] = {}
            meta_path = ep_dir / "episode.json"
            if not meta_path.is_file():
                meta_path = ep_dir / "meta.json"
            if meta_path.is_file():
                try:
                    meta = json.loads(meta_path.read_text(encoding="utf-8-sig"))
                except Exception:
                    meta = {}

            if str(meta.get("status") or "").strip().lower() == "abandoned":
                continue

            video_dir = ep_dir / "video"
            has_mp4 = video_dir.is_dir() and any(video_dir.glob("*.mp4"))
            if produced_only and not has_mp4:
                continue

            pub_status = _resolve_publish_status(meta, ep_dir)
            ep_title = str(meta.get("title") or ep_id).strip()
            created_at = _parse_iso_dt(str(meta.get("created_at") or ""))

            # Prefer video/script.json (reflects the final produced episode), fall back to briefs/*_brief.json
            ep_entries: list[HistoricalTopicEntry] = []
            script_path = video_dir / "script.json"
            if script_path.is_file():
                try:
                    sc_raw = json.loads(script_path.read_text(encoding="utf-8-sig"))
                except Exception:
                    sc_raw = {}
                if sc_raw:
                    if ep_title == ep_id and sc_raw.get("title"):
                        ep_title = str(sc_raw.get("title")).strip()
                    if created_at is None:
                        try:
                            created_at = datetime.fromtimestamp(script_path.stat().st_mtime, tz=timezone.utc)
                        except Exception:
                            created_at = None
                    first_line_by_ch: dict[str, str] = {}
                    for ln in sc_raw.get("lines") or []:
                        cid = str(ln.get("chapter_id") or "").strip()
                        txt = str(ln.get("display_text") or ln.get("text") or "").strip()
                        if not cid or not txt or cid in first_line_by_ch:
                            continue
                        # Skip generic show opening / bridge sentences if more content follows
                        if _is_transition_line(txt):
                            continue
                        first_line_by_ch[cid] = _clean_key_line(txt)
                    for ch in sc_raw.get("chapters") or []:
                        cid = str(ch.get("chapter_id") or "").strip()
                        t_title = str(ch.get("title") or "").strip()
                        if not t_title:
                            continue
                        s_label = str(ch.get("label") or t_title[:12]).strip()
                        ep_entries.append(
                            HistoricalTopicEntry(
                                episode_id=ep_id,
                                episode_title=ep_title,
                                created_at=created_at,
                                topic_title=t_title,
                                short_label=s_label,
                                produced=has_mp4,
                                published_status=pub_status,
                                key_line=first_line_by_ch.get(cid, ""),
                            )
                        )

            if not ep_entries:
                briefs_dir = ep_dir / "briefs"
                if not briefs_dir.is_dir():
                    continue
                for bp in sorted(briefs_dir.glob("*_brief.json")):
                    try:
                        raw = json.loads(bp.read_text(encoding="utf-8-sig"))
                    except Exception:
                        continue
                    t_title = str(raw.get("title") or "").strip()
                    if not t_title:
                        continue
                    if created_at is None:
                        try:
                            created_at = datetime.fromtimestamp(bp.stat().st_mtime, tz=timezone.utc)
                        except Exception:
                            created_at = None
                    s_label = str(raw.get("short_label") or t_title[:12]).strip()
                    claims = raw.get("claims") or []
                    key_line = _clean_key_line(str(claims[0].get("statement") or "")) if claims else ""
                    ep_entries.append(
                        HistoricalTopicEntry(
                            episode_id=ep_id,
                            episode_title=ep_title,
                            created_at=created_at,
                            topic_title=t_title,
                            short_label=s_label,
                            produced=has_mp4,
                            published_status=pub_status,
                            key_line=key_line,
                        )
                    )

            entries.extend(ep_entries)
        return cls(entries)

    def match_topic_candidates(
        self,
        title: str,
        *,
        max_matches: int = 2,
        now: Optional[datetime] = None,
        recent_days: int = 3,
    ) -> list[ContinuityMatch]:
        """Return up to ``max_matches`` best prior-episode matches ordered by similarity."""
        if not title or not self.entries or max_matches <= 0:
            return []
        ref_now = now or datetime.now(timezone.utc)
        q_all = _bigrams(title)
        q_sal = _salient_bigrams(title)
        if len(q_sal) < 2:
            return []

        scored: list[ContinuityMatch] = []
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
            shared_terms = tuple(sorted(shared_sal)[:5])

            q_clean = _clean_text(title)
            e_clean = _clean_text(entry.topic_title)
            lcs_m = SequenceMatcher(None, q_clean, e_clean).find_longest_match(0, len(q_clean), 0, len(e_clean))
            lcs_str = q_clean[lcs_m.a : lcs_m.a + lcs_m.size] if lcs_m.size >= 4 else ""
            has_lcs_entity = bool(
                lcs_str
                and not lcs_str.isdigit()
                and not any(tok in lcs_str for tok in ("2026年", "2025年", "2027年", "典型案例", "征求意见", "新闻发布"))
            )
            q_ctx = _salient_bigrams(title)
            e_ctx = _salient_bigrams(f"{entry.topic_title} {entry.key_line}")
            shared_ctx = q_ctx & e_ctx
            has_strong_followup = (
                (len(shared_sal) >= 3 and sal_overlap >= 0.32)
                or len(shared_sal) >= 4
                or (len(shared_sal) >= 2 and len(shared_ctx) >= 4)
                or has_lcs_entity
            )
            eff_sim = max(
                sal_overlap,
                min(0.95, len(shared_sal) / 8.0),
                0.52 if has_lcs_entity else 0.0,
            )

            if (sim_all >= 0.35 or (len(shared_sal) >= 4 and sal_overlap >= 0.55)) and age_days <= recent_days:
                scored.append(
                    ContinuityMatch(
                        relation="duplicate_recent",
                        episode_id=entry.episode_id,
                        episode_title=entry.episode_title,
                        prior_topic_title=entry.topic_title,
                        similarity=max(sim_all, sal_overlap),
                        badge_text=f"已播 · {entry.episode_title}",
                        prompt_hint="",
                        published_status=entry.published_status,
                        key_line=entry.key_line,
                        shared_terms=shared_terms,
                    )
                )
            elif has_strong_followup and (age_days > recent_days or sim_all < 0.35):
                scored.append(
                    ContinuityMatch(
                        relation="followup_callback",
                        episode_id=entry.episode_id,
                        episode_title=entry.episode_title,
                        prior_topic_title=entry.topic_title,
                        similarity=eff_sim,
                        badge_text=f"可接续 · 曾播于{entry.episode_title}",
                        prompt_hint=f"本频道曾在《{entry.episode_title}》报道过相关议题「{entry.topic_title[:24]}」",
                        published_status=entry.published_status,
                        key_line=entry.key_line,
                        shared_terms=(
                            (lcs_str,)
                            if (has_lcs_entity and len(shared_sal) < 3)
                            else tuple(sorted(shared_ctx if len(shared_sal) < 3 else shared_sal)[:5])
                        ),
                    )
                )

        # Deduplicate per (episode_id, prior_topic_title), prefer higher similarity
        scored.sort(key=lambda x: x.similarity, reverse=True)
        out: list[ContinuityMatch] = []
        seen: set[tuple[str, str]] = set()
        for m in scored:
            k = (m.episode_id, m.prior_topic_title)
            if k in seen:
                continue
            seen.add(k)
            out.append(m)
            if len(out) >= max_matches:
                break
        return out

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
