"""8-dimensional Editorial Judge (Stage 2 LLM reranker) and diverse episode portfolio selector."""

from __future__ import annotations

import json
import sys
from typing import Any, Literal, Optional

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

DEEP_DIVE_CORE_DIMENSIONS = (
    "explanatory_chain",
    "comparative_horizon",
    "thesis_contestability",
    "structural_impact",
    "data_richness",
    "institutional_friction",
)

TOPIC_BUCKETS = (
    "民生政策",
    "制度张力",
    "司法问责",
    "社会切面",
    "宏观产业",
    "公共安全",
    "国际与跨国科技",
    "例行通稿/噪音",
)

_INTL_CROSSBORDER_KEYWORDS = (
    "美国",
    "白宫",
    "欧盟",
    "欧洲",
    "日本",
    "韩国",
    "越南",
    "新加坡",
    "印度",
    "俄罗斯",
    "中东",
    "以色列",
    "伊朗",
    "乌克兰",
    "联合国",
    "世贸",
    "美联储",
    "关税",
    "贸易",
    "制裁",
    "出口管制",
    "跨境",
    "跨国",
    "海外",
    "外资",
    "地缘",
    "国际",
    "供应链",
    "反倾销",
    "芯片管制",
    "算力出口",
)

DEEP_DIVE_BUCKETS = (
    "产业与科技",
    "财政与治理",
    "国际与跨国对比",
    "社会结构与人口",
    "能源基建与环境",
    "商业与制度剖析",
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
    depth_potential: float = Field(default=0.0, ge=0.0, le=10.0)
    topic_bucket: str = Field(default="民生政策")
    is_routine_fluff: bool = Field(default=False)
    editor_note: str = Field(default="")
    search_keyword: str = Field(default="")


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
    # Concrete institutional friction, verifiable contrast & depth-ammo bonus (150-ep Reference-Info signature)
    friction_bonus = 0.0
    if card.institutional_friction >= 7.5:
        friction_bonus += 0.35
    elif card.accountability >= 7.5 and card.quantifiable_anomaly >= 7.0:
        friction_bonus += 0.25
    depth_bonus = 0.0
    if card.depth_potential >= 7.5:
        depth_bonus += 0.45
    elif card.depth_potential >= 6.0:
        depth_bonus += 0.25
    penalty = 0.0
    if card.is_routine_fluff or card.fact_delta <= 2.0 or card.topic_bucket == "例行通稿/噪音":
        penalty += 4.0
    if card.verifiability <= 2.5:
        penalty += 1.5
    return round(min(10.0, max(0.0, base + friction_bonus + depth_bonus - penalty)), 2)


class DeepDiveScorecard(BaseModel):
    """Structured 7-dimension editorial assessment for one weekend deep-dive candidate."""

    event_id: str
    explanatory_chain: float = Field(default=0.0, ge=0.0, le=10.0)
    comparative_horizon: float = Field(default=0.0, ge=0.0, le=10.0)
    thesis_contestability: float = Field(default=0.0, ge=0.0, le=10.0)
    structural_impact: float = Field(default=0.0, ge=0.0, le=10.0)
    data_richness: float = Field(default=0.0, ge=0.0, le=10.0)
    institutional_friction: float = Field(default=0.0, ge=0.0, le=10.0)
    verifiability: float = Field(default=0.0, ge=0.0, le=10.0)
    topic_bucket: str = Field(default="产业与科技")
    is_routine_fluff: bool = Field(default=False)
    editor_note: str = Field(default="")
    editor_angle: str = Field(default="")
    search_keyword: str = Field(default="")


def compute_deep_dive_score(card: DeepDiveScorecard) -> float:
    """Top-3 composite peak aggregation for 10-15 min deep-dive topics with causal-depth floor."""
    core_vals = sorted(
        [
            card.explanatory_chain,
            card.comparative_horizon,
            card.thesis_contestability,
            card.structural_impact,
            card.data_richness,
            card.institutional_friction,
        ],
        reverse=True,
    )
    p1, p2, p3 = core_vals[0], core_vals[1], core_vals[2]
    # Keep verifiability as a guardrail (0.10) so bland official press releases cannot outrank deep analysis
    base = 0.42 * p1 + 0.28 * p2 + 0.20 * p3 + 0.10 * card.verifiability
    if card.explanatory_chain < 5.0:
        base *= 0.65
    penalty = 0.0
    if card.is_routine_fluff or card.topic_bucket == "例行通稿/噪音":
        penalty += 5.0
    if card.verifiability <= 2.5:
        penalty += 2.0
    return round(max(0.0, base - penalty), 2)


_JUDGE_SYSTEM_PROMPT = """你是一位资深时事新闻总编（对标《参考信息》的选品标准），负责从候选新闻中挑出真正“信息密度高、有现实反差或实质影响”的 5–7 条跨题材拼盘选题。

核心选品偏好：
- **优先加分**：具备具体数字与量化反差（金额/比例/人数/天数反常）、**具体县市/机构/普通人的基层治理与制度荒诞反差**（如“8亿收储1.7亿卖出”“延误供暖20天”“盛两碗米饭被指违纪”“解雇当天远程清空自购手机”）、司法问责与监管重罚（典型判例/调查通报/契约违约）、实质性产业/科技/国际与跨国社会政策对照。
- **明确降权**：
  1. **多条拼盘聚合稿**（如《地方新闻精选》《商业头条》《能源早报》《界面晚报》《直通部委》等一篇塞多条无关快讯的合集）一律将 `is_routine_fluff` 设为 `true`、`topic_bucket` 设为 `"例行通稿/噪音"`；
  2. **四平八稳的常规成就通稿**（仅罗列常规增长率、无反差/无冲突/无新政落点）及字数极短浅薄快讯、例行研讨会/座谈会/调研考察/致辞，一律给 `fact_delta` 0–2 分并降权。
- 若输入附带 `golden_examples`，请仅将其作为《参考信息》的选品口味与颗粒度锚点，只对 `candidates` 逐条打分。

请对每条候选事件按以下 8 个维度打 0–10 分（整数或一位小数）：
1. livelihood_scale（公共影响与民生切身度）：是否直接影响大范围普通人的钱包、就业、教育、医疗、医保、养老、交通、消费或安全。
2. institutional_friction（制度张力与执行错位）：政策初衷 vs 基层执行、规则条文 vs 现实处境的真实反差（如“34米人行道绿灯12秒”“取消科长否决权”“入职3个月口头拒聘”）。
3. quantifiable_anomaly（量化反常与数字冲击）：是否有令人警醒或反直觉的具体数字/对比数据（如“80岁津贴5元”“26死隧道火灾”“百亿捐赠”“84亿并购”）。
4. accountability（公权力边界与契约问责）：涉及政府履约、司法典型判例、监管重罚、利益冲突、考纪或学术造假。
5. structural_signal（社会结构与代际切面）：小切口折射老龄化、教育内卷、基层财政、县域生态或商业模式演变（如“零元面馆关停”“纸质短剧进小学”）。
6. macro_industry（宏观产业与跨国科技增量）：改变行业格局、国家发展坐标或国际贸易/关税/供应链/跨国科技博弈的实质里程碑。
7. fact_delta（实质事实增量，底线维）：必须有新事件、新通报、新数据、新判例或具体多方回应；**浅薄的一两句无数据快讯、例行研讨会/座谈会/学习贯彻会/领导调研考察/空泛表态一律给 0–1 分并将 is_routine_fluff 设为 true**。
8. verifiability（可核查与可视化度，底线维）：是否有权威一手信源（部委/地方报/央媒/国际权威媒体）支撑且适合真实网页/图表呈现。
9. depth_potential（可深挖纵深潜力，加分维）：是否具备展开为 500–750 字扎实读报的纵深空间——如存在现行制度/法规/国标条文反差、历史同类事件或官方宣传“合订本”对照、多方权威媒体评论空间，或具体当事人/行业微观算账细节。

标杆参照：
- 高分正样本：《最高法发布物业纠纷典型案例：物业费不能说涨就涨》（livelihood_scale=9, accountability=8, fact_delta=9, verifiability=9, depth_potential=8.5, topic_bucket="司法问责"）
- 高分正样本：《34米宽人行道绿灯仅12秒，残疾男子被撞身亡各担半责》（institutional_friction=9.5, quantifiable_anomaly=8.5, accountability=8, fact_delta=8.5, verifiability=8, depth_potential=9, topic_bucket="制度张力"）
- 低分负样本：《某部委举办第十六届中青年干部经济研讨会》（fact_delta=1, depth_potential=1, is_routine_fluff=true, topic_bucket="例行通稿/噪音"）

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
      "depth_potential": 0,
      "topic_bucket": "民生政策|制度张力|司法问责|社会切面|宏观产业|公共安全|国际与跨国科技|例行通稿/噪音",
      "is_routine_fluff": false,
      "editor_note": "不超过28字的一句话总编点评",
      "search_keyword": "3到6字最核心专有实体检索词（如：跨省异地就医、抗癌针、售电公司），严禁泛词或截断数字"
    }
  ]
}"""


_DEEP_DIVE_SYSTEM_PROMPT = """你是一位资深深度时政与产经专栏主编（对标《睡前消息》10–15分钟深度专题标准），负责从候选事件中挑出**值得花一整期做结构性拆解、跨时空对照与数据核查**的周末专题。

请对每条候选事件按以下 7 个维度打 0–10 分（整数或一位小数）：
1. explanatory_chain（解释链条与因果纵深）：能否从单个新闻切口层层推导出背后的财政约束、制度激励、产业链规律或治理机制（而非只复述表面新闻）。
2. comparative_horizon（跨时空坐标）：是否具备跨国对照（如中国 vs 越南/日韩/新加坡/欧美）、区域对照或 5–30 年历史演化对照价值。
3. thesis_contestability（论点张力与可争议性）：能否提炼出清晰、有边界、可被正反辩论的观点（如“拆球场不如收税”），而不是“大家都同意的正确废话”。
4. structural_impact（结构性长期影响）：是否牵动人口老龄化、地方财政、产业升级、能源基建、教育/医疗/司法长期趋势。
5. data_richness（数据与图表延展度）：是否有公开统计公报、财报、年报、工程参数或裁判文书支撑 10–15 分钟图表化展开。
6. institutional_friction（制度与现实摩擦度）：政策目标、规则设计与基层/市场真实运行之间的错位。
7. verifiability（一手证据底线维）：能否找到部委/统计局/权威媒体/国际机构公开资料核实。
注意：**例行研讨会、座谈会、培训班、纯明星八卦或无纵深的一句话快讯，将 is_routine_fluff 设为 true 且 topic_bucket 设为 "例行通稿/噪音"**。

标杆参照：
- 高分正样本：《广东与越南广宁探索“一地两检”及跨境产业分工演变》（explanatory_chain=9, comparative_horizon=9.5, thesis_contestability=8, structural_impact=8.5, data_richness=8, verifiability=8.5）
- 高分正样本：《新加坡高薪公务员加薪同时宣布延退：财政纪律与老龄化治理对照》（explanatory_chain=8.5, comparative_horizon=9.5, thesis_contestability=8.5, structural_impact=9, institutional_friction=8, verifiability=8.5）
- 低分负样本：《某部委举办第十六届中青年干部经济研讨会》（explanatory_chain=1, is_routine_fluff=true, topic_bucket="例行通稿/噪音"）

请严格输出 JSON 对象：
{
  "scores": [
    {
      "event_id": "原样返回",
      "explanatory_chain": 0,
      "comparative_horizon": 0,
      "thesis_contestability": 0,
      "structural_impact": 0,
      "data_richness": 0,
      "institutional_friction": 0,
      "verifiability": 0,
      "topic_bucket": "产业与科技|财政与治理|国际与跨国对比|社会结构与人口|能源基建与环境|商业与制度剖析|例行通稿/噪音",
      "is_routine_fluff": false,
      "editor_note": "不超过28字的深度价值点评",
      "editor_angle": "不超过36字的一句话建议切入论点或核心追问",
      "search_keyword": "3到6字最核心专有实体检索词"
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
            "depth_potential",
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
        clean["search_keyword"] = str(raw.get("search_keyword") or "").strip()[:16]
        return EditorialScorecard(**clean)
    except Exception:
        return None


def _infer_bucket_from_card(card: EditorialScorecard, title: str = "") -> str:
    if card.is_routine_fluff or card.fact_delta <= 2.0:
        return "例行通稿/噪音"
    if any(k in title for k in ("火灾", "事故", "遇难", "地震", "坍塌", "爆炸", "逃生")):
        return "公共安全"
    if card.topic_bucket == "国际与跨国科技" or any(k in title for k in _INTL_CROSSBORDER_KEYWORDS):
        return "国际与跨国科技"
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


def _coerce_deep_dive_scorecard(raw: dict[str, Any], fallback_eid: str) -> Optional[DeepDiveScorecard]:
    try:
        eid = str(raw.get("event_id") or fallback_eid).strip()
        if not eid:
            return None
        clean: dict[str, Any] = {"event_id": eid}
        for field in (*DEEP_DIVE_CORE_DIMENSIONS, "verifiability"):
            val = raw.get(field, 0.0)
            try:
                num = float(val)
            except (TypeError, ValueError):
                num = 0.0
            clean[field] = max(0.0, min(10.0, num))
        bucket = str(raw.get("topic_bucket") or "产业与科技").strip()
        clean["topic_bucket"] = bucket if bucket in DEEP_DIVE_BUCKETS else "产业与科技"
        clean["is_routine_fluff"] = bool(raw.get("is_routine_fluff", False))
        clean["editor_note"] = str(raw.get("editor_note") or "").strip()[:60]
        clean["editor_angle"] = str(raw.get("editor_angle") or "").strip()[:80]
        clean["search_keyword"] = str(raw.get("search_keyword") or "").strip()[:16]
        return DeepDiveScorecard(**clean)
    except Exception:
        return None


def _infer_deep_dive_bucket(card: DeepDiveScorecard, title: str = "") -> str:
    if card.is_routine_fluff:
        return "例行通稿/噪音"
    if any(k in title for k in ("美国", "白宫", "以色列", "内塔尼亚胡", "日本", "韩国", "越南", "新加坡", "欧洲", "俄", "印", "跨国", "关税", "海外")):
        return "国际与跨国对比"
    if any(k in title for k in ("能源", "核电", "光伏", "电网", "铁路", "基建", "高铁", "水利", "隧道", "降水", "气候", "碳")):
        return "能源基建与环境"
    if any(k in title for k in ("芯片", "半导体", "CUDA", "大模型", "国产模型", "AI", "量子", "自动驾驶", "机器人", "航天")):
        return "产业与科技"
    if any(k in title for k in ("财政", "预算", "决算", "地方债", "税", "医保", "养老", "社保", "延退", "康养", "三甲", "人口", "生育")):
        return "财政与治理"
    if any(k in title for k in ("被查", "受审", "公诉", "打虎", "高官", "反腐", "问责", "通报")):
        return "财政与治理"
    if card.topic_bucket in DEEP_DIVE_BUCKETS and card.topic_bucket not in ("产业与科技", "商业与制度剖析"):
        return card.topic_bucket
    dim_to_bucket = {
        "explanatory_chain": "商业与制度剖析",
        "comparative_horizon": "国际与跨国对比",
        "thesis_contestability": "商业与制度剖析",
        "structural_impact": "社会结构与人口",
        "data_richness": "财政与治理",
        "institutional_friction": "财政与治理",
    }
    best_dim = max(DEEP_DIVE_CORE_DIMENSIONS, key=lambda d: getattr(card, d, 0.0))
    return dim_to_bucket.get(best_dim, "产业与科技")


def rerank_shortlist_with_llm(
    candidates: list[ShortlistCandidate],
    llm: Any,
    *,
    track: Literal["reference", "deep_dive"] = "reference",
    batch_size: int = 5,
    top_k: int = 8,
    golden_examples: Optional[list[str]] = None,
) -> list[ShortlistCandidate]:
    """Run Stage 2 LLM editorial scoring (8-dim reference or 7-dim deep_dive) with graceful fallback."""
    if not candidates or llm is None:
        return candidates[: max(1, top_k)]

    is_deep = track == "deep_dive"
    sys_prompt = _DEEP_DIVE_SYSTEM_PROMPT if is_deep else _JUDGE_SYSTEM_PROMPT
    clean_golden = (
        [str(g).strip()[:110] for g in golden_examples if str(g).strip()][:8]
        if (not is_deep and golden_examples)
        else []
    )
    scored_map: dict[str, Any] = {}
    for start in range(0, len(candidates), max(1, batch_size)):
        batch = candidates[start : start + max(1, batch_size)]
        payload = [
            {
                "event_id": c.event_id,
                "title": c.title,
                "sources": c.distinct_sources[:5],
                "actor_levels": c.distinct_actor_levels,
                "has_free_authoritative": c.has_free_authoritative,
                "snippet": (c.items[0].raw_text[:260 if is_deep else 200] if c.items else ""),
            }
            for c in batch
        ]
        user_obj: dict[str, Any] = {"candidates": payload}
        if clean_golden:
            user_obj["golden_examples"] = clean_golden
        user_prompt = json.dumps(user_obj, ensure_ascii=False)
        try:
            resp = llm.complete_json(system_prompt=sys_prompt, user_prompt=user_prompt)
            rows = resp.get("scores") if isinstance(resp, dict) else None
            if isinstance(rows, list):
                for idx, row in enumerate(rows):
                    if not isinstance(row, dict):
                        continue
                    fb_eid = batch[idx].event_id if idx < len(batch) else ""
                    card = (
                        _coerce_deep_dive_scorecard(row, fb_eid)
                        if is_deep
                        else _coerce_scorecard(row, fb_eid)
                    )
                    if card is not None:
                        scored_map[card.event_id] = card
        except Exception as exc:  # noqa: BLE001
            print(f"[citeline] editorial judge batch failed, keeping Stage-1 scores: {exc}", file=sys.stderr)

    for c in candidates:
        c.track = track
        card = scored_map.get(c.event_id)
        if card is not None:
            if is_deep and isinstance(card, DeepDiveScorecard):
                ed_score = compute_deep_dive_score(card)
                c.editorial_score = ed_score
                c.dimension_scores = {
                    "explanatory_chain": card.explanatory_chain,
                    "comparative_horizon": card.comparative_horizon,
                    "thesis_contestability": card.thesis_contestability,
                    "structural_impact": card.structural_impact,
                    "data_richness": card.data_richness,
                    "institutional_friction": card.institutional_friction,
                    "verifiability": card.verifiability,
                }
                c.topic_bucket = _infer_deep_dive_bucket(card, c.title)
                c.editor_note = card.editor_note
                c.editor_angle = card.editor_angle
                if getattr(card, "search_keyword", ""):
                    c.search_keyword = card.search_keyword
                c.recommended_format = "deep_dive"
                rule_norm = min(10.0, max(0.0, c.score))
                c.score = round(0.82 * ed_score + 0.18 * rule_norm, 2)
            elif isinstance(card, EditorialScorecard):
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
                if card.search_keyword:
                    c.search_keyword = card.search_keyword
                # Blend 75% LLM editorial score + 25% Stage-1 rule authority/convergence score (normalized to 0-10)
                rule_norm = min(10.0, max(0.0, c.score))
                c.score = round(0.75 * ed_score + 0.25 * rule_norm, 2)

    candidates.sort(
        key=lambda c: (
            0 if (c.history_match and c.history_match.get("relation") == "duplicate_recent") else 1,
            c.score,
            c.item_count,
        ),
        reverse=True,
    )
    return candidates[: max(1, top_k)]


def pick_diverse_episode_pack(
    candidates: list[ShortlistCandidate],
    *,
    count: Optional[int] = None,
    target_count: Optional[int] = None,
    min_count: int = 5,
    max_count: int = 7,
    max_topics: Optional[int] = None,
    max_per_bucket: int = 2,
    track: Literal["reference", "deep_dive"] = "reference",
) -> list[ShortlistCandidate]:
    """Greedily pick a top-scoring episode portfolio covering distinct topic buckets without duplicate stories."""
    from citeline.investigate.funnel import _jaccard, _title_bigrams

    def _is_recent_dup(cand: ShortlistCandidate) -> bool:
        hm = cand.history_match
        return bool(isinstance(hm, dict) and hm.get("relation") == "duplicate_recent")

    def _is_high_risk(cand: ShortlistCandidate) -> bool:
        return any("B站高危" in w for w in (cand.compliance_warnings or []))

    eligible = [
        c
        for c in candidates
        if c.topic_bucket != "例行通稿/噪音" and not _is_recent_dup(c) and not _is_high_risk(c)
    ]
    if len(eligible) < (min_count if track == "reference" else 1):
        fallback_pool = [
            c
            for c in candidates
            if c.topic_bucket != "例行通稿/噪音" and not _is_high_risk(c) and c not in eligible
        ]
        eligible.extend(fallback_pool)
    if not eligible:
        eligible = list(candidates)
    eligible = sorted(
        eligible,
        key=lambda c: (0 if _is_recent_dup(c) else 1, c.score, c.item_count),
        reverse=True,
    )

    if track == "deep_dive":
        eff_count = (
            count
            if count is not None
            else (target_count if target_count is not None else (max_topics if max_topics is not None else 2))
        )
        eff_count = max(1, eff_count)
        picked: list[ShortlistCandidate] = []
        picked_bgs: list[set[str]] = []
        used_buckets: set[str] = set()

        def _is_near_dup_dd(cand: ShortlistCandidate) -> bool:
            bg = _title_bigrams(cand.title)
            return any(_jaccard(bg, prev) >= 0.22 for prev in picked_bgs)

        for c in eligible:
            if len(picked) >= eff_count:
                break
            bucket = c.topic_bucket or "综合"
            if bucket not in used_buckets and not _is_near_dup_dd(c):
                picked.append(c)
                picked_bgs.append(_title_bigrams(c.title))
                used_buckets.add(bucket)

        picked_ids = {c.event_id for c in picked}
        for c in eligible:
            if len(picked) >= eff_count:
                break
            if c.event_id not in picked_ids and not _is_near_dup_dd(c):
                picked.append(c)
                picked_bgs.append(_title_bigrams(c.title))
                picked_ids.add(c.event_id)
        return picked

    # Reference track: default 6 stories, bounded to [min_count, max_count] (5-7) unless explicit count/max_topics passed
    lo = max(1, min_count)
    hi = max(lo, max_count)
    if count is not None:
        eff_count = max(1, count)
    elif target_count is not None:
        eff_count = max(lo, min(hi, target_count))
    elif max_topics is not None:
        eff_count = max(1, max_topics)
    else:
        eff_count = max(lo, min(hi, 6))

    bucket_cap = max(1, max_per_bucket)
    picked = []
    picked_ids = set()
    picked_bgs = []
    bucket_counts: dict[str, int] = {}

    def _is_near_dup(cand: ShortlistCandidate) -> bool:
        bg = _title_bigrams(cand.title)
        return any(_jaccard(bg, prev) >= 0.22 for prev in picked_bgs)

    from citeline.investigate.benchmark import _infer_reference_bucket

    def _effective_bucket(cand: ShortlistCandidate) -> str:
        if cand.topic_bucket and cand.topic_bucket != "综合":
            return cand.topic_bucket
        snippet = cand.items[0].raw_text[:200] if cand.items else ""
        inferred = _infer_reference_bucket(f"{cand.title} {snippet}")
        if not cand.topic_bucket:
            cand.topic_bucket = inferred
        return inferred

    # Pass 1: top-scoring non-duplicate item from each distinct non-noise bucket (aiming for >=4 distinct buckets)
    for c in eligible:
        if len(picked) >= eff_count:
            break
        bucket = _effective_bucket(c)
        if bucket_counts.get(bucket, 0) == 0 and not _is_near_dup(c):
            picked.append(c)
            picked_ids.add(c.event_id)
            picked_bgs.append(_title_bigrams(c.title))
            bucket_counts[bucket] = 1

    # Pass 2: fill remaining slots up to eff_count allowing at most max_per_bucket (default 2) per bucket
    for c in eligible:
        if len(picked) >= eff_count:
            break
        if c.event_id in picked_ids:
            continue
        bucket = _effective_bucket(c)
        if bucket_counts.get(bucket, 0) < bucket_cap and not _is_near_dup(c):
            picked.append(c)
            picked_ids.add(c.event_id)
            picked_bgs.append(_title_bigrams(c.title))
            bucket_counts[bucket] = bucket_counts.get(bucket, 0) + 1

    # Pass 3: floor safeguard — if distinct buckets are scarce on a quiet day, relax bucket_cap
    # (still blocking near-duplicates) so reference episodes meet min_count when non-dup candidates exist.
    floor_target = min(eff_count, lo)
    if len(picked) < floor_target:
        for c in eligible:
            if len(picked) >= floor_target:
                break
            if c.event_id in picked_ids:
                continue
            if not _is_near_dup(c):
                picked.append(c)
                picked_ids.add(c.event_id)
                picked_bgs.append(_title_bigrams(c.title))
                b = _effective_bucket(c)
                bucket_counts[b] = bucket_counts.get(b, 0) + 1

    return order_episode_pack_for_chaining(picked)


_CHAINING_COMPLEMENTARY_PAIRS: frozenset[frozenset[str]] = frozenset(
    {
        frozenset({"民生政策", "制度张力"}),
        frozenset({"制度张力", "司法问责"}),
        frozenset({"社会切面", "民生政策"}),
        frozenset({"社会切面", "制度张力"}),
        frozenset({"宏观产业", "国际与跨国科技"}),
        frozenset({"宏观产业", "民生政策"}),
        frozenset({"公共安全", "司法问责"}),
    }
)


def order_episode_pack_for_chaining(
    picked: list[ShortlistCandidate],
) -> list[ShortlistCandidate]:
    """Reorder selected reference stories so thematically related topics sit adjacent for soft chaining.

    Keeps the highest-scoring anchor story first, then greedily chooses the next topic with the
    strongest thematic affinity (shared entities/bigrams + same/complementary topic bucket).
    """
    if len(picked) <= 2:
        return list(picked)

    from citeline.investigate.funnel import _jaccard, _title_bigrams

    def _cand_bgs(cand: ShortlistCandidate) -> set[str]:
        snippet = cand.items[0].raw_text[:120] if cand.items else ""
        kw = cand.search_keyword or ""
        return _title_bigrams(f"{cand.title} {kw} {snippet}")

    bgs_map = {c.event_id: _cand_bgs(c) for c in picked}
    remaining = list(picked)
    ordered = [remaining.pop(0)]

    while remaining:
        prev = ordered[-1]
        prev_bg = bgs_map[prev.event_id]
        prev_bucket = prev.topic_bucket or "综合"

        def _affinity(cand: ShortlistCandidate) -> tuple[float, float]:
            cand_bucket = cand.topic_bucket or "综合"
            bucket_sim = 0.0
            if cand_bucket == prev_bucket and cand_bucket != "综合":
                bucket_sim = 2.0
            elif frozenset({prev_bucket, cand_bucket}) in _CHAINING_COMPLEMENTARY_PAIRS:
                bucket_sim = 0.85
            lexical_sim = _jaccard(prev_bg, bgs_map[cand.event_id]) * 8.0
            return (round(bucket_sim + lexical_sim, 4), cand.score)

        best_idx = max(range(len(remaining)), key=lambda i: _affinity(remaining[i]))
        ordered.append(remaining.pop(best_idx))

    return ordered


select_diverse_episode = pick_diverse_episode_pack


class SynthesizedProposal(BaseModel):
    """Stage 3 cross-story deep-dive proposal combining 1-3 related candidates into one contestable thesis."""

    proposal_id: str = Field(..., min_length=1)
    title: str = Field(..., min_length=1)
    thesis: str = Field(..., min_length=1)
    source_event_ids: list[str] = Field(default_factory=list)
    why_deep_dive: str = Field(default="")
    three_angles: list[str] = Field(default_factory=list)
    topic_bucket: str = Field(default="商业与制度剖析")
    score: float = Field(default=7.5, ge=0.0, le=10.0)


_SYNTHESIS_SYSTEM_PROMPT = """你是一位顶级深度时政与产经专栏总编（对标马督工《睡前消息》主节目水准）。
现在给你最多 25 条已经过初筛的新闻候选事件，请你完成 **Stage 3 跨条合成提案**，提炼出最多 3 个最值得做 10–15 分钟周末深度专题的王牌大题。

核心要求：
1. **优先跨条拼合**：主动寻找 2–3 条存在因果链、数据反差（如“工业利润+16% vs 社零+1%”）、产业链上下游或跨国对照关系的候选事件，合并为一个大命题；若单条本身极具长周期纵深（如大型调查/跨国产业），也可单条成题。
2. **必须是“可证伪论点”，严禁写“论文题目”**：
   - 坏例子（禁止）：“三甲医院转型康养产业的路径与成效”（无观点、不可争论）
   - 好例子（推荐）：“三甲医院下场做康养，本质是用医保与编制信用补贴老龄化消费，而非商业模式跑通”
3. **零幻觉引用**：`source_event_ids` 只能填写输入候选列表中真实存在的 `event_id`，严禁编造。
4. 给出 3 条简洁的深挖追问（历史纵深 / 跨国区域对照 / 财政与利益链）。

严格输出 JSON：
{
  "proposals": [
    {
      "proposal_id": "P1",
      "title": "不超过26字的硬核专题标题",
      "thesis": "不超过48字的一句话可证伪核心论点",
      "source_event_ids": ["eid1", "eid2"],
      "why_deep_dive": "不超过45字，说明为何值得做15分钟长专题",
      "three_angles": ["历史问：...", "对照问：...", "财政/利益问：..."],
      "topic_bucket": "产业与科技|财政与治理|国际与跨国对比|社会结构与人口|能源基建与环境|商业与制度剖析",
      "score": 8.5
    }
  ]
}"""


def synthesize_deep_dive_proposals(
    candidates: list[ShortlistCandidate],
    llm: Any,
    *,
    golden_examples: Optional[list[str]] = None,
    max_proposals: int = 3,
) -> list[SynthesizedProposal]:
    """Run Stage 3 cross-story synthesis to combine related candidates into contestable deep-dive proposals."""
    if not candidates or llm is None:
        return []

    pool = [c for c in candidates if c.topic_bucket != "例行通稿/噪音"][:20]
    if not pool:
        pool = candidates[:20]
    ref_to_eid = {f"E{idx}": c.event_id for idx, c in enumerate(pool, start=1)}
    valid_ids = set(ref_to_eid.values())

    payload: dict[str, Any] = {
        "candidates": [
            {
                "event_id": f"E{idx}",
                "title": c.title,
                "sources": c.distinct_sources[:3],
                "topic_bucket": c.topic_bucket,
                "score": c.score,
                "snippet": (c.items[0].raw_text[:140] if c.items else ""),
            }
            for idx, c in enumerate(pool, start=1)
        ]
    }
    if golden_examples:
        payload["style_reference_examples"] = [g[:90] for g in golden_examples[:4]]

    try:
        resp = llm.complete_json(
            system_prompt=_SYNTHESIS_SYSTEM_PROMPT,
            user_prompt=json.dumps(payload, ensure_ascii=False),
        )
        rows = resp.get("proposals") if isinstance(resp, dict) else None
        if not isinstance(rows, list):
            return []
        proposals: list[SynthesizedProposal] = []
        for idx, row in enumerate(rows[: max(1, max_proposals)], start=1):
            if not isinstance(row, dict):
                continue
            title = str(row.get("title") or "").strip()[:36]
            thesis = str(row.get("thesis") or "").strip()[:80]
            if not title or not thesis:
                continue
            raw_ids = row.get("source_event_ids") or []
            clean_ids: list[str] = []
            for raw_id in raw_ids:
                s_id = str(raw_id).strip()
                if s_id in ref_to_eid:
                    clean_ids.append(ref_to_eid[s_id])
                elif s_id in valid_ids:
                    clean_ids.append(s_id)
            if not clean_ids:
                continue
            bucket = str(row.get("topic_bucket") or "商业与制度剖析").strip()
            if bucket not in DEEP_DIVE_BUCKETS:
                bucket = "商业与制度剖析"
            try:
                sc = max(0.0, min(10.0, float(row.get("score", 7.5))))
            except (TypeError, ValueError):
                sc = 7.5
            angles = [str(a).strip()[:60] for a in (row.get("three_angles") or []) if str(a).strip()][:3]
            proposals.append(
                SynthesizedProposal(
                    proposal_id=str(row.get("proposal_id") or f"P{idx}").strip(),
                    title=title,
                    thesis=thesis,
                    source_event_ids=list(dict.fromkeys(clean_ids)),
                    why_deep_dive=str(row.get("why_deep_dive") or "").strip()[:80],
                    three_angles=angles,
                    topic_bucket=bucket,
                    score=round(sc, 2),
                )
            )
        proposals.sort(key=lambda p: p.score, reverse=True)
        return proposals
    except Exception as exc:  # noqa: BLE001
        print(f"[citeline] Stage 3 synthesis failed, skipping proposals: {exc}", file=sys.stderr)
        return []
