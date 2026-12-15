"""Deterministic, zero-cost episodic ingestion for Citeline channel memory.

Extracts structured entities, baseline quantitative metrics, and falsifiable
predictions/judgments from existing episode artifacts:
- Commentary (《引线观察》): `publish_pack.json` + `verified_facts.json` +
  `script_final_deai.md` (fallback `script_final.md`) + optional `memory_cards.json`
- Brief (《引线简报》): `episode.json` / `meta.json` + `briefs/*_brief.json`
"""
from __future__ import annotations

import json
import re
from collections import Counter
from pathlib import Path
from typing import Any

from .store import ChannelMemoryStore

# Policy / document identifier patterns
_POLICY_DOC_RE = re.compile(
    r"(?:20\d{2}年第\d+号(?:配套征管)?公告|国发(?:〔\d{4}〕)?\d+号文?|"
    r"财税(?:字)?(?:〔\d{4}〕)?\d+号|二十届三中全会|金税四期|韦费尔案|Wayfair)"
)
# Region & major institution patterns
_REGION_ORG_RE = re.compile(
    r"(?:财政部(?:税政司)?|海关总署|国家税务总局|国家发改委|国家统计局|国家卫健委|最高人民法院|"
    r"中国汽车流通协会|日本总务省|日本国税厅|东京都(?:特别区长会)?|加州公共政策研究所|美国政府问责局|美国最高法院|"
    r"北京|上海|重庆|广东|江苏|浙江|山东|安徽|吉林|湖北|云南|贵州|内蒙古|江西|抚州|美国|日本)"
)
# Domain concept / sector keywords (universal policy/economic/legal terms)
_CONCEPT_RE = re.compile(
    r"(?:消费税|增值税|企业所得税|土地出让收入|土地财政|地方附加税|城建税|教育费附加|"
    r"4S店|价格倒挂|零公里二手车|新能源(?:汽车)?|纯电(?:动车)?|超豪华小汽车|"
    r"烟草|成品油|白酒|珠宝玉石|游艇|产销错配|转移支付|跨区清算|分税制|"
    r"医疗事故罪|防御性医疗|医责险|医保支付|基层医院|民营医院)"
)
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


def extract_entities(text: str) -> list[tuple[str, str, int]]:
    """Extract canonical (name, category, mention_count) tuples deterministically."""
    counts: Counter[tuple[str, str]] = Counter()
    for m in _POLICY_DOC_RE.finditer(text):
        counts[(m.group(0), "policy")] += 1
    for m in _REGION_ORG_RE.finditer(text):
        val = m.group(0)
        cat = "org" if any(k in val for k in ("部", "署", "局", "委", "院", "会", "省", "厅")) else "region"
        counts[(val, cat)] += 1
    for m in _CONCEPT_RE.finditer(text):
        val = m.group(0)
        if val == "纯电":
            val = "纯电动车"
        elif val == "新能源":
            val = "新能源汽车"
        counts[(val, "sector")] += 1

    # Keep policy & high-signal domain concepts even at cnt >= 1; region/org at >= 2
    out: list[tuple[str, str, int]] = []
    for (name, cat), cnt in counts.most_common(50):
        if cat in ("policy", "sector") or cnt >= 2:
            out.append((name, cat, cnt))
    return out[:36]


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

    store.upsert_episode(
        episode_id=ep_id,
        show_type="guancha",
        episode_num=episode_num if episode_num is not None else sidecar.get("episode_num"),
        title=title,
        published_at=published_at,
        bvid=bvid or str(sidecar.get("bvid") or ""),
        duration_sec=duration_sec,
        summary=summary,
        chapters=chapters,
        source_dir=str(ep_dir),
        clear_children=True,
    )

    # 1. Entities
    ent_list = extract_entities(f"{title}\n{summary}\n{script_text.split('## 参考文献')[0]}")
    for name, cat, cnt in ent_list:
        eid = store.upsert_entity(name=name, category=cat, seen_at=published_at)
        weight = 2.0 if cat == "policy" else (1.4 if cat in ("org", "region") else 1.1)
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
    }


def ingest_brief_episode(
    store: ChannelMemoryStore,
    episode_dir: Path,
    *,
    bvid: str = "",
) -> dict[str, Any]:
    """Ingest a 《引线简报》 Studio episode (`episode.json` + `briefs/*_brief.json`)."""
    ep_dir = Path(episode_dir)
    meta_p = ep_dir / "episode.json"
    if not meta_p.is_file():
        meta_p = ep_dir / "meta.json"
    meta = json.loads(meta_p.read_text(encoding="utf-8-sig")) if meta_p.is_file() else {}
    ep_id = f"brief_{ep_dir.name}"
    title = str(meta.get("title") or ep_dir.name).strip()
    published_at = str(meta.get("created_at") or "2026-12-01")[:10]

    briefs_dir = ep_dir / "briefs"
    topic_titles: list[str] = []
    combined_text_parts: list[str] = [title]
    if briefs_dir.is_dir():
        for bp in sorted(briefs_dir.glob("*_brief.json")):
            try:
                raw = json.loads(bp.read_text(encoding="utf-8-sig"))
            except Exception:
                continue
            t = str(raw.get("title") or "").strip()
            if t:
                topic_titles.append(t)
                combined_text_parts.append(t)
            for cl in raw.get("claims") or []:
                st = str(cl.get("statement") or "").strip()
                if st:
                    combined_text_parts.append(st)

    summary = "；".join(topic_titles[:7])
    store.upsert_episode(
        episode_id=ep_id,
        show_type="brief",
        episode_num=meta.get("episode_num"),
        title=title,
        published_at=published_at,
        bvid=bvid or str(meta.get("bvid") or ""),
        summary=summary,
        source_dir=str(ep_dir),
        clear_children=True,
    )

    combined = "\n".join(combined_text_parts)
    for name, cat, cnt in extract_entities(combined):
        eid = store.upsert_entity(name=name, category=cat, seen_at=published_at)
        store.link_episode_entity(ep_id, eid, weight=1.2 if cat == "policy" else 1.0, mention_count=cnt)

    for t in topic_titles[:7]:
        store.add_claim_prediction(
            episode_id=ep_id,
            statement=t,
            kind="judgment",
            valid_at=published_at,
            status="open",
        )

    store.rebuild_fts_for_episode(ep_id)
    ep = store.get_episode(ep_id) or {}
    return {
        "ok": True,
        "episode_id": ep_id,
        "show_type": "brief",
        "title": title,
        "topics_count": len(topic_titles),
        "entities_count": len(ep.get("entities") or []),
    }
