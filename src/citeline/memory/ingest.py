"""Deterministic, zero-cost episodic ingestion for Citeline channel memory.

Extracts structured entities, baseline quantitative metrics, and falsifiable
predictions/judgments from existing episode artifacts:
- Commentary (《引线观察》): `publish_pack.json` + `verified_facts.json` +
  `script_final_deai.md` (fallback `script_final.md`) + optional `memory_cards.json`
- Brief (《引线简报》): `episode.json` / `meta.json` + `briefs/*_brief.json`
"""
from __future__ import annotations

import json
import logging
import re
from collections import Counter
from pathlib import Path
from typing import Any

from .store import ChannelMemoryStore

_DEFAULT_PRON_YAML = Path(__file__).resolve().parents[3] / "config" / "tts_pronunciation.yaml"
_PURE_CJK_WORD_RE = re.compile(r"^[\u4e00-\u9fff]{2,}$")
_JIEBA_POSSEG_READY = False

# Layer 1: High-confidence policy/doc identifiers, 《laws/titles》, and short “quoted entities”
_POLICY_DOC_RE = re.compile(
    r"(?:[\u4e00-\u9fff]{1,8}[〔\[（(]20\d{2}[〕\]）)]\d{1,5}号|"
    r"国务院令第\d+号|20\d{2}年第\d+号(?:配套征管)?公告|第\d+号公告|"
    r"国发(?:〔\d{4}〕)?\d+号文?|财税(?:字)?(?:〔\d{4}〕)?\d+号|"
    r"二十届三中全会|金税四期|韦费尔案|Wayfair)"
)
_BOOK_TITLE_RE = re.compile(r"《([^《》\n]{2,24})》")
_QUOTED_ENTITY_RE = re.compile(r"[“「]([^“”「」\n，。！？；：、]{2,12})[”」]")
_ALNUM_ENTITY_RE = re.compile(r"\b(?:\d+[A-Za-z][\u4e00-\u9fff]{0,4}|[A-Z]{2,8}(?:-\d+)?|[A-Za-z]+-\d+)\b")
_PURE_NUM_DATE_RE = re.compile(
    r"^(?:\d+(?:[.,]\d+)?(?:年|月|日|天|时|分|秒|岁|人|次|家|个|条|项|起|例|头|吨|斤|公斤|公里|米|元|万元|亿元|万亿元|美元|亿美元|%|‰|倍)?|"
    r"[一二三四五六七八九十百千万亿零两]+(?:年|月|日|天|个|条|项|次|家|省|市|县|区|人|元|万|亿)?)$"
)

# Layer 3: Strict Chinese news generic stopword table
_NEWS_STOPWORDS = {
    "记者", "报道", "消息", "网友", "部门", "方面", "相关", "目前", "今年", "日前", "近日", "近期",
    "中国", "全国", "国家", "地方", "政府", "问题", "工作", "情况", "发布", "表示", "显示",
    "大维", "小夏", "引线简报", "引线观察", "参考信息", "本期", "上期", "下期", "观众",
    "视频", "新闻", "媒体", "社会", "市场", "企业", "公司", "人员", "时间", "数据", "政策",
    "办法", "规定", "标准", "行业", "领域", "发展", "推动", "加强", "落实", "进行", "开展",
    "进一步", "以及", "同时", "此外", "但是", "因为", "所以", "如果", "这个", "那个", "我们",
    "他们", "大家", "今天", "昨天", "明天", "同比", "环比", "上涨", "下降", "增长", "亿元",
    "万元", "美元", "人民币", "专家", "人士", "机构", "平台", "系统", "机制", "模式", "方案",
    "措施", "意见", "通知", "公告", "文件", "报告", "案例", "事件", "调查", "处理", "回应",
    "内容", "结果", "过程", "范围", "条件", "要求", "目标", "重点", "核心", "关键", "基础",
    "部分", "全部", "主要", "具体", "实际", "现实", "可能", "需要", "应该", "已经", "正在",
    "全国范围", "有关", "有关部门", "工作人员", "负责人", "消费者", "老百姓", "普通人",
    "第一", "第二", "第三", "第四", "第五", "之一", "其中", "包括", "属于", "认为", "指出",
    "强调", "提出", "公布", "通报", "披露", "曝光", "引发", "关注", "热议", "争议", "背后",
}

# Quantitative metric extractor
_METRIC_RE = re.compile(
    r"(20\d{2}年(?:1[到\-—]10月|全年|12月)?)?[^，。！？；\n]{0,22}?"
    r"((?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?)\s*"
    r"(万亿元|亿元|万元|万辆|万家|亿美元|%|‰)"
)
# Prediction / risk / warning sentence markers
_PREDICTION_CUE_RE = re.compile(
    r"(?:2027年|短期内|未来|可能催生|将会|面临|很难出现|不可能|如果[^，。！？]{2,20}就会|"
    r"一旦[^，。！？]{2,20}就会|第一个风险|第二个风险|真正的价值|决定权还在)"
)


def _ensure_jieba_posseg() -> Any:
    """Lazily initialize `jieba.posseg` with custom words from `config/tts_pronunciation.yaml`."""
    global _JIEBA_POSSEG_READY
    try:
        import jieba  # type: ignore[import-not-found]
        import jieba.posseg as pseg  # type: ignore[import-not-found]
    except ImportError:
        return None
    if not _JIEBA_POSSEG_READY:
        jieba.setLogLevel(logging.WARNING)
        if _DEFAULT_PRON_YAML.is_file():
            try:
                import yaml

                data = yaml.safe_load(_DEFAULT_PRON_YAML.read_text(encoding="utf-8")) or {}
                custom_words: list[str] = []
                repl = data.get("replacements") or {}
                if isinstance(repl, dict):
                    custom_words.extend(str(k).strip() for k in repl.keys())
                custom_words.extend(str(w).strip() for w in (data.get("watchwords") or []))
                for w in custom_words:
                    if _PURE_CJK_WORD_RE.match(w):
                        jieba.add_word(w, freq=10000, tag="nz")
            except Exception:
                pass
        _JIEBA_POSSEG_READY = True
    return pseg


def _is_valid_entity(tok: str) -> bool:
    s = (tok or "").strip()
    if len(s) < 2 or len(s) > 24:
        return False
    if s in _NEWS_STOPWORDS:
        return False
    if _PURE_NUM_DATE_RE.match(s):
        return False
    if re.search(r"[\s，。！？；：、/\\|]", s):
        return False
    return True


def extract_entities(
    text: str,
    *,
    title: str = "",
    max_entities: int = 18,
) -> list[tuple[str, str, int]]:
    """Deterministic 3-layer general-news entity extractor (Regex + jieba.posseg + denoise/rank)."""
    src = str(text or "")
    title_str = str(title or "")
    if not src.strip() and not title_str.strip():
        return []
    combined = f"{title_str}\n{src}" if title_str else src

    # Track counts and highest-priority category per entity name
    counts: Counter[str] = Counter()
    best_cat: dict[str, str] = {}
    cat_priority = {"policy": 5, "org": 4, "proper": 4, "person": 4, "region": 3, "concept": 2}

    def _record(name: str, cat: str, inc: int = 1) -> None:
        clean = name.strip()
        if not _is_valid_entity(clean):
            return
        counts[clean] += inc
        prev = best_cat.get(clean)
        if prev is None or cat_priority.get(cat, 0) > cat_priority.get(prev, 0):
            best_cat[clean] = cat

    # Layer 1: High-confidence regex (policy doc IDs, 《laws/titles》, short “quoted entities”, alnum)
    for m in _POLICY_DOC_RE.finditer(combined):
        _record(m.group(0), "policy", 1)
    for m in _BOOK_TITLE_RE.finditer(combined):
        cand = m.group(1).strip()
        if _is_valid_entity(cand) and cand not in ("引线简报", "引线观察", "睡前消息"):
            _record(cand, "policy", 1)
    for m in _QUOTED_ENTITY_RE.finditer(combined):
        cand = m.group(1).strip()
        # Filter out colloquial verb phrases / short exclamations; keep proper names/projects
        if 2 <= len(cand) <= 12 and _is_valid_entity(cand) and not any(ch in cand for ch in "是不了在有要会就也都很把被"):
            _record(cand, "proper", 1)
    for m in _ALNUM_ENTITY_RE.finditer(combined):
        cand = m.group(0).strip()
        if cand.upper() not in ("HTTP", "HTTPS", "HTML", "JSON", "YAML", "UTF", "URL", "PDF", "PNG", "MP4", "WAV", "TTS"):
            _record(cand, "proper", 1)

    # Layer 2: jieba.posseg general-news extraction
    pseg = _ensure_jieba_posseg()
    noun_counts: Counter[str] = Counter()
    if pseg is not None:
        for pair in pseg.cut(combined):
            w = str(pair.word).strip()
            flag = str(pair.flag)
            if not _is_valid_entity(w):
                continue
            if flag.startswith("nt"):
                _record(w, "org", 1)
            elif flag.startswith("nz"):
                _record(w, "proper", 1)
            elif flag.startswith("nr"):
                _record(w, "person", 1)
            elif flag.startswith("ns"):
                _record(w, "region", 1)
            elif flag in ("n", "vn") and len(w) >= 2:
                noun_counts[w] += 1
        # Keep core n/vn domain terms only if in title OR mentioned >= 2 times
        for w, cnt in noun_counts.items():
            if w in best_cat:
                counts[w] = max(counts[w], cnt)
            elif (title_str and w in title_str) or cnt >= 2:
                _record(w, "concept", cnt)

    # Layer 3: Rank by title hit + POS weight + frequency, then cap at max_entities
    pos_weight_map = {"policy": 3.0, "org": 2.3, "proper": 2.2, "person": 2.1, "region": 1.5, "concept": 1.0}
    scored: list[tuple[float, int, str, str]] = []
    for name, cnt in counts.items():
        cat = best_cat.get(name, "concept")
        in_title = bool(title_str and name in title_str)
        # Drop single-mention generic concepts not in title
        if cat == "concept" and cnt < 2 and not in_title:
            continue
        score = (3.0 if in_title else 0.0) + pos_weight_map.get(cat, 1.0) + min(cnt, 8) * 0.45
        scored.append((score, cnt, name, cat))

    scored.sort(key=lambda x: (-x[0], -x[1], -len(x[2]), x[2]))
    out: list[tuple[str, str, int]] = []
    for _score, cnt, name, cat in scored[: max(1, int(max_entities))]:
        out.append((name, cat, cnt))
    return out


def _parse_float(raw_num: str) -> float | None:
    try:
        return float(raw_num.replace(",", ""))
    except ValueError:
        return None


def _extract_metrics_from_facts(
    facts_bundle: dict[str, Any],
    valid_at: str,
    *,
    script_text: str = "",
) -> list[dict[str, Any]]:
    """Extract clean quantitative baseline metrics from verified_facts.json and cited script lines."""
    out: list[dict[str, Any]] = []
    seen: set[tuple[str, str]] = set()
    facts_list = facts_bundle.get("facts") or []

    def _scan_text(text: str, src: str, url: str) -> None:
        for m in _METRIC_RE.finditer(text):
            if len(out) >= 24:
                return
            period = (m.group(1) or "").strip()
            raw_num = m.group(2)
            unit = m.group(3)
            raw_val = f"{raw_num}{unit}"
            ctx = text[max(0, m.start() - 16) : m.end()].strip()
            ctx = re.sub(r"^[，。；：、\s\"“”]+", "", ctx)[:44]
            key = (ctx[:22], raw_val)
            if key in seen or len(ctx) < 4:
                continue
            seen.add(key)
            out.append(
                {
                    "metric_key": ctx,
                    "entity_name": src[:32],
                    "value_num": _parse_float(raw_num),
                    "raw_value": raw_val,
                    "unit": unit,
                    "period_label": period,
                    "source_url": url,
                    "valid_at": valid_at,
                }
            )

    for f in facts_list:
        url = str(f.get("url") or "").strip()
        src = str(f.get("source") or "").strip()
        eqs = " ".join(str(x) for x in (f.get("exact_quotes") or []))
        text = f"{src} {f.get('claim', '')} {f.get('quote', '')} {eqs}"
        _scan_text(text, src, url)
        if len(out) >= 24:
            return out

    # Supplement from cited script sentences (links each metric directly to verified_facts URL)
    if script_text and len(out) < 24:
        body = script_text.split("## 参考文献")[0]
        for sent in re.findall(r"[^。！？\n]+[。！？]", body):
            cites = [int(x) for x in re.findall(r"\[(\d+)\]", sent)]
            clean = re.sub(r"\[\d+\]|\*\*[^*]+\*\*：", "", sent).strip()
            url = ""
            src = ""
            if cites and 1 <= cites[0] <= len(facts_list):
                fobj = facts_list[cites[0] - 1]
                url = str(fobj.get("url") or "").strip()
                src = str(fobj.get("source") or "").strip()
            _scan_text(clean, src, url)
            if len(out) >= 24:
                break
    return out


def _extract_claims_from_script(
    script_text: str,
    chapters: list[dict[str, Any]],
    valid_at: str,
) -> list[dict[str, Any]]:
    """Extract top falsifiable predictions, warnings, and core judgments balanced across all chapters."""
    body = script_text.split("## 参考文献")[0]
    sections = [sec.strip() for sec in re.split(r"\n---+\n", body) if sec.strip()]
    if sections and sections[0].lstrip().startswith("#"):
        sections = sections[1:]

    claims: list[dict[str, Any]] = []
    seen_prefix: set[str] = set()
    for sec_idx, sec in enumerate(sections):
        ch_ts = ""
        if chapters:
            ch_ts = str(chapters[min(sec_idx, len(chapters) - 1)].get("start_ts") or "")
        sec_cands: list[dict[str, Any]] = []
        for sent in re.findall(r"[^。！？\n]+[。！？]", sec):
            clean = re.sub(r"\[\d+\]|\*\*[^*]+\*\*：", "", sent).strip()
            if len(clean) < 18 or len(clean) > 160:
                continue
            if not _PREDICTION_CUE_RE.search(clean):
                continue
            prefix = clean[:16]
            if prefix in seen_prefix:
                continue
            seen_prefix.add(prefix)
            kind = (
                "warning"
                if any(k in clean for k in ("风险", "套利", "欠税", "坏账", "外流", "吸走", "抢开票"))
                else ("prediction" if any(k in clean for k in ("2027年", "短期内", "未来", "一旦", "如果")) else "judgment")
            )
            prio = 2 if kind == "warning" else (1 if kind == "prediction" else 0)
            sec_cands.append(
                {
                    "_prio": prio,
                    "kind": kind,
                    "statement": clean,
                    "falsifiable_condition": "后续官方通报、统计年报或执法案例可验证",
                    "chapter_ts": ch_ts,
                    "valid_at": valid_at,
                    "status": "open",
                }
            )
        sec_cands.sort(key=lambda x: x["_prio"], reverse=True)
        for item in sec_cands[:2]:
            item.pop("_prio", None)
            claims.append(item)
            if len(claims) >= 12:
                return claims
    return claims


def _empty_visual_profile() -> dict[str, Any]:
    return {
        "opening_style": "",
        "hero_motif": "",
        "remotion_mix": {},
        "card_type_mix": {},
        "custom_svg_count": 0,
        "real_media_count": 0,
    }


def _has_visual_profile_signal(vp: dict[str, Any] | None) -> bool:
    if not isinstance(vp, dict) or not vp:
        return False
    return any(
        bool(vp.get(k))
        for k in (
            "opening_style",
            "hero_motif",
            "remotion_mix",
            "card_type_mix",
            "custom_svg_count",
            "real_media_count",
        )
    )


def _normalize_cards_list(raw_cards: Any) -> list[dict[str, Any]]:
    """Normalize cards collection from dict or list form into a flat list of card dicts."""
    if isinstance(raw_cards, list):
        return [c for c in raw_cards if isinstance(c, dict)]
    if isinstance(raw_cards, dict):
        items: list[dict[str, Any]] = []
        for k, v in raw_cards.items():
            if isinstance(v, dict):
                item = dict(v)
                item.setdefault("id", str(k))
                items.append(item)
        return items
    return []


def _extract_cards_from_storyboard(sb: dict[str, Any]) -> list[dict[str, Any]]:
    """Extract ordered card dicts from storyboard.json across supported shapes."""
    if not isinstance(sb, dict):
        return []
    direct = _normalize_cards_list(sb.get("cards"))
    if direct:
        return direct
    collected: list[dict[str, Any]] = []
    for ch in sb.get("chapters") or []:
        if not isinstance(ch, dict):
            continue
        ch_cards = _normalize_cards_list(ch.get("cards") or ch.get("beats") or ch.get("visual_cards"))
        if ch_cards:
            collected.extend(ch_cards)
        elif ch.get("type") or ch.get("card_type"):
            collected.append(ch)
    if collected:
        return collected
    return _normalize_cards_list(sb.get("scenes"))


def extract_visual_profile(episode_dir: Path) -> dict[str, Any]:
    """Extract cross-episode visual profile from `cards_spec.yaml` (preferred) or `storyboard.json`.

    Shared contract keys:
    - opening_style: str
    - hero_motif: str
    - remotion_mix: dict[str, int]
    - card_type_mix: dict[str, int]
    - custom_svg_count: int
    - real_media_count: int
    """
    ep_dir = Path(episode_dir)
    profile = _empty_visual_profile()

    spec: dict[str, Any] = {}
    cards_yaml_p = ep_dir / "cards_spec.yaml"
    sb_p = ep_dir / "storyboard.json"
    cards: list[dict[str, Any]] = []

    if cards_yaml_p.is_file():
        try:
            import yaml

            loaded = yaml.safe_load(cards_yaml_p.read_text(encoding="utf-8-sig"))
            if isinstance(loaded, dict):
                spec = loaded
                cards = _normalize_cards_list(spec.get("cards"))
        except Exception:
            spec = {}
            cards = []

    if not cards and sb_p.is_file():
        try:
            sb = json.loads(sb_p.read_text(encoding="utf-8-sig"))
            if isinstance(sb, dict):
                if not spec:
                    spec = sb
                cards = _extract_cards_from_storyboard(sb)
        except Exception:
            cards = []

    vt = spec.get("visual_treatment") if isinstance(spec.get("visual_treatment"), dict) else {}
    hero_motif = str(vt.get("hero_motif") or spec.get("hero_motif") or "").strip()
    explicit_opening = str(vt.get("opening_style") or spec.get("opening_style") or "").strip()

    card_type_mix: Counter[str] = Counter()
    remotion_mix: Counter[str] = Counter()
    custom_svg_count = 0
    real_media_count = 0
    first_opening = ""

    svg_types = {"html_svg", "custom_svg"}
    real_media_types = {"news_photo", "real_photo", "photo", "map"}

    for card in cards:
        raw_type = str(card.get("type") or card.get("card_type") or card.get("kind") or "").strip()
        comp = str(
            card.get("composition")
            or card.get("remotion_composition")
            or card.get("component")
            or card.get("comp")
            or ""
        ).strip()
        ctype = raw_type or ("motion_clip" if comp else "")
        if ctype:
            card_type_mix[ctype] += 1
        if ctype in svg_types:
            custom_svg_count += 1
        if ctype in real_media_types:
            real_media_count += 1
        if ctype == "motion_clip" or comp:
            remotion_key = comp or "motion_clip"
            remotion_mix[remotion_key] += 1
        if not first_opening and ctype:
            first_opening = f"motion_clip:{comp}" if (ctype == "motion_clip" and comp) else ctype

    profile["opening_style"] = explicit_opening or first_opening
    profile["hero_motif"] = hero_motif
    profile["remotion_mix"] = dict(remotion_mix)
    profile["card_type_mix"] = dict(card_type_mix)
    profile["custom_svg_count"] = custom_svg_count
    profile["real_media_count"] = real_media_count
    return profile


def ingest_commentary_episode(
    store: ChannelMemoryStore,
    episode_dir: Path,
    *,
    episode_id: str | None = None,
    episode_num: int | None = None,
    bvid: str = "",
) -> dict[str, Any]:
    """Ingest a 《引线观察》 commentary episode into the bi-temporal channel memory DB."""
    ep_dir = Path(episode_dir)
    pack_p = ep_dir / "publish_pack.json"
    facts_p = ep_dir / "verified_facts.json"
    sb_p = ep_dir / "storyboard.json"
    cards_p = ep_dir / "memory_cards.json"

    script_p = ep_dir / "script_final_deai.md"
    if not script_p.is_file():
        script_p = ep_dir / "script_final.md"

    pack = json.loads(pack_p.read_text(encoding="utf-8-sig")) if pack_p.is_file() else {}
    facts_bundle = json.loads(facts_p.read_text(encoding="utf-8-sig")) if facts_p.is_file() else {}
    sb = json.loads(sb_p.read_text(encoding="utf-8-sig")) if sb_p.is_file() else {}
    script_text = script_p.read_text(encoding="utf-8-sig") if script_p.is_file() else ""
    sidecar = json.loads(cards_p.read_text(encoding="utf-8-sig")) if cards_p.is_file() else {}

    ep_id = episode_id or f"guancha_{ep_dir.name}"
    title = str(
        sidecar.get("title")
        or sb.get("episode_tag")
        or pack.get("topic")
        or facts_bundle.get("topic")
        or ep_dir.name
    ).strip()
    # Prefer clean H1 title from script if available
    h1_m = re.search(r"^#\s+(.+)$", script_text, re.M)
    if h1_m and not sidecar.get("title"):
        title = h1_m.group(1).strip()

    published_at = str(
        sidecar.get("published_at")
        or facts_bundle.get("date")
        or facts_bundle.get("generated_at")
        or ""
    ).strip()[:10]
    if not published_at:
        dm = re.search(r"(20\d{2})年(\d{1,2})月(\d{1,2})日", script_text[:500])
        published_at = f"{dm.group(1)}-{int(dm.group(2)):02d}-{int(dm.group(3)):02d}" if dm else "2026-12-15"

    chapters = pack.get("chapters") or []
    duration_sec = float(pack.get("duration_sec") or 0.0)
    summary = str(sidecar.get("summary") or "").strip()
    if not summary:
        desc_p = ep_dir / "bilibili_description.txt"
        if desc_p.is_file():
            desc_lines = [ln.strip() for ln in desc_p.read_text(encoding="utf-8-sig").splitlines() if ln.strip()]
            if len(desc_lines) >= 2:
                summary = desc_lines[1][:300]

    visual_profile = extract_visual_profile(ep_dir)

    store.upsert_episode(
        episode_id=ep_id,
        show_type="guancha",
        episode_num=episode_num if episode_num is not None else sidecar.get("episode_num"),
        item_index=0,
        item_title=title,
        parent_episode_key=ep_dir.name,
        title=title,
        published_at=published_at,
        bvid=bvid or str(sidecar.get("bvid") or ""),
        duration_sec=duration_sec,
        summary=summary,
        chapters=chapters,
        visual_profile=visual_profile if _has_visual_profile_signal(visual_profile) else None,
        source_dir=str(ep_dir),
        clear_children=True,
    )

    # 1. Entities (Top 18 for long-form commentary)
    ent_list = extract_entities(
        f"{summary}\n{script_text.split('## 参考文献')[0]}",
        title=title,
        max_entities=18,
    )
    for name, cat, cnt in ent_list:
        eid = store.upsert_entity(name=name, category=cat, seen_at=published_at)
        weight = 2.0 if cat == "policy" else (1.5 if cat in ("org", "proper", "person") else 1.1)
        store.link_episode_entity(ep_id, eid, weight=weight, mention_count=cnt)

    # 2. Claims / Predictions (sidecar overrides if provided, else deterministic extractor)
    claims_src = sidecar.get("claims") or _extract_claims_from_script(script_text, chapters, published_at)
    for c in claims_src:
        store.add_claim_prediction(
            episode_id=ep_id,
            statement=str(c["statement"]),
            kind=str(c.get("kind", "prediction")),
            falsifiable_condition=str(c.get("falsifiable_condition", "")),
            chapter_ts=str(c.get("chapter_ts", "")),
            valid_at=str(c.get("valid_at") or published_at),
            status=str(c.get("status", "open")),
        )

    # 3. Baseline quantitative metrics
    metrics_src = sidecar.get("metrics") or _extract_metrics_from_facts(facts_bundle, published_at, script_text=script_text)
    for m in metrics_src:
        store.add_metric(
            episode_id=ep_id,
            metric_key=str(m["metric_key"]),
            raw_value=str(m["raw_value"]),
            value_num=m.get("value_num"),
            unit=str(m.get("unit", "")),
            entity_name=str(m.get("entity_name", "")),
            period_label=str(m.get("period_label", "")),
            source_url=str(m.get("source_url", "")),
            valid_at=str(m.get("valid_at") or published_at),
        )

    store.rebuild_fts_for_episode(ep_id)
    ep = store.get_episode(ep_id) or {}
    return {
        "ok": True,
        "episode_id": ep_id,
        "show_type": "guancha",
        "title": title,
        "entities_count": len(ep.get("entities") or []),
        "claims_count": len(ep.get("claims") or []),
        "metrics_count": len(ep.get("metrics") or []),
        "visual_profile": visual_profile,
    }


def _brief_sort_key(path: Path) -> tuple[int, str]:
    m = re.search(r"(\d+)", path.stem)
    return (int(m.group(1)) if m else 999, path.name)


def _infer_brief_episode_num(meta: dict[str, Any], ep_dir: Path, explicit: int | None) -> int | None:
    if explicit is not None:
        return int(explicit)
    if meta.get("episode_num") is not None:
        try:
            return int(meta["episode_num"])
        except (TypeError, ValueError):
            pass
    m = re.search(r"(?:yinxian|brief_ep|ep)(\d+)$", ep_dir.name, re.I)
    if m:
        return int(m.group(1))
    return None


def _infer_brief_published_at(meta: dict[str, Any], pub_meta: dict[str, Any], script_data: dict[str, Any], ep_dir: Path) -> str:
    for cand in (
        pub_meta.get("published_at"),
        pub_meta.get("date"),
        meta.get("published_at"),
        meta.get("created_at"),
        meta.get("date"),
    ):
        s = str(cand or "").strip()
        if len(s) >= 10 and re.match(r"20\d{2}-\d{2}-\d{2}", s):
            return s[:10]
    title_str = str(script_data.get("title") or meta.get("title") or "")
    dm = re.search(r"(20\d{2})年(\d{1,2})月(\d{1,2})日", title_str)
    if dm:
        return f"{dm.group(1)}-{int(dm.group(2)):02d}-{int(dm.group(3)):02d}"
    # Fallback to mtime of script.json or directory (read-only)
    ref_p = ep_dir / "video" / "script.json"
    if not ref_p.is_file():
        ref_p = ep_dir
    try:
        from datetime import datetime, timezone

        return datetime.fromtimestamp(ref_p.stat().st_mtime, tz=timezone.utc).strftime("%Y-%m-%d")
    except Exception:
        return "2026-12-01"


def ingest_brief_episode(
    store: ChannelMemoryStore,
    episode_dir: Path,
    *,
    episode_num: int | None = None,
    bvid: str = "",
) -> dict[str, Any]:
    """Read-only item-level ingestion for a 《引线简报》 episode (`briefs/*_brief.json` + `video/script.json`).

    Each news item is stored as an independent row in `episodes` (`show_type='jianbao'`,
    `item_index=1..N`, `item_title=<news title>`, `parent_episode_key=<ep_dir.name>`)
    so cross-episode recall and duplicate detection are never diluted by unrelated stories.
    """
    ep_dir = Path(episode_dir)
    meta_p = ep_dir / "episode.json"
    if not meta_p.is_file():
        meta_p = ep_dir / "meta.json"
    meta = json.loads(meta_p.read_text(encoding="utf-8-sig")) if meta_p.is_file() else {}

    pub_meta_p = ep_dir / "video" / "publish_pack" / "publish_meta.json"
    pub_meta = json.loads(pub_meta_p.read_text(encoding="utf-8-sig")) if pub_meta_p.is_file() else {}

    script_p = ep_dir / "video" / "script.json"
    if not script_p.is_file():
        script_p = ep_dir / "script.json"
    script_data = json.loads(script_p.read_text(encoding="utf-8-sig")) if script_p.is_file() else {}

    ep_num = _infer_brief_episode_num(meta, ep_dir, episode_num)
    published_at = _infer_brief_published_at(meta, pub_meta, script_data, ep_dir)
    final_bvid = (bvid or str(pub_meta.get("bvid") or meta.get("bvid") or "")).strip()

    # Map chapter_id / topic_id -> spoken body lines from script.json (read-only enrichment)
    chapter_lines_map: dict[str, list[str]] = {}
    for ln in script_data.get("lines") or []:
        if not isinstance(ln, dict):
            continue
        cid = str(ln.get("chapter_id") or "").strip()
        txt = str(ln.get("text") or "").strip()
        if cid and txt:
            chapter_lines_map.setdefault(cid, []).append(txt)

    briefs_dir = ep_dir / "briefs"
    brief_paths = sorted(briefs_dir.glob("*_brief.json"), key=_brief_sort_key) if briefs_dir.is_dir() else []

    ingested_items: list[dict[str, Any]] = []
    total_entities = 0

    for idx, bp in enumerate(brief_paths, start=1):
        try:
            raw = json.loads(bp.read_text(encoding="utf-8-sig"))
        except Exception:
            continue
        item_title = str(raw.get("title") or "").strip()
        if not item_title:
            continue
        topic_id = str(raw.get("topic_id") or "").strip()
        item_ep_id = f"jianbao_{ep_dir.name}_t{idx:02d}"

        body_parts: list[str] = []
        claim_statements: list[str] = []
        for cl in raw.get("claims") or []:
            if isinstance(cl, dict):
                st = str(cl.get("statement") or "").strip()
                if st:
                    claim_statements.append(st)
                    body_parts.append(st)
        for extra_k in ("core_question", "opening_hook", "closing_synthesis", "depth_ammo_summary"):
            val = str(raw.get(extra_k) or "").strip()
            if val:
                body_parts.append(val)
        for ch_key in (topic_id, f"{ep_dir.name}_t{idx}", f"{ep_dir.name}_t{idx:02d}", f"t{idx}", f"t{idx:02d}"):
            if ch_key and ch_key in chapter_lines_map:
                body_parts.extend(chapter_lines_map[ch_key])
                break

        item_body = "\n".join(body_parts)
        item_summary = "；".join(claim_statements[:2])[:240] or (item_body[:240].replace("\n", " "))

        store.upsert_episode(
            episode_id=item_ep_id,
            show_type="jianbao",
            episode_num=ep_num,
            item_index=idx,
            item_title=item_title,
            parent_episode_key=ep_dir.name,
            title=item_title,
            published_at=published_at,
            bvid=final_bvid,
            summary=item_summary,
            source_dir=str(ep_dir),
            clear_children=True,
        )

        ent_list = extract_entities(item_body, title=item_title, max_entities=10)
        for name, cat, cnt in ent_list:
            eid = store.upsert_entity(name=name, category=cat, seen_at=published_at)
            weight = 2.0 if cat == "policy" else (1.5 if cat in ("org", "proper", "person") else 1.1)
            store.link_episode_entity(item_ep_id, eid, weight=weight, mention_count=cnt)
        total_entities += len(ent_list)

        # Store 1-2 open claims/watchpoints per item (prefer inquiry_points / closing_synthesis / title)
        open_notes: list[str] = []
        for iq in raw.get("inquiry_points") or []:
            s = str(iq).strip()
            if len(s) >= 8:
                open_notes.append(s)
        cs = str(raw.get("closing_synthesis") or "").strip()
        if len(cs) >= 12:
            open_notes.append(cs)
        if not open_notes:
            open_notes.append(item_title)
        for note in open_notes[:2]:
            store.add_claim_prediction(
                episode_id=item_ep_id,
                statement=note[:220],
                kind="judgment",
                valid_at=published_at,
                status="open",
            )

        # Extract quantitative baseline metrics from item claims/body
        seen_m: set[tuple[str, str]] = set()
        for m in _METRIC_RE.finditer(f"{item_title}\n{item_body}"):
            period = (m.group(1) or "").strip()
            num_str = m.group(2)
            unit = m.group(3)
            raw_val = f"{num_str}{unit}"
            ctx_left = f"{item_title}\n{item_body}"[max(0, m.start() - 16) : m.start()].strip()
            ctx_left = re.sub(r"^.*[，。！？；：、\n]", "", ctx_left).strip()
            mkey = (ctx_left or item_title[:16])[:24]
            dedup = (mkey, raw_val)
            if dedup in seen_m or len(seen_m) >= 3:
                continue
            seen_m.add(dedup)
            store.add_metric(
                episode_id=item_ep_id,
                metric_key=mkey,
                raw_value=raw_val,
                value_num=_parse_float(num_str),
                unit=unit,
                entity_name=ent_list[0][0] if ent_list else "",
                period_label=period,
                valid_at=published_at,
            )

        store.rebuild_fts_for_episode(item_ep_id)
        ingested_items.append(
            {
                "episode_id": item_ep_id,
                "item_index": idx,
                "item_title": item_title,
                "entities_count": len(ent_list),
                "entities": [e[0] for e in ent_list],
            }
        )

    return {
        "ok": True,
        "episode_id": ingested_items[0]["episode_id"] if len(ingested_items) == 1 else f"jianbao_{ep_dir.name}",
        "show_type": "jianbao",
        "parent_episode_key": ep_dir.name,
        "episode_num": ep_num,
        "published_at": published_at,
        "bvid": final_bvid,
        "topics_count": len(ingested_items),
        "episode_ids": [it["episode_id"] for it in ingested_items],
        "entities_count": total_entities,
        "items": ingested_items,
    }
