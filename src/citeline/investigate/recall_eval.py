"""Reference-Info (参考信息) reverse recall benchmark & dead-source health audit."""

from __future__ import annotations

import json
import re
import urllib.request
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable, Optional

import yaml

from citeline.investigate.funnel import ShortlistCandidate, _headline_for_item
from citeline.schema.models import UnifiedItem

_GITHUB_COMMITS_URL = (
    "https://api.github.com/repos/bedtimenews/bedtimenews-archive-contents/commits"
    "?per_page=30"
)
_GITHUB_RAW_BASE = (
    "https://raw.githubusercontent.com/bedtimenews/bedtimenews-archive-contents/main/"
)

_EP_PATH_RE = re.compile(r"reference/\d+-\d+/\d+")
_FM_TITLE_RE = re.compile(r"^title:\s*(.+)$", re.MULTILINE)
_FM_DESC_RE = re.compile(r"^description:\s*(.+)$", re.MULTILINE)
_FM_DATE_RE = re.compile(r"^date:\s*([0-9]{4}-[0-9]{2}-[0-9]{2})", re.MULTILINE)

# Generic stopwords to ignore when extracting story match keywords
_STOPWORDS = frozenset(
    {
        "中国", "我国", "全国", "国内", "国外", "地方", "政府", "部门", "社会", "经济", "市场",
        "企业", "公司", "人员", "工作", "问题", "事件", "情况", "发展", "改革", "政策", "管理",
        "服务", "安全", "教育", "建设", "推进", "加强", "提高", "要求", "表示", "认为", "指出",
        "引发", "讨论", "关注", "曝光", "通报", "发布", "公布", "宣布", "回应", "调查", "处理",
        "目前", "今年", "明年", "近年", "多地", "多省", "部分", "相关", "其中", "一个", "进行",
        "没有", "应该", "应当", "已经", "开始", "实现", "成为", "出现", "存在", "导致", "造成",
    }
)
_PARTICLE_CHARS = frozenset("的了和与在以为对被将把从向到中上下都也已未不没有是称说等及或并而但")
_CONTINUATION_START_RE = re.compile(r"^(?:围绕|其中|此前|此外|同时|对此|不过|然而|但是|因此|这|其|该)")


@dataclass
class ReferenceStory:
    """One individual news story extracted from a Reference-Info episode summary."""

    episode_num: int
    episode_date: str
    story_index: int
    summary: str
    match_tokens: list[str] = field(default_factory=list)


_TOKEN_RE = re.compile(r"[A-Za-z]{2,12}\d*|\d+(?:\.\d+)?(?:亿|万|%|％|元|天|年|死|人)|[\u4e00-\u9fff]{2,8}")


def split_episode_description_to_stories(description: str) -> list[str]:
    """Split a Reference-Info frontmatter description into individual news stories."""
    text = (description or "").strip()
    if not text:
        return []
    raw_sents = [s.strip() for s in re.split(r"[。！？]+", text) if s.strip()]
    stories: list[str] = []
    for sent in raw_sents:
        if stories and _CONTINUATION_START_RE.match(sent):
            stories[-1] = f"{stories[-1]}。{sent}"
        else:
            stories.append(sent)
    return stories


def extract_story_signature_tokens(summary: str) -> list[str]:
    """Extract high-signal entity/number tokens for cross-checking against archive & shortlist."""
    tokens: list[str] = []
    seen: set[str] = set()
    for m in re.finditer(r"[“\"《]([^”\"》]{2,12})[”\"》]", summary):
        tok = m.group(1).strip()
        if tok and tok not in _STOPWORDS and tok not in seen:
            seen.add(tok)
            tokens.append(tok)

    # Split Chinese text by grammatical particles first so we only keep clean noun/entity chunks
    cleaned_summary = re.sub(r"[的了和与在以为对被将把从向到中上下都也已未不没有是称说等及或并而但，、；：（）()]", " ", summary)
    for raw in _TOKEN_RE.findall(cleaned_summary):
        if raw in _STOPWORDS or any(ch in _PARTICLE_CHARS for ch in raw):
            continue
        if re.fullmatch(r"[\u4e00-\u9fff]+", raw):
            if len(raw) <= 4:
                if raw not in seen:
                    seen.add(raw)
                    tokens.append(raw)
            else:
                for n in (4, 3):
                    for i in range(0, len(raw) - n + 1):
                        sub = raw[i : i + n]
                        if sub not in _STOPWORDS and sub not in seen:
                            seen.add(sub)
                            tokens.append(sub)
        elif raw not in seen:
            seen.add(raw)
            tokens.append(raw)
    return tokens[:24]


def fetch_latest_reference_stories(
    *,
    episodes: int = 5,
    benchmark_path: Optional[Path] = None,
    offline_only: bool = False,
) -> list[ReferenceStory]:
    """Fetch latest N Reference-Info episodes from GitHub archive (or local benchmark fallback)."""
    stories: list[ReferenceStory] = []

    if not offline_only:
        try:
            req = urllib.request.Request(_GITHUB_COMMITS_URL, headers={"User-Agent": "citeline-eval-recall"})
            with urllib.request.urlopen(req, timeout=15) as resp:
                commits = json.loads(resp.read().decode("utf-8"))
            ep_paths: list[str] = []
            seen_paths: set[str] = set()
            for c in commits:
                msg = (c.get("commit") or {}).get("message") or ""
                for m in _EP_PATH_RE.findall(msg):
                    if m not in seen_paths:
                        seen_paths.add(m)
                        ep_paths.append(m)
                if len(ep_paths) >= episodes:
                    break

            for ep_path in ep_paths[:episodes]:
                ep_num = int(ep_path.rsplit("/", 1)[-1])
                raw_url = f"{_GITHUB_RAW_BASE}{ep_path}.md"
                r2 = urllib.request.Request(raw_url, headers={"User-Agent": "citeline-eval-recall"})
                with urllib.request.urlopen(r2, timeout=15) as resp2:
                    md = resp2.read().decode("utf-8", errors="replace")
                m_desc = _FM_DESC_RE.search(md)
                m_date = _FM_DATE_RE.search(md)
                if not m_desc:
                    continue
                ep_date = m_date.group(1) if m_date else ""
                for idx, st in enumerate(split_episode_description_to_stories(m_desc.group(1)), start=1):
                    stories.append(
                        ReferenceStory(
                            episode_num=ep_num,
                            episode_date=ep_date,
                            story_index=idx,
                            summary=st,
                            match_tokens=extract_story_signature_tokens(st),
                        )
                    )
        except Exception:
            stories = []

    if not stories and benchmark_path and benchmark_path.is_file():
        bm = json.loads(benchmark_path.read_text(encoding="utf-8"))
        topics = bm.get("topics") or []
        ep_nums = sorted({int(t.get("episode_num") or 0) for t in topics if t.get("episode_num")}, reverse=True)[:episodes]
        ep_set = set(ep_nums)
        idx_by_ep: Counter[int] = Counter()
        for t in topics:
            en = int(t.get("episode_num") or 0)
            if en not in ep_set:
                continue
            idx_by_ep[en] += 1
            summ = str(t.get("summary") or t.get("title") or "").strip()
            if not summ:
                continue
            stories.append(
                ReferenceStory(
                    episode_num=en,
                    episode_date=str(t.get("date") or "")[:10],
                    story_index=idx_by_ep[en],
                    summary=summ,
                    match_tokens=extract_story_signature_tokens(summ),
                )
            )

    return stories


def _story_matches_text(story: ReferenceStory, headline: str, body: str) -> tuple[bool, list[str]]:
    """Return True if a candidate/item headline+lead strongly matches a ReferenceStory."""
    if not story.match_tokens:
        return False, []
    hl = headline or ""
    lead = f"{hl}\n{(body or '')[:500]}"
    # Deduplicate overlapping substrings so "国家电"+"家电网" counts as 1 non-overlapping concept
    matched_hl = [tok for tok in story.match_tokens if tok in hl]
    matched_lead = [tok for tok in story.match_tokens if tok in lead]

    def _non_overlapping(toks: list[str]) -> list[str]:
        kept: list[str] = []
        for t in sorted(toks, key=len, reverse=True):
            if not any((t in k or k in t) for k in kept):
                kept.append(t)
        return kept

    uniq_hl = _non_overlapping(matched_hl)
    uniq_lead = _non_overlapping(matched_lead)

    if len(uniq_hl) >= 2 and sum(len(x) for x in uniq_hl[:3]) >= 5:
        return True, uniq_hl[:4]
    if any(len(x) >= 4 for x in uniq_hl):
        return True, uniq_hl[:3]
    if len(uniq_lead) >= 3 and sum(len(x) for x in uniq_lead[:3]) >= 8:
        return True, uniq_lead[:4]
    return False, []


def audit_dead_sources(
    sources_yaml: Optional[Path],
    items: Iterable[UnifiedItem],
) -> dict[str, Any]:
    """Compare configured enabled sources against archived items to flag zero-output dead routes."""
    counts: Counter[str] = Counter(it.source_name for it in items)
    if not sources_yaml or not sources_yaml.is_file():
        return {
            "configured_enabled": 0,
            "active_count": len(counts),
            "dead_sources": [],
            "active_sources": dict(counts.most_common(30)),
        }
    raw = yaml.safe_load(sources_yaml.read_text(encoding="utf-8")) or {}
    enabled_names = [
        str(s.get("name") or "").strip()
        for s in (raw.get("sources") or [])
        if s.get("enabled", True) and s.get("name")
    ]
    dead = [name for name in enabled_names if counts.get(name, 0) == 0]
    active = {name: counts[name] for name in enabled_names if counts.get(name, 0) > 0}
    return {
        "configured_enabled": len(enabled_names),
        "active_count": len(active),
        "dead_count": len(dead),
        "dead_sources": dead,
        "active_sources": dict(sorted(active.items(), key=lambda kv: kv[1], reverse=True)),
    }


def evaluate_reference_recall(
    stories: list[ReferenceStory],
    items: list[UnifiedItem],
    candidates: list[ShortlistCandidate],
    *,
    sources_yaml: Optional[Path] = None,
) -> dict[str, Any]:
    """Compute Archive Recall, Shortlist Recall, per-story diagnosis, and dead-source health."""
    item_blobs = [
        (it.source_name, _headline_for_item(it), (it.raw_text or "")[:800])
        for it in items
    ]
    cand_blobs = [
        (
            idx + 1,
            c.title,
            c.score,
            "\n".join((it.raw_text or "")[:600] for it in c.items[:3]),
        )
        for idx, c in enumerate(candidates)
    ]

    details: list[dict[str, Any]] = []
    in_archive = 0
    in_shortlist = 0

    for st in stories:
        arch_hits: list[dict[str, str]] = []
        for src, hl, body in item_blobs:
            ok, toks = _story_matches_text(st, hl, body)
            if ok:
                arch_hits.append({"source": src, "headline": hl[:50], "tokens": ",".join(toks)})
                if len(arch_hits) >= 3:
                    break

        sl_rank: Optional[int] = None
        sl_title: Optional[str] = None
        for rank, c_title, c_score, c_body in cand_blobs:
            ok, _ = _story_matches_text(st, c_title, c_body)
            if ok:
                sl_rank = rank
                sl_title = c_title
                break

        if arch_hits:
            in_archive += 1
        if sl_rank is not None:
            in_shortlist += 1

        status = (
            "HIT_SHORTLIST"
            if sl_rank is not None
            else ("ARCHIVED_MISSED" if arch_hits else "MISSING_IN_ARCHIVE")
        )
        details.append(
            {
                "episode": st.episode_num,
                "date": st.episode_date,
                "story_index": st.story_index,
                "status": status,
                "shortlist_rank": sl_rank,
                "shortlist_title": sl_title,
                "archive_hits": arch_hits,
                "summary": st.summary[:90],
            }
        )

    total = len(stories)
    archive_recall = round(in_archive / total, 3) if total else 0.0
    shortlist_recall_overall = round(in_shortlist / total, 3) if total else 0.0
    shortlist_recall_given_archive = round(in_shortlist / in_archive, 3) if in_archive else 0.0

    return {
        "total_stories": total,
        "in_archive": in_archive,
        "in_shortlist": in_shortlist,
        "archive_recall": archive_recall,
        "shortlist_recall_overall": shortlist_recall_overall,
        "shortlist_recall_given_archive": shortlist_recall_given_archive,
        "source_health": audit_dead_sources(sources_yaml, items),
        "stories": details,
    }
