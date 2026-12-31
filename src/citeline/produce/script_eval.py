"""Deterministic, reusable 100-point Broadcast Script Quality Evaluator."""

from __future__ import annotations

import re
import statistics
from datetime import date, datetime
from typing import Any, Optional

from pydantic import BaseModel, Field

from citeline.produce.scriptwriter import VideoScript, ScriptLine, verify_no_hallucinated_facts
from citeline.schema.models import FactClaim, InvestigationBrief


class DimensionScore(BaseModel):
    """Score and diagnostic issues for one evaluation dimension."""

    name: str
    key: str
    score: float
    max_score: float
    issues: list[str] = Field(default_factory=list)


class TopicEvalSummary(BaseModel):
    """Per-topic quality summary (0-100 scale)."""

    topic_id: str
    title: str
    score: float
    issues: list[str] = Field(default_factory=list)


class ScriptEvalReport(BaseModel):
    """Complete 100-point broadcast script evaluation report."""

    total_score: float
    grade: str
    dimensions: list[DimensionScore]
    topics: list[TopicEvalSummary]
    summary: str
    top_issues: list[str] = Field(default_factory=list)
    all_issues: list[str] = Field(default_factory=list)
    blocking_issues: list[str] = Field(default_factory=list)
    compliance_warnings: list[str] = Field(default_factory=list)
    news_photo_warnings: list[str] = Field(default_factory=list)
    high_risk_pronunciations: list[str] = Field(default_factory=list)
    ai_slop_warnings: list[str] = Field(default_factory=list)
    oversized_tts_group_warnings: list[str] = Field(default_factory=list)
    visual_card_warnings: list[str] = Field(default_factory=list)
    editorial_depth_warnings: list[str] = Field(default_factory=list)
    continuity_issues: list[dict[str, Any]] = Field(default_factory=list)
    ai_cliche_hits: int = Field(default=0)
    depth_ammo_coverage: float = Field(default=1.0)
    direct_quote_ratio: float = Field(default=0.0)
    de_template_score: float = Field(default=100.0)
    duration_warnings: list[str] = Field(default_factory=list)
    duration_notices: list[str] = Field(default_factory=list)
    estimated_duration_min: float = Field(default=0.0)
    total_spoken_chars: int = Field(default=0)


# ---------------------------------------------------------------------------
# Generic linguistic & broadcast patterns (zero case-specific hardcoding)
# ---------------------------------------------------------------------------

_BOILERPLATE_TRANSITIONS = (
    "再来看下一条消息",
    "再来看下一条",
    "接下来看下一条",
    "下面来看下一条",
    "再看下一条消息",
)

_BROADCASTER_FILLER_WORDS = (
    "先来看",
    "再来看",
    "最后来看",
    "接下来看",
    "产经市场关注",
    "产业与资本市场关注",
    "宏观面来看",
    "宏观层面来看",
    "引发热议",
    "备受关注",
    "最新调度",
    "最新进展",
    "最新审批进展",
    "终审结果",
)

_STRICT_FILLER_PREFIX_RE = re.compile(r"^(?:先看|再看|最后看|关注.{1,14}的)")

_PRAISE_TARGET_RE = re.compile(
    r"(?:同比增长|增长|增加值|经济|消费|投资|营收|募资|市值|股价|新规|政策|通知|条例|意见稿|印发|实施|监管|获批)"
)

_COUNTER_SIDE_RE = re.compile(
    r"(?:不过|但是|但|然而|却|回落|下降|下滑|收窄|亏损|担忧|争议|冲突|风险|警告|反对|质疑|呼吁|尚无|不得|禁止|限制|难点|代价|压力|承压|放缓|分化|未最终确定|倒退|投诉)"
)

_DISCLOSURE_TRIGGER_RE = re.compile(
    r"(?:披露|回访|获悉|通报|公开|报道|公布|发布|近日|今日|当天|最新|终审|判决|回应)"
)

_MEDIA_PREFIX_RE = re.compile(
    r"^(?:[\u4e00-\u9fff]{2,8}(?:早报|晚报|快讯|午报|电报|聚焦|观察|周报|日报)\s*[｜|：:]|"
    r"(?:真实信源|事实核查)\s*[：:])"
)

_DOUBLE_COL_SPACE_RE = re.compile(r"[\u4e00-\u9fff]\s+[\u4e00-\u9fff]")

_ROBOTIC_BRIDGES = (
    "从公开数据来看",
    "从现行规则来看",
    "从公开资料来看",
    "从数据层面来看",
)

_BUREAUCRATIC_PHRASES = (
    "予以保障",
    "坚实保障",
    "旨在",
    "一体推进",
    "专业化水平",
    "总体平稳",
    "良性运营",
    "向新向优",
    "紧紧围绕",
    "统筹推进",
    "扎实推进",
    "有力有效",
    "高质量发展",
    "提供有力支撑",
)

# Grounded in 100-episode Reference-Info full-text audit (512k chars: 0-1 hits total)
_AI_EVAL_CLICHES = (
    "颇具讽刺意味的是",
    "讽刺的是",
    "堪称魔幻",
    "值得深思",
    "令人深思",
    "不难看出",
    "总而言之",
    "综上所述",
    "换言之",
    "不可否认",
)

_HOLLOW_ELEVATION_RE = re.compile(
    r"(?:的边界正进一步收紧|值得我们持续关注|引发社会广泛深思|敲响了警钟|背后折射出.{0,10}深层(?:问题|矛盾)|亟待各方共同努力)"
)

_DIRECT_QUOTE_RE = re.compile(r"(?:“[^”]{4,}”|「[^」]{4,}」|\"[^\"]{6,}\")")
_QUOTE_SPAN_INNER_RE = re.compile(r"(?:“([^”]{2,})”|「([^」]{2,})」|\"([^\"]{4,})\")")
_QUOTE_ATTRIBUTION_BEFORE_RE = re.compile(
    r"(?:称|表示|说|直言|指出|回应|强调|写道|总结|告诉|认为|呼吁|警告|提醒|透露|"
    r"点名|解释|介绍|表态|回复|发文|发帖|留言|坦言|质疑|反对|反问|质问|吐槽|感慨|感叹)"
    r"[^，。！？；\n]{0,6}[，,：:\s]{0,3}$"
)
_QUOTE_INTERNAL_PUNCT_RE = re.compile(r"[，,。！？；：]")
_OFFICIAL_PRESS_RE = re.compile(
    r"(?:印发|召开|部署|出台|通知|意见稿|发布会|公报|通稿|工作会议|联合印发|"
    r"国家发改委|财政部|工信部|教育部|商务部|人社部|住建部|交通运输部|农业农村部|国家统计局|央行|国务院)"
)
_ACCIDENT_EXEMPT_RE = re.compile(
    r"(?:死亡|遇难|伤亡|事故|喷爆|火灾|失火|通报|立案|查处|吃空饷|排查整治|被罚|处罚|注销|撤回|召回|赔付|拒赔)"
)
_DEPTH_AMMO_ROLES = frozenset({"rule_regulation", "historical_parallel", "media_commentary", "micro_account"})


def _has_real_spoken_quote(text: str) -> bool:
    """Return True if text has a real attributed/clause spoken quote (excluding short term-quotes like “两新”/“一函两书”)."""
    if not text:
        return False
    for m in _QUOTE_SPAN_INNER_RE.finditer(text):
        inner = (m.group(1) or m.group(2) or m.group(3) or "").strip()
        core_len = len(_clean_text(inner))
        if core_len <= 5:
            continue
        if core_len >= 10:
            return True
        if _QUOTE_INTERNAL_PUNCT_RE.search(inner):
            return True
        before = text[max(0, m.start() - 18) : m.start()]
        if _QUOTE_ATTRIBUTION_BEFORE_RE.search(before):
            return True
    return False


def _is_one_sided_press_release_chapter(full_topic_text: str) -> bool:
    """Return True when a chapter reads like a pure one-sided official press release lacking counter-side/tension."""
    if not full_topic_text:
        return False
    has_official_or_praise = bool(
        _PRAISE_TARGET_RE.search(full_topic_text) or _OFFICIAL_PRESS_RE.search(full_topic_text)
    )
    if not has_official_or_praise:
        return False
    if _COUNTER_SIDE_RE.search(full_topic_text):
        return False
    if _ACCIDENT_EXEMPT_RE.search(full_topic_text):
        return False
    return True

# ---------------------------------------------------------------------------
# Deterministic Serious-News Chinese AI-ism Linter (warn-only, reusable across
# 《引线简报》 script_eval & 《引线观察》 commentary QA)
# Distilled from stop-slop-zh, Humanizer-zh (v3/PR39), humanizer-zh-plus,
# anti-vibe-writing, and sloptotal StructuralEngine CV — strictly calibrated for
# restrained, fact-driven broadcast/think-tank prose (zero marketing colloquialisms).
# ---------------------------------------------------------------------------

_SLOP_QUOTED_SPAN_RE = re.compile(r"(?:“[^”]*”|「[^」]*」|\"[^\"]*\")")

_SLOP_FILLER_PHRASES: tuple[str, ...] = (
    "值得注意的是",
    "需要指出的是",
    "不可否认",
    "毋庸置疑",
    "不难发现",
    "不难看出",
    "显而易见",
    "众所周知",
    "某种程度上",
    "在很大程度上",
    "一定程度上",
    "某种意义上",
    "总而言之",
    "综上所述",
    "一言以蔽之",
    "换言之",
    "归根结底",
    "说到底",
    "毫无疑问",
    "释放信号",
    "底层逻辑",
    "赋能",
    "生态位",
    "全链路",
    "重要抓手",
    "核心抓手",
    "有力抓手",
    "形成闭环",
    "重塑格局",
    "引发广泛关注",
    "引发社会广泛深思",
    "敲响了警钟",
    "写下浓墨重彩的一笔",
)

_SLOP_TEMPLATE_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("悬浮信号套话", re.compile(r"释放出?[^，。！？\n]{1,8}信号")),
    ("对称递进堆砌", re.compile(r"不仅[^。！？\n]{2,26}而且")),
    ("假对比递进", re.compile(r"不仅是?[^。！？\n]{2,22}更是")),
    ("模板对比句式", re.compile(r"与其说[^。！？\n]{2,22}不如说")),
    ("对称平衡模板", re.compile(r"一方面[^。！？\n]{4,48}另一方面")),
    ("过度拔高套话", re.compile(r"标志着[^，。！？\n]{0,12}(?:进入|迈入|开启|新时代|新阶段)")),
    ("假深刻万能动词", re.compile(r"(?:充分|深刻)?彰显了[^，。！？\n]{0,12}(?:决心|实力|价值|意义|追求|担当)")),
    ("时代背景起手式", re.compile(r"随着[^，。！？\n]{2,16}的不断(?:发展|推进|深化|升级)")),
)

_SLOP_FOUR_CHAR_COMMA_RE = re.compile(
    r"(?<![\u4e00-\u9fff])([\u4e00-\u9fff]{4}(?:，[\u4e00-\u9fff]{4})+)(?![\u4e00-\u9fff])"
)
_SLOP_FOUR_CHAR_DUN_RE = re.compile(r"([\u4e00-\u9fff]{4}(?:、[\u4e00-\u9fff]{4})+)")
_SLOP_EMPTY_FOUR_CHAR_SET: frozenset[str] = frozenset(
    {
        "与此同时",
        "毋庸置疑",
        "不言而喻",
        "显而易见",
        "众所周知",
        "持续深化",
        "不断推进",
        "逐步完善",
        "全面提升",
        "深度融合",
        "高效协同",
        "凝心聚力",
        "统筹推进",
        "扎实推进",
        "稳步推进",
        "加快推进",
        "深入推进",
        "大力推进",
        "协同推进",
        "提质增效",
        "行稳致远",
        "精准发力",
        "多措并举",
        "齐头并进",
        "相得益彰",
        "稳中向好",
        "蓬勃发展",
        "有力有效",
        "息息相关",
        "相辅相成",
        "不可或缺",
        "至关重要",
        "事半功倍",
        "得心应手",
        "井井有条",
        "游刃有余",
        "任重道远",
        "未来可期",
        "势在必行",
        "一脉相承",
        "深远影响",
        "深刻变革",
    }
)
_SLOP_FACTUAL_LIST_SUFFIXES: tuple[str, ...] = (
    "保险",
    "银行",
    "部门",
    "公司",
    "机构",
    "系统",
    "学院",
    "大学",
    "中心",
    "基金",
    "资金",
    "集团",
    "铁路",
    "公路",
    "机场",
    "港口",
    "医院",
    "学校",
    "企业",
    "行业",
    "地区",
    "城市",
    "省份",
    "国家",
    "市场",
    "产品",
    "证券",
    "信托",
    "期货",
)

_SLOP_ENDING_RHETORICAL_RE = re.compile(
    r"(?:(?:吗|呢|走向何方)|(?:能否|会不会|是否|究竟|又该如何|该如何|值得|怎么看)[^。！？\n]{0,24})[？?]\s*$"
)
_SLOP_ENDING_ELEVATION_RE = re.compile(
    r"(?:让我们拭目以待|拭目以待|未来可期|挑战与机遇并存|任重而道远|值得我们持续关注|"
    r"很值得盯紧|见分晓|才是接下来的硬仗|有待时间检验|的边界正进一步收紧|"
    r"亟待各方共同努力|相信在不久的将来|还有很长的路要走|值得全社会深思|值得深思|令人深思)"
)

_SLOP_SENT_SPLIT_RE = re.compile(r"(?<=[。！？；?])\s*|\n+")
_SLOP_CORE_CHAR_RE = re.compile(r"[\u4e00-\u9fffA-Za-z0-9]")


def lint_chinese_ai_slop(
    text: str,
    *,
    sentences: Optional[list[str]] = None,
    context_label: str = "",
    check_ending: bool = True,
    min_sentences_for_variance: int = 6,
    low_variance_cv_threshold: float = 0.22,
) -> dict[str, Any]:
    """Deterministic serious-news Chinese AI-ism linter (warnings-only).

    Checks four high-precision dimensions on unquoted narrative prose (verbatim
    quotes inside “...” / 「...」 are stripped so attributed speech is never
    falsely flagged):
      1. High-frequency filler/floating phrases & symmetric template stacking.
      2. Low sentence-length variance (flat mechanical rhythm, CV = stdev / mean).
      3. Consecutive 4-character idiom/phrase stacking (>=3 blocks, or >=2 when
         hitting known empty AI 4-char fillers).
      4. Ending rhetorical questions or forced macro-elevation / pundit closings.
    """
    prefix = f"[{context_label}] " if context_label else ""
    raw_text = (text or "").strip()
    unquoted_text = _SLOP_QUOTED_SPAN_RE.sub(" ", raw_text)

    warnings: list[str] = []
    filler_hits: list[dict[str, Any]] = []
    four_char_hits: list[str] = []
    ending_hits: list[dict[str, str]] = []
    variance_hit: Optional[dict[str, Any]] = None

    # 1. Filler phrases & symmetric template stacking
    seen_fillers: set[str] = set()
    for phrase in _SLOP_FILLER_PHRASES:
        cnt = unquoted_text.count(phrase)
        if cnt > 0 and phrase not in seen_fillers:
            seen_fillers.add(phrase)
            filler_hits.append({"kind": "套话/悬浮词", "match": phrase, "count": cnt})
    for kind, pat in _SLOP_TEMPLATE_PATTERNS:
        for m in pat.finditer(unquoted_text):
            snippet = m.group(0).strip()
            if snippet and snippet not in seen_fillers:
                seen_fillers.add(snippet)
                filler_hits.append({"kind": kind, "match": snippet[:32], "count": 1})

    if filler_hits:
        preview = "、".join(
            f"「{h['match']}」" + (f"×{h['count']}" if h["count"] > 1 else "")
            for h in filler_hits[:5]
        )
        extra = f" 等共 {len(filler_hits)} 项" if len(filler_hits) > 5 else ""
        warnings.append(
            f"{prefix}去AI味提醒（高频套话/对称堆砌）：命中 {preview}{extra}，建议直陈事实与数据"
        )

    # 2. Sentence length variance (burstiness CV on unquoted sentences)
    if sentences is not None:
        raw_sents = [s.strip() for s in sentences if (s or "").strip()]
    else:
        raw_sents = [s.strip() for s in _SLOP_SENT_SPLIT_RE.split(raw_text) if s.strip()]

    sent_lengths: list[int] = []
    for s in raw_sents:
        core_n = len(_SLOP_CORE_CHAR_RE.findall(s))
        if core_n >= 6:
            sent_lengths.append(core_n)

    mean_len = 0.0
    stdev_len = 0.0
    cv_val: Optional[float] = None
    if len(sent_lengths) >= 2:
        mean_len = statistics.mean(sent_lengths)
        stdev_len = statistics.stdev(sent_lengths)
        cv_val = (stdev_len / mean_len) if mean_len > 0 else 0.0
        if len(sent_lengths) >= min_sentences_for_variance and cv_val < low_variance_cv_threshold:
            variance_hit = {
                "sentence_count": len(sent_lengths),
                "mean_len": round(mean_len, 1),
                "stdev_len": round(stdev_len, 1),
                "cv": round(cv_val, 3),
                "threshold": low_variance_cv_threshold,
            }
            warnings.append(
                f"{prefix}去AI味提醒（句长方差过低）：共 {len(sent_lengths)} 句，均长 {mean_len:.1f} 字、"
                f"变异系数 CV={cv_val:.3f}（< {low_variance_cv_threshold:.2f}），节奏过于均匀，建议混入短句断拍与长句展开"
            )
    elif len(sent_lengths) == 1:
        mean_len = float(sent_lengths[0])

    # 3. Consecutive 4-character idiom/phrase stacking
    seen_4c: set[str] = set()
    for m in _SLOP_FOUR_CHAR_COMMA_RE.finditer(unquoted_text):
        run = m.group(1)
        blocks = run.split("，")
        if len(blocks) >= 3 or (len(blocks) == 2 and any(b in _SLOP_EMPTY_FOUR_CHAR_SET for b in blocks)):
            if run not in seen_4c:
                seen_4c.add(run)
                four_char_hits.append(run)
    for m in _SLOP_FOUR_CHAR_DUN_RE.finditer(unquoted_text):
        run = m.group(1)
        start, end = m.span(1)
        left_is_cjk = start > 0 and "\u4e00" <= unquoted_text[start - 1] <= "\u9fff"
        right_is_cjk = end < len(unquoted_text) and "\u4e00" <= unquoted_text[end] <= "\u9fff"
        strict_bounded = (not left_is_cjk) and (not right_is_cjk)
        blocks = run.split("、")
        empty_hits = sum(1 for b in blocks if b in _SLOP_EMPTY_FOUR_CHAR_SET)
        factual_hits = sum(1 for b in blocks if b.endswith(_SLOP_FACTUAL_LIST_SUFFIXES))
        if (
            empty_hits >= 2
            or (len(blocks) >= 3 and empty_hits >= 1)
            or (len(blocks) >= 3 and strict_bounded and factual_hits < len(blocks) - 1)
            or (len(blocks) == 2 and empty_hits >= 1 and strict_bounded)
        ):
            if run not in seen_4c:
                seen_4c.add(run)
                four_char_hits.append(run)
    if four_char_hits:
        preview_4c = "、".join(f"「{x}」" for x in four_char_hits[:3])
        warnings.append(
            f"{prefix}去AI味提醒（连续四字格堆砌）：命中 {preview_4c}，建议改用具体动词与数字直白陈述"
        )

    # 4. Ending rhetorical question or forced elevation / pundit cliché
    if check_ending and raw_sents:
        tail_sents = [s for s in raw_sents[-2:] if len(_SLOP_CORE_CHAR_RE.findall(s)) >= 4]
        seen_end: set[str] = set()
        for ts in tail_sents:
            ts_unquoted = _SLOP_QUOTED_SPAN_RE.sub(" ", ts).strip()
            if not ts_unquoted:
                continue
            em = _SLOP_ENDING_ELEVATION_RE.search(ts_unquoted)
            if em and em.group(0) not in seen_end:
                seen_end.add(em.group(0))
                ending_hits.append({"kind": "结尾升华/点评腔", "match": em.group(0), "sentence": ts[:36]})
                warnings.append(
                    f"{prefix}去AI味提醒（结尾升华/点评腔）：句尾含「{em.group(0)}」（{ts[:28]}），建议止步于硬事实或一手回应"
                )
            elif _SLOP_ENDING_RHETORICAL_RE.search(ts_unquoted) and ts[:28] not in seen_end:
                seen_end.add(ts[:28])
                ending_hits.append({"kind": "结尾反问腔", "match": ts_unquoted[-16:], "sentence": ts[:36]})
                warnings.append(
                    f"{prefix}去AI味提醒（结尾反问腔）：「{ts[:32]}」，严肃新闻/评述应以事实或明确判断收尾而非反问悬念"
                )

    return {
        "passed": len(warnings) == 0,
        "warning_count": len(warnings),
        "warnings": warnings,
        "hits": {
            "filler_cliches": filler_hits,
            "low_sentence_variance": variance_hit,
            "four_char_stacking": four_char_hits,
            "ending_rhetorical_or_elevation": ending_hits,
        },
        "stats": {
            "sentence_count": len(sent_lengths),
            "mean_sentence_len": round(mean_len, 2),
            "stdev_sentence_len": round(stdev_len, 2),
            "sentence_len_cv": round(cv_val, 3) if cv_val is not None else None,
        },
    }


def format_ai_slop_markdown(lint_result: dict[str, Any], *, max_items: int = 12) -> str:
    """Format `lint_chinese_ai_slop` output as concise Markdown bullet lines (warn-only)."""
    warns = list(lint_result.get("warnings") or [])
    if not warns:
        return "（未检出明显 AI 套话、四字格堆砌、结尾反问/升华腔或句长均质告警）"
    lines = [f"- {w}" for w in warns[:max_items]]
    if len(warns) > max_items:
        lines.append(f"- ……另有 {len(warns) - max_items} 条去 AI 味提醒")
    return "\n".join(lines)

_POLICY_SLOGAN_RE = re.compile(
    r"(?:支持.{0,14}调配|确保.{0,16}(?:治疗|及时|有效)|予以.{0,6}保障|良性运营|"
    r"专业化水平|一体推进|旨在|意义重大|高质量发展|提供有力支撑|全面加强|深入贯彻|扎实推进)"
)

_EMPTY_META_RE = re.compile(
    r"(?:对.{0,28}(?:数据|情况|政策|报告|工作)进行解读|"
    r"解读.{0,28}(?:数据|情况|政策|报告)$|"
    r"召开(?:新闻)?发布会介绍.{0,20}(?:情况|数据)$|"
    r"就.{0,24}(?:情况|数据)进行(?:介绍|说明|解读)$)"
)

_CLOSING_BEAT_RE = re.compile(
    r"(?:回应|表示|介入调查|等待|通报|下一步|将坚持|提醒|建议|影响|意味着|"
    r"累计|总体来看|换句话说|值得关注|后续|明确|厘清|表态|答复|立案|处理)"
)

_HANGING_QUOTE_RE = re.compile(
    r"(?:发帖称|回应称|通报称|介绍称|强调称|发文称|表示|指出|透露|认为|称)$"
)

_CONTRAST_MARKERS_RE = re.compile(
    r"(?:同比|环比|分别|其中|首次|转为|扩大|回落|上涨|下降|增长|翻倍|创.{0,4}新高|创.{0,4}新低)"
)

_METRIC_NUM_RE = re.compile(
    r"\d+(?:\.\d+)?(?:%|个百分点|亿元|万元|元|件|人|名|家|套|辆|吨|小时|倍|项|起|次|个)"
)

_YEAR_MONTH_RE = re.compile(r"(?:20\d{2}年)?(?:前(\d{1,2})个月|1[—–\-至](\d{1,2})月份?|(?<!\d)(\d{1,2})月份?)")
_YEAR_ONLY_RE = re.compile(r"(20\d{2})年")
_RAW_YEAR_SPOKEN_RE = re.compile(r"(?<!\d)(?:19|20)\d{2}年")
_RAW_PERCENT_SPOKEN_RE = re.compile(r"\d+(?:\.\d+)?%")
_PUNCT_SPACE_RE = re.compile(r"[，。；！？、：“”‘’《》\"'（）()\s·\-—–｜|]")

# ---------------------------------------------------------------------------
# 《引线简报》 8–12 分钟体量口径（对标《参考信息》；与 docs/yinxian_brief_charter.md 同步）
# 仅用于非阻断的体量告警，绝不影响事实/算术/去套话等阻断项。
# ---------------------------------------------------------------------------
BRIEF_TARGET_MINUTES: tuple[float, float] = (8.0, 12.0)
BRIEF_SWEET_WPM: tuple[int, int] = (255, 275)
BRIEF_HARD_WPM: tuple[int, int] = (240, 300)
BRIEF_REGULAR_TOPIC_RANGE: tuple[int, int] = (7, 10)
BRIEF_THICK_TOPIC_RANGE: tuple[int, int] = (6, 8)
BRIEF_THICK_MIN_AVG_BODY_CHARS = 380
BRIEF_LEGACY_STORY_MAX_CHARS = 450


def brief_total_char_bounds() -> dict[str, int]:
    """Total spoken-character bounds derived from minutes x WPM (hard = absolute, soft = sweet-spot edge)."""
    lo_min, hi_min = BRIEF_TARGET_MINUTES
    return {
        "hard_min": int(round(lo_min * BRIEF_HARD_WPM[0])),
        "soft_min": int(round(lo_min * BRIEF_SWEET_WPM[0])),
        "soft_max": int(round(hi_min * BRIEF_SWEET_WPM[1])),
        "hard_max": int(round(hi_min * BRIEF_HARD_WPM[1])),
    }


def brief_effective_story_max(story_max: int, topic_count: int) -> int:
    """Smoothly relax the legacy per-topic cap (450) when fewer, thicker topics share the 12-minute budget.

    Only the untouched legacy default is relaxed; an explicit custom cap (e.g. 180) is always honoured.
    """
    if int(story_max) != BRIEF_LEGACY_STORY_MAX_CHARS:
        return int(story_max)
    n_eff = max(BRIEF_THICK_TOPIC_RANGE[0], int(topic_count))
    budget = int(brief_total_char_bounds()["hard_max"] * 0.92 / n_eff)
    return max(int(story_max), budget)


def _eval_brief_duration(
    topics: list[tuple[Optional[InvestigationBrief], str, str, list[ScriptLine]]],
    script: VideoScript,
    profile: Optional[Any] = None,
) -> tuple[list[str], list[str], float, int]:
    """Non-blocking episode volume gate: 8–12 min, 7–10 topics (or 6–8 thick topics)."""
    warnings: list[str] = []
    notices: list[str] = []
    total_chars = sum(
        len(_clean_text((ln.spoken_text or ln.display_text or "")))
        for ln in script.lines
    )
    wpm_lo = int(getattr(profile, "target_wpm_min", BRIEF_HARD_WPM[0]) or BRIEF_HARD_WPM[0]) if profile is not None else BRIEF_HARD_WPM[0]
    wpm_hi = int(getattr(profile, "target_wpm_max", BRIEF_HARD_WPM[1]) or BRIEF_HARD_WPM[1]) if profile is not None else BRIEF_HARD_WPM[1]
    sweet_mid = (BRIEF_SWEET_WPM[0] + BRIEF_SWEET_WPM[1]) / 2.0
    est_min = round(total_chars / sweet_mid, 1) if total_chars else 0.0
    lo_min, hi_min = BRIEF_TARGET_MINUTES
    bounds = brief_total_char_bounds()
    hard_min = int(round(lo_min * wpm_lo))
    hard_max = int(round(hi_min * wpm_hi))

    if total_chars < hard_min:
        warnings.append(
            f"全片口播仅约 {total_chars} 字（估算 {est_min:.1f} 分钟，低于 {lo_min:g} 分钟下限 {hard_min} 字），"
            "体量偏短：请补真新闻条数或纵横对照/微观算账，严禁用套话注水"
        )
    elif total_chars > hard_max:
        warnings.append(
            f"全片口播约 {total_chars} 字（估算 {est_min:.1f} 分钟，超过 {hi_min:g} 分钟上限 {hard_max} 字），"
            "体量超长：请删减弱增量条目或压缩单条篇幅"
        )
    elif total_chars < bounds["soft_min"]:
        notices.append(
            f"全片口播约 {total_chars} 字（估算 {est_min:.1f} 分钟），贴近 {lo_min:g} 分钟下沿，"
            f"按甜点语速 {BRIEF_SWEET_WPM[0]}–{BRIEF_SWEET_WPM[1]} WPM 可能不足 {lo_min:g} 分钟"
        )
    elif total_chars > bounds["soft_max"]:
        notices.append(
            f"全片口播约 {total_chars} 字（估算 {est_min:.1f} 分钟），贴近 {hi_min:g} 分钟上沿，"
            f"按甜点语速 {BRIEF_SWEET_WPM[0]}–{BRIEF_SWEET_WPM[1]} WPM 可能超出 {hi_min:g} 分钟"
        )

    content_topics = [
        (title, t_lines)
        for _brief, _tid, title, t_lines in topics
        if any(not _is_greeting_or_outro(ln) for ln in t_lines)
    ]
    n = len(content_topics)
    if n:
        body_lens = [
            len(_clean_text("".join(ln.display_text for ln in t_lines if not _is_greeting_or_outro(ln))))
            for _title, t_lines in content_topics
        ]
        avg_body = sum(body_lens) / n
        reg_lo, reg_hi = BRIEF_REGULAR_TOPIC_RANGE
        thick_lo, thick_hi = BRIEF_THICK_TOPIC_RANGE
        if n < thick_lo:
            warnings.append(
                f"全片仅 {n} 条（下限 {thick_lo} 条）：8–12 分钟版应为常规 {reg_lo}–{reg_hi} 条，"
                f"或 {thick_lo}–{thick_hi} 条加厚纵横对照与微观算账"
            )
        elif n > reg_hi:
            warnings.append(
                f"全片达 {n} 条（上限 {reg_hi} 条）：条目过多易注水且难以保证逐句溯源，请合并或删减弱增量条目"
            )
        elif n < reg_lo and avg_body < BRIEF_THICK_MIN_AVG_BODY_CHARS:
            warnings.append(
                f"全片 {n} 条属加厚版（{thick_lo}–{thick_hi} 条），但平均正文仅 {avg_body:.0f} 字"
                f"（应 >= {BRIEF_THICK_MIN_AVG_BODY_CHARS} 字），请补纵横对照与微观算账，或增至 {reg_lo} 条以上"
            )
        if n >= reg_lo and total_chars < bounds["soft_min"] and avg_body < 280:
            notices.append(
                f"全片共 {n} 条，单条平均正文仅 {avg_body:.0f} 字（< 280 字），"
                f"导致总字数 {total_chars} 字跌破 {lo_min:g} 分钟甜点下沿（{bounds['soft_min']} 字），"
                "建议适度补足纵横对照或微观算账"
            )
        if reg_lo <= n <= thick_hi and avg_body >= BRIEF_THICK_MIN_AVG_BODY_CHARS * 1.6:
            notices.append(f"平均每条正文达 {avg_body:.0f} 字，请确认为真增量而非注水")
    return warnings, notices, est_min, total_chars


def _grade_for_score(score: float) -> str:
    if score >= 90.0:
        return "S"
    if score >= 82.0:
        return "A"
    if score >= 72.0:
        return "B"
    if score >= 60.0:
        return "C"
    return "D"


def _clean_text(text: str) -> str:
    return _PUNCT_SPACE_RE.sub("", text or "")


def _bigrams(text: str) -> set[str]:
    s = _clean_text(text)
    if len(s) < 2:
        return set()
    return {s[i : i + 2] for i in range(len(s) - 1)}


def _bigram_overlap(a: str, b: str) -> float:
    bg_a = _bigrams(a)
    bg_b = _bigrams(b)
    if len(bg_a) < 5 or len(bg_b) < 5:
        return 0.0
    inter = len(bg_a & bg_b)
    if inter < 4:
        return 0.0
    return inter / min(len(bg_a), len(bg_b))


def _extract_title_time_anchor(title: str) -> tuple[Optional[int], Optional[int], bool]:
    """Return (year, primary_month, is_ytd) extracted from brief.title."""
    year_m = _YEAR_ONLY_RE.search(title or "")
    year = int(year_m.group(1)) if year_m else None
    ym = _YEAR_MONTH_RE.search(title or "")
    if ym:
        if ym.group(1):
            return (year, int(ym.group(1)), True)
        if ym.group(2):
            return (year, int(ym.group(2)), True)
        if ym.group(3):
            return (year, int(ym.group(3)), False)
    return (year, None, False)


def _extract_core_numbers(text: str) -> set[str]:
    """Extract non-date numeric metrics (e.g. 0.6%, 927亿元, 6件) from text."""
    # Strip dates like 2026年11月9日 / 前11个月 / 1至11月 and quoted/standalone 4-digit years like “汉语盘点2026”
    scrubbed = re.sub(r"20\d{2}年(?:\d{1,2}月份?(?:\d{1,2}日)?)?", " ", text or "")
    scrubbed = re.sub(r"(?:前\d{1,2}个月|1[—–\-至]\d{1,2}月份?|\d{1,2}月份?(?:\d{1,2}日)?)", " ", scrubbed)
    scrubbed = re.sub(r"20\d{2}届", " ", scrubbed)
    scrubbed = re.sub(r"(?<![0-9.])20\d{2}(?![0-9.%亿万元套起个家倍])", " ", scrubbed)
    nums: set[str] = set()
    for m in re.finditer(r"\d+(?:\.\d+)?%?", scrubbed):
        tok = m.group(0)
        nums.add(tok)
    return nums


_CN_DIGIT_MAP = str.maketrans("0123456789.", "零一二三四五六七八九点")


def _number_variants(num_tok: str) -> set[str]:
    """Return Arabic & common Chinese spoken/display variants for a numeric token (e.g. '257', '4.5%')."""
    tok = (num_tok or "").strip()
    if not tok:
        return set()
    is_pct = tok.endswith("%")
    bare = tok.rstrip("%")
    variants = {tok, bare}
    if is_pct:
        variants.add(f"百分之{bare}")
    # Simple integer / decimal Chinese forms (handles e.g. 257 -> 二百五十七 / 两百五十七, 4.5% -> 百分之四点五)
    try:
        if "." in bare:
            ip, fp = bare.split(".", 1)
            ip_cn = _int_to_cn(int(ip))
            fp_cn = fp.translate(_CN_DIGIT_MAP)
            for pfx in ip_cn:
                variants.add(f"{pfx}点{fp_cn}")
                if is_pct:
                    variants.add(f"百分之{pfx}点{fp_cn}")
        else:
            for cn in _int_to_cn(int(bare)):
                variants.add(cn)
                if is_pct:
                    variants.add(f"百分之{cn}")
    except (ValueError, OverflowError):
        pass
    return variants


def _int_to_cn(n: int) -> set[str]:
    """Convert 0..9999 integers to common Chinese spoken strings (with 二/两 variants)."""
    if n < 0 or n > 9999:
        return set()
    digits = "零一二三四五六七八九"
    if n < 10:
        res = {digits[n]}
        if n == 2:
            res.add("两")
        return res
    units = [(1000, "千"), (100, "百"), (10, "十"), (1, "")]
    out = ""
    rem = n
    zero_pending = False
    for uval, uname in units:
        d = rem // uval
        rem %= uval
        if d:
            if zero_pending and out:
                out += "零"
            zero_pending = False
            if uval == 10 and d == 1 and not out:
                out += "十"
            else:
                out += digits[d] + uname
        elif out:
            zero_pending = True
    variants = {out}
    if out.startswith("二百"):
        variants.add("两百" + out[2:])
    if out.startswith("二千"):
        variants.add("两千" + out[2:])
    return variants


def _number_present_in_text(num_tok: str, text: str) -> bool:
    if not text:
        return False
    return any(v in text for v in _number_variants(num_tok))


def _is_greeting_or_outro(line: ScriptLine) -> bool:
    txt = (line.display_text or "").strip()
    if line.shot_type == "host_center" and line.claim_id is None:
        return True
    if line.claim_id is None and any(
        txt.startswith(p) for p in ("欢迎收看", "大家好", "好的，本期", "本期", "我们下期再见", "下期再见")
    ):
        return True
    return False


def _group_lines_by_topic(
    script: VideoScript,
    briefs: list[InvestigationBrief],
) -> list[tuple[Optional[InvestigationBrief], str, str, list[ScriptLine]]]:
    """Map script lines to (brief, topic_id, title, lines) tuples."""
    if not briefs:
        return [(None, script.topic_id, script.title, list(script.lines))]

    if len(briefs) == 1:
        b = briefs[0]
        return [(b, b.topic_id, b.title, list(script.lines))]

    lines_by_ch: dict[str, list[ScriptLine]] = {}
    for ln in script.lines:
        lines_by_ch.setdefault(ln.chapter_id, []).append(ln)

    results: list[tuple[Optional[InvestigationBrief], str, str, list[ScriptLine]]] = []
    if len(script.chapters) == len(briefs):
        for ch, b in zip(script.chapters, briefs):
            results.append((b, b.topic_id, b.title, lines_by_ch.get(ch.chapter_id, [])))
        return results

    # Fallback: match by title or ep_t{idx+1}
    used_chs: set[str] = set()
    for idx, b in enumerate(briefs):
        matched_ch = None
        for ch in script.chapters:
            if ch.chapter_id in used_chs:
                continue
            if ch.title == b.title or ch.chapter_id == f"ep_t{idx + 1}" or ch.chapter_id == b.topic_id:
                matched_ch = ch
                break
        if matched_ch is None and idx < len(script.chapters) and script.chapters[idx].chapter_id not in used_chs:
            matched_ch = script.chapters[idx]
        if matched_ch is not None:
            used_chs.add(matched_ch.chapter_id)
            results.append((b, b.topic_id, b.title, lines_by_ch.get(matched_ch.chapter_id, [])))
        else:
            results.append((b, b.topic_id, b.title, []))
    return results


def _group_claim_blocks(lines: list[ScriptLine]) -> list[tuple[str, list[ScriptLine]]]:
    """Group consecutive body lines belonging to the same claim_id."""
    blocks: list[tuple[str, list[ScriptLine]]] = []
    for ln in lines:
        if ln.claim_id is None:
            continue
        if blocks and blocks[-1][0] == ln.claim_id:
            blocks[-1][1].append(ln)
        else:
            blocks.append((ln.claim_id, [ln]))
    return blocks


def _is_empty_meta_text(text: str) -> bool:
    if not _EMPTY_META_RE.search(text or ""):
        return False
    return len(_extract_core_numbers(text)) == 0


def _is_slogan_claim_text(text: str) -> bool:
    if not _POLICY_SLOGAN_RE.search(text or ""):
        return False
    return len(_extract_core_numbers(text)) == 0


def _is_current_period_claim(claim: FactClaim, anchor_month: Optional[int]) -> bool:
    if anchor_month is None:
        return True
    st = claim.statement or ""
    if re.search(rf"(?:前{anchor_month}个月|1[—–\-至]{anchor_month}月份?|(?<!\d){anchor_month}月份?)", st):
        return True
    if claim.event_time is not None and claim.event_time.month == anchor_month:
        # Ensure the statement itself does not explicitly anchor on a different month
        other_m = _YEAR_MONTH_RE.search(st)
        if other_m:
            m_val = int(other_m.group(1) or other_m.group(2) or other_m.group(3))
            return m_val == anchor_month
        return True
    return False


def _is_high_salience_claim(claim: FactClaim) -> bool:
    st = claim.statement or ""
    if _is_empty_meta_text(st) or _is_slogan_claim_text(st):
        return False
    has_metric = bool(_METRIC_NUM_RE.search(st))
    has_contrast = bool(_CONTRAST_MARKERS_RE.search(st))
    return has_metric and (has_contrast or len(_extract_core_numbers(st)) >= 2)


# ---------------------------------------------------------------------------
# Six-dimension evaluators
# ---------------------------------------------------------------------------


def _eval_hook_transition(
    topics: list[tuple[Optional[InvestigationBrief], str, str, list[ScriptLine]]],
    *,
    strict_editorial: bool = False,
) -> tuple[DimensionScore, dict[str, tuple[float, list[str]]]]:
    max_score = 20.0
    issues: list[str] = []
    per_topic: dict[str, tuple[float, list[str]]] = {}

    boilerplate_hits = 0
    transition_prefixes: dict[str, int] = {}

    for _brief, tid, title, t_lines in topics:
        t_score = max_score
        t_issues: list[str] = []

        # Collect opening lines before first claim_id (excluding pure host greeting)
        opener_lines: list[ScriptLine] = []
        first_claim_lines: list[ScriptLine] = []
        first_cid: Optional[str] = None
        for ln in t_lines:
            if _is_greeting_or_outro(ln):
                continue
            if ln.claim_id is None and first_cid is None:
                opener_lines.append(ln)
            elif ln.claim_id is not None:
                if first_cid is None:
                    first_cid = ln.claim_id
                if ln.claim_id == first_cid:
                    first_claim_lines.append(ln)

        inspect_openers = opener_lines if opener_lines else first_claim_lines[:1]
        if not inspect_openers:
            t_score -= 4.0
            msg = f"[{title[:14]}] 缺少有效导语或开场句"
            t_issues.append(msg)
            issues.append(msg)
            per_topic[tid] = (max(0.0, t_score), t_issues)
            continue

        filler_check_lines = list(inspect_openers)
        if opener_lines and first_claim_lines:
            first_c_ln = first_claim_lines[0]
            if first_c_ln not in filler_check_lines:
                filler_check_lines.append(first_c_ln)

        filler_penalized = False
        for ol in inspect_openers:
            txt = (ol.display_text or "").strip()
            if any(bp in txt for bp in _BOILERPLATE_TRANSITIONS):
                boilerplate_hits += 1
                filler_penalized = True
                t_score -= 2.5
                msg = f"[{title[:14]}] 使用套话转场「{txt[:16]}」"
                t_issues.append(msg)
                issues.append(msg)
            if _MEDIA_PREFIX_RE.search(txt):
                t_score -= 2.5
                msg = f"[{title[:14]}] 导语残留媒体栏目头「{txt[:16]}」"
                t_issues.append(msg)
                issues.append(msg)
            if _DOUBLE_COL_SPACE_RE.search(txt):
                t_score -= 2.5
                msg = f"[{title[:14]}] 导语含原始双栏空格标题「{txt[:20]}」"
                t_issues.append(msg)
                issues.append(msg)

        if not filler_penalized:
            for fl in filler_check_lines:
                ftxt = (fl.display_text or "").strip()
                hit_fw = next((fw for fw in _BROADCASTER_FILLER_WORDS if fw in ftxt), None)
                if hit_fw is None and strict_editorial:
                    m_st = _STRICT_FILLER_PREFIX_RE.match(ftxt)
                    if m_st:
                        hit_fw = m_st.group(0)
                if hit_fw:
                    t_score -= 4.0
                    msg = (
                        f"[{title[:14]}] 含播音腔过渡水句「{hit_fw}」，"
                        "建议删除过渡水句，改用硬事实直接冷切或短句软串联"
                    )
                    t_issues.append(msg)
                    issues.append(msg)
                    break

        # Track repeated transition opener strings across stories
        lead_txt = (inspect_openers[0].display_text or "").strip()
        if lead_txt:
            transition_prefixes[lead_txt] = transition_prefixes.get(lead_txt, 0) + 1

        # Check opening hook conciseness (<=30 chars for opening clause)
        hook_candidates = [
            (ol.display_text or "").strip()
            for ol in inspect_openers
            if not any(bp in (ol.display_text or "") for bp in _BOILERPLATE_TRANSITIONS)
            and (ol.display_text or "").strip() not in ("先来看第一条", "第一条")
        ]
        hook_clause = hook_candidates[0] if hook_candidates else lead_txt
        if len(hook_clause) > 30:
            t_score -= 2.0
            msg = f"[{title[:14]}] 开场导语过长（{len(hook_clause)}字 > 30字）"
            t_issues.append(msg)
            issues.append(msg)

        # Check if story starts with vague policy slogan before stating the news fact
        first_claim_text = "，".join((x.display_text or "").strip() for x in first_claim_lines)
        if first_claim_text and _is_slogan_claim_text(first_claim_text):
            t_score -= 3.0
            msg = f"[{title[:14]}] 首条正文以空泛政策意义句开篇，未先抛核心新闻事实"
            t_issues.append(msg)
            issues.append(msg)

        per_topic[tid] = (max(0.0, t_score), t_issues)

    avg_score = sum(v[0] for v in per_topic.values()) / max(1, len(per_topic))

    # Episode-level penalty for repeated identical transition lines across stories
    repeat_penalty = 0.0
    repeated_txts = {txt for txt, cnt in transition_prefixes.items() if cnt >= 2}
    for txt, cnt in transition_prefixes.items():
        if cnt >= 2:
            repeat_penalty += min(4.0, 1.5 * (cnt - 1))
            issues.append(f"多条新闻重复使用相同转场句「{txt[:16]}」（{cnt}次）")
    if boilerplate_hits >= 2 and repeat_penalty == 0.0:
        repeat_penalty += 2.0

    if repeated_txts:
        for _brief, tid, _title, t_lines in topics:
            first_non_greet = next((ln for ln in t_lines if not _is_greeting_or_outro(ln)), None)
            if first_non_greet and (first_non_greet.display_text or "").strip() in repeated_txts:
                cur_s, cur_i = per_topic[tid]
                per_topic[tid] = (max(0.0, cur_s - 2.0), cur_i)

    final_score = round(max(0.0, min(max_score, avg_score - repeat_penalty)), 1)
    dim = DimensionScore(
        name="导语与转场",
        key="hook_transition",
        score=final_score,
        max_score=max_score,
        issues=issues,
    )
    return dim, per_topic


def _eval_salience_contrast(
    topics: list[tuple[Optional[InvestigationBrief], str, str, list[ScriptLine]]],
    *,
    strict_editorial: bool = False,
) -> tuple[DimensionScore, dict[str, tuple[float, list[str]]]]:
    max_score = 20.0
    issues: list[str] = []
    per_topic: dict[str, tuple[float, list[str]]] = {}

    topics_with_quote = 0
    for brief, tid, title, t_lines in topics:
        t_score = max_score
        t_issues: list[str] = []
        body_lines = [ln for ln in t_lines if ln.claim_id is not None]
        body_text = "，".join(ln.display_text for ln in body_lines)
        full_topic_text = "，".join(ln.display_text for ln in t_lines if not _is_greeting_or_outro(ln))
        if _has_real_spoken_quote(full_topic_text):
            topics_with_quote += 1
        blocks = _group_claim_blocks(t_lines)

        if not body_lines:
            t_score = 0.0
            msg = f"[{title[:14]}] 缺少正文事实陈述"
            t_issues.append(msg)
            issues.append(msg)
            per_topic[tid] = (t_score, t_issues)
            continue

        # 1. Empty meta-sentence check
        for cid, blines in blocks:
            btext = "，".join(x.display_text for x in blines)
            if _is_empty_meta_text(btext):
                t_score -= 4.5
                msg = f"[{title[:14]}] 存在空洞元话语「{btext[:24]}」（未给出实质结论）"
                t_issues.append(msg)
                issues.append(msg)

        if brief is not None and brief.claims:
            # 2. Title core numbers & entity coverage in body
            title_nums = _extract_core_numbers(brief.title)
            brief_all_text = "\n".join(c.statement for c in brief.claims)
            grounded_title_nums = {n for n in title_nums if n in brief_all_text or n.rstrip("%") in brief_all_text}
            missing_title_nums = [
                n for n in sorted(grounded_title_nums)
                if not _number_present_in_text(n, body_text)
            ]
            if missing_title_nums:
                t_score -= min(6.0, 4.0 * len(missing_title_nums))
                msg = f"[{title[:14]}] 正文遗漏标题核心数字：{', '.join(missing_title_nums)}"
                t_issues.append(msg)
                issues.append(msg)

            # 3. High-contrast / numeric detail claims coverage (scoped to current period)
            _, anchor_month, _ = _extract_title_time_anchor(brief.title)
            cur_claims = [c for c in brief.claims if _is_current_period_claim(c, anchor_month)]
            pool = cur_claims if cur_claims else brief.claims
            salient_claims = [c for c in pool if _is_high_salience_claim(c)]
            if len(salient_claims) >= 2:
                emitted_cids = {cid for cid, _ in blocks}
                covered = 0
                for sc in salient_claims:
                    if sc.claim_id in emitted_cids:
                        covered += 1
                    else:
                        sc_nums = _extract_core_numbers(sc.statement)
                        if sc_nums:
                            for _bcid, blines in blocks:
                                btext = "，".join(x.display_text for x in blines)
                                matched_nums = sum(1 for n in sc_nums if n in btext)
                                if matched_nums >= max(1, (len(sc_nums) + 1) // 2) and _bigram_overlap(sc.statement, btext) >= 0.45:
                                    covered += 1
                                    break
                target_cov = min(2, len(salient_claims))
                if covered < target_cov:
                    deficit = target_cov - covered
                    penalty = 3.5 * deficit
                    if len(salient_claims) >= 4 and covered <= 1:
                        penalty = 6.0
                    t_score -= penalty
                    msg = (
                        f"[{title[:14]}] 简报含 {len(salient_claims)} 条当期高反差数据事实，"
                        f"文稿仅覆盖 {covered} 条"
                    )
                    t_issues.append(msg)
                    issues.append(msg)

            # 4. Depth-ammo coverage check (when brief has verified rule/history/commentary/micro claims)
            depth_claims = [c for c in brief.claims if c.evidence_role in _DEPTH_AMMO_ROLES]
            if len(depth_claims) >= 2:
                emitted_cids = {cid for cid, _ in blocks}
                depth_covered = sum(1 for dc in depth_claims if dc.claim_id in emitted_cids)
                if depth_covered == 0:
                    t_score -= 2.5
                    msg = (
                        f"[{title[:14]}] 简报含 {len(depth_claims)} 条纵深弹药（制度/历史/评论/微观），"
                        "但文稿未展开任何一条"
                    )
                    t_issues.append(msg)
                    issues.append(msg)

        if (
            strict_editorial
            and _PRAISE_TARGET_RE.search(full_topic_text)
            and not _COUNTER_SIDE_RE.search(full_topic_text)
            and not _ACCIDENT_EXEMPT_RE.search(full_topic_text)
        ):
            t_score -= 1.5
            msg = (
                f"[{title[:14]}] 存在单边报喜/纯通稿风险"
                "（涉及经济、企业或政策但缺少转折、约束条件、代价或正反对照）"
            )
            t_issues.append(msg)
            issues.append(msg)

        per_topic[tid] = (max(0.0, t_score), t_issues)

    avg_score = sum(v[0] for v in per_topic.values()) / max(1, len(per_topic))
    ep_quote_penalty = 0.0
    if strict_editorial and topics:
        quote_ratio = topics_with_quote / len(topics)
        if quote_ratio < 0.5:
            ep_quote_penalty = round(max(2.5, min(5.0, (0.5 - quote_ratio) * 10.0)), 1)
            issues.append(
                f"全片原话直引覆盖率仅 {quote_ratio:.0%}（< 50%），请补充当事人、专家或一线媒体的精准原话直引"
            )
    dim = DimensionScore(
        name="重点与数据反差",
        key="salience_contrast",
        score=round(max(0.0, min(max_score, avg_score - ep_quote_penalty)), 1),
        max_score=max_score,
        issues=issues,
    )
    return dim, per_topic


def _eval_narrative_structure(
    script: VideoScript,
    topics: list[tuple[Optional[InvestigationBrief], str, str, list[ScriptLine]]],
    *,
    strict_editorial: bool = False,
    story_target_chars_min: int = 220,
    story_target_chars_max: int = 450,
) -> tuple[DimensionScore, dict[str, tuple[float, list[str]]]]:
    max_score = 20.0
    issues: list[str] = []
    per_topic: dict[str, tuple[float, list[str]]] = {}

    bridge_counts: dict[str, int] = {}
    for ln in script.lines:
        txt = (ln.display_text or "").strip()
        for br in _ROBOTIC_BRIDGES:
            if br in txt:
                bridge_counts[br] = bridge_counts.get(br, 0) + 1

    for brief, tid, title, t_lines in topics:
        t_score = max_score
        t_issues: list[str] = []
        blocks = _group_claim_blocks(t_lines)

        if not blocks:
            t_score = 4.0
            msg = f"[{title[:14]}] 缺少结构化叙事段落"
            t_issues.append(msg)
            issues.append(msg)
            per_topic[tid] = (t_score, t_issues)
            continue

        # 1. Inverted-pyramid check: core headline fact should precede generic policy slogans
        title_nums = _extract_core_numbers(brief.title if brief else title)
        first_slogan_idx: Optional[int] = None
        first_core_idx: Optional[int] = None
        for idx, (_cid, blines) in enumerate(blocks):
            btext = "，".join(x.display_text for x in blines)
            if first_slogan_idx is None and _is_slogan_claim_text(btext):
                first_slogan_idx = idx
            if first_core_idx is None:
                has_title_num = bool(title_nums and any(n in btext or n.rstrip("%") in btext for n in title_nums))
                has_concrete = len(_extract_core_numbers(btext)) > 0 or _bigram_overlap(btext, title) >= 0.35
                if (has_title_num or has_concrete) and not _is_slogan_claim_text(btext) and not _is_empty_meta_text(btext):
                    first_core_idx = idx

        if first_slogan_idx is not None and first_core_idx is not None and first_slogan_idx < first_core_idx:
            t_score -= 6.0
            msg = f"[{title[:14]}] 违反倒金字塔结构：空泛意义/政策口号排在核心新闻事实之前"
            t_issues.append(msg)
            issues.append(msg)

        # 2. Closing / response / takeaway beat check
        #    In strict_editorial mode (《引线简报》), stopping cleanly on a hard fact/quote is
        #    preferred and intentionally NOT penalized (prevents stiff AI-authored takeaway lines).
        if not strict_editorial:
            last_block_text = "，".join(x.display_text for x in blocks[-1][1])
            has_closing = bool(_CLOSING_BEAT_RE.search(last_block_text))
            if not has_closing and brief is not None and brief.closing_synthesis:
                tail_text = "，".join(ln.display_text for ln in t_lines[-4:])
                if _bigram_overlap(tail_text, brief.closing_synthesis) >= 0.30:
                    has_closing = True
            if not has_closing:
                t_score -= 3.5
                msg = f"[{title[:14]}] 结尾缺少回应、影响或收束落点，呈数据/事实悬空结束"
                t_issues.append(msg)
                issues.append(msg)

        # 2b. Hollow macro-elevation ending redline
        full_topic_text = "，".join(ln.display_text for ln in t_lines if not _is_greeting_or_outro(ln))
        elev_m = _HOLLOW_ELEVATION_RE.search(full_topic_text)
        if elev_m:
            t_score -= 2.0
            msg = f"[{title[:14]}] 含空洞升华套话「{elev_m.group(0)}」（应以硬事实/原话冷静收尾）"
            t_issues.append(msg)
            issues.append(msg)

        # 3. Minimum beat completeness when brief has enough claims
        if brief is not None and len(brief.claims) >= 3 and len(blocks) < 2:
            t_score -= 2.5
            msg = f"[{title[:14]}] 叙事层次过薄（仅 {len(blocks)} 条核心事实）"
            t_issues.append(msg)
            issues.append(msg)

        # 4. Strict editorial depth budget (compact brief 220-450 chars per topic)
        if strict_editorial:
            body_chars = len(_clean_text("".join(ln.display_text for ln in t_lines if not _is_greeting_or_outro(ln))))
            min_chars = max(120, int(story_target_chars_min or 220))
            if body_chars < min_chars:
                shortfall = (min_chars - body_chars) / max(1, min_chars)
                depth_ded = min(7.0, round(max(1.5, shortfall * 10.0), 1))
                t_score -= depth_ded
                msg = (
                    f"[{title[:14]}] 正文仅 {body_chars} 字（低于 {min_chars} 字基线），"
                    "信息密度偏薄，请按《参考信息》四件套补足多源表态与对照数据"
                )
                t_issues.append(msg)
                issues.append(msg)
            max_chars = max(min_chars + 40, int(story_target_chars_max or 450))
            if body_chars > max_chars:
                over_ratio = (body_chars - max_chars) / max(1, max_chars)
                over_ded = min(3.0, round(max(1.0, over_ratio * 8.0), 1))
                t_score -= over_ded
                msg = f"[{title[:14]}] 正文达 {body_chars} 字（超过 {max_chars} 字上限），建议精简以控制成片节奏"
                t_issues.append(msg)
                issues.append(msg)

        per_topic[tid] = (max(0.0, t_score), t_issues)

    avg_score = sum(v[0] for v in per_topic.values()) / max(1, len(per_topic))

    # Episode-level robotic bridge repetition penalty
    bridge_penalty = 0.0
    repeated_bridges = {br for br, cnt in bridge_counts.items() if cnt >= 2}
    for br, cnt in bridge_counts.items():
        if cnt >= 2:
            bridge_penalty += min(6.0, 3.0 + 1.5 * (cnt - 2))
            issues.append(f"机械过渡词「{br}」全片重复出现 {cnt} 次")
    if repeated_bridges:
        for _brief, tid, _title, t_lines in topics:
            if any(any(br in (ln.display_text or "") for br in repeated_bridges) for ln in t_lines):
                cur_s, cur_i = per_topic[tid]
                per_topic[tid] = (max(0.0, cur_s - 2.5), cur_i)

    final_score = round(max(0.0, min(max_score, avg_score - bridge_penalty)), 1)
    dim = DimensionScore(
        name="叙事结构",
        key="narrative_structure",
        score=final_score,
        max_score=max_score,
        issues=issues,
    )
    return dim, per_topic


def _eval_conciseness_dedup(
    topics: list[tuple[Optional[InvestigationBrief], str, str, list[ScriptLine]]],
) -> tuple[DimensionScore, dict[str, tuple[float, list[str]]]]:
    max_score = 15.0
    issues: list[str] = []
    per_topic: dict[str, tuple[float, list[str]]] = {}

    for _brief, tid, title, t_lines in topics:
        t_score = max_score
        t_issues: list[str] = []
        content_lines = [ln for ln in t_lines if not _is_greeting_or_outro(ln)]

        # 1. Adjacent line bigram overlap within the same topic
        dup_pairs = 0
        for i in range(len(content_lines) - 1):
            a_ln = content_lines[i]
            b_ln = content_lines[i + 1]
            a_txt = a_ln.display_text
            b_txt = b_ln.display_text
            ov = _bigram_overlap(a_txt, b_txt)
            same_claim = a_ln.claim_id is not None and a_ln.claim_id == b_ln.claim_id
            threshold = 0.65 if same_claim else 0.40
            if ov >= threshold:
                dup_pairs += 1
                msg = f"[{title[:14]}] 相邻句高度重复（重叠率 {ov:.0%}）：「{a_txt[:14]}」/「{b_txt[:14]}」"
                t_issues.append(msg)
                issues.append(msg)

        # Also check adjacent distinct claim blocks for duplicate reporting
        blocks = _group_claim_blocks(t_lines)
        for i in range(len(blocks) - 1):
            a_text = "，".join(x.display_text for x in blocks[i][1])
            b_text = "，".join(x.display_text for x in blocks[i + 1][1])
            ov = _bigram_overlap(a_text, b_text)
            if ov >= 0.40:
                dup_pairs += 1
                msg = f"[{title[:14]}] 相邻事实块重复表述（重叠率 {ov:.0%}，{blocks[i][0]}→{blocks[i + 1][0]}）"
                t_issues.append(msg)
                issues.append(msg)

        if dup_pairs:
            t_score -= min(6.0, 2.5 * dup_pairs)

        # 2. Bureaucratic boilerplate & AI evaluative cliche density
        full_text = "，".join(ln.display_text for ln in content_lines)
        bureau_hits = [p for p in _BUREAUCRATIC_PHRASES if p in full_text]
        if bureau_hits:
            t_score -= min(5.0, 1.5 * len(bureau_hits))
            msg = f"[{title[:14]}] 含公文套话：{'、'.join(bureau_hits[:4])}"
            t_issues.append(msg)
            issues.append(msg)

        ai_hits = [p for p in _AI_EVAL_CLICHES if p in full_text]
        if ai_hits:
            t_score -= min(7.5, 2.5 * len(ai_hits))
            msg = f"[{title[:14]}] 含 AI 评价腔禁用词：{'、'.join(ai_hits[:4])}"
            t_issues.append(msg)
            issues.append(msg)

        # 3. Per-story word budget (aligned with 100-ep Reference-Info Q25-Q75 705-843 chars)
        char_count = len(_clean_text(full_text))
        if char_count < 60:
            t_score -= 2.5
            msg = f"[{title[:14]}] 单条口播字数过短（{char_count}字 < 60字）"
            t_issues.append(msg)
            issues.append(msg)
        elif char_count > 880:
            t_score -= 2.5
            msg = f"[{title[:14]}] 单条口播字数过长（{char_count}字 > 880字）"
            t_issues.append(msg)
            issues.append(msg)

        per_topic[tid] = (max(0.0, t_score), t_issues)

    avg_score = sum(v[0] for v in per_topic.values()) / max(1, len(per_topic))
    # Episode-level overuse guard for "值得注意的是" (allowed <=1 per episode, matching 100-ep baseline)
    notable_cnt = sum(
        (ln.display_text or "").count("值得注意的是")
        for _b, _tid, _t, t_lines in topics
        for ln in t_lines
    )
    notable_penalty = 0.0
    if notable_cnt >= 2:
        notable_penalty = min(4.5, 1.5 * (notable_cnt - 1))
        issues.append(f"过渡词「值得注意的是」全片高频出现 {notable_cnt} 次（应控制在 ≤1 次）")

    dim = DimensionScore(
        name="简洁与去冗余",
        key="conciseness_dedup",
        score=round(max(0.0, min(max_score, avg_score - notable_penalty)), 1),
        max_score=max_score,
        issues=issues,
    )
    return dim, per_topic


def _infer_episode_reference_date(
    topics: list[tuple[Optional[InvestigationBrief], str, str, list[ScriptLine]]],
    script: Optional[VideoScript] = None,
) -> date:
    """Infer deterministic reference date from script title, brief claims, or line event_times."""
    cands: list[date] = []
    if script is not None and getattr(script, "title", None):
        for m in re.finditer(r"(20\d{2})年(\d{1,2})月(\d{1,2})日", script.title):
            try:
                cands.append(date(int(m.group(1)), int(m.group(2)), int(m.group(3))))
            except ValueError:
                pass
    for brief, _tid, _title, t_lines in topics:
        if brief is not None:
            for c in brief.claims:
                if getattr(c, "event_time", None) is not None:
                    cands.append(c.event_time.date())
        for ln in t_lines:
            ev = (getattr(ln, "event_time", None) or "").strip()
            m = re.match(r"^(20\d{2})-(\d{2})-(\d{2})", ev)
            if m:
                try:
                    cands.append(date(int(m.group(1)), int(m.group(2)), int(m.group(3))))
                except ValueError:
                    pass
    return max(cands) if cands else date.today()


def _extract_body_past_dates(text: str, ref_date: date) -> list[date]:
    """Extract past dates (<= ref_date) mentioned in body text, ignoring future effective dates."""
    out: list[date] = []
    occupied: list[tuple[int, int]] = []
    for m in re.finditer(r"(20\d{2})[-年](\d{1,2})[-月](\d{1,2})日?", text or ""):
        occupied.append((m.start(), m.end()))
        try:
            d = date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
            if d <= ref_date:
                out.append(d)
        except ValueError:
            pass
    for m in re.finditer(r"(20\d{2})年(\d{1,2})月", text or ""):
        if any(s <= m.start() < e for s, e in occupied):
            continue
        occupied.append((m.start(), m.end()))
        try:
            y, mon = int(m.group(1)), int(m.group(2))
            d = date(y, mon, 28)
            if y == ref_date.year and mon == ref_date.month and d > ref_date:
                d = ref_date
            if d <= ref_date:
                out.append(d)
        except ValueError:
            pass
    for m in re.finditer(r"(?<!\d)(\d{1,2})月(\d{1,2})日", text or ""):
        if any(s <= m.start() < e for s, e in occupied):
            continue
        try:
            mon, day = int(m.group(1)), int(m.group(2))
            y = ref_date.year if mon <= ref_date.month else ref_date.year - 1
            d = date(y, mon, day)
            if d <= ref_date:
                out.append(d)
        except ValueError:
            pass
    return out


def _eval_temporal_coherence(
    topics: list[tuple[Optional[InvestigationBrief], str, str, list[ScriptLine]]],
    *,
    script: Optional[VideoScript] = None,
    strict_editorial: bool = False,
) -> tuple[DimensionScore, dict[str, tuple[float, list[str]]]]:
    max_score = 10.0
    issues: list[str] = []
    per_topic: dict[str, tuple[float, list[str]]] = {}
    anchored_scores: list[float] = []
    ref_date = _infer_episode_reference_date(topics, script) if strict_editorial else date.today()

    for brief, tid, title, t_lines in topics:
        t_score = max_score
        t_issues: list[str] = []
        include_in_avg = False

        if strict_editorial:
            content_lines = [ln for ln in t_lines if not _is_greeting_or_outro(ln)]
            body_text = "，".join(ln.display_text for ln in content_lines)
            past_dates = _extract_body_past_dates(body_text, ref_date)
            if past_dates:
                min_age_days = min((ref_date - d).days for d in past_dates)
                if min_age_days > 45:
                    lead_two = "，".join((ln.display_text or "").strip() for ln in content_lines[:2])
                    if not _DISCLOSURE_TRIGGER_RE.search(lead_two):
                        t_score -= 4.0
                        include_in_avg = True
                        msg = (
                            f"[{title[:14]}] 核心事件时间距今超过45天（{min_age_days}天），"
                            "且首两句缺少当日披露/回访/通报等触发节点"
                        )
                        t_issues.append(msg)
                        issues.append(msg)

        anchor_year, anchor_month, _is_ytd = _extract_title_time_anchor(brief.title if brief else title)
        if anchor_month is None:
            t_score = max(0.0, t_score)
            per_topic[tid] = (t_score, t_issues)
            if include_in_avg:
                anchored_scores.append(t_score)
            continue

        # Verify whether current-period claims actually exist in the brief
        has_current_claims = True
        if brief is not None and brief.claims:
            has_current_claims = any(_is_current_period_claim(c, anchor_month) for c in brief.claims)

        if not has_current_claims:
            t_score = max(0.0, t_score)
            per_topic[tid] = (t_score, t_issues)
            anchored_scores.append(t_score)
            continue

        blocks = _group_claim_blocks(t_lines)
        for cid, blines in blocks:
            btext = "，".join(x.display_text for x in blines)
            mentions_anchor = bool(
                re.search(rf"(?:前{anchor_month}个月|1[—–\-至]{anchor_month}月份?|(?<!\d){anchor_month}月份?)", btext)
            )
            if mentions_anchor:
                continue

            # Check explicit prior-month citation in text
            stale_month: Optional[int] = None
            for m in _YEAR_MONTH_RE.finditer(btext):
                m_val = int(m.group(1) or m.group(2) or m.group(3))
                if m_val < anchor_month:
                    # Allow only if explicitly framed as comparative reference (e.g. 比10月 / 较10月)
                    prefix = btext[max(0, m.start() - 3) : m.start()]
                    if any(cp in prefix for cp in ("比", "较", "与", "较上", "自")):
                        continue
                    stale_month = m_val
                    break

            # Also check event_time month if prior and no anchor mention
            if stale_month is None:
                ev_time = blines[0].event_time or ""
                ev_m = re.match(r"(\d{4})-(\d{2})-\d{2}", ev_time)
                if ev_m:
                    ev_y, ev_mon = int(ev_m.group(1)), int(ev_m.group(2))
                    if (anchor_year is None or ev_y == anchor_year) and ev_mon < anchor_month:
                        if not any(kw in btext for kw in ("比上月", "较上月", "与上月")):
                            stale_month = ev_mon

            if stale_month is not None:
                t_score -= 4.0
                msg = (
                    f"[{title[:14]}] 标题锚定 {anchor_month}月，但正文 {cid} 引用了"
                    f"过时 {stale_month}月数据作为主体内容"
                )
                t_issues.append(msg)
                issues.append(msg)

        t_score = max(0.0, t_score)
        per_topic[tid] = (t_score, t_issues)
        anchored_scores.append(t_score)

    if anchored_scores:
        avg_score = sum(anchored_scores) / len(anchored_scores)
    else:
        avg_score = max_score

    dim = DimensionScore(
        name="时效一致性",
        key="temporal_coherence",
        score=round(max(0.0, min(max_score, avg_score)), 1),
        max_score=max_score,
        issues=issues,
    )
    return dim, per_topic


def _eval_broadcast_factuality(
    topics: list[tuple[Optional[InvestigationBrief], str, str, list[ScriptLine]]],
) -> tuple[DimensionScore, dict[str, tuple[float, list[str]]]]:
    max_score = 15.0
    issues: list[str] = []
    per_topic: dict[str, tuple[float, list[str]]] = {}

    for brief, tid, title, t_lines in topics:
        t_score = max_score
        t_issues: list[str] = []

        extra_parts = [title]
        if brief is not None:
            for opt in (brief.opening_hook, brief.closing_synthesis, brief.core_question):
                if opt:
                    extra_parts.append(opt)
        extra_allowed = "\n".join(extra_parts)
        source_claims = brief.claims if brief is not None else []

        hallucination_hits = 0
        hanging_quote_hits = 0
        rhythm_hits = 0
        norm_hits = 0
        dunhao_hits = 0
        source_mismatch_hits = 0

        _official_disp_re = re.compile(r"(?:官方通报|政府(?:已)?通报|联合调查组|警方立案|公安部声明)")
        _commentary_marker_re = re.compile(r"(?:[三四五六七八九十]问|锐评|社评|时评|评论文章)")
        _named_media_re = re.compile(
            r"(财新|南方周末|界面新闻|澎湃新闻|新京报|第一财经|联合早报|中新网|中国新闻网)(?:报道|还原|披露|获悉|反映|指出|援引|快评指出)"
        )

        for ln in t_lines:
            disp = (ln.display_text or "").strip()
            spk = (ln.spoken_text or "").strip()

            # 1. Hallucination / subjective hype check
            if not _is_greeting_or_outro(ln) and source_claims:
                if not verify_no_hallucinated_facts(source_claims, disp, extra_allowed_text=extra_allowed):
                    hallucination_hits += 1
                    msg = f"[{title[:14]}] 疑似未锚定数字或主观煽情：「{disp[:24]}」"
                    t_issues.append(msg)
                    issues.append(msg)

            # 2. Hanging quote break check
            stripped_disp = disp.rstrip("，。；！？：")
            if _HANGING_QUOTE_RE.search(stripped_disp):
                hanging_quote_hits += 1
                msg = f"[{title[:14]}] 悬空引语断句：「{disp[:24]}」"
                t_issues.append(msg)
                issues.append(msg)

            # 3. Clause length rhythm check
            if not _is_greeting_or_outro(ln):
                c_len = len(stripped_disp)
                if c_len > 36 or (0 < c_len <= 4):
                    rhythm_hits += 1
                    msg = f"[{title[:14]}] 分句节奏异常（{c_len}字）：「{disp[:20]}」"
                    t_issues.append(msg)
                    issues.append(msg)

            # 4. Spoken text year / percent normalization check
            if (_RAW_YEAR_SPOKEN_RE.search(disp) and _RAW_YEAR_SPOKEN_RE.search(spk)) or (
                _RAW_PERCENT_SPOKEN_RE.search(disp) and _RAW_PERCENT_SPOKEN_RE.search(spk)
            ):
                norm_hits += 1
                msg = f"[{title[:14]}] spoken_text 未完成年份或百分比口语归一化：「{spk[:22]}」"
                t_issues.append(msg)
                issues.append(msg)

            # 5. Trailing dunhao (、) line break check (never split parallel phrases across subtitle lines)
            if disp.endswith("、"):
                dunhao_hits += 1
                msg = f"[{title[:14]}] 顿号行尾劈行：「{disp[-16:]}」"
                t_issues.append(msg)
                issues.append(msg)

            # 5b. Mid-line Chinese period (。) check (never leave an internal full-stop inside a single subtitle line)
            if "。" in disp.rstrip("。！？"):
                dunhao_hits += 1
                msg = f"[{title[:14]}] 字幕中置句号残留：「{disp[:24]}」"
                t_issues.append(msg)
                issues.append(msg)

            # 5c. Keyword & wording consistency check between spoken_text and display_text
            sp_text = (getattr(ln, "spoken_text", "") or "").strip()
            if sp_text and disp:
                for kw in ("一审", "二审", "未掌握", "配合警方取证", "补贴", "暂未", "拟中选", "不超过"):
                    if kw in sp_text and kw not in disp:
                        msg = f"[{title[:14]}] 字幕疑似省略口播关键限定词「{kw}」：「{disp[:24]}」"
                        t_issues.append(msg)
                        issues.append(msg)
                from difflib import SequenceMatcher as _SM

                _strip_num_re = re.compile(
                    r"[\s，。；：、！？“”‘’\"'《》「」『』〈〉（）()—–\-·%\d.a-zA-Z零〇一二三四五六七八九十两百千万亿点分之至到于]+"
                )
                _d_core = _strip_num_re.sub("", disp)
                _s_core = _strip_num_re.sub("", sp_text)
                if len(_d_core) >= 6 and len(_s_core) >= 6:
                    _sim = _SM(None, _d_core, _s_core).ratio()
                    if _sim < 0.78:
                        msg = f"[{title[:14]}] 字幕与口播严重不一致（相似度{_sim:.2f}）：「{disp[:22]}」"
                        t_issues.append(msg)
                        issues.append(msg)
                    elif _sim < 0.88:
                        msg = f"[{title[:14]}] 字幕与口播措辞偏差较大（相似度{_sim:.2f}）：「{disp[:22]}」"
                        t_issues.append(msg)
                        issues.append(msg)

            # 6. Source-tier, bare-table-row & named-media visual binding check
            src_str = (ln.source_name or "").strip()
            hq_str = (ln.highlight_quote or "").strip()
            if hq_str:
                from citeline.produce.evidence_shot import _is_flattened_table_wall

                if _is_flattened_table_wall(hq_str):
                    source_mismatch_hits += 1
                    msg = f"[{title[:14]}] 红线卡绑定无表头裸统计表行（须改配 comparison_table 图卡）：「{hq_str[:28]}」"
                    t_issues.append(msg)
                    issues.append(msg)
            if _official_disp_re.search(disp) and _commentary_marker_re.search(hq_str):
                source_mismatch_hits += 1
                msg = f"[{title[:14]}] 信源层级错配（官方通报句绑定评论稿红线）：「{disp[:22]}」"
                t_issues.append(msg)
                issues.append(msg)
            m_media = _named_media_re.search(disp)
            if m_media and src_str:
                mentioned = m_media.group(1)
                core_name = mentioned[:-2] if mentioned.endswith("新闻") and len(mentioned) > 2 else mentioned
                if mentioned not in src_str and core_name not in src_str:
                    source_mismatch_hits += 1
                    msg = f"[{title[:14]}] 点名媒体与绑定信源不一致（口播提{mentioned}，绑定{src_str}）：「{disp[:22]}」"
                    t_issues.append(msg)
                    issues.append(msg)

        t_score -= min(10.0, 5.0 * hallucination_hits)
        t_score -= min(4.5, 1.5 * hanging_quote_hits)
        t_score -= min(3.0, 0.5 * rhythm_hits)
        t_score -= min(3.0, 1.0 * norm_hits)
        t_score -= min(3.0, 1.5 * dunhao_hits)
        t_score -= min(4.0, 2.0 * source_mismatch_hits)

        per_topic[tid] = (max(0.0, t_score), t_issues)

    avg_score = sum(v[0] for v in per_topic.values()) / max(1, len(per_topic))
    dim = DimensionScore(
        name="播报规范与零幻觉",
        key="broadcast_factuality",
        score=round(max(0.0, min(max_score, avg_score)), 1),
        max_score=max_score,
        issues=issues,
    )
    return dim, per_topic


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------


def _eval_visual_source_compliance(
    topics: list[tuple[Optional[InvestigationBrief], str, str, list[ScriptLine]]],
    restricted_sources: list[str],
    item_source_map: dict[str, str],
) -> tuple[list[str], dict[str, tuple[float, list[str]]]]:
    """Flag restricted external/sensitive visual sources in Bilibili display lines."""
    clean_restricted = [str(s).strip() for s in (restricted_sources or []) if str(s).strip()]
    if not clean_restricted:
        return ([], {})

    warnings: list[str] = []
    topic_deductions: dict[str, tuple[float, list[str]]] = {}
    for _brief, tid, title, t_lines in topics:
        hits_by_src: dict[str, list[int]] = {}
        for ln in t_lines:
            if getattr(ln, "shot_type", None) == "host_center" or _is_greeting_or_outro(ln):
                continue
            candidates: list[str] = []
            if ln.source_name:
                candidates.append(str(ln.source_name).strip())
            if ln.evidence_item_id and ln.evidence_item_id in item_source_map:
                candidates.append(item_source_map[ln.evidence_item_id])
            matched_kw: Optional[str] = None
            for cand in candidates:
                cand_low = cand.lower()
                for kw in clean_restricted:
                    if kw.lower() in cand_low:
                        matched_kw = kw
                        break
                if matched_kw:
                    break
            if matched_kw:
                hits_by_src.setdefault(matched_kw, []).append(int(ln.line_id))

        if not hits_by_src:
            continue
        t_msgs: list[str] = []
        for matched_kw, line_ids in hits_by_src.items():
            uniq_ids = sorted(set(line_ids))
            if len(uniq_ids) == 1:
                line_spec = f"Line {uniq_ids[0]}"
            else:
                line_spec = f"Line {uniq_ids[0]}–{uniq_ids[-1]}"
            msg = (
                f"[合规高危告警][{title[:14]}] B站展示画面命中境外高敏信源「{matched_kw}」"
                f"（{line_spec}，共 {len(uniq_ids)} 行）：可用于信息核验，"
                "但B站展示卡片请替换为国内权威媒体转引源。"
            )
            t_msgs.append(msg)
            warnings.append(msg)
        deduction = min(15.0, 8.0 * len(hits_by_src))
        topic_deductions[tid] = (deduction, t_msgs)

    return (warnings, topic_deductions)


_HIGH_RISK_LATIN_RE = re.compile(
    r"(?<![A-Za-z])(?:[A-Za-z]{2,}(?:[-.]?\d+(?:\.\d+)?)*|\d+(?:\.\d+)?[A-Za-z]+|[A-Za-z]\d+(?:\.\d+)?)(?![A-Za-z])"
)
_HIGH_RISK_BARE_NUM_RE = re.compile(r"(?<![A-Za-z0-9.])\d{3,}(?:\.\d+)?(?![A-Za-z0-9.])|(?<![A-Za-z0-9.])\d+\.\d+(?![A-Za-z0-9.])")
_HIGH_RISK_POLYPHONES = ("重创", "调拨", "行长", "单于", "胴体", "倒损", "互扇", "秘鲁", "两重")


def _eval_news_photo_sources(
    script: VideoScript,
    stores: Optional[list],
    *,
    min_chars: int = 300,
) -> list[str]:
    """Flag news_photo opener lines bound to short-stub archive items (< min_chars)."""
    if not stores:
        return []
    warnings: list[str] = []
    checked: set[tuple[str, str]] = set()
    for ln in script.lines:
        if ln.shot_type != "news_photo" or not ln.evidence_item_id:
            continue
        key = (ln.chapter_id, ln.evidence_item_id)
        if key in checked:
            continue
        checked.add(key)
        raw_text = ""
        found = False
        for st in stores:
            if st is None:
                continue
            try:
                it = st.get(ln.evidence_item_id) if hasattr(st, "get") else st.load_item(ln.evidence_item_id)
            except Exception:
                it = None
            if it is not None:
                found = True
                raw_text = _clean_text(getattr(it, "raw_text", None) or getattr(it, "summary", None) or "")
                break
        if found and len(raw_text) < min_chars:
            warnings.append(
                f"章节 {ln.chapter_id}（Line {ln.line_id}）的 news_photo 绑定信源正文仅 {len(raw_text)} 字"
                f"（低于 {min_chars} 字门槛），易退化为短讯聚合，请改绑同题主报道源"
            )
        elif not found:
            warnings.append(
                f"章节 {ln.chapter_id}（Line {ln.line_id}）的 news_photo绑定信源失联（item_id={ln.evidence_item_id[:12]}）"
            )
    return warnings


def _scan_high_risk_pronunciations(
    script: VideoScript,
    *,
    pronunciation_dict_path: Optional[str | Any] = None,
) -> list[str]:
    """Scan tts_group spoken_text (and display_text for watchwords) for acronyms/units, bare numbers, and polyphones."""
    from citeline.produce.scriptwriter import load_tts_watchwords

    watchwords = load_tts_watchwords(pronunciation_dict_path)
    grouped_spk: dict[tuple[str, int], list[str]] = {}
    grouped_disp: dict[tuple[str, int], list[str]] = {}
    order: list[tuple[str, int]] = []
    for ln in script.lines:
        gid = ln.tts_group if ln.tts_group is not None else ln.line_id
        gkey = (ln.chapter_id, gid)
        if gkey not in grouped_spk:
            grouped_spk[gkey] = []
            grouped_disp[gkey] = []
            order.append(gkey)
        spk_txt = (ln.spoken_text or ln.display_text or "").strip()
        disp_txt = (ln.display_text or "").strip()
        if spk_txt:
            grouped_spk[gkey].append(spk_txt)
        if disp_txt:
            grouped_disp[gkey].append(disp_txt)

    findings: list[str] = []
    for gkey in order:
        _ch_id, gid = gkey
        joined_spk = "".join(grouped_spk[gkey])
        joined_disp = "".join(grouped_disp[gkey])
        if not joined_spk and not joined_disp:
            continue
        tags: list[str] = []
        latin_hits = list(dict.fromkeys(_HIGH_RISK_LATIN_RE.findall(joined_spk)))
        if latin_hits:
            tags.append("英文/代号: " + ", ".join(latin_hits[:6]))
        # Strip latin tokens first so model versions like GPT-6.3 aren't double-flagged as bare decimals
        no_latin = _HIGH_RISK_LATIN_RE.sub(" ", joined_spk)
        num_hits = list(dict.fromkeys(_HIGH_RISK_BARE_NUM_RE.findall(no_latin)))
        if num_hits:
            tags.append("裸数字: " + ", ".join(num_hits[:6]))
        poly_src = f"{joined_disp}\n{joined_spk}"
        poly_hits = [w for w in watchwords if w in poly_src]
        if poly_hits:
            tags.append("易错多音词: " + ", ".join(poly_hits[:8]))
        if tags:
            findings.append(f"[g={gid}] " + " | ".join(tags))
    return findings


def evaluate_continuity_delta_gate(
    briefs: list[InvestigationBrief],
    memory_store: Any,
    *,
    ref_date: Optional[Any] = None,
    exclude_parent_key: str = "",
) -> tuple[list[dict[str, Any]], list[str], list[str]]:
    """Deterministic anti-rehash gate checking `continuity_status`, `continuity_ref`, and `delta_fact`.

    Matrix:
      1. recall score < 0.35 -> PASS
      2. 0.35 <= score < 0.55 and undeclared -> WARN (non-blocking)
      3. days_since <= 14 and score >= 0.55 and undeclared -> FAIL (blocking)
      4. declared `followup`: missing continuity_ref / empty or <12 CJK chars delta_fact
         / 2-gram overlap >= 0.70 with matched prior summary -> FAIL; else PASS
      5. declared `distinct_same_entity`: delta_fact >= 8 CJK chars -> PASS (INFO); else FAIL
    """
    from citeline.memory.history import _jaccard, _salient_bigrams
    from citeline.memory.recall import _days_between_iso, recall_related_memory

    records: list[dict[str, Any]] = []
    blocking_fails: list[str] = []
    warnings: list[str] = []

    if memory_store is None or not briefs:
        return records, blocking_fails, warnings

    def _cjk_len(s: str) -> int:
        return len(re.findall(r"[\u4e00-\u9fff]", s or ""))

    for brief in briefs:
        claims_preview = " ".join(c.statement for c in (brief.claims or [])[:2])
        query = f"{brief.title}\n{claims_preview}".strip()
        hits = recall_related_memory(
            memory_store,
            query,
            exclude_parent_key=exclude_parent_key,
            top_k=3,
            min_score=0.25,
        )
        top = hits[0] if hits else None
        score = float(top.get("score") or 0.0) if top else 0.0
        days_since = _days_between_iso(str(top.get("published_at") or ""), ref_date=ref_date) if top else 999
        prior_id = str(top.get("episode_id") or "") if top else ""
        prior_badge = str(top.get("source_badge") or "") if top else ""
        prior_title = str(top.get("item_title") or top.get("title") or "") if top else ""
        prior_summary = str(top.get("summary") or prior_title) if top else ""

        c_status = brief.continuity_status
        c_ref = (brief.continuity_ref or "").strip()
        d_fact = (brief.delta_fact or "").strip()
        d_cjk = _cjk_len(d_fact)

        # Case 4: explicit followup
        if c_status == "followup":
            ref_ep = memory_store.get_episode(c_ref) if c_ref else None
            ref_text = (
                f"{ref_ep.get('item_title') or ref_ep.get('title') or ''} {ref_ep.get('summary') or ''}"
                if ref_ep
                else f"{prior_title} {prior_summary}"
            )
            ov = _jaccard(_salient_bigrams(d_fact), _salient_bigrams(ref_text)) if d_fact and ref_text else 0.0
            if not c_ref:
                msg = f"[{brief.title[:14]}] 连续性门禁 FAIL：声明 followup 但缺少 continuity_ref"
                blocking_fails.append(msg)
                records.append({"topic_id": brief.topic_id, "title": brief.title, "level": "FAIL", "status": "followup", "prior_id": prior_id, "prior_badge": prior_badge, "prior_title": prior_title, "score": round(score, 3), "delta_fact": d_fact, "message": msg})
            elif d_cjk < 12:
                msg = f"[{brief.title[:14]}] 连续性门禁 FAIL：声明 followup 但 delta_fact 有效汉字不足12字（当前{d_cjk}字）"
                blocking_fails.append(msg)
                records.append({"topic_id": brief.topic_id, "title": brief.title, "level": "FAIL", "status": "followup", "prior_id": c_ref or prior_id, "prior_badge": prior_badge, "prior_title": prior_title, "score": round(score, 3), "delta_fact": d_fact, "message": msg})
            elif ov >= 0.70:
                msg = f"[{brief.title[:14]}] 连续性门禁 FAIL：delta_fact 与往期摘要重合度过高（{ov:.2f}>=0.70，疑似复述旧闻）"
                blocking_fails.append(msg)
                records.append({"topic_id": brief.topic_id, "title": brief.title, "level": "FAIL", "status": "followup", "prior_id": c_ref or prior_id, "prior_badge": prior_badge, "prior_title": prior_title, "score": round(score, 3), "delta_fact": d_fact, "message": msg})
            else:
                records.append({"topic_id": brief.topic_id, "title": brief.title, "level": "PASS", "status": "followup", "prior_id": c_ref, "prior_badge": prior_badge, "prior_title": prior_title, "score": round(score, 3), "delta_fact": d_fact, "message": f"有效续集放行（关联 {c_ref}）"})
            continue

        # Case 5: explicit distinct_same_entity
        if c_status == "distinct_same_entity":
            if d_cjk < 8:
                msg = f"[{brief.title[:14]}] 连续性门禁 FAIL：声明 distinct_same_entity 但差异说明(delta_fact)不足8个汉字（当前{d_cjk}字）"
                blocking_fails.append(msg)
                records.append({"topic_id": brief.topic_id, "title": brief.title, "level": "FAIL", "status": "distinct_same_entity", "prior_id": prior_id, "prior_badge": prior_badge, "prior_title": prior_title, "score": round(score, 3), "delta_fact": d_fact, "message": msg})
            else:
                records.append({"topic_id": brief.topic_id, "title": brief.title, "level": "INFO", "status": "distinct_same_entity", "prior_id": prior_id, "prior_badge": prior_badge, "prior_title": prior_title, "score": round(score, 3), "delta_fact": d_fact, "message": f"同名实体不同事件放行：{d_fact}"})
            continue

        # Cases 1-3: undeclared or 'new'
        if score < 0.35:
            continue
        if days_since <= 14 and score >= 0.55:
            msg = (
                f"[{brief.title[:14]}] 连续性门禁 FAIL：与近{days_since}天往期 {prior_badge}《{prior_title[:24]}》"
                f"({prior_id})高重合(score={score:.2f})且未声明 continuity_status/delta_fact"
            )
            blocking_fails.append(msg)
            records.append({"topic_id": brief.topic_id, "title": brief.title, "level": "FAIL", "status": c_status or "undeclared", "prior_id": prior_id, "prior_badge": prior_badge, "prior_title": prior_title, "score": round(score, 3), "delta_fact": d_fact, "message": msg})
        elif score >= 0.35:
            msg = (
                f"[{brief.title[:14]}] 连续性门禁 WARN：命中往期 {prior_badge}《{prior_title[:24]}》"
                f"({prior_id}, score={score:.2f})，建议核对是否需声明 followup 与 delta_fact"
            )
            warnings.append(msg)
            records.append({"topic_id": brief.topic_id, "title": brief.title, "level": "WARN", "status": c_status or "undeclared", "prior_id": prior_id, "prior_badge": prior_badge, "prior_title": prior_title, "score": round(score, 3), "delta_fact": d_fact, "message": msg})

    return records, blocking_fails, warnings


_CARD_FULL_DATE_RE = re.compile(r"(20\d{2}|19\d{2})[-/.年](\d{1,2})[-/.月](\d{1,2})日?")
_CARD_YEAR_RE = re.compile(r"(?<!\d)(20\d{2}|19\d{2})(?!\d)")


def _extract_card_dates_and_years(text: str) -> tuple[set[tuple[int, int, int]], set[int]]:
    full_dates: set[tuple[int, int, int]] = set()
    for m in _CARD_FULL_DATE_RE.finditer(text or ""):
        try:
            y, mon, d = int(m.group(1)), int(m.group(2)), int(m.group(3))
            if 1 <= mon <= 12 and 1 <= d <= 31:
                full_dates.add((y, mon, d))
        except ValueError:
            pass
    years = {int(m.group(1)) for m in _CARD_YEAR_RE.finditer(text or "")}
    return full_dates, years


def _card_item_mentioned_in_text(
    item: dict[str, Any],
    text: str,
    *,
    other_labels: Optional[list[str]] = None,
) -> bool:
    """Return True if a visual card series item's label or value is mentioned in text."""
    if not text:
        return False
    clean_sent = _clean_text(text)

    val = item.get("value")
    if val is not None and str(val).strip() != "":
        val_str = str(val).strip()
        if _number_present_in_text(val_str, text):
            return True
        try:
            fval = float(val_str.rstrip("%"))
            if fval >= 10000 and fval % 1000 == 0:
                wan = fval / 10000.0
                wan_str = str(int(wan)) if wan.is_integer() else f"{wan:g}"
                if any(f"{v}万" in text for v in _number_variants(wan_str)):
                    return True
        except ValueError:
            pass

    raw_label = str(item.get("label") or "").strip()
    clean_label = _clean_text(raw_label)
    if len(clean_label) >= 2 and clean_label in clean_sent:
        return True

    other_clean = [_clean_text(ol) for ol in (other_labels or []) if ol]
    tokens = [
        t for t in re.split(r"[\s/｜|·—–\-()（）\[\]【】,:：、]+", raw_label)
        if len(_clean_text(t)) >= 2
    ]
    for tok in tokens:
        ct = _clean_text(tok)
        if len(ct) >= 2 and ct in clean_sent and not any(ct in oc for oc in other_clean):
            return True
    m_mon = re.search(r"(\d{1,2}月(?:\d{1,2}日)?)", raw_label)
    if m_mon:
        mon_tok = m_mon.group(1)
        if mon_tok in text and not any(mon_tok in (ol or "") for ol in (other_labels or [])):
            return True
    return False


def _eval_visual_card_consistency(
    script: VideoScript,
    topics: list[tuple[Optional[InvestigationBrief], str, str, list[ScriptLine]]],
) -> list[str]:
    """Check VisualDataCardSpec date consistency and highlight-vs-first-bound-sentence alignment."""
    warnings: list[str] = []
    first_bound_line: dict[str, ScriptLine] = {}
    for ln in script.lines:
        cid = (getattr(ln, "visual_card_id", None) or "").strip()
        if cid and cid not in first_bound_line:
            first_bound_line[cid] = ln

    seen_cards: set[str] = set()
    for brief, _tid, title, _t_lines in topics:
        if brief is None or not getattr(brief, "visual_cards", None):
            continue
        for card in brief.visual_cards:
            if card.card_id in seen_cards:
                continue
            seen_cards.add(card.card_id)

            # (a) Date consistency between subtitle and source_attribution
            sub_dates, sub_years = _extract_card_dates_and_years(card.subtitle or "")
            src_dates, src_years = _extract_card_dates_and_years(card.source_attribution or "")
            if sub_years and src_years and sub_years.isdisjoint(src_years):
                same_md_diff_year = any(
                    (sd[1], sd[2]) == (td[1], td[2]) and sd[0] != td[0]
                    for sd in sub_dates
                    for td in src_dates
                )
                source_predates_subtitle = max(src_years) < max(sub_years)
                if source_predates_subtitle or same_md_diff_year:
                    warnings.append(
                        f"[{title[:14]}] 图卡日期口径冲突（card_id={card.card_id}）："
                        f"subtitle「{card.subtitle}」与 source_attribution「{card.source_attribution}」年份矛盾，请核对发布日期"
                    )

            # (b) Highlight alignment warning for bar_chart / comparison_table
            if card.card_type in ("bar_chart", "comparison_table") and card.series:
                hl_items = [
                    it for it in card.series
                    if isinstance(it, dict) and str(it.get("style") or "").strip().lower() == "highlight"
                ]
                other_items = [
                    it for it in card.series
                    if isinstance(it, dict) and str(it.get("style") or "").strip().lower() != "highlight"
                ]
                bound_ln = first_bound_line.get(card.card_id)
                if hl_items and other_items and bound_ln is not None:
                    first_txt = f"{bound_ln.display_text or ''} {bound_ln.spoken_text or ''}".strip()
                    other_labels = [str(it.get("label") or "") for it in other_items]
                    hl_labels = [str(it.get("label") or "") for it in hl_items]

                    hl_mentioned = any(
                        _card_item_mentioned_in_text(it, first_txt, other_labels=other_labels)
                        for it in hl_items
                    )
                    emphasized_others = [
                        it for it in other_items
                        if _card_item_mentioned_in_text(it, first_txt, other_labels=hl_labels)
                    ]
                    if not hl_mentioned and emphasized_others:
                        hl_preview = "、".join(
                            str(it.get("label") or it.get("value") or "") for it in hl_items[:2]
                        )
                        other_preview = "、".join(
                            str(it.get("label") or it.get("value") or "") for it in emphasized_others[:2]
                        )
                        warnings.append(
                            f"[{title[:14]}] 图卡高亮焦点与首句错位（card_id={card.card_id}，Line {bound_ln.line_id}）："
                            f"高亮项「{hl_preview}」未在绑定首句出现，而首句强调了「{other_preview}」，请对齐 highlight 与首句口播"
                        )
    return warnings


def evaluate_episode_script(
    script: VideoScript,
    briefs: list[InvestigationBrief],
    stores: Optional[list] = None,
    profile: Optional[Any] = None,
    memory_store: Optional[Any] = None,
    exclude_parent_key: str = "",
) -> ScriptEvalReport:
    """Evaluate a multi-topic or single-topic VideoScript on a 100-point rubric."""
    topics = _group_lines_by_topic(script, briefs)
    strict_editorial = bool(getattr(profile, "strict_editorial_eval", False)) if profile is not None else False
    story_min_chars = int(getattr(profile, "story_target_chars_min", 220) or 220) if profile is not None else 220
    story_max_chars = int(getattr(profile, "story_target_chars_max", 450) or 450) if profile is not None else 450
    if strict_editorial:
        _n_content_topics = sum(
            1 for _b, _t, _ti, _tl in topics if any(not _is_greeting_or_outro(x) for x in _tl)
        )
        story_max_chars = brief_effective_story_max(story_max_chars, _n_content_topics)

    dim_hook, pt_hook = _eval_hook_transition(topics, strict_editorial=strict_editorial)
    dim_salience, pt_salience = _eval_salience_contrast(topics, strict_editorial=strict_editorial)
    dim_struct, pt_struct = _eval_narrative_structure(
        script,
        topics,
        strict_editorial=strict_editorial,
        story_target_chars_min=story_min_chars,
        story_target_chars_max=story_max_chars,
    )
    dim_concise, pt_concise = _eval_conciseness_dedup(topics)
    dim_time, pt_time = _eval_temporal_coherence(topics, script=script, strict_editorial=strict_editorial)
    dim_fact, pt_fact = _eval_broadcast_factuality(topics)

    item_source_map: dict[str, str] = {}
    if stores:
        for st in stores:
            if st is None:
                continue
            for ln in script.lines:
                eid = ln.evidence_item_id
                if eid and eid not in item_source_map:
                    try:
                        it = st.get(eid) if hasattr(st, "get") else st.load_item(eid)
                        if it and getattr(it, "source_name", None):
                            item_source_map[eid] = str(it.source_name)
                    except Exception:
                        pass

    restricted_sources = list(getattr(profile, "restricted_visual_sources", None) or []) if profile is not None else []
    compliance_warnings, compliance_deductions = _eval_visual_source_compliance(
        topics,
        restricted_sources,
        item_source_map,
    )
    if compliance_deductions:
        base_fact_avg = sum(v[0] for v in pt_fact.values()) / max(1, len(pt_fact))
        ep_compliance_penalty = min(dim_fact.max_score, sum(d for d, _ in compliance_deductions.values()))
        for tid, (ded, msgs) in compliance_deductions.items():
            cur_s, cur_issues = pt_fact[tid]
            pt_fact[tid] = (max(0.0, cur_s - ded), cur_issues + msgs)
        dim_fact.issues.extend(compliance_warnings)
        dim_fact.score = round(
            max(0.0, min(dim_fact.max_score, base_fact_avg - ep_compliance_penalty)),
            1,
        )

    # Optional direct-quote grounding check against archived source raw_text
    # 0. Mixed evidence_item_id within same (chapter_id, tts_group) -> blocking gate
    grp_items: dict[tuple[str, int], list[str]] = {}
    grp_titles: dict[tuple[str, int], tuple[str, str]] = {}
    for _brief, tid, title, t_lines in topics:
        for ln in t_lines:
            if not ln.evidence_item_id or ln.shot_type == "host_center":
                continue
            gid = ln.tts_group if ln.tts_group is not None else ln.line_id
            gkey = (ln.chapter_id, gid)
            lst = grp_items.setdefault(gkey, [])
            if ln.evidence_item_id not in lst:
                lst.append(ln.evidence_item_id)
            grp_titles.setdefault(gkey, (tid, title))
    for gkey, eids in grp_items.items():
        if len(eids) >= 2:
            tid_g, title_g = grp_titles[gkey]
            msg = f"[{title_g[:14]}] 同组混绑多信源（g={gkey[1]} 绑定 {len(eids)} 个 evidence_item_id）"
            dim_fact.issues.append(msg)
            pt_fact[tid_g][1].append(msg)

    # 0b. High-visibility non-blocking UGC weak-source review hint
    ugc_seen: set[tuple[str, str]] = set()
    _ugc_name_markers = ("知乎", "B站", "微博", "贴吧", "小红书", "虎扑", "豆瓣")
    for _brief, tid, title, t_lines in topics:
        for ln in t_lines:
            src_n = (ln.source_name or "").strip()
            if not src_n or ln.shot_type == "host_center":
                continue
            if any(m in src_n for m in _ugc_name_markers):
                ukey = (tid, src_n)
                if ukey not in ugc_seen:
                    ugc_seen.add(ukey)
                    msg = f"[{title[:14]}] 弱信源复核提示（引用 {src_n} 等 UGC 渠道，建议人工核验一手出处）"
                    dim_fact.issues.append(msg)
                    pt_fact[tid][1].append(msg)

    # Grounded direct quotes + conservative qualifier-hardening INFO check
    _cautious_qualifiers = ("应该", "外界看不到", "一度", "不足", "可能", "初步")
    if stores:
        item_texts: dict[str, str] = {}
        item_raw_texts: dict[str, str] = {}
        all_corpus_parts: list[str] = []
        for st in stores:
            if st is None:
                continue
            for ln in script.lines:
                eid = ln.evidence_item_id
                if eid and eid not in item_texts:
                    try:
                        it = st.get(eid) if hasattr(st, "get") else st.load_item(eid)
                        if it and getattr(it, "raw_text", None):
                            item_raw_texts[eid] = str(it.raw_text)
                            cleaned = _clean_text(it.raw_text)
                            item_texts[eid] = cleaned
                            all_corpus_parts.append(cleaned)
                    except Exception:
                        pass
        combined_corpus = "".join(all_corpus_parts)
        quote_re = re.compile(r"(?:“([^”]{8,})”|「([^」]{8,})」)")
        unmatched_quote_deduct = 0.0
        for _brief, tid, title, t_lines in topics:
            # Build group-level display text so co-group clauses sharing a single-sentence highlight_quote
            # (e.g. Henan Hebi + Liu Xu's "应该" in the same tts_group) do not trigger false positives.
            group_disp_map: dict[tuple[str, int], str] = {}
            for _ln in t_lines:
                _gid = _ln.tts_group if _ln.tts_group is not None else _ln.line_id
                _gk = (_ln.chapter_id, _gid)
                group_disp_map[_gk] = f"{group_disp_map.get(_gk, '')}{(_ln.display_text or '').strip()}"
            seen_qual_keys: set[tuple[str, int, str]] = set()
            for ln in t_lines:
                disp = (ln.display_text or "").strip()
                gid_cur = ln.tts_group if ln.tts_group is not None else ln.line_id
                group_disp = group_disp_map.get((ln.chapter_id, gid_cur), disp)
                # Qualifier-hardening check (sentence-level window inside highlight_quote, checked against whole tts_group)
                hq = (ln.highlight_quote or "").strip()
                if hq and disp:
                    hq_sents = [s.strip() for s in re.split(r"(?<=[。！？；])(?![”’）」』》】\"'])", hq) if s.strip()] or [hq]
                    disp_c = _clean_text(disp)
                    disp_bi = {disp_c[i : i + 2] for i in range(max(0, len(disp_c) - 1))}
                    best_hq_sent = ""
                    best_ov = 0.0
                    has_anchor = False
                    for hs in hq_sents:
                        hs_c = _clean_text(hs)
                        if not hs_c:
                            continue
                        hs_bi = {hs_c[i : i + 2] for i in range(max(0, len(hs_c) - 1))}
                        ov = len(disp_bi & hs_bi) / max(1, min(len(disp_bi), len(hs_bi))) if (disp_bi and hs_bi) else 0.0
                        anchor4 = any(disp_c[i : i + 4] in hs_c for i in range(0, max(0, len(disp_c) - 3)))
                        if (ov, int(anchor4)) > (best_ov, int(has_anchor)):
                            best_ov = ov
                            has_anchor = anchor4
                            best_hq_sent = hs
                    if best_hq_sent and (best_ov >= 0.25 or has_anchor):
                        for qual in _cautious_qualifiers:
                            if qual in best_hq_sent and qual not in group_disp:
                                qkey = (tid, gid_cur, qual)
                                if qkey in seen_qual_keys:
                                    break
                                seen_qual_keys.add(qkey)
                                msg = f"[{title[:14]}] 口径复核提示（原文含谨慎限定词“{qual}”，正文未保留）：「{disp[:22]}」"
                                dim_fact.issues.append(msg)
                                pt_fact[tid][1].append(msg)
                                break
                for qm in quote_re.finditer(disp):
                    q_raw = (qm.group(1) or qm.group(2) or "").strip()
                    q_clean = _clean_text(q_raw)
                    if len(q_clean) < 8:
                        continue
                    target_text = item_texts.get(ln.evidence_item_id or "", "") or combined_corpus
                    if not target_text:
                        continue
                    # Grounded if full clean quote or at least 60% of 6-char windows appear in source
                    if q_clean not in target_text:
                        win = 6
                        chunks = [q_clean[i : i + win] for i in range(0, max(1, len(q_clean) - win + 1), 3)]
                        hit_ratio = sum(1 for c in chunks if c in target_text) / max(1, len(chunks))
                        if hit_ratio < 0.6:
                            msg = f"[{title[:14]}] 直接引语未在对应原文命中：「{q_raw[:22]}」"
                            dim_fact.issues.append(msg)
                            pt_fact[tid][1].append(msg)
                            unmatched_quote_deduct = min(6.0, unmatched_quote_deduct + 2.0)
                            pt_fact[tid] = (max(0.0, pt_fact[tid][0] - 2.0), pt_fact[tid][1])
        if unmatched_quote_deduct > 0:
            dim_fact.score = round(max(0.0, dim_fact.score - unmatched_quote_deduct), 2)

    news_photo_warnings = _eval_news_photo_sources(script, stores, min_chars=300)

    # Collect hard structural blocking issues (mid-line period, trailing dunhao, source mismatch, mixed group, missing quote, dead photo item, severe voice/display mismatch)
    blocking_markers = (
        "字幕中置句号残留",
        "顿号行尾劈行",
        "信源层级错配",
        "红线卡绑定无表头裸统计表行",
        "同组混绑多信源",
        "直接引语未在对应原文命中",
        "news_photo绑定信源失联",
        "字幕与口播严重不一致",
    )
    blocking_issues: list[str] = []
    for iss in dim_fact.issues + news_photo_warnings:
        if any(m in iss for m in blocking_markers) and iss not in blocking_issues:
            blocking_issues.append(iss)

    dimensions = [dim_hook, dim_salience, dim_struct, dim_concise, dim_time, dim_fact]
    total_score = round(sum(d.score for d in dimensions), 1)
    grade = _grade_for_score(total_score)

    topic_summaries: list[TopicEvalSummary] = []
    for _brief, tid, title, _t_lines in topics:
        t_total = (
            pt_hook[tid][0]
            + pt_salience[tid][0]
            + pt_struct[tid][0]
            + pt_concise[tid][0]
            + pt_time[tid][0]
            + pt_fact[tid][0]
        )
        t_issues = (
            pt_hook[tid][1]
            + pt_salience[tid][1]
            + pt_struct[tid][1]
            + pt_concise[tid][1]
            + pt_time[tid][1]
            + pt_fact[tid][1]
        )
        topic_summaries.append(
            TopicEvalSummary(
                topic_id=tid,
                title=title,
                score=round(max(0.0, min(100.0, t_total)), 1),
                issues=t_issues,
            )
        )

    high_risk_pronunciations = _scan_high_risk_pronunciations(
        script,
        pronunciation_dict_path=getattr(profile, "pronunciation_dict_path", None) if profile is not None else None,
    )

    # Collect ALL unique issues across compliance, photo warnings, and every dimension (no silent drop)
    ordered_dims = sorted(dimensions, key=lambda d: (d.score / max(1.0, d.max_score)))
    all_issues: list[str] = []
    seen_all: set[str] = set()
    for iss in compliance_warnings + news_photo_warnings:
        if iss not in seen_all:
            seen_all.add(iss)
            all_issues.append(iss)
    for d in dimensions:
        for iss in d.issues:
            if iss not in seen_all:
                seen_all.add(iss)
                all_issues.append(iss)

    # Round-robin top_issues summary across chapters (max 2 per chapter first, then fill) so Chapter 1 can't starve others
    top_issues: list[str] = []
    seen: set[str] = set()
    for cw in compliance_warnings + news_photo_warnings:
        if cw not in seen:
            seen.add(cw)
            top_issues.append(cw)
        if len(top_issues) >= 8:
            break
    if len(top_issues) < 8:
        ch_buckets: dict[str, list[str]] = {}
        for t in topic_summaries:
            ch_buckets[t.title[:14]] = [iss for iss in t.issues if iss not in seen]
        for rnd in range(2):
            for _k, b_list in ch_buckets.items():
                if rnd < len(b_list) and b_list[rnd] not in seen:
                    seen.add(b_list[rnd])
                    top_issues.append(b_list[rnd])
                    if len(top_issues) >= 8:
                        break
            if len(top_issues) >= 8:
                break
    if len(top_issues) < 8:
        for d in ordered_dims:
            for iss in d.issues:
                if iss not in seen:
                    seen.add(iss)
                    top_issues.append(iss)
                if len(top_issues) >= 8:
                    break
            if len(top_issues) >= 8:
                break

    weakest = ordered_dims[0]
    if total_score >= 82.0:
        summary = (
            f"文稿综合得分 {total_score}/100（{grade}级），整体符合专业播报标准；"
            f"相对可优化项为「{weakest.name}」（{weakest.score}/{weakest.max_score:g}）。"
        )
    else:
        summary = (
            f"文稿综合得分 {total_score}/100（{grade}级），主要短板集中在「{weakest.name}」"
            f"（{weakest.score}/{weakest.max_score:g}），共检出 {sum(len(d.issues) for d in dimensions)} 项待优化问题。"
        )

    # Compute Reference-Info 100-ep diagnostic indicators
    ai_cliche_hits = 0
    notable_total = 0
    topics_with_quote = 0
    depth_eligible = 0
    depth_hit = 0
    for brief, _tid, _title, t_lines in topics:
        topic_text = "，".join(ln.display_text for ln in t_lines if not _is_greeting_or_outro(ln))
        ai_cliche_hits += sum(topic_text.count(p) for p in _AI_EVAL_CLICHES)
        ai_cliche_hits += len(_HOLLOW_ELEVATION_RE.findall(topic_text))
        notable_total += topic_text.count("值得注意的是")
        if _has_real_spoken_quote(topic_text):
            topics_with_quote += 1
        if brief is not None:
            d_claims = [c for c in brief.claims if c.evidence_role in _DEPTH_AMMO_ROLES]
            if d_claims:
                depth_eligible += 1
                emitted_cids = {ln.claim_id for ln in t_lines if ln.claim_id}
                if any(dc.claim_id in emitted_cids for dc in d_claims):
                    depth_hit += 1
    if notable_total >= 2:
        ai_cliche_hits += notable_total - 1
    direct_quote_ratio = round(topics_with_quote / max(1, len(topics)), 3)
    depth_ammo_coverage = round(depth_hit / depth_eligible, 3) if depth_eligible > 0 else 1.0
    de_template_score = round(max(0.0, 100.0 - 15.0 * ai_cliche_hits), 1)

    continuity_issues: list[dict[str, Any]] = []
    if memory_store is not None and briefs:
        ref_d = _infer_episode_reference_date(topics, script=script)
        c_records, c_fails, c_warns = evaluate_continuity_delta_gate(
            briefs,
            memory_store,
            ref_date=ref_d,
            exclude_parent_key=exclude_parent_key,
        )
        continuity_issues.extend(c_records)
        for cf in c_fails:
            if cf not in blocking_issues:
                blocking_issues.append(cf)
            if cf not in all_issues:
                all_issues.insert(0, cf)
            if cf not in top_issues:
                top_issues.insert(0, cf)
        for cw in c_warns:
            if cw not in all_issues:
                all_issues.append(cw)

    # Non-blocking deterministic Chinese AI-ism Linter (warnings-only; never alters rubric scores)
    ai_slop_warnings: list[str] = []
    all_narrative_sents: list[str] = []
    for _brief, _tid, title, t_lines in topics:
        content_lines = [
            (ln.display_text or "").strip()
            for ln in t_lines
            if not _is_greeting_or_outro(ln) and (ln.display_text or "").strip()
        ]
        if not content_lines:
            continue
        joined_topic = "".join(content_lines)
        semantic_topic_sents = [
            s.strip() for s in _SLOP_SENT_SPLIT_RE.split(joined_topic) if s.strip()
        ]
        all_narrative_sents.extend(semantic_topic_sents)
        topic_lint = lint_chinese_ai_slop(
            "\n".join(content_lines),
            sentences=semantic_topic_sents,
            context_label=title[:14],
            check_ending=True,
        )
        for w in topic_lint["warnings"]:
            if w not in ai_slop_warnings:
                ai_slop_warnings.append(w)
    if len(topics) >= 2 and len(all_narrative_sents) >= 6:
        ep_var_lint = lint_chinese_ai_slop(
            "",
            sentences=all_narrative_sents,
            context_label="全片节奏",
            check_ending=False,
        )
        for w in ep_var_lint["warnings"]:
            if w not in ai_slop_warnings:
                ai_slop_warnings.append(w)

    # Non-blocking check for oversized explicit tts_group blocks (causes TTS instability & stuck cards)
    oversized_tts_group_warnings: list[str] = []
    grp_buckets: dict[str, list[ScriptLine]] = {}
    for ln in script.lines:
        raw_grp = getattr(ln, "tts_group", None)
        if raw_grp is None:
            continue
        grp = str(raw_grp).strip()
        if not grp:
            continue
        grp_buckets.setdefault(grp, []).append(ln)
    for grp, g_lines in grp_buckets.items():
        merged_txt = "".join((x.display_text or "").strip() for x in g_lines)
        plain_len = len(re.sub(r"\s+", "", merged_txt))
        sent_cnt = len(re.findall(r"[。！？!?]", merged_txt))
        if plain_len > 75 or sent_cnt > 3 or len(g_lines) > 3:
            oversized_tts_group_warnings.append(
                f"tts_group={grp} 偏长（{len(g_lines)} 行 / {plain_len} 字 / {sent_cnt} 句），"
                "建议拆分为 <=2 句且 <=70 字，避免配音波动与静态卡滞留"
            )

    # Non-blocking visual card date consistency & highlight alignment checks
    visual_card_warnings = _eval_visual_card_consistency(script, topics)
    for vcw in visual_card_warnings:
        if vcw not in all_issues:
            all_issues.append(vcw)
        if vcw not in top_issues and len(top_issues) < 8:
            top_issues.append(vcw)

    # Non-blocking Charter editorial depth reminder: >2 pure one-sided official press-release chapters
    editorial_depth_warnings: list[str] = []
    one_sided_titles: list[str] = []
    for _brief, _tid, title, t_lines in topics:
        topic_text = "，".join(ln.display_text for ln in t_lines if not _is_greeting_or_outro(ln))
        if _is_one_sided_press_release_chapter(topic_text):
            one_sided_titles.append(title[:14])
    if len(one_sided_titles) > 2:
        ed_msg = (
            f"全片纯单边官方通稿章节达 {len(one_sided_titles)} 条"
            f"（超过宪法上限 2 条：{'、'.join(one_sided_titles[:4])}），"
            "建议补充纵向/横向对照、真实人物原话或微观算账切口"
        )
        editorial_depth_warnings.append(ed_msg)
        if ed_msg not in all_issues:
            all_issues.append(ed_msg)

    # Non-blocking 8–12 minute volume gate (strict editorial / 《引线简报》 only)
    duration_warnings: list[str] = []
    duration_notices: list[str] = []
    est_duration_min = 0.0
    total_spoken_chars = 0
    if strict_editorial:
        duration_warnings, duration_notices, est_duration_min, total_spoken_chars = _eval_brief_duration(
            topics, script, profile
        )
        for dw in duration_warnings:
            if dw not in all_issues:
                all_issues.append(dw)

    return ScriptEvalReport(
        total_score=total_score,
        grade=grade,
        dimensions=dimensions,
        topics=topic_summaries,
        summary=summary,
        top_issues=top_issues,
        all_issues=all_issues,
        blocking_issues=blocking_issues,
        compliance_warnings=compliance_warnings,
        news_photo_warnings=news_photo_warnings,
        high_risk_pronunciations=high_risk_pronunciations,
        ai_slop_warnings=ai_slop_warnings,
        oversized_tts_group_warnings=oversized_tts_group_warnings,
        visual_card_warnings=visual_card_warnings,
        editorial_depth_warnings=editorial_depth_warnings,
        continuity_issues=continuity_issues,
        ai_cliche_hits=ai_cliche_hits,
        depth_ammo_coverage=depth_ammo_coverage,
        direct_quote_ratio=direct_quote_ratio,
        de_template_score=de_template_score,
        duration_warnings=duration_warnings,
        duration_notices=duration_notices,
        estimated_duration_min=est_duration_min,
        total_spoken_chars=total_spoken_chars,
    )


def format_eval_markdown(report: ScriptEvalReport) -> str:
    """Format a ScriptEvalReport as a concise editorial Markdown report."""
    lines: list[str] = [
        f"## 文稿专业评分：{report.total_score:.1f}/100（{report.grade}级）",
        "",
        report.summary,
        "",
        f"- 去模板化得分：**{report.de_template_score:.1f}/100**（AI 评价腔命中 `{report.ai_cliche_hits}` 次）",
        f"- 纵深弹药覆盖率：**{report.depth_ammo_coverage:.0%}** ｜ 原话直引覆盖率：**{report.direct_quote_ratio:.0%}**",
        "",
        "### 六维得分",
        "",
        "| 维度 | 得分 | 满分 | 主要问题 |",
        "| --- | ---: | ---: | --- |",
    ]
    for d in report.dimensions:
        issue_preview = "；".join(d.issues[:2]) if d.issues else "无明显问题"
        lines.append(f"| {d.name} (`{d.key}`) | {d.score:.1f} | {d.max_score:.0f} | {issue_preview} |")

    if report.topics:
        lines.extend(["", "### 分条评分", ""])
        for t in report.topics:
            t_iss = f" — {'；'.join(t.issues[:2])}" if t.issues else " — 表现良好"
            lines.append(f"- **{t.title}**（`{t.topic_id}`）：**{t.score:.1f}/100**{t_iss}")

    if report.compliance_warnings:
        lines.extend(["", "### 高优先级合规告警", ""])
        for cw in report.compliance_warnings:
            lines.append(f"- {cw}")

    if report.continuity_issues:
        lines.extend(["", "### 连续性防冷饭门禁（`delta_fact` 核验）", ""])
        for ci in report.continuity_issues:
            df = f"｜delta_fact：「{ci['delta_fact']}」" if ci.get("delta_fact") else ""
            lines.append(f"- **[{ci.get('level', 'INFO')}]** {ci.get('message', '')}{df}")

    if report.ai_slop_warnings:
        lines.extend(["", "### 去 AI 味质检提醒（仅告警）", ""])
        for sw in report.ai_slop_warnings:
            lines.append(f"- {sw}")

    if report.oversized_tts_group_warnings:
        lines.extend(["", "### `tts_group` 长度提醒（仅告警）", ""])
        for gw in report.oversized_tts_group_warnings:
            lines.append(f"- {gw}")

    if report.visual_card_warnings:
        lines.extend(["", "### 数据图卡一致性提醒（日期/高亮对位）", ""])
        for vcw in report.visual_card_warnings:
            lines.append(f"- {vcw}")

    if report.editorial_depth_warnings:
        lines.extend(["", "### 编辑深度与反纯通稿提醒（对齐宪法）", ""])
        for edw in report.editorial_depth_warnings:
            lines.append(f"- {edw}")

    if report.duration_warnings or report.duration_notices:
        lines.extend(
            [
                "",
                f"### 体量与时长提醒（8–12 分钟口径，估算 {report.estimated_duration_min:.1f} 分钟 / {report.total_spoken_chars} 字）",
                "",
            ]
        )
        for dw in report.duration_warnings:
            lines.append(f"- {dw}")
        for dn in report.duration_notices:
            lines.append(f"- （提示）{dn}")

    if report.top_issues:
        lines.extend(["", "### 优先修复项", ""])
        for iss in report.top_issues:
            lines.append(f"- {iss}")

    return "\n".join(lines) + "\n"
