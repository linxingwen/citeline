"""Bilibili publish-pack generator for 《引线观察》 long-form commentary episodes.

Produces 1:1 chapter timestamps aligned with `renderer.py` + deduplicated article-level
reference URLs from `verified_facts.json`, outputting `bilibili_description.txt` and
`publish_pack.json`.
"""
from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from citeline.shared.publish_utils import (
    TAG_STOPWORDS as _TAG_STOPWORDS,
    TRAILING_PARTICLES as _TRAILING_PARTICLES,
    clean_article_title,
    clean_source_name,
    extract_clean_tags,
    extract_main_title_stem as _extract_commentary_main_stem,
    render_publish_ready_md,
)

_COMMENTARY_EXTRA_TAG_STOPWORDS: frozenset[str] = frozenset(
    {
        "消费",
        "专项",
        "行动",
        "方案",
        "提振",
        "促进",
        "加强",
        "推进",
        "相关",
        "重点",
        "措施",
        "意见",
        "规划",
        "实施",
        "落地",
        "建设",
        "发展",
        "提升",
        "优化",
        "改革",
        "政策",
        "行业",
        "市场",
        "政府",
        "国家",
        "领域",
        "核心",
        "关键",
        "部分",
        "全部",
    }
)

_ALL_COMMENTARY_TAG_STOPWORDS: frozenset[str] = _TAG_STOPWORDS | _COMMENTARY_EXTRA_TAG_STOPWORDS

_CHAPTER_NUM_PREFIX_RE = re.compile(
    r"^(?:第[一二三四五六七八九十百\d]+[章节部分期]\s*[·、.．:：\-]?\s*|"
    r"[一二三四五六七八九十]{1,3}\s*[·、.．:：\-]\s*|"
    r"\d{1,2}\s*(?:[·、.．:：\-]\s*|\s+))"
)


def _strip_chapter_number(label: str) -> str:
    """Strip mechanical chapter numbers (e.g. ``01 ``, ``02、``, ``一·``) for conversational copy."""
    s = (label or "").strip()
    cleaned = _CHAPTER_NUM_PREFIX_RE.sub("", s).strip()
    return cleaned or s


def _clean_reference_title(raw: str) -> str:
    """Clean source/article reference title without mid-title ellipsis truncation."""
    cleaned = clean_article_title(clean_source_name(raw), max_len=240)
    return cleaned.rstrip("…").strip()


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


_CLICKBAIT_PATTERNS: tuple[str, ...] = (
    "震惊",
    "突发",
    "全网怒了",
    "彻底凉了",
    "细思极恐",
    "真相曝光",
    "万万没想到",
    "不转不是",
    "炸锅",
    "看哭了",
    "泪目",
    "居然",
)

_BUREAUCRATIC_PATTERNS: tuple[str, ...] = (
    r"关于.+的通知",
    r"工作综述",
    r"相关问题研究",
    r"全面贯彻落实",
    r"运行总体平稳",
)

_DOUBLE_PUNCT_TOKENS: tuple[str, ...] = ("？：", "：：", "？！", "！？", "，，", "。。")


def _sanitize_title_text(text: str) -> str:
    """Normalize whitespace, drop leading brand brackets, and collapse double punctuation."""
    s = re.sub(r"\s+", " ", (text or "").strip())
    s = re.sub(r"^【\s*(?:引线观察|引线简报)[^】]*】\s*", "", s).strip()
    s = re.sub(r"^《[^》]+》\s*", "", s).strip()
    s = re.sub(r"[？?]\s*[：:]", "：", s)
    s = re.sub(r"[：:]\s*[：:]", "：", s)
    s = re.sub(r"[？?]\s*[！!]|[！!]\s*[？?]", "？", s)
    s = re.sub(r"[，,]{2,}", "，", s)
    s = re.sub(r"。{2,}", "。", s)
    return s.strip()


def _fit_stem_with_suffix(stem: str, suffix: str, *, max_chars: int = 45) -> str:
    """Fit ``stem + suffix`` within ``max_chars`` without mid-particle chops or dangling punctuation."""
    cand = f"{stem}{suffix}"
    if len(cand) <= max_chars:
        return cand
    budget = max(2, max_chars - len(suffix))
    trimmed = stem[:budget].rstrip("".join(_TRAILING_PARTICLES) + "，,、：:？?！!。；; ")
    if not trimmed:
        trimmed = stem[:budget]
    return f"{trimmed}{suffix}"


def audit_packaging_title(title: str, *, max_chars: int = 45) -> dict[str, Any]:
    """Audit a commentary title against packaging rules (length, no clickbait, no bureaucratic filler, no double punct)."""
    import re

    t = (title or "").strip()
    clickbait_hits = [w for w in _CLICKBAIT_PATTERNS if w in t]
    bureaucratic_hits = [pat for pat in _BUREAUCRATIC_PATTERNS if re.search(pat, t)]
    double_punct_hits = [tok for tok in _DOUBLE_PUNCT_TOKENS if tok in t]
    within_limit = 0 < len(t) <= max_chars
    front_loaded_ok = bool(t) and not bool(re.match(r"^[【《\[][^】》\]]{2,}[】》\]]", t))
    passed = within_limit and not clickbait_hits and not bureaucratic_hits and not double_punct_hits
    return {
        "title": t,
        "chars": len(t),
        "within_limit": within_limit,
        "front_loaded_ok": front_loaded_ok,
        "clickbait_hits": clickbait_hits,
        "bureaucratic_hits": bureaucratic_hits,
        "double_punct_hits": double_punct_hits,
        "passed": passed,
    }


def _build_commentary_title_options(
    *,
    show_name: str,
    topic: str,
    override_titles: list[str] | None = None,
) -> list[dict[str, Any]]:
    """Build 3 concrete, issue-driven, <=45-char Chinese title options (inverted-pyramid, non-clickbait)."""
    import re

    if override_titles:
        cleaned = [_sanitize_title_text(t) for t in override_titles if t and t.strip()][:3]
        if cleaned:
            labels = ["精修主推", "备选风格二", "备选风格三"]
            return [
                {"style": labels[i] if i < len(labels) else f"备选{i+1}", "title": t, "chars": len(t)}
                for i, t in enumerate(cleaned)
            ]

    core = _sanitize_title_text(topic)
    stem = _extract_commentary_main_stem(core)
    tail = f"｜{show_name}"

    detail = ""
    if "：" in core:
        detail = core.split("：", 1)[1].strip()
    elif ":" in core:
        detail = core.split(":", 1)[1].strip()

    # Option 1: Core contrast / issue-first (front-loaded concrete anchor, show_name at tail)
    cand1 = f"{core}{tail}" if core else f"{stem}{tail}"
    if len(cand1) > 45 and detail:
        first_clause = re.split(r"[，,；;。]", detail, maxsplit=1)[0].strip()
        if first_clause and len(f"{stem}：{first_clause}{tail}") <= 45:
            cand1 = f"{stem}：{first_clause}{tail}"
    if len(cand1) > 45:
        for tpl in (
            f"{stem}：一手证据与核心账本{tail}",
            f"{stem}：核心事实复盘{tail}",
            f"{stem}深度复盘{tail}",
        ):
            if len(tpl) <= 45:
                cand1 = tpl
                break
        else:
            cand1 = _fit_stem_with_suffix(stem, f"深度复盘{tail}")

    # Option 2: Mechanism & cost/incentive breakdown (declarative, natural, domain-neutral, no clickbait)
    cand2 = ""
    for tpl in (
        f"{stem}：利益链条与成本账本拆解{tail}",
        f"{stem}：成本与制度边界拆解{tail}",
        f"{stem}：机制与账本拆解{tail}",
    ):
        if len(tpl) <= 45:
            cand2 = tpl
            break
    if not cand2:
        cand2 = _fit_stem_with_suffix(stem, f"：机制拆解{tail}")

    # Option 3: Ethical information-gap question (concrete anchor + causal bottleneck, no hardcoded "监管漏洞")
    cand3 = ""
    for tpl in (
        f"{stem}，到底卡在了哪一环？{tail}",
        f"{stem}，症结究竟卡在哪？{tail}",
        f"{stem}，卡点出在哪？{tail}",
    ):
        if len(tpl) <= 45:
            cand3 = tpl
            break
    if not cand3:
        cand3 = _fit_stem_with_suffix(stem, f"，卡点在哪？{tail}")

    cand1 = _sanitize_title_text(cand1)
    cand2 = _sanitize_title_text(cand2)
    cand3 = _sanitize_title_text(cand3)

    return [
        {"style": "核心反差 / 议题直击", "title": cand1, "chars": len(cand1)},
        {"style": "机制与账本拆解", "title": cand2, "chars": len(cand2)},
        {"style": "伦理悬念提问", "title": cand3, "chars": len(cand3)},
    ]


def _build_commentary_tags(
    *,
    show_name: str,
    topic: str,
    facts_bundle: dict[str, Any],
    max_tags: int = 10,
) -> list[str]:
    """Extract 8-10 clean 2-6 char search tags, filtering generic stopwords from jieba extraction."""
    fact_texts = [
        f"{f.get('source', '')} {f.get('claim', '')} {f.get('text', '')} {f.get('summary', '')}"
        for f in (facts_bundle.get("facts") or [])
        if isinstance(f, dict)
    ]
    corpus = f"{topic} " + " ".join(fact_texts)
    fallback_tags = ("公共治理", "制度分析", "财经观察", "时事评论", "深度解析")
    raw_tags = extract_clean_tags(
        show_name=show_name,
        corpus=corpus,
        domain_keywords=_COMMENTARY_DOMAIN_TAGS,
        default_seeds=("深度评述", "社会观察", "社科"),
        fallback_tags=fallback_tags,
        jieba_text=topic + " " + " ".join(fact_texts[:12]),
        use_jieba=True,
        min_len=2,
        max_len=6,
        max_tags=max_tags,
        strip_ascii_digits=True,
        filter_particles=True,
    )
    tags = [t for t in raw_tags if t not in _ALL_COMMENTARY_TAG_STOPWORDS]

    if len(tags) < max_tags:
        jieba_text = topic + " " + " ".join(fact_texts[:12])
        try:
            import jieba.posseg as pseg

            strip_re = re.compile(r"[\s#【】《》“”\"'：:，,。！？?!0-9A-Za-z._-]+")
            for word, flag in pseg.cut(jieba_text):
                if flag not in ("ns", "nt", "nz", "n", "vn"):
                    continue
                s = strip_re.sub("", (word or "").strip())
                if not (2 <= len(s) <= 5):
                    continue
                if s in _ALL_COMMENTARY_TAG_STOPWORDS:
                    continue
                if s[-1] in _TRAILING_PARTICLES or s[0] in _TRAILING_PARTICLES:
                    continue
                if s not in tags:
                    tags.append(s)
                if len(tags) >= max_tags:
                    break
        except ImportError:
            pass

    for fb in fallback_tags:
        if len(tags) >= min(8, max_tags):
            break
        if fb not in tags and fb not in _ALL_COMMENTARY_TAG_STOPWORDS:
            tags.append(fb)
    return tags[: min(max_tags, 10)]


_DESC_TRUNCATE_SUFFIX = "\n…（更多一手参考链接见置顶评论）\n"


def _truncate_description_lines(desc_lines: list[str], *, max_chars: int = 1950) -> str:
    """Truncate description strictly on whole-line boundaries so URLs are never split mid-line."""
    full_text = "\n".join(desc_lines) + "\n"
    if len(full_text) <= max_chars:
        return full_text

    budget = max(0, max_chars - len(_DESC_TRUNCATE_SUFFIX))
    kept: list[str] = []
    used = 0
    for line in desc_lines:
        # Account for joining newline between lines
        add_len = len(line) + (1 if kept else 0)
        if used + add_len > budget:
            break
        kept.append(line)
        used += add_len

    # Trim trailing blank lines before appending notice
    while kept and not kept[-1].strip():
        kept.pop()
    if not kept:
        return _DESC_TRUNCATE_SUFFIX.lstrip("\n")
    return "\n".join(kept) + _DESC_TRUNCATE_SUFFIX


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
        src = _clean_reference_title(raw_src) or raw_src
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

    desc_text = _truncate_description_lines(desc_lines, max_chars=1950)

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
    cov43 = next(
        (
            cand
            for cand in (
                episode_dir / "cover_16x9_4x3.png",
                episode_dir / "cover_4x3.png",
            )
            if cand.is_file()
        ),
        None,
    )
    clean_chapters_for_copy = [
        {**ch, "label": _strip_chapter_number(str(ch.get("label") or ch.get("title") or ""))}
        for ch in chapters
    ]
    ready_md = render_publish_ready_md(
        show_type="guancha",
        show_name=show_name,
        topic_id=episode_dir.name,
        title_options=title_opts,
        recommended_zone=recommended_zone,
        recommended_tags=recommended_tags,
        description_text=desc_text,
        chapters=clean_chapters_for_copy,
        mp4_path=str(mp4_cands[0]) if mp4_cands else "",
        cover_path=str(cov16) if cov16.is_file() else "",
        cover_4x3_path=str(cov43) if cov43 is not None else "",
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
