"""Hybrid cross-episode memory recall (Entity overlap + FTS5 + Salient Bigrams + Open-Prediction Boost).

Generates restrained, 《睡前消息》-style callback briefs (`callback_brief.md`) for
Gate 1 research and `related_episodes` payloads for `publish_pack.py`.
"""
from __future__ import annotations

from collections import Counter
import re
from typing import Any

from citeline.memory.history import _jaccard, _salient_bigrams

from .ingest import extract_entities
from .store import ChannelMemoryStore

_TOKEN_RE = re.compile(r"[\u4e00-\u9fff]{2,}|[A-Za-z0-9]{2,}")

_OPENING_ALTERNATIVES: list[tuple[str, str]] = [
    ("webpage_evidence", "原件直击（webpage_evidence）"),
    ("motion_clip:MicroBillLedger", "微观账单（MicroBillLedger）"),
    ("html_svg", "反常识大数字 / 定制图（html_svg）"),
    ("real_photo", "实景切入（real_photo）"),
]


def build_visual_cooling_advice(recent_profiles: list[dict[str, Any]]) -> list[str]:
    """Generate cross-episode opening/template cooling suggestions from recent visual profiles."""
    if not recent_profiles:
        return []
    window_2 = [
        str((item.get("visual_profile") or {}).get("opening_style") or "").strip()
        for item in recent_profiles[:2]
    ]
    window_2 = [s for s in window_2 if s]
    window_3 = [
        str((item.get("visual_profile") or {}).get("opening_style") or "").strip()
        for item in recent_profiles[:3]
    ]
    window_3 = [s for s in window_3 if s]

    counts_2 = Counter(window_2)
    counts_3 = Counter(window_3)
    repeated = [style for style, cnt in counts_2.items() if cnt >= 2]
    if not repeated:
        repeated = [style for style, cnt in counts_3.items() if cnt >= 2]

    used_set = set(window_3)
    alternatives = [label for key, label in _OPENING_ALTERNATIVES if key not in used_set]
    if not alternatives:
        alternatives = [label for _, label in _OPENING_ALTERNATIVES]
    alt_str = " / ".join(alternatives[:3])

    advice: list[str] = []
    if repeated:
        for style in repeated:
            advice.append(
                f"⚠️ **冷却建议**：开场形态 `{style}` 在近 1–2 期（或近 3 期）已重复使用，"
                f"本期建议主动冷却并切换为：{alt_str}。"
            )
    elif window_2:
        advice.append(
            f"上一期开场形态为 `{window_2[0]}`，本期可优先轮换至：{alt_str}。"
        )
    return advice


def render_visual_profile_section(recent_profiles: list[dict[str, Any]]) -> str:
    """Render the Markdown block for recent visual profiles and cooling recommendations."""
    lines = ["## 近 3 期视觉画像与本期冷却建议", ""]
    if not recent_profiles:
        lines.append("暂无已记录的近 3 期视觉画像（入库含 `cards_spec.yaml` 或 `storyboard.json` 的剧集后自动填充）。")
        lines.append("")
        return "\n".join(lines)

    for item in recent_profiles[:3]:
        ep_num = item.get("episode_num")
        ep_id = str(item.get("episode_id") or "")
        title = str(item.get("title") or ep_id)
        label = f"第{ep_num}期" if ep_num is not None else ep_id
        vp = item.get("visual_profile") or {}
        opening = str(vp.get("opening_style") or "-")
        hero = str(vp.get("hero_motif") or "-")
        remotion_mix = vp.get("remotion_mix") or {}
        card_type_mix = vp.get("card_type_mix") or {}
        svg_cnt = int(vp.get("custom_svg_count") or 0)
        media_cnt = int(vp.get("real_media_count") or 0)

        remotion_str = ", ".join(f"{k}:{v}" for k, v in remotion_mix.items()) if remotion_mix else "无"
        type_str = ", ".join(f"{k}:{v}" for k, v in card_type_mix.items()) if card_type_mix else "无"
        lines.append(
            f"- **{label}**《{title}》｜开场：`{opening}` ｜ Hero Motif：`{hero}` ｜ "
            f"积木分布：{remotion_str} ｜ 卡片类型：{type_str} ｜ 原创图数：`{svg_cnt}` ｜ 实景媒体数：`{media_cnt}`"
        )

    lines.append("")
    for tip in build_visual_cooling_advice(recent_profiles):
        lines.append(f"- {tip}")
    lines.append("")
    return "\n".join(lines)


def _query_terms(query: str) -> list[str]:
    ents = [name for name, _, _ in extract_entities(query)]
    words = _TOKEN_RE.findall(query)
    # Also include 2-char salient bigrams for Chinese substring recall in FTS5
    bgs = list(_salient_bigrams(query))[:12]
    return list(dict.fromkeys(ents + words + bgs))


def recall_related_memory(
    store: ChannelMemoryStore,
    query: str,
    *,
    exclude_episode_id: str = "",
    exclude_parent_key: str = "",
    include_abandoned: bool = False,
    show_type: str = "guancha",
    top_k: int = 3,
    min_score: float = 0.14,
) -> list[dict[str, Any]]:
    """Retrieve top-K prior episodes/items related to a new topic/news query."""
    q_clean = (query or "").strip()
    if not q_clean:
        return []

    recent_visual_profiles = store.get_recent_visual_profiles(show_type=show_type, limit=3)
    visual_cooling_advice = build_visual_cooling_advice(recent_visual_profiles)

    q_entities = {name for name, _, _ in extract_entities(q_clean, title=q_clean, max_entities=12)}
    q_bigrams = _salient_bigrams(q_clean)
    fts_scores = store.fts_search_episode_ids(_query_terms(q_clean), limit=24)

    episodes = store.list_episodes(include_abandoned=include_abandoned)
    ranked: list[dict[str, Any]] = []

    for ep in episodes:
        ep_id = str(ep["episode_id"])
        parent_key = str(ep.get("parent_episode_key") or "")
        if not include_abandoned and str(ep.get("status") or "published").strip().lower() == "abandoned":
            continue
        if exclude_episode_id and ep_id == exclude_episode_id:
            continue
        if exclude_parent_key and (parent_key == exclude_parent_key or ep_id == exclude_parent_key):
            continue

        ep_ent_map = {str(e["name"]): float(e.get("weight", 1.0)) for e in (ep.get("entities") or [])}
        # Also allow substring match for entities directly mentioned in query
        matched_entities = sorted(
            name for name in ep_ent_map if (name in q_entities or name in q_clean)
        )
        ent_score = min(1.0, sum(ep_ent_map[n] for n in matched_entities) / 3.5) if matched_entities else 0.0

        ep_title = str(ep.get("item_title") or ep.get("title") or "")
        ep_summary = str(ep.get("summary") or "")
        ep_text = f"{ep_title} {ep_summary} " + " ".join(
            str(c.get("statement", "")) for c in (ep.get("claims") or [])[:6]
        )
        title_jaccard = round(_jaccard(q_bigrams, _salient_bigrams(ep_title)), 4)
        bg_score = max(title_jaccard, _jaccard(q_bigrams, _salient_bigrams(ep_text)))
        fts_score = float(fts_scores.get(ep_id, 0.0))

        # Check matching open predictions / warnings (require bigram overlap or >=2 matched entities to avoid single-word noise)
        open_claims = [c for c in (ep.get("claims") or []) if c.get("status") == "open"]
        matched_claims: list[dict[str, Any]] = []
        for c in open_claims:
            st = str(c.get("statement", ""))
            c_ov = _jaccard(q_bigrams, _salient_bigrams(st))
            ent_hits = [n for n in matched_entities if n in st]
            if c_ov >= 0.08 or len(ent_hits) >= 2 or (len(ent_hits) == 1 and bg_score >= 0.05):
                matched_claims.append(c)
        open_boost = 0.16 if matched_claims else 0.0

        total_score = round(0.50 * ent_score + 0.30 * bg_score + 0.20 * fts_score + open_boost, 4)
        if total_score < min_score:
            continue

        # Select top 4 most relevant baseline metrics
        matched_metrics: list[dict[str, Any]] = []
        for m in ep.get("metrics") or []:
            mk = str(m.get("metric_key", ""))
            if any(n in mk for n in matched_entities) or _jaccard(q_bigrams, _salient_bigrams(mk)) >= 0.06:
                matched_metrics.append(m)
        if not matched_metrics:
            matched_metrics = (ep.get("metrics") or [])[:3]

        show_type = str(ep.get("show_type") or "guancha")
        show_label = "引线观察" if show_type == "guancha" else "引线简报"
        ep_num = ep.get("episode_num")
        ep_label = f"《{show_label}》第{ep_num}期" if ep_num else f"《{show_label}》({ep_id})"
        source_badge = f"[{show_label}·第{ep_num}期]" if ep_num else f"[{show_label}·{parent_key or ep_id}]"
        badge = "[合订本可核验]" if matched_claims else "[往期背景对照]"

        ranked.append(
            {
                "episode_id": ep_id,
                "show_type": show_type,
                "show_label": show_label,
                "source_badge": source_badge,
                "episode_num": ep_num,
                "item_index": int(ep.get("item_index") or 0),
                "item_title": ep_title,
                "parent_episode_key": parent_key,
                "episode_label": ep_label,
                "title": ep_title,
                "summary": ep_summary,
                "published_at": ep.get("published_at") or "",
                "bvid": ep.get("bvid") or "",
                "score": total_score,
                "title_jaccard": title_jaccard,
                "entity_score": round(ent_score, 4),
                "bigram_score": round(bg_score, 4),
                "fts_score": round(fts_score, 4),
                "badge": badge,
                "matched_entities": matched_entities,
                "matched_open_claims": matched_claims[:3],
                "baseline_metrics": matched_metrics[:4],
                "callback_hint": (
                    f"可在口播中克制带一句（≤15字）：例如“我们在{ep_label}算过这笔账/提示过这个风险”，"
                    f"并将往期链接放入简介底部【相关往期回顾】。"
                ),
                "recent_visual_profiles": recent_visual_profiles,
                "visual_cooling_advice": visual_cooling_advice,
            }
        )

    ranked.sort(key=lambda x: x["score"], reverse=True)
    return ranked[: max(1, int(top_k))]


def render_callback_brief(
    query: str,
    matches: list[dict[str, Any]],
    *,
    store: ChannelMemoryStore | None = None,
    recent_visual_profiles: list[dict[str, Any]] | None = None,
    show_type: str = "guancha",
) -> str:
    """Render a concise Markdown callback brief for Gate 1 research & drafting."""
    resolved_profiles = recent_visual_profiles
    if resolved_profiles is None:
        if store is not None:
            resolved_profiles = store.get_recent_visual_profiles(show_type=show_type, limit=3)
        elif matches and isinstance(matches[0].get("recent_visual_profiles"), list):
            resolved_profiles = matches[0]["recent_visual_profiles"]
        else:
            resolved_profiles = []

    lines = [
        "# 跨期回溯底账卡（Channel Memory Callback Brief）",
        "",
        f"> **查询选题**：{query.strip()}",
        f"> **命中往期数**：{len(matches)} 条（严格克制：仅在确有前后对照/预测兑现价值时于口播轻带 1 句，导流放简介底部）",
        "",
    ]
    if not matches:
        lines.append("未命中高相关往期记录，本期为全新独立议题。")
        lines.append("")
        if resolved_profiles:
            lines.append(render_visual_profile_section(resolved_profiles))
        return "\n".join(lines).rstrip() + "\n"

    for idx, m in enumerate(matches, start=1):
        bvid_str = f" ｜ `{m['bvid']}`" if m.get("bvid") else ""
        lines.append(f"## {idx}. {m['badge']} {m['episode_label']}：{m['title']}{bvid_str}")
        lines.append(f"- **发布日期**：{m.get('published_at', '')} ｜ **匹配度**：`{m['score']:.3f}`")
        if m.get("matched_entities"):
            lines.append(f"- **重合实体**：{', '.join(m['matched_entities'])}")
        if m.get("matched_open_claims"):
            lines.append("- **待核验的往期判断 / 预测**：")
            for c in m["matched_open_claims"]:
                ts = f"[{c['chapter_ts']}] " if c.get("chapter_ts") else ""
                lines.append(f"  - `#{c['claim_id']}` ({c['kind']}/{c['status']}) {ts}{c['statement']}")
        if m.get("baseline_metrics"):
            lines.append("- **往期基线数据（可用于算跨期差值）**：")
            for mt in m["baseline_metrics"]:
                per = f"[{mt['period_label']}] " if mt.get("period_label") else ""
                tag = " *(历史基线，已被新期替代)*" if mt.get("invalidated_at") else ""
                lines.append(f"  - {per}{mt['metric_key']} -> **{mt['raw_value']}**{tag}")
        lines.append(f"- **克制口播建议**：{m['callback_hint']}")
        lines.append("")
    if resolved_profiles:
        lines.append(render_visual_profile_section(resolved_profiles))
    return "\n".join(lines)


PROGRESS_TRIGGER_WORDS: tuple[str, ...] = (
    "约谈", "通报", "批捕", "留置", "起诉", "宣判", "提级", "立案",
    "回应", "道歉", "整改", "落地", "生效", "实施", "新规", "二审",
    "最新", "进展", "后续", "反转", "辟谣", "复查", "暂停", "恢复",
)


def _days_between_iso(prior_date: str, ref_date: Any = None) -> int:
    from datetime import date, datetime, timezone

    if isinstance(ref_date, datetime):
        ref_d = ref_date.date()
    elif isinstance(ref_date, date):
        ref_d = ref_date
    elif isinstance(ref_date, str) and len(ref_date.strip()) >= 10:
        try:
            ref_d = date.fromisoformat(ref_date.strip()[:10])
        except ValueError:
            ref_d = datetime.now(timezone.utc).date()
    else:
        ref_d = datetime.now(timezone.utc).date()

    s = (prior_date or "").strip()[:10]
    if len(s) == 10:
        try:
            return max(0, (ref_d - date.fromisoformat(s)).days)
        except ValueError:
            pass
    return 0


def classify_continuity(
    title: str,
    summary: str,
    store: ChannelMemoryStore,
    *,
    ref_date: Any = None,
    exclude_episode_id: str = "",
    exclude_parent_key: str = "",
) -> tuple[str, dict[str, Any] | None]:
    """Three-factor continuity classifier (`NEW` | `FOLLOWUP_CANDIDATE` | `DUPLICATE_SUSPECT`).

    Combines hybrid recall score + time delta (<=7d / 8-14d / >14d) + progress trigger words
    and open `claims_predictions` without silently dropping candidates.
    """
    query = f"{(title or '').strip()}\n{(summary or '').strip()}".strip()
    if not query:
        return "NEW", None

    hits = recall_related_memory(
        store,
        query,
        exclude_episode_id=exclude_episode_id,
        exclude_parent_key=exclude_parent_key,
        top_k=3,
        min_score=0.25,
    )
    if not hits:
        return "NEW", None

    top = hits[0]
    score = float(top.get("score") or 0.0)
    if score < 0.30:
        return "NEW", None

    title_j = float(top.get("title_jaccard") or 0.0)
    prior_title_str = str(top.get("item_title") or top.get("title") or "")
    days_since = _days_between_iso(str(top.get("published_at") or ""), ref_date=ref_date)
    probe_text = f"{title or ''} {summary or ''}"
    # Only treat progress trigger words as NEW progress if not already verbatim in the prior title
    # (prevents an identical copy of an "约谈/通报" headline from bypassing DUPLICATE_SUSPECT)
    matched_cues = [
        w for w in PROGRESS_TRIGGER_WORDS
        if w in probe_text and (w not in prior_title_str or days_since > 2)
    ]
    if title_j >= 0.75 and days_since <= 14:
        matched_cues = []
    has_progress_cue = bool(matched_cues)
    has_open_claim = bool(top.get("matched_open_claims"))

    # Build compact 1-line baseline / open claim preview
    open_claims = top.get("matched_open_claims") or []
    metrics = top.get("baseline_metrics") or []
    if open_claims:
        baseline_preview = str(open_claims[0].get("statement") or "")[:64]
    elif metrics:
        m0 = metrics[0]
        baseline_preview = f"{m0.get('metric_key', '')}: {m0.get('raw_value', '')}"[:64]
    else:
        baseline_preview = str(top.get("summary") or top.get("item_title") or "")[:64]

    if (
        days_since <= 14
        and not has_progress_cue
        and (score >= 0.55 or (score >= 0.45 and title_j >= 0.35))
    ):
        status = "DUPLICATE_SUSPECT"
        reason = f"近{days_since}天内高重合(score={score:.2f}, title_j={title_j:.2f})且无进展触发词"
    elif has_progress_cue or has_open_claim or days_since > 7:
        status = "FOLLOWUP_CANDIDATE"
        reasons: list[str] = []
        if has_progress_cue:
            reasons.append(f"进展词:{'/'.join(matched_cues[:2])}")
        if has_open_claim:
            reasons.append("命中未决悬念")
        if days_since > 7:
            reasons.append(f"距上次{days_since}天")
        reason = "、".join(reasons)
    else:
        status = "FOLLOWUP_CANDIDATE"
        reason = f"跨期实体重合(score={score:.2f})"

    match_info: dict[str, Any] = {
        "episode_id": str(top.get("episode_id") or ""),
        "show_type": str(top.get("show_type") or ""),
        "show_label": str(top.get("show_label") or ""),
        "source_badge": str(top.get("source_badge") or top.get("episode_label") or ""),
        "episode_num": top.get("episode_num"),
        "item_index": int(top.get("item_index") or 0),
        "item_title": str(top.get("item_title") or top.get("title") or ""),
        "published_at": str(top.get("published_at") or ""),
        "days_since": days_since,
        "score": round(score, 4),
        "title_jaccard": round(title_j, 4),
        "matched_entities": list(top.get("matched_entities") or [])[:5],
        "baseline_or_claim": baseline_preview,
        "reason": reason,
        "bvid": str(top.get("bvid") or ""),
    }
    return status, match_info

