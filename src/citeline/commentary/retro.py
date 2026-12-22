"""Dynamic commentary topic rubric & peer retrospective engine for 《引线观察》.

Replaces rigid hardcoded topic rules with a living, versioned rubric
(`commentary_rubric.json`) that:
1. Bootstraps empirical topic distributions from synced 《睡前消息》 (`main`) archives
   (`data/benchmark/golden_topics.json`).
2. Scores candidate topics dynamically using the current live rubric weights + freshness check.
3. Runs post-episode / weekly peer retrospectives comparing our candidates/episodes against
   the latest 《睡前消息》 / 《参考信息》 episodes, separating:
   - `matched_hits`: overlapping structural topics
   - `peer_blind_spots`: peer topics we missed (gently boosts underrepresented buckets/signals)
   - `differentiation_wins`: strong structural topics unique to our show (protects our own voice)
4. Records every weight update in `history_log` with transparent numeric rationale so rules
   evolve without overfitting or degrading quality.
"""
from __future__ import annotations

import json
import re
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from citeline.investigate.benchmark import (
    DEFAULT_REFERENCE_BENCHMARK_PATH,
    REFERENCE_BUCKETS,
    _BUCKET_KEYWORDS,
    _CONTRAST_SIGNAL_RE,
    _NUMERIC_SIGNAL_RE,
)
from citeline.investigate.recall_eval import extract_story_signature_tokens

DEFAULT_MAIN_BENCHMARK_PATH = Path("data/benchmark/golden_topics.json")
DEFAULT_RUBRIC_PATH = Path("data/benchmark/commentary_rubric.json")

_STRUCTURAL_TENSION_RE = re.compile(
    r"(?:财政|预算|债务|医保|社保|养老|监管|改革|制度|司法|判例|问责|政策|条例|办法|考核|"
    r"垄断|补贴|关税|制裁|产业|供应链|转型|裁员|破产|亏损|涨价|收费|审批|一刀切|形式主义|"
    r"选举|工会|外交|地缘|撤退|实验|疫苗|论文|科技奖)"
)
_CROSS_BORDER_RE = re.compile(
    r"(?:美国|美帝|欧盟|欧洲|英国|法国|德国|日本|韩国|印度|俄罗斯|乌克兰|以色列|中东|"
    r"越南|新加坡|东南亚|非洲|乌干达|拉美|台湾|国民党|联合国|美联储|跨国|海外|出海|外资|全球)"
)


def classify_topic_bucket(text: str) -> str:
    """Assign a topic summary/title to its primary thematic bucket."""
    s = (text or "").strip()
    best_bucket = "社会切面"
    best_hits = 0
    for bucket in REFERENCE_BUCKETS:
        kws = _BUCKET_KEYWORDS.get(bucket, ())
        hits = sum(1 for kw in kws if kw in s)
        if hits > best_hits:
            best_hits = hits
            best_bucket = bucket
    return best_bucket


def _group_main_episodes(benchmark_data: dict[str, Any], show_type: str = "main") -> list[dict[str, Any]]:
    """Group topic entries in golden_topics.json by episode_num (newest first)."""
    by_ep: dict[int, dict[str, Any]] = {}
    for t in benchmark_data.get("topics") or []:
        if t.get("show_type") != show_type:
            continue
        ep_num = int(t.get("episode_num", 0))
        if ep_num not in by_ep:
            by_ep[ep_num] = {
                "episode_num": ep_num,
                "episode_title": t.get("episode_title", ""),
                "date": t.get("date", ""),
                "summaries": [],
            }
        summ = (t.get("summary") or "").strip()
        if summ:
            by_ep[ep_num]["summaries"].append(summ)

    episodes: list[dict[str, Any]] = []
    for ep_num in sorted(by_ep.keys(), reverse=True):
        ep = by_ep[ep_num]
        combined = f"{ep['episode_title']} {' '.join(ep['summaries'])}".strip()
        ep["combined_text"] = combined
        ep["bucket"] = classify_topic_bucket(combined)
        ep["tokens"] = extract_story_signature_tokens(combined)
        ep["has_numeric"] = bool(_NUMERIC_SIGNAL_RE.search(combined))
        ep["has_contrast"] = bool(_CONTRAST_SIGNAL_RE.search(combined))
        ep["has_structural_tension"] = bool(_STRUCTURAL_TENSION_RE.search(combined))
        ep["has_cross_border"] = bool(_CROSS_BORDER_RE.search(combined))
        ep["subtopic_count"] = len(ep["summaries"])
        episodes.append(ep)
    return episodes


def bootstrap_rubric_from_archive(
    benchmark_path: Path = DEFAULT_MAIN_BENCHMARK_PATH,
    rubric_path: Path | None = DEFAULT_RUBRIC_PATH,
    *,
    show_type: str = "main",
) -> dict[str, Any]:
    """Build or refresh a living commentary rubric from synced 《睡前消息》 archive episodes."""
    data = json.loads(benchmark_path.read_text(encoding="utf-8"))
    episodes = _group_main_episodes(data, show_type=show_type)
    if not episodes:
        raise ValueError(f"No episodes with show_type={show_type!r} found in {benchmark_path}")

    n = len(episodes)
    bucket_counts = Counter(ep["bucket"] for ep in episodes)
    bucket_shares = {b: round(bucket_counts.get(b, 0) / n, 4) for b in REFERENCE_BUCKETS}

    # Smooth empirical shares into scoring weights (floor 0.08 so no bucket is ever starved)
    raw_weights = {b: max(0.08, bucket_shares[b]) for b in REFERENCE_BUCKETS}
    w_total = sum(raw_weights.values())
    bucket_weights = {b: round(v / w_total, 4) for b, v in raw_weights.items()}

    token_freq = Counter(tok for ep in episodes for tok in ep["tokens"])
    top_entities = [tok for tok, _ in token_freq.most_common(25)]

    signals = {
        "numeric_rate": round(sum(1 for e in episodes if e["has_numeric"]) / n, 4),
        "contrast_rate": round(sum(1 for e in episodes if e["has_contrast"]) / n, 4),
        "structural_tension_rate": round(sum(1 for e in episodes if e["has_structural_tension"]) / n, 4),
        "cross_border_rate": round(sum(1 for e in episodes if e["has_cross_border"]) / n, 4),
        "multi_story_synthesis_rate": round(sum(1 for e in episodes if e["subtopic_count"] >= 2) / n, 4),
    }

    now_iso = datetime.now(timezone.utc).isoformat()
    rubric: dict[str, Any] = {
        "version": 1,
        "updated_at": now_iso,
        "peer_show": "睡前消息" if show_type == "main" else show_type,
        "source_benchmark": str(benchmark_path),
        "source_episodes_analyzed": n,
        "episode_range": [episodes[-1]["episode_num"], episodes[0]["episode_num"]],
        "bucket_shares_empirical": bucket_shares,
        "bucket_weights": bucket_weights,
        "signal_profile": signals,
        "dimension_weights": {
            "bucket_fit": 25.0,
            "structural_tension": 30.0,
            "numeric_and_contrast": 20.0,
            "cross_border_or_comparative": 10.0,
            "blind_spot_boost": 15.0,
        },
        "top_peer_entities": top_entities,
        "active_blind_spot_tokens": [],
        "differentiation_wins": [],
        "history_log": [
            {
                "version": 1,
                "timestamp": now_iso,
                "action": "bootstrap_from_archive",
                "summary": (
                    f"Bootstrapped from {n} {show_type} episodes "
                    f"(#{episodes[-1]['episode_num']}-#{episodes[0]['episode_num']}); "
                    f"top buckets: {', '.join(f'{k}({v:.0%})' for k, v in sorted(bucket_shares.items(), key=lambda kv: -kv[1])[:3])}"
                ),
            }
        ],
    }

    if rubric_path is not None:
        rubric_path.parent.mkdir(parents=True, exist_ok=True)
        rubric_path.write_text(json.dumps(rubric, ensure_ascii=False, indent=2), encoding="utf-8")
    return rubric


def score_candidate_with_rubric(
    candidate: dict[str, Any],
    rubric: dict[str, Any],
    *,
    reference_date: datetime | None = None,
) -> dict[str, Any]:
    """Dynamically score one candidate topic using the current live rubric."""
    title = (candidate.get("title") or "").strip()
    summary = (candidate.get("summary") or "").strip()
    text = f"{title} {summary}".strip()
    bucket = classify_topic_bucket(text)
    tokens = extract_story_signature_tokens(text)

    dw = rubric.get("dimension_weights") or {}
    bw = rubric.get("bucket_weights") or {}
    max_bw = max(bw.values()) if bw else 1.0
    bucket_score = float(dw.get("bucket_fit", 25.0)) * (float(bw.get(bucket, 0.1)) / max(0.01, max_bw))

    tension_hits = len(_STRUCTURAL_TENSION_RE.findall(text))
    tension_score = min(float(dw.get("structural_tension", 30.0)), tension_hits * 10.0)

    num_hit = 1.0 if _NUMERIC_SIGNAL_RE.search(text) else 0.0
    con_hit = 1.0 if _CONTRAST_SIGNAL_RE.search(text) else 0.0
    num_con_score = float(dw.get("numeric_and_contrast", 20.0)) * (0.55 * num_hit + 0.45 * con_hit)

    cb_score = float(dw.get("cross_border_or_comparative", 10.0)) if _CROSS_BORDER_RE.search(text) else 0.0

    blind_tokens = set(rubric.get("active_blind_spot_tokens") or [])
    matched_blind = sorted(set(tokens) & blind_tokens)
    blind_score = min(float(dw.get("blind_spot_boost", 15.0)), len(matched_blind) * 7.5)

    # Freshness advisory (non-rigid: flags stale topics >14 days without fresh trigger)
    stale_warning = False
    age_days: int | None = None
    date_str = (candidate.get("date") or "").strip()
    if date_str:
        try:
            dt = datetime.strptime(date_str[:10], "%Y-%m-%d").replace(tzinfo=timezone.utc)
            ref = reference_date or datetime.now(timezone.utc)
            age_days = max(0, (ref - dt).days)
            if age_days > 14:
                stale_warning = True
        except ValueError:
            pass

    total = round(bucket_score + tension_score + num_con_score + cb_score + blind_score, 2)
    return {
        "title": title,
        "summary": summary,
        "date": date_str,
        "bucket": bucket,
        "tokens": tokens,
        "score": total,
        "breakdown": {
            "bucket_fit": round(bucket_score, 2),
            "structural_tension": round(tension_score, 2),
            "numeric_and_contrast": round(num_con_score, 2),
            "cross_border_or_comparative": round(cb_score, 2),
            "blind_spot_boost": round(blind_score, 2),
        },
        "matched_blind_spot_tokens": matched_blind,
        "age_days": age_days,
        "stale_warning": stale_warning,
    }


def load_our_topics_from_json(path: Path) -> list[dict[str, Any]]:
    """Normalize either a manual topic list or raw `citeline shortlist` JSON output into retro topics."""
    raw = json.loads(path.read_text(encoding="utf-8-sig"))
    if isinstance(raw, list):
        entries = raw
    elif isinstance(raw, dict):
        entries = raw.get("topics") or raw.get("candidates") or raw.get("items") or raw.get("clusters") or []
    else:
        entries = []

    normalized: list[dict[str, Any]] = []
    for ent in entries:
        if not isinstance(ent, dict):
            continue
        title = (ent.get("title") or ent.get("headline") or ent.get("topic") or ent.get("keyword") or "").strip()
        summary = (ent.get("summary") or ent.get("rationale") or ent.get("reason") or ent.get("description") or "").strip()
        if not summary and isinstance(ent.get("items"), list):
            summary = " ".join(str(x.get("title", "")) for x in ent["items"][:3] if isinstance(x, dict)).strip()
        date_str = str(ent.get("date") or ent.get("published_at") or ent.get("latest_at") or "")[:10]
        if title or summary:
            normalized.append({"title": title or summary[:40], "summary": summary, "date": date_str})
    return normalized


def _token_overlap(tokens_a: list[str], tokens_b: list[str]) -> list[str]:
    set_a, set_b = set(tokens_a), set(tokens_b)
    direct = sorted(set_a & set_b)
    if direct:
        return direct
    # Substring fallback for 2+ char entities (e.g. "埃博拉" vs "埃博拉病毒")
    hits: list[str] = []
    for a in set_a:
        if len(a) < 2:
            continue
        for b in set_b:
            if len(b) >= 2 and (a in b or b in a):
                hits.append(a if len(a) <= len(b) else b)
    return sorted(set(hits))


def _fmt_rate_pct(value: float | None) -> str:
    if value is None:
        return "-"
    pct = value * 100.0 if 0.0 <= value <= 1.0 else value
    return f"{pct:.1f}%"


def sync_episode_performance_to_memory(
    memory_db: Path,
    *,
    episode_key: str = "",
    bvid: str = "",
    platform: str = "bilibili",
    snapshot_date: str | None = None,
    views: int = 0,
    play: int | None = None,
    likes: int = 0,
    coins: int = 0,
    favorites: int = 0,
    danmaku: int = 0,
    replies: int = 0,
    shares: int = 0,
    ctr: float | None = None,
    retention: float | None = None,
    avg_watch_sec: float | None = None,
    extra: dict[str, Any] | None = None,
    note: str = "",
) -> dict[str, Any]:
    """Record a single episode's real performance metrics summary into channel_memory.db."""
    from citeline.memory import ChannelMemoryStore

    store = ChannelMemoryStore(memory_db)
    return store.record_episode_performance(
        episode_key=episode_key,
        bvid=bvid,
        platform=platform,
        snapshot_date=snapshot_date,
        views=views,
        play=play,
        likes=likes,
        coins=coins,
        favorites=favorites,
        danmaku=danmaku,
        replies=replies,
        shares=shares,
        ctr=ctr,
        retention=retention,
        avg_watch_sec=avg_watch_sec,
        extra=extra,
        note=note,
    )


def build_performance_summary(performance_rows: list[dict[str, Any]]) -> dict[str, Any]:
    """Aggregate episode performance rows into a deterministic summary for retro reports."""
    rows = [r for r in performance_rows if isinstance(r, dict)]
    if not rows:
        return {
            "episodes_tracked": 0,
            "total_views": 0,
            "avg_views": 0.0,
            "avg_ctr": None,
            "avg_retention": None,
            "episodes": [],
        }

    normalized: list[dict[str, Any]] = []
    for r in rows:
        views = int(r.get("views", r.get("view", r.get("play", 0))) or 0)
        ctr_val = float(r["ctr"]) if r.get("ctr") is not None else None
        ret_val = float(r["retention"]) if r.get("retention") is not None else None
        extra = r.get("extra") if isinstance(r.get("extra"), dict) else {}
        title = str(r.get("episode_title") or r.get("title") or extra.get("title") or r.get("episode_key") or "")
        normalized.append(
            {
                "episode_key": str(r.get("episode_key") or r.get("episode_id") or r.get("bvid") or ""),
                "title": title,
                "bvid": str(r.get("bvid") or ""),
                "platform": str(r.get("platform") or "bilibili"),
                "snapshot_date": str(r.get("snapshot_date") or ""),
                "views": views,
                "likes": int(r.get("likes", r.get("like", 0)) or 0),
                "coins": int(r.get("coins", r.get("coin", 0)) or 0),
                "favorites": int(r.get("favorites", r.get("favorite", 0)) or 0),
                "ctr": ctr_val,
                "retention": ret_val,
                "avg_watch_sec": float(r["avg_watch_sec"]) if r.get("avg_watch_sec") is not None else None,
            }
        )

    total_views = sum(x["views"] for x in normalized)
    ctrs = [x["ctr"] for x in normalized if x["ctr"] is not None]
    rets = [x["retention"] for x in normalized if x["retention"] is not None]
    return {
        "episodes_tracked": len(normalized),
        "total_views": total_views,
        "avg_views": round(total_views / len(normalized), 1),
        "avg_ctr": round(sum(ctrs) / len(ctrs), 4) if ctrs else None,
        "avg_retention": round(sum(rets) / len(rets), 4) if rets else None,
        "episodes": normalized,
    }


def run_commentary_retro(
    our_topics: list[dict[str, Any]],
    *,
    benchmark_path: Path = DEFAULT_MAIN_BENCHMARK_PATH,
    rubric_path: Path = DEFAULT_RUBRIC_PATH,
    peer_count: int = 10,
    show_type: str = "main",
    apply_update: bool = False,
    report_md_path: Path | None = None,
    memory_db: Path | None = None,
    performance_metrics: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Compare our episode/candidate topics against the latest `peer_count` peer episodes.

    Produces:
    - `matched_hits`: overlapping structural topics
    - `peer_blind_spots`: peer episodes we missed
    - `differentiation_wins`: high-scoring unique topics we spotted that peers did not cover
    If `apply_update=True`, gently updates `rubric_path` (bounded step + history_log).
    """
    if rubric_path.is_file():
        rubric = json.loads(rubric_path.read_text(encoding="utf-8"))
    else:
        rubric = bootstrap_rubric_from_archive(benchmark_path, rubric_path if apply_update else None, show_type=show_type)

    bench_data = json.loads(benchmark_path.read_text(encoding="utf-8"))
    peer_eps = _group_main_episodes(bench_data, show_type=show_type)[: max(1, peer_count)]

    scored_ours = [score_candidate_with_rubric(t, rubric) for t in our_topics]

    matched_hits: list[dict[str, Any]] = []
    peer_blind_spots: list[dict[str, Any]] = []
    matched_our_indices: set[int] = set()

    for pep in peer_eps:
        best_idx = -1
        best_overlap: list[str] = []
        for idx, ot in enumerate(scored_ours):
            ov = _token_overlap(ot["tokens"], pep["tokens"])
            if len(ov) > len(best_overlap):
                best_overlap = ov
                best_idx = idx
        if best_idx >= 0 and len(best_overlap) >= 1:
            matched_our_indices.add(best_idx)
            matched_hits.append(
                {
                    "peer_episode": pep["episode_num"],
                    "peer_title": pep["episode_title"],
                    "our_title": scored_ours[best_idx]["title"],
                    "overlap_tokens": best_overlap[:6],
                    "bucket": pep["bucket"],
                }
            )
        else:
            peer_blind_spots.append(
                {
                    "peer_episode": pep["episode_num"],
                    "peer_title": pep["episode_title"],
                    "date": pep["date"],
                    "bucket": pep["bucket"],
                    "key_tokens": pep["tokens"][:6],
                    "has_structural_tension": pep["has_structural_tension"],
                    "has_numeric": pep["has_numeric"],
                }
            )

    differentiation_wins: list[dict[str, Any]] = []
    for idx, ot in enumerate(scored_ours):
        if idx in matched_our_indices:
            continue
        if ot["score"] >= 45.0:
            differentiation_wins.append(
                {
                    "our_title": ot["title"],
                    "bucket": ot["bucket"],
                    "score": ot["score"],
                    "stale_warning": ot["stale_warning"],
                    "breakdown": ot["breakdown"],
                }
            )

    recall_rate = round(len(matched_hits) / max(1, len(peer_eps)), 4)

    # Compute gentle, bounded rubric weight adjustment proposals
    missed_buckets = Counter(b["bucket"] for b in peer_blind_spots)
    old_weights = dict(rubric.get("bucket_weights") or {})
    proposed_weights = dict(old_weights)
    if missed_buckets:
        for b, cnt in missed_buckets.items():
            if b in proposed_weights:
                # Bounded gentle nudge (+0.015 per missed episode, capped at +0.04 per retro)
                proposed_weights[b] = proposed_weights[b] + min(0.04, 0.015 * cnt)
        w_sum = sum(proposed_weights.values()) or 1.0
        proposed_weights = {k: round(v / w_sum, 4) for k, v in proposed_weights.items()}

    new_blind_tokens: list[str] = []
    for b in peer_blind_spots:
        for tok in b["key_tokens"][:3]:
            if tok not in new_blind_tokens:
                new_blind_tokens.append(tok)

    updated_version = rubric.get("version", 1)
    if apply_update:
        updated_version = int(rubric.get("version", 1)) + 1
        now_iso = datetime.now(timezone.utc).isoformat()
        rubric["version"] = updated_version
        rubric["updated_at"] = now_iso
        rubric["bucket_weights"] = proposed_weights
        # Keep rolling window of up to 30 active blind-spot tokens so rubric stays fresh
        merged_blind = (new_blind_tokens + list(rubric.get("active_blind_spot_tokens") or []))[:30]
        rubric["active_blind_spot_tokens"] = list(dict.fromkeys(merged_blind))
        wins_hist = list(rubric.get("differentiation_wins") or [])
        for w in differentiation_wins:
            wins_hist.insert(0, {"date": now_iso[:10], "title": w["our_title"], "bucket": w["bucket"], "score": w["score"]})
        rubric["differentiation_wins"] = wins_hist[:30]
        rubric.setdefault("history_log", []).append(
            {
                "version": updated_version,
                "timestamp": now_iso,
                "action": "peer_retro_update",
                "peer_count": len(peer_eps),
                "matched_hits": len(matched_hits),
                "peer_blind_spots": len(peer_blind_spots),
                "differentiation_wins": len(differentiation_wins),
                "recall_rate": recall_rate,
                "missed_buckets": dict(missed_buckets),
            }
        )
        rubric_path.parent.mkdir(parents=True, exist_ok=True)
        rubric_path.write_text(json.dumps(rubric, ensure_ascii=False, indent=2), encoding="utf-8")

    perf_rows: list[dict[str, Any]] = list(performance_metrics or [])
    missing_bvid_fix_commands: list[str] = []
    missing_bvid_reminder = ""
    if memory_db is not None and Path(memory_db).is_file():
        from citeline.memory import ChannelMemoryStore

        mstore = ChannelMemoryStore(Path(memory_db))
        if not perf_rows:
            perf_rows = mstore.list_episode_performance(latest_per_episode=True)
        mst = mstore.stats()
        missing_bvid_fix_commands = list(mst.get("missing_bvid_fix_commands") or [])
        missing_bvid_reminder = str(mst.get("missing_bvid_reminder") or "")

    perf_summary = build_performance_summary(perf_rows) if (perf_rows or memory_db is not None) else None

    result = {
        "ok": True,
        "rubric_version": updated_version,
        "applied": apply_update,
        "peer_episodes_checked": len(peer_eps),
        "our_topics_checked": len(scored_ours),
        "recall_rate": recall_rate,
        "matched_hits": matched_hits,
        "peer_blind_spots": peer_blind_spots,
        "differentiation_wins": differentiation_wins,
        "weight_diff": {
            b: {"before": old_weights.get(b, 0.0), "after": proposed_weights.get(b, 0.0)}
            for b in REFERENCE_BUCKETS
            if old_weights.get(b) != proposed_weights.get(b)
        },
    }
    if perf_summary is not None:
        result["performance_summary"] = perf_summary
    if missing_bvid_fix_commands:
        result["missing_bvid_episodes_count"] = len(missing_bvid_fix_commands)
        result["missing_bvid_fix_commands"] = missing_bvid_fix_commands

    if report_md_path is not None:
        lines = [
            f"# 《引线观察》同期选题复盘报告（Rubric v{updated_version}）",
            "",
            f"- 对照样本：近 **{len(peer_eps)}** 期《{rubric.get('peer_show', '睡前消息')}》 vs 我方 **{len(scored_ours)}** 条候选/选题",
            f"- 同期共鸣命中：**{len(matched_hits)}** 条（召回率 `{recall_rate:.1%}`）",
            f"- 竞品命中但我方遗漏盲区：**{len(peer_blind_spots)}** 条",
            f"- 我方高分差异化/潜在超越选题：**{len(differentiation_wins)}** 条",
            "",
            "## 1. 同期共鸣命中",
        ]
        if matched_hits:
            for h in matched_hits:
                lines.append(f"- [#{h['peer_episode']}] {h['peer_title']} ↔ **{h['our_title']}**（重合实体：`{', '.join(h['overlap_tokens'])}`）")
        else:
            lines.append("- 无")

        lines.append("\n## 2. 竞品盲区（补采与加权线索）")
        for b in peer_blind_spots:
            lines.append(f"- [#{b['peer_episode']} · {b['bucket']}] {b['peer_title']}（关键词：`{', '.join(b['key_tokens'])}`）")

        lines.append("\n## 3. 我方高分差异化选题（保留独立视角）")
        if differentiation_wins:
            for w in differentiation_wins:
                stale_tag = " `[偏旧需补新触发点]`" if w["stale_warning"] else ""
                lines.append(f"- **{w['our_title']}**（{w['bucket']} · 评分 `{w['score']}`）{stale_tag}")
        else:
            lines.append("- 无")

        if perf_summary is not None and perf_summary["episodes_tracked"] > 0:
            lines.append("\n## 4. 我方已发布期次真实表现复盘（B站数据）")
            lines.append(
                f"- 已入库复盘期次：**{perf_summary['episodes_tracked']}** 期 ｜ "
                f"累计播放：**{perf_summary['total_views']}** ｜ "
                f"场均播放：**{perf_summary['avg_views']}** ｜ "
                f"平均 CTR：`{_fmt_rate_pct(perf_summary['avg_ctr'])}` ｜ "
                f"平均留存：`{_fmt_rate_pct(perf_summary['avg_retention'])}`"
            )
            lines.append("")
            lines.append("| 期次 / 标题 | BV号 | 快照日期 | 播放 | 点赞 | 投币 | 收藏 | CTR | 完播/留存 |")
            lines.append("|---|---|---|---:|---:|---:|---:|---:|---:|")
            for ep in perf_summary["episodes"][:15]:
                ep_title = str(ep["title"] or ep["episode_key"]).replace("|", "｜")[:34]
                lines.append(
                    f"| {ep_title} | `{ep['bvid'] or '-'}` | {ep['snapshot_date'] or '-'} | "
                    f"{ep['views']} | {ep['likes']} | {ep['coins']} | {ep['favorites']} | "
                    f"{_fmt_rate_pct(ep['ctr'])} | {_fmt_rate_pct(ep['retention'])} |"
                )

        if missing_bvid_reminder:
            lines.append("\n## 5. 未补录 BV 号提醒")
            lines.append(missing_bvid_reminder)

        report_md_path.parent.mkdir(parents=True, exist_ok=True)
        report_md_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
        result["report_md"] = str(report_md_path)

    return result
