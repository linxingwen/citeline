"""Golden topic benchmark sync (from bedtimenews-archive-contents) and quantitative shortlist evaluator."""

from __future__ import annotations

import json
import os
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Literal, Optional

import httpx
import yaml
from pydantic import BaseModel, Field

from citeline.schema.models import ActorLevel, Channel, UnifiedItem

_REPO = "bedtimenews/bedtimenews-archive-contents"
_RANGE_DIR_RE = re.compile(r"^(\d+)-(\d+)$")
_EP_FILE_RE = re.compile(r"^(\d+)\.md$")
_FRONTMATTER_RE = re.compile(r"^---\s*\n(.*?)\n---\s*\n", re.DOTALL)


class BenchmarkTopic(BaseModel):
    """One verified golden news topic extracted from Reference-Info or Bedtime News."""

    topic_key: str
    show_type: Literal["reference", "main"]
    episode_num: int
    episode_title: str
    date: str = ""
    summary: str


class BenchmarkDataset(BaseModel):
    """Cached local golden benchmark dataset."""

    synced_at: str
    repo: str = _REPO
    reference_episodes: int = 0
    main_episodes: int = 0
    topics: list[BenchmarkTopic] = Field(default_factory=list)


def parse_archive_frontmatter(
    md_text: str,
    *,
    show_type: Literal["reference", "main"],
    episode_num: int,
) -> list[BenchmarkTopic]:
    """Extract per-story golden topics from an archive Markdown file's YAML frontmatter."""
    m = _FRONTMATTER_RE.match(md_text or "")
    if not m:
        return []
    try:
        meta = yaml.safe_load(m.group(1)) or {}
    except Exception:
        return []
    if not isinstance(meta, dict):
        return []
    ep_title = str(meta.get("title") or "").strip()
    desc = str(meta.get("description") or "").strip()
    raw_date = meta.get("date") or meta.get("dateCreated") or ""
    date_str = str(raw_date)[:10] if raw_date else ""

    # Split description by Chinese sentence boundaries into distinct news stories
    segments: list[str] = []
    if desc:
        for seg in re.split(r"[。！？]\s*", desc):
            s = seg.strip()
            if len(s) >= 12:
                segments.append(s)
    if not segments and ep_title:
        # Fallback: split title after 】 by ；
        clean_t = re.sub(r"^【[^】]+】\s*", "", ep_title)
        for seg in re.split(r"[；;]\s*", clean_t):
            s = seg.strip()
            if len(s) >= 4:
                segments.append(s)

    out: list[BenchmarkTopic] = []
    for idx, seg in enumerate(segments, start=1):
        out.append(
            BenchmarkTopic(
                topic_key=f"{show_type}_{episode_num}_{idx}",
                show_type=show_type,
                episode_num=episode_num,
                episode_title=ep_title,
                date=date_str,
                summary=seg,
            )
        )
    return out


def _detect_proxy() -> Optional[str]:
    for key in ("HTTPS_PROXY", "https_proxy", "HTTP_PROXY", "http_proxy", "CITELINE_PROXY"):
        val = os.getenv(key, "").strip()
        if val:
            return val
    return None


def _list_latest_episode_paths(
    client: httpx.Client,
    show_dir: str,
    count: int,
) -> list[tuple[int, str]]:
    if count <= 0:
        return []
    r = client.get(f"https://api.github.com/repos/{_REPO}/contents/{show_dir}")
    r.raise_for_status()
    range_dirs: list[tuple[int, str]] = []
    for entry in r.json():
        if entry.get("type") != "dir":
            continue
        m = _RANGE_DIR_RE.match(entry.get("name", ""))
        if m:
            range_dirs.append((int(m.group(1)), entry["name"]))
    range_dirs.sort(key=lambda x: x[0], reverse=True)

    collected: list[tuple[int, str]] = []
    for _, dname in range_dirs:
        if len(collected) >= count:
            break
        r2 = client.get(f"https://api.github.com/repos/{_REPO}/contents/{show_dir}/{dname}")
        if r2.status_code != 200:
            continue
        ep_files: list[tuple[int, str]] = []
        for fentry in r2.json():
            fm = _EP_FILE_RE.match(fentry.get("name", ""))
            if fm:
                ep_files.append((int(fm.group(1)), f"{show_dir}/{dname}/{fentry['name']}"))
        ep_files.sort(key=lambda x: x[0], reverse=True)
        for ep_num, rel_path in ep_files:
            collected.append((ep_num, rel_path))
            if len(collected) >= count:
                break
    return collected


def sync_benchmark_topics(
    out_json: Path,
    *,
    reference_count: int = 40,
    main_count: int = 20,
    proxy: Optional[str] = None,
    timeout_s: float = 15.0,
) -> BenchmarkDataset:
    """Sync latest Reference-Info and Bedtime News golden topics from GitHub into local JSON."""
    eff_proxy = proxy or _detect_proxy()
    client_kwargs: dict[str, Any] = {"timeout": timeout_s, "follow_redirects": True}
    if eff_proxy:
        client_kwargs["proxy"] = eff_proxy

    topics: list[BenchmarkTopic] = []
    ref_eps = 0
    main_eps = 0

    with httpx.Client(**client_kwargs) as client:
        for show_type, show_dir, cnt in (
            ("reference", "reference", reference_count),
            ("main", "main", main_count),
        ):
            ep_list = _list_latest_episode_paths(client, show_dir, cnt)
            for ep_num, rel_path in ep_list:
                raw_url = f"https://raw.githubusercontent.com/{_REPO}/main/{rel_path}"
                resp = client.get(raw_url)
                if resp.status_code != 200:
                    continue
                parsed = parse_archive_frontmatter(
                    resp.text,
                    show_type=show_type,  # type: ignore[arg-type]
                    episode_num=ep_num,
                )
                if parsed:
                    topics.extend(parsed)
                    if show_type == "reference":
                        ref_eps += 1
                    else:
                        main_eps += 1

    dataset = BenchmarkDataset(
        synced_at=datetime.now(timezone.utc).isoformat(),
        reference_episodes=ref_eps,
        main_episodes=main_eps,
        topics=topics,
    )
    out_json.parent.mkdir(parents=True, exist_ok=True)
    out_json.write_text(dataset.model_dump_json(indent=2), encoding="utf-8")
    return dataset


def _benchmark_topic_to_item(topic: BenchmarkTopic, anchor_dt: datetime) -> UnifiedItem:
    return UnifiedItem.create(
        channel=Channel.NEWS_APP,
        actor_level=ActorLevel.LOCAL_MEDIA,
        source_name=f"Benchmark-{topic.show_type}",
        published_at=anchor_dt,
        collected_at=anchor_dt,
        url=f"https://benchmark.local/{topic.topic_key}",
        title=topic.summary[:40],
        raw_text=topic.summary,
    )


def evaluate_shortlist_against_benchmark(
    dataset: BenchmarkDataset,
    negative_items: list[UnifiedItem],
    *,
    rank_fn: Callable[[list[UnifiedItem], int], list[Any]],
    show_filter: Literal["all", "reference", "main"] = "all",
    sample_positives: int = 12,
    sample_negatives: int = 12,
    top_k: int = 10,
) -> dict[str, Any]:
    """Mix golden benchmark positive topics with real negative/noise items and measure precision & noise leakage."""
    anchor_dt = datetime(2026, 12, 7, 8, 0, tzinfo=timezone.utc)
    if show_filter == "all":
        pool = list(dataset.topics)
    else:
        pool = [t for t in dataset.topics if t.show_type == show_filter]
    pos_topics = pool[:sample_positives]
    pos_items = [_benchmark_topic_to_item(t, anchor_dt) for t in pos_topics]
    pos_urls = {it.url for it in pos_items}

    # Normalize negative item timestamps near anchor_dt so freshness filter doesn't trivially drop them
    neg_items: list[UnifiedItem] = []
    for it in negative_items[:sample_negatives]:
        neg_items.append(
            UnifiedItem.create(
                channel=it.channel,
                actor_level=it.actor_level,
                source_name=it.source_name,
                published_at=anchor_dt,
                collected_at=anchor_dt,
                url=it.url,
                title=it.title,
                raw_text=it.raw_text,
            )
        )

    mixed = pos_items + neg_items
    ranked = rank_fn(mixed, top_k)

    hits = 0
    leaks = 0
    leaked_titles: list[str] = []
    hit_urls: set[str] = set()
    for cand in ranked[:top_k]:
        c_urls = {it.url for it in getattr(cand, "items", [])}
        if c_urls & pos_urls:
            hits += 1
            hit_urls.update(c_urls & pos_urls)
        else:
            leaks += 1
            leaked_titles.append(getattr(cand, "title", "")[:40])

    eval_k = max(1, min(top_k, len(ranked)))
    missed_pos = [t.summary[:40] for t, it in zip(pos_topics, pos_items) if it.url not in hit_urls][:6]
    return {
        "show_filter": show_filter,
        "positives_tested": len(pos_items),
        "negatives_tested": len(neg_items),
        "top_k": eval_k,
        "top_k_hits": hits,
        "top_k_precision": round(hits / eval_k, 3),
        "noise_leak_count": leaks,
        "noise_leak_rate": round(leaks / eval_k, 3),
        "leaked_negatives": leaked_titles,
        "missed_positives_sample": missed_pos,
    }
