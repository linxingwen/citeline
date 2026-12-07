"""8-dimensional Editorial Judge (Stage 2 LLM reranker) and diverse episode portfolio selector."""

from __future__ import annotations

import json
import sys
from typing import Any, Optional

from pydantic import BaseModel, Field

from citeline.investigate.funnel import ShortlistCandidate

CORE_DIMENSIONS = (
    "livelihood_scale",
    "institutional_friction",
    "quantifiable_anomaly",
    "accountability",
    "structural_signal",
    "macro_industry",
)

TOPIC_BUCKETS = (
    "民生政策",
    "制度张力",
    "司法问责",
    "社会切面",
    "宏观产业",
    "公共安全",
    "例行通稿/噪音",
)


class EditorialScorecard(BaseModel):
    """Structured 8-dimension editorial assessment for one candidate news event."""

    event_id: str
    livelihood_scale: float = Field(default=0.0, ge=0.0, le=10.0)
    institutional_friction: float = Field(default=0.0, ge=0.0, le=10.0)
    quantifiable_anomaly: float = Field(default=0.0, ge=0.0, le=10.0)
    accountability: float = Field(default=0.0, ge=0.0, le=10.0)
    structural_signal: float = Field(default=0.0, ge=0.0, le=10.0)
    macro_industry: float = Field(default=0.0, ge=0.0, le=10.0)
    fact_delta: float = Field(default=0.0, ge=0.0, le=10.0)
    verifiability: float = Field(default=0.0, ge=0.0, le=10.0)
    topic_bucket: str = Field(default="民生政策")
    is_routine_fluff: bool = Field(default=False)
    editor_note: str = Field(default="")


def compute_editorial_score(card: EditorialScorecard) -> float:
    """Non-linear peak-strength aggregation: reward strong 1-2 core dimensions, penalize fluff."""
    core_vals = sorted(
        [
            card.livelihood_scale,
            card.institutional_friction,
            card.quantifiable_anomaly,
            card.accountability,
            card.structural_signal,
            card.macro_industry,
        ],
        reverse=True,
    )
    p1, p2 = core_vals[0], core_vals[1]
    base = 0.45 * p1 + 0.25 * p2 + 0.18 * card.fact_delta + 0.12 * card.verifiability
    penalty = 0.0
    if card.is_routine_fluff or card.fact_delta <= 2.0 or card.topic_bucket == "例行通稿/噪音":
        penalty += 4.0
    if card.verifiability <= 2.5:
        penalty += 1.5
    return round(max(0.0, base - penalty), 2)


_JUDGE_SYSTEM_PROMPT = """你是一位资深时事新闻总编（对标《参考信息》《睡前消息》的选品标准），负责从候选新闻中挑出真正“重要”或“极具讨论价值”的选题。

请对每条候选事件按以下 8 个维度打 0–10 分（整数或一位小数）：
1. livelihood_scale（公共影响与民生切身度）：是否直接影响大范围普通人的钱包、就业、教育、医疗、医保、养老、交通、消费或安全。
2. institutional_friction（制度张力与执行错位）：政策初衷 vs 基层执行、规则条文 vs 现实处境的反差（如“34米人行道绿灯12秒”“取消科长否决权”“入职3个月口头拒聘”）。
3. quantifiable_anomaly（量化反常与数字冲击）：是否有令人警醒或反直觉的具体数字/数据（如“80岁津贴5元”“26死隧道火灾”“百亿捐赠”“84亿并购”）。
4. accountability（公权力边界与契约问责）：涉及政府履约、司法典型判例、监管重罚、利益冲突、考纪或学术造假。
5. structural_signal（社会结构与代际切面）：小切口折射老龄化、教育内卷、基层财政、县域生态或商业模式演变（如“零元面馆关停”“纸质短剧进小学”）。
6. macro_industry（宏观与产业硬核增量）：改变行业格局或国家发展坐标的实质里程碑（如“天问二号采样”“人类发展指数迈入极高水平”）。
7. fact_delta（实质事实增量，底线维）：必须有新事件、新通报、新数据或新判例；**例行研讨会、座谈会、学习贯彻会、领导调研考察、空泛表态一律给 0–1 分并将 is_routine_fluff 设为 true**。
8. verifiability（可核查与可视化度，底线维）：是否有权威一手信源（部委/地方报/央媒）支撑且适合真实网页/图表呈现。

标杆参照：
- 高分正样本：《最高法发布物业纠纷典型案例：物业费不能说涨就涨》（livelihood_scale=9, accountability=8, fact_delta=9, verifiability=9）
- 高分正样本：《34米宽人行道绿灯仅12秒，残疾男子被撞身亡各担半责》（institutional_friction=9.5, quantifiable_anomaly=8.5, accountability=8, fact_delta=8.5, verifiability=8）
- 低分负样本：《某部委举办第十六届中青年干部经济研讨会》（fact_delta=1, is_routine_fluff=true, topic_bucket="例行通稿/噪音"）

请严格输出 JSON 对象：
{
  "scores": [
    {
      "event_id": "原样返回",
      "livelihood_scale": 0,
      "institutional_friction": 0,
      "quantifiable_anomaly": 0,
      "accountability": 0,
      "structural_signal": 0,
      "macro_industry": 0,
      "fact_delta": 0,
      "verifiability": 0,
      "topic_bucket": "民生政策|制度张力|司法问责|社会切面|宏观产业|公共安全|例行通稿/噪音",
      "is_routine_fluff": false,
      "editor_note": "不超过28字的一句话总编点评"
    }
  ]
}"""


def _coerce_scorecard(raw: dict[str, Any], fallback_eid: str) -> Optional[EditorialScorecard]:
    try:
        eid = str(raw.get("event_id") or fallback_eid).strip()
        if not eid:
            return None
        clean: dict[str, Any] = {"event_id": eid}
        for field in (
            *CORE_DIMENSIONS,
            "fact_delta",
            "verifiability",
        ):
            val = raw.get(field, 0.0)
            try:
                num = float(val)
            except (TypeError, ValueError):
                num = 0.0
            clean[field] = max(0.0, min(10.0, num))
        bucket = str(raw.get("topic_bucket") or "民生政策").strip()
        clean["topic_bucket"] = bucket if bucket in TOPIC_BUCKETS else "民生政策"
        clean["is_routine_fluff"] = bool(raw.get("is_routine_fluff", False))
        clean["editor_note"] = str(raw.get("editor_note") or "").strip()[:60]
        return EditorialScorecard(**clean)
    except Exception:
        return None


def _infer_bucket_from_card(card: EditorialScorecard, title: str = "") -> str:
    if card.is_routine_fluff or card.fact_delta <= 2.0:
        return "例行通稿/噪音"
    if any(k in title for k in ("火灾", "事故", "遇难", "地震", "坍塌", "爆炸", "逃生")):
        return "公共安全"
    dim_to_bucket = {
        "livelihood_scale": "民生政策",
        "institutional_friction": "制度张力",
        "quantifiable_anomaly": "制度张力",
        "accountability": "司法问责",
        "structural_signal": "社会切面",
        "macro_industry": "宏观产业",
    }
    best_dim = max(CORE_DIMENSIONS, key=lambda d: getattr(card, d, 0.0))
    if card.topic_bucket in TOPIC_BUCKETS and card.topic_bucket != "民生政策":
        return card.topic_bucket
    return dim_to_bucket.get(best_dim, "民生政策")


def rerank_shortlist_with_llm(
    candidates: list[ShortlistCandidate],
    llm: Any,
    *,
    batch_size: int = 5,
    top_k: int = 8,
) -> list[ShortlistCandidate]:
    """Run Stage 2 8-dimension LLM editorial scoring on Stage 1 candidates with graceful fallback."""
    if not candidates or llm is None:
        return candidates[: max(1, top_k)]

    scored_map: dict[str, EditorialScorecard] = {}
    for start in range(0, len(candidates), max(1, batch_size)):
        batch = candidates[start : start + max(1, batch_size)]
        payload = [
            {
                "event_id": c.event_id,
                "title": c.title,
                "sources": c.distinct_sources[:5],
                "actor_levels": c.distinct_actor_levels,
                "has_free_authoritative": c.has_free_authoritative,
                "snippet": (c.items[0].raw_text[:200] if c.items else ""),
            }
            for c in batch
        ]
        user_prompt = json.dumps({"candidates": payload}, ensure_ascii=False)
        try:
            resp = llm.complete_json(system_prompt=_JUDGE_SYSTEM_PROMPT, user_prompt=user_prompt)
            rows = resp.get("scores") if isinstance(resp, dict) else None
            if isinstance(rows, list):
                for idx, row in enumerate(rows):
                    if not isinstance(row, dict):
                        continue
                    fb_eid = batch[idx].event_id if idx < len(batch) else ""
                    card = _coerce_scorecard(row, fb_eid)
                    if card is not None:
                        scored_map[card.event_id] = card
        except Exception as exc:  # noqa: BLE001
            print(f"[citeline] editorial judge batch failed, keeping Stage-1 scores: {exc}", file=sys.stderr)

    for c in candidates:
        card = scored_map.get(c.event_id)
        if card is not None:
            ed_score = compute_editorial_score(card)
            c.editorial_score = ed_score
            c.dimension_scores = {
                "livelihood_scale": card.livelihood_scale,
                "institutional_friction": card.institutional_friction,
                "quantifiable_anomaly": card.quantifiable_anomaly,
                "accountability": card.accountability,
                "structural_signal": card.structural_signal,
                "macro_industry": card.macro_industry,
                "fact_delta": card.fact_delta,
                "verifiability": card.verifiability,
            }
            c.topic_bucket = _infer_bucket_from_card(card, c.title)
            c.editor_note = card.editor_note
            # Blend 75% LLM editorial score + 25% Stage-1 rule authority/convergence score (normalized to 0-10)
            rule_norm = min(10.0, max(0.0, c.score))
            c.score = round(0.75 * ed_score + 0.25 * rule_norm, 2)

    candidates.sort(key=lambda c: (c.score, c.item_count), reverse=True)
    return candidates[: max(1, top_k)]


def pick_diverse_episode_pack(
    candidates: list[ShortlistCandidate],
    *,
    count: int = 4,
) -> list[ShortlistCandidate]:
    """Greedily pick a top-scoring episode portfolio covering distinct topic buckets without duplicate stories."""
    from citeline.investigate.funnel import _jaccard, _title_bigrams

    eligible = [c for c in candidates if c.topic_bucket != "例行通稿/噪音"]
    if not eligible:
        eligible = list(candidates)
    picked: list[ShortlistCandidate] = []
    picked_bgs: list[set[str]] = []
    used_buckets: set[str] = set()

    def _is_near_dup(cand: ShortlistCandidate) -> bool:
        bg = _title_bigrams(cand.title)
        return any(_jaccard(bg, prev) >= 0.22 for prev in picked_bgs)

    # Pass 1: highest-scoring non-duplicate candidate from each distinct topic bucket
    for c in eligible:
        if len(picked) >= count:
            break
        bucket = c.topic_bucket or "综合"
        if bucket not in used_buckets and not _is_near_dup(c):
            picked.append(c)
            picked_bgs.append(_title_bigrams(c.title))
            used_buckets.add(bucket)

    # Pass 2: fill remaining slots with highest remaining non-duplicate scores
    picked_ids = {c.event_id for c in picked}
    for c in eligible:
        if len(picked) >= count:
            break
        if c.event_id not in picked_ids and not _is_near_dup(c):
            picked.append(c)
            picked_bgs.append(_title_bigrams(c.title))
            picked_ids.add(c.event_id)
    return picked
