"""Bilibili publish-pack generator for 《引线观察》 long-form commentary episodes.

Produces 1:1 chapter timestamps aligned with `renderer.py` + deduplicated article-level
reference URLs from `verified_facts.json`, outputting `bilibili_description.txt` and
`publish_pack.json`.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any


def _fmt_ts(sec: float) -> str:
    s = max(0, int(round(sec)))
    mm, ss = divmod(s, 60)
    hh, mm = divmod(mm, 60)
    return f"{hh:02d}:{mm:02d}:{ss:02d}" if hh > 0 else f"{mm:02d}:{ss:02d}"


def compute_chapter_timestamps(
    manifest: dict[str, Any],
    chapters_cfg: list[dict[str, Any]] | None,
) -> list[dict[str, Any]]:
    """Compute 1:1 chapter start/end timestamps matching `renderer.py` chapter bar."""
    sentences = manifest.get("sentences") or []
    full_duration = float(manifest.get("duration_sec") or manifest.get("duration") or 0.0)
    if not chapters_cfg:
        return [{"id": 1, "label": "全片正文", "start_sec": 0.0, "start_ts": "00:00", "end_sec": full_duration}]

    turn_to_cid: dict[int, int] = {}
    for ch in chapters_cfg:
        for t_i in ch.get("turns", []):
            turn_to_cid[int(t_i)] = int(ch["id"])

    bounds: dict[int, list[float]] = {}
    for s in sentences:
        cid = turn_to_cid.get(int(s.get("turn_idx", 1)), int(chapters_cfg[0]["id"]))
        a, b = float(s.get("a", 0.0)), float(s.get("b", 0.0))
        if cid not in bounds:
            bounds[cid] = [a, b]
        else:
            bounds[cid][0] = min(bounds[cid][0], a)
            bounds[cid][1] = max(bounds[cid][1], b)

    spans: list[dict[str, Any]] = []
    cursor = 0.0
    for i, ch in enumerate(chapters_cfg):
        cid = int(ch["id"])
        st = 0.0 if i == 0 else cursor
        en = full_duration if i == len(chapters_cfg) - 1 else (
            bounds[cid][1] if cid in bounds else st + full_duration / max(1, len(chapters_cfg))
        )
        if i < len(chapters_cfg) - 1:
            next_cid = int(chapters_cfg[i + 1]["id"])
            if next_cid in bounds:
                en = max(en, bounds[next_cid][0])
        en = min(full_duration, max(st + 1.0, en)) if full_duration > 0 else st
        spans.append(
            {
                "id": cid,
                "label": str(ch.get("label", f"章节{cid}")),
                "start_sec": round(st, 2),
                "start_ts": _fmt_ts(st),
                "end_sec": round(en, 2),
            }
        )
        cursor = en
    return spans


_TRAILING_PARTICLES = set("与和及的在被把从为了着过于向对等或而但却也都就还")
_TAG_STOPWORDS = {
    "问题", "情况", "部门", "有关", "方面", "工作", "制度", "机制", "事件", "报道",
    "新闻", "消息", "通知", "公告", "文件", "内容", "时间", "方式", "地方", "人员",
    "企业", "公司", "中国", "全国", "社会", "进行", "开展", "出现", "发生", "导致",
    "通道", "变成", "如何", "为何", "什么", "穿透", "背后", "真实", "全面", "最新",
}
_COMMENTARY_DOMAIN_TAGS: tuple[tuple[str, str], ...] = (
    ("濒死病猪", "食品安全"),
    ("病死猪", "食品安全"),
    ("病猪", "食品安全"),
    ("食安", "食品安全"),
    ("屠宰", "生猪屠宰"),
    ("假耳标", "假耳标"),
    ("耳标", "检疫监管"),
    ("检疫", "检疫监管"),
    ("兽医", "动物防疫"),
    ("防疫", "动物防疫"),
    ("哈尔滨", "哈尔滨"),
    ("黑龙江", "黑龙江"),
    ("山东", "跨省追责"),
    ("无害化", "财政补贴"),
    ("补贴", "财政补贴"),
    ("监管", "行业监管"),
    ("约谈", "行政问责"),
    ("消费税", "消费税"),
    ("财税", "财税改革"),
    ("养老金", "养老金"),
    ("医保", "医疗保障"),
    ("基层", "基层治理"),
    ("人工智能", "人工智能"),
    ("房地产", "房地产"),
)


def _extract_commentary_main_stem(topic: str) -> str:
    """Extract a clean event/topic stem without trailing punctuation or colon-glued clauses."""
    import re

    core = re.sub(r"^《[^》]+》\s*", "", (topic or "").strip())
    core = re.sub(r"\s+", " ", core).strip()
    # Split on colon first so "主事件名：长副标题？" yields clean "主事件名"
    if "：" in core:
        stem = core.split("：", 1)[0].strip()
    elif ":" in core:
        stem = core.split(":", 1)[0].strip()
    else:
        stem = core
    stem = re.split(r"[？?！!。；;]", stem, maxsplit=1)[0].strip()
    stem = stem.rstrip("，,、：: ")
    if len(stem) > 20:
        # Trim at a comma if available, otherwise clean trim without dangling particle
        if "，" in stem[:20]:
            stem = stem.split("，", 1)[0].strip()
        else:
            stem = stem[:18].rstrip("".join(_TRAILING_PARTICLES) + "，,、 ")
    return stem or "本期深度观察"


def _build_commentary_title_options(
    *,
    show_name: str,
    topic: str,
    override_titles: list[str] | None = None,
) -> list[dict[str, Any]]:
    """Build 3 fluent, <=45-char Chinese title options with zero double-punctuation or mid-word truncation."""
    import re

    if override_titles:
        cleaned = [t.strip() for t in override_titles if t and t.strip()][:3]
        if cleaned:
            labels = ["精修主推", "备选风格二", "备选风格三"]
            return [
                {"style": labels[i] if i < len(labels) else f"备选{i+1}", "title": t, "chars": len(t)}
                for i, t in enumerate(cleaned)
            ]

    core = re.sub(r"^《[^》]+》\s*", "", (topic or "").strip())
    stem = _extract_commentary_main_stem(core)

    # Option 1: full topic if <=45 chars, otherwise stem + crisp hook
    cand1 = f"【{show_name}】{core}"
    if len(cand1) > 45:
        cand1 = f"【{show_name}】{stem}：一层层拆透背后的真实账本"
        if len(cand1) > 45:
            cand1 = f"【{show_name}】{stem}深度复盘"

    # Option 2: macro + institutional analysis (strictly <=45 chars, never hard-chopped)
    cand2 = f"{stem}：真实账本与制度漏洞全复盘｜{show_name}"
    if len(cand2) > 45:
        cand2 = f"{stem}：真实账本与制度漏洞｜{show_name}"
    if len(cand2) > 45:
        cand2 = f"{stem}：深度账本拆解｜{show_name}"

    # Option 3: natural question hook (no colon collision, strictly <=45 chars)
    cand3 = f"复盘{stem}：监管漏洞究竟出在哪个环节？｜{show_name}"
    if len(cand3) > 45:
        cand3 = f"{stem}，漏洞究竟出在哪个环节？｜{show_name}"
    if len(cand3) > 45:
        cand3 = f"{stem}，问题出在哪？｜{show_name}"

    return [
        {"style": "核心反差 / 热点直击", "title": cand1, "chars": len(cand1)},
        {"style": "宏观 + 制度拆解", "title": cand2, "chars": len(cand2)},
        {"style": "悬念提问式", "title": cand3, "chars": len(cand3)},
    ]


def _build_commentary_tags(
    *,
    show_name: str,
    topic: str,
    facts_bundle: dict[str, Any],
    max_tags: int = 10,
) -> list[str]:
    """Extract 8-10 clean 2-6 char search tags from topic & verified_facts (never chopping chapter titles)."""
    import re

    tags: list[str] = []

    def _add(t: str) -> None:
        s = re.sub(r"[\s#【】《》“”\"'：:，,。！？?!0-9A-Za-z._-]+", "", (t or "").strip())
        if not (2 <= len(s) <= 6):
            return
        if s in _TAG_STOPWORDS or s[-1] in _TRAILING_PARTICLES or s[0] in _TRAILING_PARTICLES:
            return
        if s not in tags:
            tags.append(s)

    for seed in (show_name, "深度评述", "社会观察", "社科"):
        _add(seed)

    fact_texts = [
        f"{f.get('source', '')} {f.get('claim', '')} {f.get('text', '')} {f.get('summary', '')}"
        for f in (facts_bundle.get("facts") or [])
        if isinstance(f, dict)
    ]
    corpus = f"{topic} " + " ".join(fact_texts)

    for kw, tag in _COMMENTARY_DOMAIN_TAGS:
        if kw in corpus:
            _add(tag)
        if len(tags) >= max_tags:
            return tags[:max_tags]

    # Use jieba POS tagging on topic + facts to pull clean 2-5 char noun/entity terms
    try:
        import jieba.posseg as pseg

        for word, flag in pseg.cut(topic + " " + " ".join(fact_texts[:12])):
            if flag in ("ns", "nt", "nz", "n", "vn") and 2 <= len(word) <= 5:
                _add(word)
            if len(tags) >= max_tags:
                break
    except Exception:
        pass

    for fallback in ("公共治理", "制度分析", "财经观察", "时事评论", "深度解析"):
        if len(tags) >= 8:
            break
        _add(fallback)

    return tags[:max_tags]


def build_commentary_publish_pack(
    episode_dir: Path,
    *,
    storyboard_path: Path | None = None,
    manifest_path: Path | None = None,
    facts_path: Path | None = None,
    out_dir: Path | None = None,
    show_name: str = "引线观察",
    summary_blurb: str = "",
    related_episodes: list[dict[str, Any]] | None = None,
    title_options_override: list[str] | None = None,
    episode_num: int | None = None,
) -> dict[str, Any]:
    """Generate Bilibili description text (timestamps + verified references), publish_ready.md (7 blocks), and JSON pack."""
    from citeline.produce.publish_pack import (
        _clean_article_title,
        _clean_source_name,
        render_publish_ready_md,
    )

    sb_p = storyboard_path or (episode_dir / "storyboard.json")
    sb = json.loads(sb_p.read_text(encoding="utf-8")) if sb_p.is_file() else {}

    m_p = manifest_path
    if m_p is None:
        for cand_rel in (sb.get("manifest", ""), "audio/vo_manifest.json", "audio/vo_manifest_v3.json"):
            if cand_rel and (episode_dir / cand_rel).is_file():
                m_p = episode_dir / cand_rel
                break
    manifest = json.loads(m_p.read_text(encoding="utf-8")) if (m_p and m_p.is_file()) else {"duration_sec": 0.0, "sentences": []}

    f_p = facts_path or (episode_dir / "verified_facts.json")
    facts_bundle = json.loads(f_p.read_text(encoding="utf-8")) if f_p.is_file() else {}

    topic = str(facts_bundle.get("topic") or manifest.get("topic") or sb.get("episode_tag") or episode_dir.name)
    chapters = compute_chapter_timestamps(manifest, sb.get("chapters"))

    # Deduplicated reference list preserving order, cleaning noisy source suffixes/titles
    references: list[dict[str, str]] = []
    seen_urls: set[str] = set()
    for f in facts_bundle.get("facts") or []:
        url = (f.get("url") or "").strip()
        raw_src = (f.get("source") or f.get("id") or "公开信源").strip()
        src = _clean_article_title(_clean_source_name(raw_src)) or raw_src
        if url and url not in seen_urls:
            seen_urls.add(url)
            references.append({"source": src, "url": url})

    desc_lines: list[str] = [f"【{show_name}】{topic}"]
    if summary_blurb.strip():
        desc_lines.extend(["", summary_blurb.strip()])

    desc_lines.extend(["", "【本期章节】"])
    for ch in chapters:
        desc_lines.append(f"{ch['start_ts']} {ch['label']}")

    if references:
        desc_lines.extend(["", "【一手信源与参考文献】"])
        for idx, ref in enumerate(references, start=1):
            desc_lines.append(f"[{idx}] {ref['source']} {ref['url']}")

    rel_list = [r for r in (related_episodes or []) if r.get("title")]
    if rel_list:
        desc_lines.extend(["", "【相关往期回顾】"])
        for rel in rel_list[:3]:
            ep_lbl = str(rel.get("episode_label") or rel.get("episode_id") or "").strip()
            bvid = str(rel.get("bvid") or "").strip()
            bvid_part = f" {bvid}" if bvid else ""
            prefix = f"{ep_lbl}：" if ep_lbl else ""
            desc_lines.append(f"- {prefix}{rel['title']}{bvid_part}")

    desc_text = "\n".join(desc_lines) + "\n"
    if len(desc_text) > 1950:
        desc_text = desc_text[:1945].rstrip() + "\n…\n"

    target_dir = out_dir or episode_dir
    target_dir.mkdir(parents=True, exist_ok=True)
    desc_path = target_dir / "bilibili_description.txt"
    pack_path = target_dir / "publish_pack.json"
    ready_path = target_dir / "publish_ready.md"
    desc_path.write_text(desc_text, encoding="utf-8")

    recommended_zone = "知识 · 社科·法律·心理"
    recommended_tags = _build_commentary_tags(
        show_name=show_name,
        topic=topic,
        facts_bundle=facts_bundle,
    )
    title_opts = _build_commentary_title_options(
        show_name=show_name,
        topic=topic,
        override_titles=title_options_override,
    )

    mp4_cands = sorted(episode_dir.glob("*1080p*.mp4")) or sorted(episode_dir.glob("*.mp4"))
    cov16 = episode_dir / "cover_16x9.png"
    cov43 = episode_dir / "cover_16x9_4x3.png"
    ready_md = render_publish_ready_md(
        show_type="guancha",
        show_name=show_name,
        topic_id=episode_dir.name,
        title_options=title_opts,
        recommended_zone=recommended_zone,
        recommended_tags=recommended_tags,
        description_text=desc_text,
        chapters=chapters,
        mp4_path=str(mp4_cands[0]) if mp4_cands else "",
        cover_path=str(cov16) if cov16.is_file() else "",
        cover_4x3_path=str(cov43) if cov43.is_file() else "",
        episode_num=episode_num,
    )
    ready_path.write_text(ready_md, encoding="utf-8")

    pack = {
        "ok": True,
        "show_name": show_name,
        "topic": topic,
        "title_options": title_opts,
        "recommended_zone": recommended_zone,
        "recommended_tags": recommended_tags,
        "duration_sec": float(manifest.get("duration_sec") or 0.0),
        "chapter_count": len(chapters),
        "reference_count": len(references),
        "chapters": chapters,
        "references": references,
        "related_episodes": rel_list[:3],
        "description_path": str(desc_path),
        "publish_ready_path": str(ready_path),
        "pack_path": str(pack_path),
    }
    pack_path.write_text(json.dumps(pack, ensure_ascii=False, indent=2), encoding="utf-8")
    return pack
