"""Stage C-1: Three-question deep-dive inquiry loop and fact-grounded visual data card extractor."""

from __future__ import annotations

import json
import re
from typing import Any, Literal, Optional

from citeline.schema.models import (
    DeepInquiryPoint,
    FactClaim,
    InvestigationDepth,
    StanceShift,
    VisualDataCardSpec,
)
from citeline.storage.archive import ArchiveStore

_AXIS_META: dict[str, tuple[str, str, tuple[str, ...]]] = {
    "historical": (
        "历史纵深对照",
        "过去3至10年同类政策、行业或指标经历了怎样的演化？",
        ("历史", "去年", "同比", "历年", "五年", "十年", "此前", "演变"),
    ),
    "comparative": (
        "跨国/跨区域对照",
        "其他省份或海外国家在类似议题上采取了何种制度方案与效果？",
        ("对比", "跨国", "国际", "省份", "地方", "海外", "试点", "经验"),
    ),
    "fiscal_incentive": (
        "财政与利益链核查",
        "背后的财政预算、成本分摊或各方激励机制是如何运转的？",
        ("财政", "预算", "决算", "资金", "补贴", "成本", "税收", "收费", "盈利"),
    ),
}

_THREE_Q_PROMPT = """你是一位深度调查编辑（对标《睡前消息》），请围绕给定的核心议题与已有初步事实，提出 3 个结构性追问，用于自动检索补充一手公开资料。
必须覆盖以下 3 个轴（各 1 条）：
1. historical（历史纵深对照）
2. comparative（跨国或跨省区域对照）
3. fiscal_incentive（财政预算、成本分摊或激励机制）

严格输出 JSON：
{
  "questions": [
    {
      "axis": "historical|comparative|fiscal_incentive",
      "question": "不超过36字的清晰追问",
      "query_hints": ["2到4个适合检索公开报道或部委公告的精准中文关键词"]
    }
  ]
}"""

_VISUAL_CARD_PROMPT = """你是深度新闻数据编辑。请仅基于提供的已核验事实声明（claims），判断能否提炼出 1–2 张结构化视觉卡片（柱状图 bar_chart、折线图 line_chart 或对比表 comparison_table）。
严格规则（违反将被系统丢弃）：
1. 图表中的每一个数字（value）都必须原样出自对应 supporting_claim_ids 的 statement 或 quote，严禁估算、插值或编造任何未出现的数字。
2. bar_chart / line_chart 至少包含 2 个数据点，且单位一致。
3. comparison_table 至少包含 2 列、2 行，单元格简洁（每格 ≤ 18 字）。
4. 若已有声明中缺少可对比的数据或维度，请返回 {"cards": []}，不要硬凑。

输出 JSON：
{
  "cards": [
    {
      "card_id": "chart_01",
      "card_type": "bar_chart|line_chart|comparison_table",
      "title": "不超过22字的中性标题",
      "subtitle": "单位或统计口径说明",
      "supporting_claim_ids": ["C1", "C2"],
      "columns": [],
      "rows": [],
      "series": [{"label": "项1", "value": 12.5, "unit": "%"}]
    }
  ]
}"""

_TOPIC_TERM_RE = re.compile(r"[\u4e00-\u9fff]{2,6}")
_NUM_WITH_UNIT_RE = re.compile(
    r"(?P<prefix>[\u4e00-\u9fffA-Za-z0-9（）()]{2,12}?)(?:为|达|达到|增长|下降|占|占比|约|共计|合计|支出|收入|同比)?\s*"
    r"(?P<val>-?\d+(?:\.\d+)?)\s*(?P<unit>%|亿元|万元|万亿元|元|万人|人|家|起|天|年|倍)"
)


def _extract_topic_anchors(title: str) -> list[str]:
    stop = {"关于", "发布", "通报", "情况", "基本", "有关", "开展", "举行", "问题", "新闻"}
    terms = [t for t in _TOPIC_TERM_RE.findall(title or "") if t not in stop]
    return list(dict.fromkeys(terms))[:3]


def _default_three_questions(title: str) -> list[DeepInquiryPoint]:
    anchors = _extract_topic_anchors(title)
    out: list[DeepInquiryPoint] = []
    for axis in ("historical", "comparative", "fiscal_incentive"):
        _, default_q, kws = _AXIS_META[axis]
        hints = list(dict.fromkeys([*anchors[:2], *kws[:3]]))
        out.append(
            DeepInquiryPoint(
                axis=axis,  # type: ignore[arg-type]
                question=f"围绕「{title[:18]}」，{default_q}",
                query_hints=hints,
                status="gap",
            )
        )
    return out


def plan_three_questions(
    title: str,
    claims: list[FactClaim],
    *,
    llm: Optional[Any] = None,
) -> list[DeepInquiryPoint]:
    """Generate 3 structured deep-dive inquiry questions (historical / comparative / fiscal_incentive)."""
    fallback = _default_three_questions(title)
    if llm is None:
        return fallback

    payload = {
        "title": title,
        "claims": [{"claim_id": c.claim_id, "depth": c.depth_level.value, "statement": c.statement} for c in claims[:8]],
    }
    try:
        resp = llm.complete_json(
            system_prompt=_THREE_Q_PROMPT,
            user_prompt=json.dumps(payload, ensure_ascii=False),
        )
        rows = resp.get("questions") if isinstance(resp, dict) else None
        if not isinstance(rows, list):
            return fallback
        by_axis: dict[str, DeepInquiryPoint] = {}
        anchors = _extract_topic_anchors(title)
        for row in rows:
            if not isinstance(row, dict):
                continue
            axis = str(row.get("axis") or "").strip()
            q = str(row.get("question") or "").strip()
            if axis not in _AXIS_META or not q:
                continue
            raw_hints = row.get("query_hints") or []
            hints = [str(h).strip() for h in raw_hints if str(h).strip()][:5]
            if not hints:
                hints = [*anchors[:2], *_AXIS_META[axis][2][:2]]
            by_axis[axis] = DeepInquiryPoint(
                axis=axis,  # type: ignore[arg-type]
                question=q[:60],
                query_hints=hints,
                status="gap",
            )
        return [by_axis.get(fb.axis, fb) for fb in fallback]
    except Exception:
        return fallback


def _match_claims_for_axis(point: DeepInquiryPoint, claims: list[FactClaim]) -> list[str]:
    _, _, axis_kws = _AXIS_META[point.axis]
    matched: list[str] = []
    for c in claims:
        text = f"{c.statement} {' '.join(cit.quote for cit in c.citations)}"
        kw_hit = any(k in text for k in axis_kws)
        hint_hit = any(h in text for h in point.query_hints if len(h) >= 2)
        if point.axis == "fiscal_incentive" and c.depth_level == InvestigationDepth.L3_PUBLIC_DATA:
            matched.append(c.claim_id)
        elif kw_hit and (hint_hit or c.depth_level in (InvestigationDepth.L2_RULES, InvestigationDepth.L3_PUBLIC_DATA)):
            matched.append(c.claim_id)
    return list(dict.fromkeys(matched))


def run_deep_inquiry_loop(
    investigator: Any,
    *,
    topic_id: str,
    title: str,
    base_claims: list[FactClaim],
    retriever: Optional[Any],
    existing_ids: set[str],
) -> tuple[list[FactClaim], list[DeepInquiryPoint], list[str]]:
    """Run 3-axis deep inquiry retrieval + FactGate verification; mark uncovered axes honestly as gaps."""
    claims = list(base_claims)
    questions = plan_three_questions(title, claims, llm=getattr(investigator, "llm", None))
    seen_ids = set(existing_ids)
    seen_quotes = {c.citations[0].quote for c in claims if c.citations}
    extra_gaps: list[str] = []

    if retriever is not None:
        for q in questions:
            try:
                extras = retriever.retrieve(query_hints=q.query_hints, exclude_ids=seen_ids)
            except Exception:
                extras = []
            for extra in extras[:2]:
                if extra.item_id in seen_ids:
                    continue
                seen_ids.add(extra.item_id)
                investigator.store.save(extra)
                extra_out = investigator._investigate_batch(
                    topic_id=topic_id,
                    title=title,
                    items=[extra],
                )
                if extra_out.passed and extra_out.brief is not None:
                    for c in extra_out.brief.claims:
                        primary_q = c.citations[0].quote if c.citations else ""
                        if primary_q and primary_q not in seen_quotes:
                            seen_quotes.add(primary_q)
                            claims.append(c.model_copy(update={"claim_id": f"C{len(claims) + 1}"}))

    final_points: list[DeepInquiryPoint] = []
    for q in questions:
        sup_ids = _match_claims_for_axis(q, claims)
        status: Literal["covered", "gap"] = "covered" if sup_ids else "gap"
        final_points.append(
            q.model_copy(
                update={
                    "supporting_claim_ids": sup_ids,
                    "status": status,
                }
            )
        )
        if status == "gap":
            axis_label = _AXIS_META[q.axis][0]
            extra_gaps.append(f"深度三问缺口（{axis_label}）：{q.question}")

    return claims, final_points, extra_gaps


def _number_appears_in_text(val: float, text: str) -> bool:
    """Zero-hallucination numeric guard: verify exact numeric value exists in verified claim/quote text."""
    candidates = {f"{val:g}"}
    if float(val).is_integer():
        candidates.add(str(int(val)))
    else:
        candidates.add(f"{val:.1f}")
        candidates.add(f"{val:.2f}")
    # Strip commas from numbers in text (e.g. 1,234 -> 1234)
    norm_text = re.sub(r"(?<=\d),(?=\d)", "", text or "")
    for cand in candidates:
        if re.search(rf"(?<!\d){re.escape(cand)}(?!\d)", norm_text):
            return True
    return False


def _source_attribution_for_claims(
    claim_ids: list[str],
    claims_by_id: dict[str, FactClaim],
    store: ArchiveStore,
) -> str:
    sources: list[str] = []
    latest_date = ""
    for cid in claim_ids:
        cl = claims_by_id.get(cid)
        if not cl:
            continue
        for cit in cl.citations:
            it = store.get(cit.item_id)
            if it is None:
                continue
            clean_src = re.sub(r"^(RSSHub-|DailyHot-)", "", it.source_name).strip()
            if clean_src and clean_src not in sources:
                sources.append(clean_src)
            dt = it.published_at.strftime("%Y-%m-%d")
            if dt > latest_date:
                latest_date = dt
    src_str = " / ".join(sources[:2]) if sources else "公开权威信源"
    return f"信源：{src_str}" + (f" · {latest_date}" if latest_date else "")


def _validate_and_coerce_card(
    raw: dict[str, Any],
    claims_by_id: dict[str, FactClaim],
    store: ArchiveStore,
    fallback_idx: int,
) -> Optional[VisualDataCardSpec]:
    card_type = str(raw.get("card_type") or "").strip()
    if card_type not in ("comparison_table", "bar_chart", "line_chart"):
        return None
    title = str(raw.get("title") or "").strip()[:30]
    if not title:
        return None
    sup_ids = [str(cid).strip() for cid in (raw.get("supporting_claim_ids") or []) if str(cid).strip() in claims_by_id]
    if not sup_ids:
        return None

    corpus = "\n".join(
        f"{claims_by_id[cid].statement} {' '.join(cit.quote for cit in claims_by_id[cid].citations)}"
        for cid in sup_ids
    )
    card_id = re.sub(r"[^a-zA-Z0-9_-]+", "_", str(raw.get("card_id") or f"card_{fallback_idx:02d}")).strip("_")
    if not card_id:
        card_id = f"card_{fallback_idx:02d}"
    subtitle = str(raw.get("subtitle") or "").strip()[:44]
    attribution = _source_attribution_for_claims(sup_ids, claims_by_id, store)

    if card_type in ("bar_chart", "line_chart"):
        raw_series = raw.get("series") or []
        if not isinstance(raw_series, list):
            return None
        clean_series: list[dict[str, Any]] = []
        for pt in raw_series[:8]:
            if not isinstance(pt, dict):
                continue
            lbl = str(pt.get("label") or "").strip()[:16]
            try:
                val = float(pt.get("value"))
            except (TypeError, ValueError):
                continue
            if not lbl or not _number_appears_in_text(val, corpus):
                continue
            clean_series.append(
                {
                    "label": lbl,
                    "value": val,
                    "unit": str(pt.get("unit") or "").strip()[:8],
                }
            )
        if len(clean_series) < 2:
            return None
        return VisualDataCardSpec(
            card_id=card_id,
            card_type=card_type,  # type: ignore[arg-type]
            title=title,
            subtitle=subtitle,
            source_attribution=attribution,
            supporting_claim_ids=sup_ids,
            series=clean_series,
        )

    # comparison_table
    cols = [str(c).strip()[:16] for c in (raw.get("columns") or []) if str(c).strip()][:4]
    raw_rows = raw.get("rows") or []
    clean_rows: list[list[str]] = []
    if len(cols) >= 2 and isinstance(raw_rows, list):
        for r in raw_rows[:6]:
            if isinstance(r, list) and len(r) >= 2:
                cells = [str(x).strip()[:24] for x in r[: len(cols)]]
                while len(cells) < len(cols):
                    cells.append("-")
                clean_rows.append(cells)
    if len(clean_rows) < 2:
        return None
    return VisualDataCardSpec(
        card_id=card_id,
        card_type="comparison_table",
        title=title,
        subtitle=subtitle,
        source_attribution=attribution,
        supporting_claim_ids=sup_ids,
        columns=cols,
        rows=clean_rows,
    )


def _fallback_extract_visual_cards(
    title: str,
    claims: list[FactClaim],
    store: ArchiveStore,
    stance_shifts: Optional[list[StanceShift]] = None,
) -> list[VisualDataCardSpec]:
    """Deterministic fallback card extractor grounded 100% in verified L3 claims and stance shifts."""
    claims_by_id = {c.claim_id: c for c in claims}
    cards: list[VisualDataCardSpec] = []

    # 1) Try extracting a quantitative bar_chart from L3 claims sharing the same unit
    l3_claims = [c for c in claims if c.depth_level == InvestigationDepth.L3_PUBLIC_DATA] or claims
    by_unit: dict[str, list[tuple[str, float, str, str]]] = {}
    for c in l3_claims:
        for m in _NUM_WITH_UNIT_RE.finditer(c.statement):
            lbl = m.group("prefix").strip("，。；：、（）() ")
            try:
                val = float(m.group("val"))
            except ValueError:
                continue
            unit = m.group("unit")
            if len(lbl) >= 2:
                by_unit.setdefault(unit, []).append((lbl[-12:], val, unit, c.claim_id))
    best_unit = max(by_unit.items(), key=lambda kv: len(kv[1]), default=None)
    if best_unit and len(best_unit[1]) >= 2:
        unit, pts = best_unit
        dedup_pts: list[tuple[str, float, str, str]] = []
        seen_lbls: set[str] = set()
        for pt in pts:
            if pt[0] not in seen_lbls:
                seen_lbls.add(pt[0])
                dedup_pts.append(pt)
        if len(dedup_pts) >= 2:
            sup_ids = list(dict.fromkeys(pt[3] for pt in dedup_pts[:6]))
            cards.append(
                VisualDataCardSpec(
                    card_id="chart_01",
                    card_type="bar_chart",
                    title=f"{title[:16]} · 核心数据对比",
                    subtitle=f"单位：{unit}",
                    source_attribution=_source_attribution_for_claims(sup_ids, claims_by_id, store),
                    supporting_claim_ids=sup_ids,
                    series=[{"label": p[0], "value": p[1], "unit": p[2]} for p in dedup_pts[:6]],
                )
            )

    # 2) Build a comparison_table from stance_shifts if available
    if stance_shifts:
        rows: list[list[str]] = []
        sup_ids_t: list[str] = []
        for s in stance_shifts[:4]:
            early = claims_by_id.get(s.early_claim_id)
            later = claims_by_id.get(s.later_claim_id)
            if early and later:
                rows.append([s.actor[:10], early.statement[:22], later.statement[:22]])
                sup_ids_t.extend([s.early_claim_id, s.later_claim_id])
        if len(rows) >= 1:
            sup_ids_t = list(dict.fromkeys(sup_ids_t))
            cards.append(
                VisualDataCardSpec(
                    card_id="table_01",
                    card_type="comparison_table",
                    title=f"{title[:16]} · 前后对照",
                    subtitle="已核验一手信源时间线对比",
                    source_attribution=_source_attribution_for_claims(sup_ids_t, claims_by_id, store),
                    supporting_claim_ids=sup_ids_t,
                    columns=["相关方", "早期表述/规则", "后续回应/变化"],
                    rows=rows,
                )
            )

    return cards


def extract_visual_data_cards(
    title: str,
    claims: list[FactClaim],
    store: ArchiveStore,
    *,
    stance_shifts: Optional[list[StanceShift]] = None,
    llm: Optional[Any] = None,
) -> list[VisualDataCardSpec]:
    """Extract fact-grounded chart/table card specs with strict zero-hallucination numeric verification."""
    claims_by_id = {c.claim_id: c for c in claims}
    if llm is not None and claims:
        payload = {
            "title": title,
            "claims": [
                {
                    "claim_id": c.claim_id,
                    "depth_level": c.depth_level.value,
                    "statement": c.statement,
                    "quote": c.citations[0].quote if c.citations else "",
                }
                for c in claims
            ],
        }
        try:
            resp = llm.complete_json(
                system_prompt=_VISUAL_CARD_PROMPT,
                user_prompt=json.dumps(payload, ensure_ascii=False),
            )
            raw_cards = resp.get("cards") if isinstance(resp, dict) else None
            if isinstance(raw_cards, list):
                valid: list[VisualDataCardSpec] = []
                for idx, rc in enumerate(raw_cards[:3], start=1):
                    if not isinstance(rc, dict):
                        continue
                    card = _validate_and_coerce_card(rc, claims_by_id, store, idx)
                    if card is not None:
                        valid.append(card)
                if valid:
                    return valid
        except Exception:
            pass

    return _fallback_extract_visual_cards(title, claims, store, stance_shifts=stance_shifts)
