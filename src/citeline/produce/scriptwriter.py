"""Scriptwriter and OmniVoice TTS bridge for 03_produce."""

from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import tempfile
import wave
from pathlib import Path
from typing import Any, Literal, Optional

from pydantic import BaseModel, Field

from citeline.produce.profiles import REFERENCE_PROFILE, ShowProfile
from citeline.schema.models import ActorLevel, CitationSpan, FactClaim, InvestigationBrief, InvestigationDepth, UnifiedItem
from citeline.storage.archive import ArchiveStore

_MEDIA_INSTITUTION_MARKERS = (
    "新闻",
    "日报",
    "晚报",
    "晨报",
    "时报",
    "广播",
    "电视",
    "卫视",
    "融媒",
    "发布",
    "政务",
    "观察",
    "澎湃",
    "财新",
    "新华",
    "央视",
    "央广",
    "人民",
    "中新",
    "早报",
    "官微",
    "官方",
    "公安",
    "教育",
    "应急",
    "财政",
    "司法",
    "法院",
    "检察",
    "卫健",
    "政府",
    "安委会",
)
_UGC_PLATFORM_HOSTS = ("bilibili.com", "douyin.com", "xiaohongshu.com", "weibo.com", "zhihu.com")
_UGC_SOURCE_PREFIXES = ("B站-", "抖音-", "小红书-", "微博-", "知乎-")


def is_low_credibility_ugc_source(
    source_name: str,
    url: str = "",
    *,
    item: Optional[UnifiedItem] = None,
) -> bool:
    """Generically identify unverified personal UGC/repost accounts without hardcoding names."""
    if item is not None and item.actor_level in (
        ActorLevel.CENTRAL_GOV,
        ActorLevel.LOCAL_GOV,
        ActorLevel.CENTRAL_MEDIA,
        ActorLevel.LOCAL_MEDIA,
    ):
        return False
    src = (source_name or "").strip()
    low_url = (url or "").lower()
    is_ugc_platform = any(src.startswith(p) for p in _UGC_SOURCE_PREFIXES) or any(
        h in low_url for h in _UGC_PLATFORM_HOSTS
    )
    if not is_ugc_platform:
        return False
    if any(marker in src for marker in _MEDIA_INSTITUTION_MARKERS):
        return False
    return True


def clause_quote_overlap(clause: str, quote: str) -> float:
    """Return bigram overlap ratio [0, 1] between a narration clause and a citation quote."""
    c_clean = re.sub(r"[，。；！？、：“”‘’《》\s]", "", clause or "")
    q_clean = re.sub(r"[，。；！？、：“”‘’《》\s]", "", quote or "")
    if len(c_clean) < 2 or len(q_clean) < 2:
        return 0.0
    bg_c = {c_clean[i : i + 2] for i in range(len(c_clean) - 1)}
    bg_q = {q_clean[i : i + 2] for i in range(len(q_clean) - 1)}
    return len(bg_c & bg_q) / max(1, len(bg_c))


_CLAUSE_NUM_RE = re.compile(r"\d+(?:\.\d+)?%?")


def _extract_clause_numbers(text: str) -> list[str]:
    """Extract numeric tokens (excluding bare 4-digit years) that anchor a factual clause."""
    nums = []
    for tok in _CLAUSE_NUM_RE.findall(text or ""):
        plain = tok.rstrip("%")
        if len(plain) == 4 and plain.startswith(("19", "20")) and not tok.endswith("%"):
            continue
        nums.append(tok)
    return nums


def _citation_match_score(clause: str, quote: str) -> float:
    """Combine bigram overlap with exact numeric-token coverage for clause->citation binding."""
    base = clause_quote_overlap(clause, quote)
    nums = _extract_clause_numbers(clause)
    if not nums:
        return base
    q = quote or ""
    hits = sum(1 for tok in nums if tok in q or tok.rstrip("%") in q)
    return base + 0.45 * (hits / len(nums))


def _locate_exact_span_in_raw_text(clause: str, raw_text: str) -> Optional[str]:
    """Locate the exact original sentence/sub-clause in raw_text matching clause numbers & wording.

    Returns a verbatim substring of ``raw_text`` (12-80 chars) so Playwright highlights the
    exact spoken fact even when the upstream claim citation truncated a trailing sub-clause.
    """
    if not clause or not raw_text:
        return None
    nums = _extract_clause_numbers(clause)
    # Build verbatim candidate spans from sentence/semicolon segments and 1-2 comma windows
    candidates: list[str] = []
    for seg in re.split(r"[。！？；\n]+", raw_text):
        seg_s = seg.strip()
        if len(seg_s) < 8:
            continue
        if len(seg_s) <= 80:
            candidates.append(seg_s)
        parts = [p.strip() for p in re.split(r"[，,]", seg_s) if p.strip()]
        for i in range(len(parts)):
            single = parts[i]
            if 8 <= len(single) <= 80 and single in raw_text:
                candidates.append(single)
            if i + 1 < len(parts):
                start_pos = seg_s.find(parts[i])
                end_pos = seg_s.find(parts[i + 1], start_pos + len(parts[i]))
                if start_pos != -1 and end_pos != -1:
                    pair = seg_s[start_pos : end_pos + len(parts[i + 1])].strip()
                    if 10 <= len(pair) <= 85 and pair in raw_text:
                        candidates.append(pair)
    if not candidates:
        return None

    best_span: Optional[str] = None
    best_score = 0.0
    for cand in candidates:
        if nums:
            num_hits = sum(1 for tok in nums if tok in cand or tok.rstrip("%") in cand)
            if num_hits == 0:
                continue
            num_ratio = num_hits / len(nums)
        else:
            num_ratio = 0.0
        bg = clause_quote_overlap(clause, cand)
        # Prefer tighter spans on near-ties so the red underline is surgical rather than a whole paragraph
        length_bonus = 0.04 if len(cand) <= 45 else 0.0
        score = bg + 0.65 * num_ratio + length_bonus
        if score > best_score:
            best_score = score
            best_span = cand

    if best_span is None:
        return None
    min_bg = 0.25 if nums else 0.45
    if clause_quote_overlap(clause, best_span) < min_bg:
        return None
    return best_span


def _pick_best_citation_for_clause(
    clause: str,
    citations: list[CitationSpan],
    store: ArchiveStore,
    *,
    allow_ugc_sources: bool = False,
    prev_citation: Optional[CitationSpan] = None,
) -> CitationSpan:
    """Bind each spoken clause to its best-matching citation with tie-break continuity."""
    if len(citations) == 1:
        return citations[0]
    eligible = [
        cit
        for cit in citations
        if allow_ugc_sources
        or not is_low_credibility_ugc_source(
            (store.get(cit.item_id).source_name if store.get(cit.item_id) else ""),
            (store.get(cit.item_id).url if store.get(cit.item_id) else ""),
            item=store.get(cit.item_id),
        )
    ] or citations
    scored = [(cit, _citation_match_score(clause, cit.quote)) for cit in eligible]
    best_cit, best_score = max(scored, key=lambda pair: pair[1])
    if prev_citation is not None:
        for cit, sc in scored:
            if cit.item_id == prev_citation.item_id and cit.quote == prev_citation.quote:
                # Preserve visual continuity on ties / near-ties instead of jumping back to cit[0]
                if best_score - sc <= 0.04:
                    return cit
                break
    return best_cit


def _resolve_clause_evidence(
    clause: str,
    claim: FactClaim,
    store: Optional[ArchiveStore],
    *,
    allow_ugc_sources: bool = False,
    prev_citation: Optional[CitationSpan] = None,
) -> tuple[Optional[CitationSpan], Optional[str], Optional[str]]:
    """Resolve (matched_citation, exact_highlight_quote, source_name) for one spoken clause.

    1. Picks the best citation with numeric-coverage weighting and previous-clause tie continuity.
    2. If the spoken clause carries concrete numbers missing from ``best_cit.quote`` (e.g. an
       upstream truncated citation) or has low overlap, dynamically re-anchors ``highlight_quote``
       to the verbatim matching sentence in the verified ``item.raw_text``.
    """
    if not claim.citations:
        return (None, None, None)
    if store is None:
        best_cit = max(claim.citations, key=lambda c: _citation_match_score(clause, c.quote))
        return (best_cit, best_cit.quote, "公开报道")

    best_cit = _pick_best_citation_for_clause(
        clause,
        claim.citations,
        store,
        allow_ugc_sources=allow_ugc_sources,
        prev_citation=prev_citation,
    )
    best_item = store.get(best_cit.item_id)
    src_name = best_item.source_name if best_item else "公开报道"
    chosen_quote = best_cit.quote

    nums = _extract_clause_numbers(clause)
    missing_num = any((tok not in chosen_quote and tok.rstrip("%") not in chosen_quote) for tok in nums)
    low_overlap = clause_quote_overlap(clause, chosen_quote) < 0.30

    if missing_num or low_overlap:
        # Search best_cit's raw_text first, then other non-UGC citations in this claim
        search_cits = [best_cit] + [
            c for c in claim.citations if not (c.item_id == best_cit.item_id and c.quote == best_cit.quote)
        ]
        for cand_cit in search_cits:
            cand_item = store.get(cand_cit.item_id)
            if not cand_item or not cand_item.raw_text:
                continue
            if not allow_ugc_sources and is_low_credibility_ugc_source(
                cand_item.source_name, cand_item.url, item=cand_item
            ):
                continue
            reanchored = _locate_exact_span_in_raw_text(clause, cand_item.raw_text)
            if reanchored and _citation_match_score(clause, reanchored) > _citation_match_score(clause, chosen_quote) + 0.08:
                return (cand_cit, reanchored, cand_item.source_name or src_name)

    return (best_cit, chosen_quote, src_name)


_SHORT_LABEL_PREFIX_RE = re.compile(
    r"^(?:真实信源|事实核查|关于|[\u4e00-\u9fff]{2,8}(?:早报|晚报|快讯|午报|电报|聚焦)\s*[｜|：:]\s*|"
    r"(?:国家统计局|国家发改委|国家医保局|国家能源局|中国政府网|新华社|人民网|国务院|外交部|商务部|工信部|财政部)\s*[：:]\s*|"
    r"20\d{2}年(?:前?\d+个?月|\d+月份|\d+月)?)"
)


def _visual_cn_len(text: str) -> float:
    return sum(0.55 if ord(ch) < 128 else 1.0 for ch in text)


def _trim_without_mid_token(text: str, max_visual: float) -> str:
    """Trim text to max_visual Chinese-equivalent width without slicing ASCII words or numbers in half."""
    if _visual_cn_len(text) <= max_visual:
        return text
    acc = 0.0
    cut = len(text)
    for idx, ch in enumerate(text):
        w = 0.55 if ord(ch) < 128 else 1.0
        if acc + w > max_visual:
            cut = idx
            break
        acc += w
    # Back off if we landed mid-ASCII word/number (e.g. "CPI" -> "CP" or "927" -> "92")
    while cut > 2 and cut < len(text) and text[cut - 1].isascii() and text[cut - 1].isalnum() and text[cut].isascii() and text[cut].isalnum():
        cut -= 1
    return text[:cut].rstrip("与和及的：:，, ")


def make_clean_short_label(brief: InvestigationBrief, *, max_len: int = 7) -> str:
    """Derive a complete, human-readable 4-7 char chapter label without mid-word or mid-number truncation."""
    if brief.short_label and brief.short_label.strip():
        return _trim_without_mid_token(brief.short_label.strip(), max_len + 1.2)
    s = (brief.title or "").strip()
    for _ in range(3):
        nxt = _SHORT_LABEL_PREFIX_RE.sub("", s).strip()
        if nxt == s:
            break
        s = nxt
    s = re.sub(r"^(贵州|中国)", "", s)
    s = re.sub(r"[《》“”\"'：:｜|]", "", s)
    s = re.sub(r"(事实核查|争议报道|引才争议|核查|致\d+人遇难|致\d+死|事故|同比上涨[\d.]+%|同比下降[\d.]+%)$", "", s).strip()
    if len(s) <= max_len:
        return s or brief.title[:max_len]
    # Remove intermediate highway/admin modifiers before snapping to semantic suffixes
    compact = re.sub(r"[\u4e00-\u9fff]{1,2}高速(?:公路)?", "", s)
    if 3 <= len(compact) <= max_len:
        return compact
    # Prefer snapping to natural 2-4 char semantic suffixes rather than slicing a word in half
    for suffix in (
        "师范生",
        "隧道火灾",
        "火灾",
        "典型案例",
        "管理办法",
        "泄题",
        "预付",
        "消费价格",
        "公诉",
        "反腐",
        "腐败",
        "条例",
        "通报",
        "争议",
        "事件",
        "风波",
    ):
        pos = s.find(suffix)
        if pos != -1:
            if pos + len(suffix) <= max_len + 1:
                return s[: pos + len(suffix)]
            if len(s[:2] + suffix) <= max_len + 1:
                return s[:2] + suffix
    # Split on whitespace/punctuation and pick cleanest lead phrase
    parts = [p for p in re.split(r"[\s，,；;]+", s) if len(p) >= 2]
    if parts and _visual_cn_len(parts[0]) <= max_len + 1.2:
        return parts[0]
    return _trim_without_mid_token(s, max_len + 0.5)


class ChapterSpec(BaseModel):
    """Bottom progress-bar chapter segment."""

    chapter_id: str
    label: str = Field(description="Short 2-6 char label for the chapter bar.")
    title: str


class ScriptLine(BaseModel):
    """Single spoken + subtitled line synchronized with TTS timeline."""

    line_id: int
    chapter_id: str
    claim_id: Optional[str] = None
    display_text: str = Field(description="Clean subtitle text (ideally 8-16 Chinese chars).")
    spoken_text: str = Field(description="TTS-friendly spoken Chinese text.")
    evidence_item_id: Optional[str] = None
    highlight_quote: Optional[str] = None
    depth_level: Optional[str] = None
    actor: Optional[str] = None
    event_time: Optional[str] = None
    source_name: Optional[str] = None
    shot_type: Literal["host_center", "news_photo", "editorial_clipping"] = Field(
        default="editorial_clipping",
        description="Broadcast visual shot grammar: host_center (intro/outro), news_photo (lead photo), or editorial_clipping.",
    )
    tts_group: Optional[int] = Field(
        default=None,
        description="Index into merged TTS timeline.json sentences when multiple subtitle clauses share one TTS utterance.",
    )
    visual_card_id: Optional[str] = Field(
        default=None,
        description="Optional VisualDataCardSpec.card_id (chart/table card) bound to this line.",
    )


class VideoScript(BaseModel):
    """Complete narration script and evidence bindings for one video slice."""

    topic_id: str
    title: str
    chapters: list[ChapterSpec]
    lines: list[ScriptLine]


_DIGIT_CH = {"0": "零", "1": "一", "2": "二", "3": "三", "4": "四", "5": "五", "6": "六", "7": "七", "8": "八", "9": "九"}


def _int_to_cn_wan(num: int) -> str:
    """Convert 5-8 digit integers (e.g. 416464) into clear spoken Chinese with 万 (41万6464) so TTS never misreads."""
    wan, rem = divmod(num, 10000)
    if rem == 0:
        return f"{wan}万"
    if rem < 1000:
        return f"{wan}万零{rem}"
    return f"{wan}万{rem}"


def _normalize_spoken_text(text: str) -> str:
    """Convert symbols/punctuation/years/large numbers into natural spoken Chinese for TTS."""
    s = text.strip()
    s = re.sub(r"(\d{4})年", lambda m: "".join(_DIGIT_CH[ch] for ch in m.group(1)) + "年", s)
    # Convert date/number ranges like "1—10月" or "1-11月" to "1至10月" before replacing em-dash
    s = re.sub(r"(\d+)\s*[—–\-]\s*(\d+)", r"\1至\2", s)
    # Convert 5-8 digit integers before units (e.g. 416464亿元 -> 41万6464亿元) so TTS reads them cleanly
    s = re.sub(r"(?<!\d)(\d{5,8})(?=(?:亿元|万元|元|吨|千瓦|辆|套|家|人|名|条|件))", lambda m: _int_to_cn_wan(int(m.group(1))), s)
    s = re.sub(r"(\d+(?:\.\d+)?)%", r"百分之\1", s)
    s = s.replace("《", "").replace("》", "")
    s = s.replace("“", "").replace("”", "")
    s = s.replace("‘", "").replace("’", "")
    s = s.replace('"', "").replace("—", "，").replace("–", "至")
    s = re.sub(r"\s+", " ", s).strip()
    return s


_SPOKEN_TITLE_PREFIX_RE = re.compile(
    r"^(?:真实信源|事实核查|[\u4e00-\u9fff]{2,8}(?:早报|晚报|快讯|午报|电报|聚焦|简报|日报|周报))\s*[｜|：:]\s*"
)


def _clean_spoken_title(title: str) -> str:
    """Clean raw web/column prefixes and double-column spaces for natural broadcast narration."""
    s = (title or "").strip()
    for _ in range(3):
        nxt = _SPOKEN_TITLE_PREFIX_RE.sub("", s).strip()
        if nxt == s:
            break
        s = nxt
    s = re.sub(r"(?:事实核查|核查)$", "", s).strip()
    # Replace double-column web headline spaces between Chinese/numeric segments with Chinese comma
    s = re.sub(r"(?<=[\u4e00-\u9fff0-9%])\s+(?=[\u4e00-\u9fff])", "，", s)
    s = re.sub(r"\s+", " ", s).strip(" ，,：:|｜")
    return s or (title or "").strip()


_YEAR_RE = re.compile(r"(20\d{2})年")
_YTD_MONTH_RE = re.compile(r"(?:前(\d{1,2})个月|1\s*[—–\-至到]\s*(\d{1,2})月)")
_SINGLE_MONTH_RE = re.compile(r"(?<!前)(?<![—–\-至到\d])(\d{1,2})月份?(?![—–\-至到])")


def _extract_title_temporal_anchor(title: str) -> tuple[Optional[int], Optional[int], bool]:
    """Extract (year, month, is_ytd) from a brief title, e.g. '2026年11月' or '前11个月'."""
    s = title or ""
    ym = _YEAR_RE.search(s)
    year = int(ym.group(1)) if ym else None
    ytd = _YTD_MONTH_RE.search(s)
    if ytd:
        month = int(ytd.group(1) or ytd.group(2))
        if 1 <= month <= 12:
            return (year, month, True)
    sm = _SINGLE_MONTH_RE.search(s)
    if sm:
        month = int(sm.group(1))
        if 1 <= month <= 12:
            return (year, month, False)
    return (year, None, False)


def _temporal_anchor_match_tier(claim: FactClaim, title: str) -> int:
    """Return 2 (matches title time anchor), 1 (neutral/no conflict), or 0 (stale/prior-month mismatch)."""
    t_year, t_month, t_is_ytd = _extract_title_temporal_anchor(title)
    st = claim.statement or ""
    if t_month is None:
        if t_year is not None:
            if f"{t_year}年" in st or (claim.event_time and claim.event_time.year == t_year):
                return 2
            other_years = [int(y) for y in _YEAR_RE.findall(st)]
            if other_years and t_year not in other_years:
                return 0
        return 1

    ytd_months = [int(m1 or m2) for m1, m2 in _YTD_MONTH_RE.findall(st) if 1 <= int(m1 or m2) <= 12]
    single_months = [int(m) for m in _SINGLE_MONTH_RE.findall(st) if 1 <= int(m) <= 12]
    mentioned_months = set(ytd_months + single_months)

    if t_is_ytd:
        if t_month in ytd_months or t_month in mentioned_months:
            return 2
    else:
        if t_month in single_months or t_month in ytd_months:
            return 2

    if mentioned_months and t_month not in mentioned_months:
        return 0

    if claim.event_time is not None:
        if claim.event_time.month == t_month and (t_year is None or claim.event_time.year == t_year):
            return 2
        if t_year is not None and claim.event_time.year == t_year and claim.event_time.month < t_month:
            return 0
    return 1


_CONTRAST_MARKERS = (
    "首次",
    "转为",
    "由降转涨",
    "由涨转降",
    "创新高",
    "创新低",
    "跃升",
    "突破",
    "翻倍",
    "其中",
    "分别",
    "个百分点",
)
_SCALE_UNITS_RE = re.compile(r"\d+(?:\.\d+)?\s*(?:%|亿元|万元|万|千瓦|吨|个统筹地区|件|起|人|名|家)")


def _numeric_contrast_bonus(statement: str) -> float:
    """Score concrete numeric specificity and high-contrast reversals/breakdowns."""
    st = statement or ""
    score = 0.0
    nums = _SCALE_UNITS_RE.findall(st)
    score += min(len(nums), 4) * 1.0
    if "%" in st:
        score += 1.0
    if any(w in st for w in ("上涨", "增长", "上升")) and any(w in st for w in ("下降", "下跌", "回落", "减少")):
        score += 1.5
    for m in _CONTRAST_MARKERS:
        if m in st:
            score += 0.8
    return score


_EMPTY_META_RE = re.compile(
    r"(?:对.{0,28}(?:数据|情况|政策|文件|报告|指标|条例|办法).{0,6}(?:进行解读|作出解读|进行介绍|予以解读|进行说明)|"
    r"召开(?:新闻)?发布会(?:介绍|通报|解读)|出席(?:新闻)?发布会(?:介绍|通报|解读))"
)
_CONCRETE_FINDING_RE = re.compile(
    r"(?:\d+(?:\.\d+)?%|\d+(?:\.\d+)?(?:亿元|万元|万人|个百分点|件|起|倍)|(?:表示|指出|称|强调|透露)[：:])"
)


def _is_empty_meta_claim(statement: str) -> bool:
    """Detect hollow meta-sentences that only state someone interpreted/introduced data without concrete findings."""
    st = (statement or "").strip()
    if not st:
        return True
    return bool(_EMPTY_META_RE.search(st) and not _CONCRETE_FINDING_RE.search(st))


_POLICY_SLOGAN_MARKERS = (
    "予以保障",
    "坚实保障",
    "良性运营",
    "旨在",
    "一体推进",
    "专业化水平",
    "高质量发展",
    "提供有力支撑",
    "确保患者得到",
    "确保定点",
    "支持医院更灵活",
    "进一步提升",
    "不断提升",
    "持续推进",
    "保驾护航",
    "积极贡献",
)


def _is_generic_policy_slogan(statement: str) -> bool:
    """Detect generic policy-benefit/significance slogans lacking concrete figures or actions."""
    st = (statement or "").strip()
    if not st or re.search(r"\d", st):
        return False
    return any(m in st for m in _POLICY_SLOGAN_MARKERS)


_HANGING_QUOTE_SUFFIXES = (
    "发帖称",
    "回应称",
    "回复称",
    "发文称",
    "通报称",
    "表示",
    "指出",
    "认为",
    "透露",
    "强调",
    "披露",
    "介绍",
    "提到",
    "写道",
    "称",
)


def _split_subtitle_clauses(text: str, *, max_chars: int = 24) -> list[str]:
    """Split a sentence into natural spoken Chinese breath units (never mid-word or on enumeration pause '、')."""
    raw_parts = [p.strip() for p in re.split(r"[，。；！？：]+", text) if p.strip()]
    clauses: list[str] = []

    # Natural syntactic break tokens in Chinese (never pause right after "的" or split words like "中级"/"中国")
    break_after = ("了", "之后", "以后", "过程中", "要求", "规定", "实施", "宣布")
    break_before = ("但", "而", "并", "与", "对", "在", "从", "被", "以及", "或者", "如果", "同时", "此外")

    def _split_long_clause(part: str) -> list[str]:
        if len(part) <= max_chars:
            return [part]
        candidates: list[int] = []
        for i in range(6, len(part) - 5):
            if part[i - 1].isascii() and part[i].isascii():
                continue
            if any(part[i:].startswith(tok) for tok in break_before):
                candidates.append(i)
            elif any(part[:i].endswith(tok) for tok in break_after):
                candidates.append(i)
        if candidates:
            mid = len(part) / 2
            best = min(candidates, key=lambda idx: abs(idx - mid))
            return _split_long_clause(part[:best].strip()) + _split_long_clause(part[best:].strip())
        return [part]

    pieces: list[str] = []
    for part in raw_parts:
        pieces.extend(p for p in _split_long_clause(part) if p)

    forward_prefixes = ("但", "而", "并", "或者", "以及", "其中", "对于", "此外", "随后", "同时", "不过", "总之")
    i = 0
    while i < len(pieces):
        cur = pieces[i]
        is_short_date = len(cur) <= 12 and cur.endswith(("年", "月", "日", "底", "起", "初"))
        is_transition = len(cur) <= 8 and cur.startswith(forward_prefixes)
        is_short_opener = len(cur) <= 5 and not clauses
        is_hanging_quote = cur.endswith(_HANGING_QUOTE_SUFFIXES) and i + 1 < len(pieces)
        if is_hanging_quote and len(cur) + len(pieces[i + 1]) + 1 <= 48:
            pieces[i + 1] = f"{cur}，{pieces[i + 1]}"
            i += 1
            continue
        if (is_short_date or is_transition or is_short_opener) and i + 1 < len(pieces) and len(cur) + len(pieces[i + 1]) + 1 <= 34:
            pieces[i + 1] = f"{cur}，{pieces[i + 1]}"
            i += 1
            continue
        merge_back_limit = max_chars + 8 if len(cur) <= 4 else max_chars
        if len(cur) < 6 and clauses and len(clauses[-1]) + len(cur) + 1 <= merge_back_limit and not cur.startswith(forward_prefixes):
            clauses[-1] = f"{clauses[-1]}，{cur}"
        else:
            clauses.append(cur)
        i += 1
    return clauses or [text]


_AUTONOMOUS_ETHNIC_RE = re.compile(
    r"([\u4e00-\u9fff]{2,3})(?:苗族|布依族|土家族|壮族|回族|维吾尔族|藏族|蒙古族|朝鲜族|哈萨克族|彝族|白族|傣族|侗族|瑶族|黎族|哈尼族|佤族|畲族|水族|东乡族|纳西族|景颇族|土族|羌族|布朗族|撒拉族|毛南族|仡佬族|锡伯族){1,3}自治县"
)


def _polish_for_spoken_narration(statement: str) -> str:
    """Generically tighten bureaucratic phrasing into natural spoken Chinese without altering facts."""
    s = statement.strip()
    s = _AUTONOMOUS_ETHNIC_RE.sub(r"\1县", s)
    s = re.sub(r"([\u4e00-\u9fff]{2,3})自治县", r"\1县", s)
    s = re.sub(r"([\u4e00-\u9fff]{2,3})第一中学", r"\1一中", s)
    s = s.replace("工作人员称此事还在调查处理当中", "工作人员回应称此事还在调查处理")
    # Smooth awkward subject-shift compound clauses ("将X滞留...，Y产生...")
    s = re.sub(r"，将([^，。]{2,10})滞留([^，。]{2,8})，", r"，\1滞留在\2。随后，", s)
    return s


def _classify_chapter(claim: FactClaim) -> tuple[str, str, str]:
    """Map a claim to (chapter_id, short_label, full_title) following news inverted-pyramid order."""
    st = claim.statement
    if claim.depth_level == InvestigationDepth.L3_PUBLIC_DATA or any(
        k in st for k in ("生产总值", "财政", "一般公共预算", "医共体", "示范县")
    ):
        return ("ch_l3", "公开数据", "公开统计与财政底账")
    if claim.depth_level == InvestigationDepth.L2_RULES or "条例" in st:
        return ("ch_l2", "规则对照", "现行法规与专业对照")
    if any(
        k in st
        for k in (
            "通报",
            "调查组",
            "介入调查",
            "回应",
            "工作人员称",
            "工作人员表示",
            "负责人",
            "答复",
            "澄清",
            "挂牌督办",
            "立案",
            "拒绝接受补偿",
            "赔偿标准",
            "补偿标准",
        )
    ):
        return ("ch_resp", "各方回应", "官方通报与后续进展")
    if any(
        k in st
        for k in (
            "不能聘用",
            "解除就业协议",
            "不能签订聘用合同",
            "未载明",
            "9人获准入编",
            "被拒的12名",
            "发帖称",
            "高度重合",
            "涉嫌泄题",
            "质疑",
            "起火",
            "遇难",
        )
    ):
        return ("ch_reject", "争议焦点", "核心冲突与转折")
    return ("ch_hire", "事件起因", "事件起因与背景")


def build_video_script(
    brief: InvestigationBrief,
    store: ArchiveStore,
    *,
    max_claims: Optional[int] = None,
    include_intro_outro: bool = True,
    profile: Optional[ShowProfile] = None,
    allow_ugc_sources: bool = False,
) -> VideoScript:
    """Build a deterministic, FactGate-grounded script driven by ShowProfile."""
    prof = profile or REFERENCE_PROFILE
    effective_max = max_claims if max_claims is not None else prof.feature_max_claims
    chapter_order = [
        ("ch_hire", "事件起因", "事件起因与背景"),
        ("ch_reject", "争议焦点", "核心冲突与转折"),
        ("ch_resp", "各方回应", "官方通报与后续进展"),
        ("ch_l2", "规则对照", "现行法规与专业对照"),
        ("ch_l3", "公开数据", "公开统计与财政底账"),
    ]

    def _claim_is_only_ugc(c: FactClaim) -> bool:
        if allow_ugc_sources or not c.citations:
            return False
        for cit in c.citations:
            it = store.get(cit.item_id)
            if not is_low_credibility_ugc_source(
                it.source_name if it else "",
                it.url if it else "",
                item=it,
            ):
                return False
        return True

    # Select balanced claims across chapters so the video stays 2-3.5 minutes
    non_ugc_claims = [c for c in brief.claims if not _claim_is_only_ugc(c)]
    filtered_claims = [c for c in non_ugc_claims if not _is_empty_meta_claim(c.statement)]
    candidate_pool = filtered_claims or non_ugc_claims or list(brief.claims)

    grouped: dict[str, list[FactClaim]] = {cid: [] for cid, _, _ in chapter_order}
    for claim in candidate_pool:
        cid, _, _ = _classify_chapter(claim)
        grouped[cid].append(claim)

    _FILLER_STRIP_RE = re.compile(r"(?:发帖称|回应称|回复称|表示|指出|网友|多名|相关|本次|此次|以及|其中|[，。；！？、：“”‘’《》\s])")
    _DATE_NUM_RE = re.compile(r"(?:20\d{2}年|\d{1,2}月份?|\d{1,2}日)")

    def _non_date_numbers(st: str) -> set[str]:
        cleaned = _DATE_NUM_RE.sub("", st or "")
        return set(_NUMBER_TOKEN_RE.findall(cleaned))

    def _is_redundant(cand: FactClaim, existing: list[tuple[str, FactClaim]]) -> bool:
        s1 = _FILLER_STRIP_RE.sub("", cand.statement or "")
        bg1 = {s1[i : i + 2] for i in range(max(0, len(s1) - 1))}
        if not bg1:
            return False
        nums1 = _non_date_numbers(cand.statement)
        for _, prev in existing:
            s2 = _FILLER_STRIP_RE.sub("", prev.statement or "")
            bg2 = {s2[i : i + 2] for i in range(max(0, len(s2) - 1))}
            if not bg2:
                continue
            inter = len(bg1 & bg2)
            jaccard = inter / len(bg1 | bg2)
            overlap = inter / max(1, min(len(bg1), len(bg2)))
            nums2 = _non_date_numbers(prev.statement)
            # Distinct quantitative facts sharing a subject/date prefix should not be over-deduplicated
            if nums1 and nums2 and nums1 != nums2:
                if jaccard >= 0.55:
                    return True
            elif jaccard >= 0.30 or overlap >= 0.42:
                return True
        return False

    clean_title = _clean_spoken_title(brief.title)
    title_bg = {clean_title[i : i + 2] for i in range(max(0, len(clean_title) - 1))}

    def _title_match_score(st: str) -> float:
        if not title_bg or not st:
            return 0.0
        sbg = {st[i : i + 2] for i in range(max(0, len(st) - 1))}
        return len(title_bg & sbg) / max(1, len(title_bg))

    def _is_news_lead_claim(c: FactClaim) -> bool:
        """Detect a current news-trigger announcement (e.g. '最高检发布典型案例共6件') that should lead before old background."""
        st = c.statement
        has_release_verb = any(v in st for v in ("发布", "公布", "印发", "宣布", "数据显示", "消息"))
        return has_release_verb and _title_match_score(st) >= 0.28

    def _chrono_key(c: FactClaim) -> tuple[int, int, str, str]:
        lead_priority = 0 if _is_news_lead_claim(c) else 1
        slogan_penalty = 1 if _is_generic_policy_slogan(c.statement) else 0
        if c.event_time is not None:
            return (lead_priority, slogan_penalty, c.event_time.strftime("%Y-%m-%dT%H:%M:%S"), c.claim_id)
        if "赔偿标准" in c.statement or "补偿标准" in c.statement:
            return (lead_priority, slogan_penalty, "2026-12-03T00:00:00", c.claim_id)
        return (lead_priority, slogan_penalty, "9999-12-31T23:59:59", c.claim_id)

    def _l3_rank_key(c: FactClaim) -> tuple[int, int, float, float, float, str]:
        # (a) matches title time anchor & title bigrams first
        tier = _temporal_anchor_match_tier(c, brief.title)
        t_score = _title_match_score(c.statement)
        title_bucket = 0 if t_score >= 0.22 else 1
        # (b) newest event_time descending so current-month figures beat prior-month figures
        ts_desc = -c.event_time.timestamp() if c.event_time is not None else 0.0
        # (c) high-contrast/specific numeric detail bonus
        contrast = _numeric_contrast_bonus(c.statement)
        return (-tier, title_bucket, -t_score, ts_desc, -contrast, c.claim_id)

    for cid in grouped:
        if cid == "ch_l3":
            grouped[cid].sort(key=_l3_rank_key)
        else:
            grouped[cid].sort(key=_chrono_key)
    selected_claims: list[tuple[str, FactClaim]] = []
    per_chapter_cap = {
        "ch_hire": 3,
        "ch_reject": 4,
        "ch_resp": 5,
        "ch_l2": 3,
        "ch_l3": 2,
    }
    for cid, _, _ in chapter_order:
        cap = per_chapter_cap.get(cid, 3)
        added = 0
        for c in grouped[cid]:
            if added >= cap or len(selected_claims) >= effective_max:
                break
            if _is_redundant(c, selected_claims):
                continue
            selected_claims.append((cid, c))
            added += 1

    # Fallback if a topic has different structure and selected_claims is empty
    if not selected_claims:
        selected_claims = [("ch_hire", c) for c in brief.claims[:effective_max]]

    # Inverted-Pyramid Lead Promotion:
    # When headline fact lives in L3_public_data and earlier chapters only contain generic policy slogans,
    # promote the L3 core fact claims to lead BEFORE the generic significance/benefit slogans.
    l3_entries = [pair for pair in selected_claims if pair[0] == "ch_l3"]
    non_l3_entries = [pair for pair in selected_claims if pair[0] != "ch_l3"]
    if l3_entries and non_l3_entries:
        has_title_l3 = any(
            _title_match_score(c.statement) >= 0.18 or _temporal_anchor_match_tier(c, brief.title) == 2
            for _, c in l3_entries
        )
        all_non_l3_slogans = all(_is_generic_policy_slogan(c.statement) for _, c in non_l3_entries)
        if has_title_l3 and all_non_l3_slogans:
            selected_claims = l3_entries + non_l3_entries

    chapter_meta = {cid: (label, title) for cid, label, title in chapter_order}
    chapters: list[ChapterSpec] = []
    seen_ch_spec: set[str] = set()
    for cid, _ in selected_claims:
        if cid not in seen_ch_spec:
            seen_ch_spec.add(cid)
            label, title = chapter_meta.get(cid, ("核心事实", "核心事实"))
            chapters.append(ChapterSpec(chapter_id=cid, label=label, title=title))

    lines: list[ScriptLine] = []
    line_id = 0

    def _add_narration(
        chapter_id: str,
        sentence: str,
        *,
        claim: Optional[FactClaim] = None,
        item_id: Optional[str] = None,
        quote: Optional[str] = None,
        source_name: Optional[str] = None,
        shot_type: Literal["host_center", "news_photo", "editorial_clipping"] = "editorial_clipping",
        rest_shot_type: Optional[Literal["host_center", "news_photo", "editorial_clipping"]] = None,
    ) -> None:
        nonlocal line_id
        for c_idx, clause in enumerate(_split_subtitle_clauses(sentence)):
            eff_shot = shot_type if (c_idx == 0 or rest_shot_type is None) else rest_shot_type
            lines.append(
                ScriptLine(
                    line_id=line_id,
                    chapter_id=chapter_id,
                    claim_id=claim.claim_id if claim else None,
                    display_text=clause,
                    spoken_text=_normalize_spoken_text(clause),
                    evidence_item_id=item_id,
                    highlight_quote=quote,
                    depth_level=claim.depth_level.value if claim else None,
                    actor=claim.actor if claim else None,
                    event_time=claim.event_time.strftime("%Y-%m-%d") if (claim and claim.event_time) else None,
                    source_name=source_name,
                    shot_type=eff_shot,
                )
            )
            line_id += 1

    if include_intro_outro:
        first_claim = selected_claims[0][1]
        first_cit = first_claim.citations[0]
        first_item = store.get(first_cit.item_id)
        spoken_title = _clean_spoken_title(brief.title)
        if brief.opening_hook:
            opening_line = brief.opening_hook
            if not opening_line.startswith(("大家好", "欢迎")):
                opening_line = f"欢迎收看本期{prof.show_name}。{opening_line}"
        else:
            opening_line = prof.single_opening_template.format(
                show_name=prof.show_name,
                spoken_title=spoken_title,
            )
        _add_narration(
            chapters[0].chapter_id,
            opening_line,
            claim=first_claim,
            item_id=first_cit.item_id,
            quote=first_cit.quote,
            source_name=first_item.source_name if first_item else None,
            shot_type="host_center",
            rest_shot_type="news_photo",
        )
        if prof.include_core_question and brief.core_question:
            _add_narration(
                chapters[0].chapter_id,
                brief.core_question,
                claim=first_claim,
                item_id=first_cit.item_id,
                quote=first_cit.quote,
                source_name=first_item.source_name if first_item else None,
            )

    chapter_bridges: dict[str, Optional[str]] = (
        {
            "ch_hire": None,
            "ch_reject": None,
            "ch_resp": None,
            "ch_l2": None,
            "ch_l3": None,
        }
        if prof.profile_id != "deep_dive"
        else {
            "ch_hire": None,
            "ch_reject": None,
            "ch_resp": None,
            "ch_l2": "对照现行规定与公开资料来看，",
            "ch_l3": "再看公开的经济社会与统计数据。",
        }
    )

    _EMPTY_DATELINE_RE = re.compile(r"^(?:新华社|中新社|人民网|本报)[\u4e00-\u9fff]{0,6}\d{1,2}月\d{1,2}日电[。，、\s]*$")

    claim_to_vcard: dict[str, str] = {}
    for vc in brief.visual_cards:
        for sup_cid in vc.supporting_claim_ids:
            claim_to_vcard.setdefault(sup_cid, vc.card_id)

    seen_chapters: set[str] = set()
    for cid, claim in selected_claims:
        cit = claim.citations[0]
        if _EMPTY_DATELINE_RE.match((cit.quote or "").strip()):
            continue
        item = store.get(cit.item_id)
        src_name = item.source_name if item else "公开报道"
        if cid not in seen_chapters:
            seen_chapters.add(cid)
            bridge = chapter_bridges.get(cid)
            if bridge and not (cid == chapters[0].chapter_id and len(lines) <= 4):
                _add_narration(
                    cid,
                    bridge,
                    claim=claim,
                    item_id=cit.item_id,
                    quote=cit.quote,
                    source_name=src_name,
                )

        pre_len = len(lines)
        _add_narration(
            cid,
            _polish_for_spoken_narration(claim.statement),
            claim=claim,
            item_id=cit.item_id,
            quote=cit.quote,
            source_name=src_name,
        )
        bound_vcard = claim_to_vcard.get(claim.claim_id)
        if bound_vcard and len(lines) > pre_len:
            for ln in lines[pre_len:]:
                ln.visual_card_id = bound_vcard
        # Re-bind each emitted clause to its exact matching citation/span (with tie-break continuity)
        if len(lines) > pre_len and claim.citations:
            prev_cit: Optional[CitationSpan] = None
            for ln in lines[pre_len:]:
                if ln.claim_id != claim.claim_id:
                    continue
                matched_cit, exact_quote, resolved_src = _resolve_clause_evidence(
                    ln.display_text,
                    claim,
                    store,
                    allow_ugc_sources=allow_ugc_sources,
                    prev_citation=prev_cit,
                )
                if matched_cit is not None:
                    ln.evidence_item_id = matched_cit.item_id
                    ln.highlight_quote = exact_quote or matched_cit.quote
                    ln.source_name = resolved_src or src_name
                    prev_cit = matched_cit

    if prof.include_stance_shifts and brief.stance_shifts:
        last_cid, last_claim = selected_claims[-1]
        last_cit = last_claim.citations[0]
        last_item = store.get(last_cit.item_id)
        for shift in brief.stance_shifts[:2]:
            _add_narration(
                last_cid,
                f"前后对照来看，{shift.actor}的表态出现变化：{shift.shift_summary}",
                claim=last_claim,
                item_id=last_cit.item_id,
                quote=last_cit.quote,
                source_name=last_item.source_name if last_item else None,
            )

    if brief.closing_synthesis:
        last_cid, last_claim = selected_claims[-1]
        last_cit = last_claim.citations[0]
        last_item = store.get(last_cit.item_id)
        _add_narration(
            last_cid,
            brief.closing_synthesis,
            claim=last_claim,
            item_id=last_cit.item_id,
            quote=last_cit.quote,
            source_name=last_item.source_name if last_item else None,
        )

    if include_intro_outro:
        last_cid, last_claim = selected_claims[-1]
        last_cit = last_claim.citations[0]
        last_item = store.get(last_cit.item_id)
        _add_narration(
            last_cid,
            prof.closing_template.format(show_name=prof.show_name),
            claim=last_claim,
            item_id=last_cit.item_id,
            quote=last_cit.quote,
            source_name=last_item.source_name if last_item else None,
            shot_type="host_center",
        )

    return VideoScript(topic_id=brief.topic_id, title=brief.title, chapters=chapters, lines=lines)


_SUBJECTIVE_BLOCKLIST = (
    "令人震惊",
    "太离谱",
    "必须严惩",
    "惊天黑幕",
    "毫无疑问",
    "简直不可思议",
    "彻底实锤",
    "良心何在",
)

_NUMBER_TOKEN_RE = re.compile(r"\d+(?:\.\d+)?%?")


def verify_no_hallucinated_facts(
    source_claims: list[FactClaim],
    candidate_text: str,
    *,
    extra_allowed_text: str = "",
) -> bool:
    """Reject LLM-polished lines that introduce ungrounded numbers or subjective hype."""
    if not candidate_text or not candidate_text.strip():
        return False
    for bad in _SUBJECTIVE_BLOCKLIST:
        if bad in candidate_text:
            return False

    source_corpus_parts = [extra_allowed_text]
    for c in source_claims:
        source_corpus_parts.append(c.statement)
        if c.actor:
            source_corpus_parts.append(c.actor)
        if c.event_time:
            source_corpus_parts.append(c.event_time.strftime("%Y-%m-%d"))
            source_corpus_parts.append(f"{c.event_time.year}年{c.event_time.month}月{c.event_time.day}日")
        for cit in c.citations:
            source_corpus_parts.append(cit.quote)
    source_corpus = "\n".join(source_corpus_parts)

    allowed_nums = set(_NUMBER_TOKEN_RE.findall(source_corpus))
    # Also allow base numeric values without % when % is written as 百分之X
    allowed_plain = {tok.rstrip("%") for tok in allowed_nums}
    for tok in _NUMBER_TOKEN_RE.findall(candidate_text):
        plain = tok.rstrip("%")
        if tok not in allowed_nums and plain not in allowed_plain:
            return False
    return True


def _rank_story_candidates_for_llm(
    brief: InvestigationBrief,
    store: Optional[ArchiveStore],
    *,
    allow_ugc_sources: bool = False,
    limit: int = 12,
) -> list[FactClaim]:
    """Select and prioritize up to `limit` non-empty, non-UGC FactClaims for story-level editorial composition."""
    def _is_only_ugc(c: FactClaim) -> bool:
        if allow_ugc_sources or store is None or not c.citations:
            return False
        for cit in c.citations:
            it = store.get(cit.item_id)
            if not is_low_credibility_ugc_source(
                it.source_name if it else "",
                it.url if it else "",
                item=it,
            ):
                return False
        return True

    non_ugc = [c for c in brief.claims if not _is_only_ugc(c)]
    non_meta = [c for c in non_ugc if not _is_empty_meta_claim(c.statement)]
    pool = non_meta or non_ugc or list(brief.claims)

    clean_title = _clean_spoken_title(brief.title)
    title_bg = {clean_title[i : i + 2] for i in range(max(0, len(clean_title) - 1))}

    def _tscore(st: str) -> float:
        if not title_bg or not st:
            return 0.0
        sbg = {st[i : i + 2] for i in range(max(0, len(st) - 1))}
        return len(title_bg & sbg) / max(1, len(title_bg))

    def _sort_key(c: FactClaim) -> tuple[int, int, int, float, float, float, str]:
        tier = _temporal_anchor_match_tier(c, brief.title)
        slogan_pen = 1 if _is_generic_policy_slogan(c.statement) else 0
        t_sc = _tscore(c.statement)
        title_hit = 0 if t_sc >= 0.20 else 1
        contrast = _numeric_contrast_bonus(c.statement)
        ts_desc = -c.event_time.timestamp() if c.event_time is not None else 0.0
        return (slogan_pen, -tier, title_hit, -t_sc, -contrast, ts_desc, c.claim_id)

    ranked = sorted(pool, key=_sort_key)
    return ranked[:limit]


def _compose_story_with_llm(
    brief: InvestigationBrief,
    store: Optional[ArchiveStore],
    llm: Any,
    *,
    chapter_id: str,
    position: Literal["first", "subsequent", "last"],
    profile: ShowProfile,
    include_greeting: bool,
    extra_allowed_text: str = "",
    allow_ugc_sources: bool = False,
) -> Optional[list[ScriptLine]]:
    """Run 1 compact Story-Level Editorial Composer LLM call for a single topic."""
    candidates = _rank_story_candidates_for_llm(
        brief,
        store,
        allow_ugc_sources=allow_ugc_sources,
        limit=12,
    )
    if not candidates:
        return None

    claims_by_id = {c.claim_id: c for c in brief.claims}
    clean_title = _clean_spoken_title(brief.title)
    cand_payload = [
        {
            "claim_id": c.claim_id,
            "event_time": c.event_time.strftime("%Y-%m-%d") if c.event_time else "",
            "depth_level": c.depth_level.value,
            "statement": c.statement,
        }
        for c in candidates
    ]

    sys_prompt = (
        "你是《参考信息》风格专业新闻读报节目的资深口播编导。"
        "请基于给定选题的核查候选事实，为这一条新闻撰写紧凑、克制、信息密度高的 4 拍倒金字塔口播稿（共 4–6 句，总字数约 150–250 字，对应 35–55 秒）：\n"
        "1. 第1拍（领域/时间锚点导语，≤30字）：3秒内让观众听出所属领域与核心新闻。"
        "若 position=='first' 且需要问候，以“欢迎收看本期<show_name>，”自然带入首条新闻；"
        "若 position=='subsequent' 或 'last'，用简洁的领域转场切入，严禁机械重复“再来看下一条消息，”，也不要照念带空格或专栏前缀的网页原标题。\n"
        "2. 第2拍（核心头条事实）：倒金字塔先行，先交代最核心主体、时间节点与关键数字/结论，绝不把空泛政策意义放在核心事实前面。\n"
        "3. 第3拍（1–2 组最锋利的具体细节或反差）：从候选池挑选最具对比感的数据分项、具体案例或首次/拐点变化；必删“予以保障”“一体推进”“专业化水平”“良性运营”等公文官话套话，必删“某某对数据进行解读”类无结论元叙述，不要机械使用“从公开数据来看，”。\n"
        "4. 第4拍（官方回应/制度背景与冷静收束）：自然交代各方回应或实际影响，冷静克制收尾，不煽情、不上价值。\n"
        "硬约束：\n"
        "- 每条输出必须严格绑定候选池中真实存在的单一 claim_id，且单句气口自然，严禁在引语动词（“发帖称”“回应称”“表示”“指出”）后落句号截断；\n"
        "- 零幻觉红线：严禁编造或篡改任何数字、百分比、金额、年份、日期、人名或机构名，严禁主观煽情词；\n"
        '- 严格输出 JSON：{"lines": [{"claim_id": "C1", "text": "..."}]}。'
    )
    user_prompt = json.dumps(
        {
            "position": position,
            "show_name": profile.show_name,
            "title": clean_title,
            "candidates": cand_payload,
        },
        ensure_ascii=False,
    )
    try:
        res = llm.complete_json(system_prompt=sys_prompt, user_prompt=user_prompt)
    except Exception:
        return None

    if not isinstance(res, dict):
        return None
    raw_lines = res.get("lines")
    if not isinstance(raw_lines, list) or len(raw_lines) < 2:
        return None

    allowed_extra = "\n".join(filter(None, [extra_allowed_text, brief.title, clean_title, profile.show_name]))
    parsed_beats: list[tuple[FactClaim, str]] = []
    for entry in raw_lines:
        if not isinstance(entry, dict):
            return None
        cid = str(entry.get("claim_id") or "").strip()
        txt = str(entry.get("text") or "").strip()
        if not cid or cid not in claims_by_id or not txt:
            return None
        bound_claim = claims_by_id[cid]
        # Zero-hallucination check against bound claim + topic corpus
        if not verify_no_hallucinated_facts(
            brief.claims,
            txt,
            extra_allowed_text=allowed_extra,
        ):
            return None
        parsed_beats.append((bound_claim, txt))

    if len(parsed_beats) < 2:
        return None

    claim_to_vcard: dict[str, str] = {}
    for vc in brief.visual_cards:
        for sup_cid in vc.supporting_claim_ids:
            claim_to_vcard.setdefault(sup_cid, vc.card_id)

    def _resolve_citation(
        clause: str,
        claim: FactClaim,
        prev_cit: Optional[CitationSpan] = None,
    ) -> tuple[Optional[CitationSpan], Optional[str], Optional[str], Optional[str]]:
        matched_cit, exact_quote, s_name = _resolve_clause_evidence(
            clause,
            claim,
            store,
            allow_ugc_sources=allow_ugc_sources,
            prev_citation=prev_cit,
        )
        if matched_cit is None:
            return (None, None, None, None)
        return (matched_cit, matched_cit.item_id, exact_quote or matched_cit.quote, s_name or "公开报道")

    emitted: list[ScriptLine] = []
    first_claim = parsed_beats[0][0]
    if include_greeting and not parsed_beats[0][1].startswith(("欢迎收看", "大家好")):
        greeting = f"欢迎收看本期{profile.show_name}。"
        _, it_id, h_quote, s_name = _resolve_citation(greeting, first_claim)
        emitted.append(
            ScriptLine(
                line_id=0,
                chapter_id=chapter_id,
                claim_id=first_claim.claim_id,
                display_text=greeting.rstrip("。"),
                spoken_text=_normalize_spoken_text(greeting.rstrip("。")),
                evidence_item_id=it_id,
                highlight_quote=h_quote,
                depth_level=first_claim.depth_level.value,
                actor=first_claim.actor,
                event_time=first_claim.event_time.strftime("%Y-%m-%d") if first_claim.event_time else None,
                source_name=s_name,
                shot_type="host_center",
                visual_card_id=claim_to_vcard.get(first_claim.claim_id),
            )
        )
        greeting_already_emitted = True
    else:
        greeting_already_emitted = False

    last_claim_id: Optional[str] = None
    last_cit: Optional[CitationSpan] = None
    for b_idx, (bound_claim, beat_text) in enumerate(parsed_beats):
        clauses = _split_subtitle_clauses(beat_text)
        vcard_id = claim_to_vcard.get(bound_claim.claim_id)
        if bound_claim.claim_id != last_claim_id:
            last_cit = None
            last_claim_id = bound_claim.claim_id
        for c_idx, clause in enumerate(clauses):
            if b_idx == 0:
                if include_greeting and not greeting_already_emitted and c_idx == 0:
                    eff_shot: Literal["host_center", "news_photo", "editorial_clipping"] = "host_center"
                else:
                    eff_shot = "news_photo"
            else:
                eff_shot = "editorial_clipping"
            matched_cit, it_id, h_quote, s_name = _resolve_citation(clause, bound_claim, prev_cit=last_cit)
            if matched_cit is not None:
                last_cit = matched_cit
            emitted.append(
                ScriptLine(
                    line_id=0,
                    chapter_id=chapter_id,
                    claim_id=bound_claim.claim_id,
                    display_text=clause,
                    spoken_text=_normalize_spoken_text(clause),
                    evidence_item_id=it_id,
                    highlight_quote=h_quote,
                    depth_level=bound_claim.depth_level.value,
                    actor=bound_claim.actor,
                    event_time=bound_claim.event_time.strftime("%Y-%m-%d") if bound_claim.event_time else None,
                    source_name=s_name,
                    shot_type=eff_shot,
                    visual_card_id=vcard_id,
                )
            )
    return emitted


def polish_script_with_llm(
    script: VideoScript,
    claims: list[FactClaim],
    llm: Any,
    *,
    extra_allowed_text: str = "",
    briefs: Optional[list[InvestigationBrief]] = None,
    stores: Optional[list[ArchiveStore]] = None,
    profile: Optional[ShowProfile] = None,
    allow_ugc_sources: bool = False,
) -> VideoScript:
    """Optionally polish deterministic narration with an LLM while enforcing zero hallucination.

    When ``briefs`` is supplied, runs Story-Level Editorial Composition (1 compact LLM call per
    story) with strict ``verify_no_hallucinated_facts`` gating, shot-grammar preservation, and
    per-story deterministic fallback. Otherwise keeps backward-compatible group-level polishing.
    """
    if briefs:
        prof = profile or REFERENCE_PROFILE
        has_intro = bool(script.lines and script.lines[0].shot_type == "host_center")
        closing_lines: list[ScriptLine] = []
        body_lines = list(script.lines)
        while body_lines and body_lines[-1].shot_type == "host_center" and len(body_lines) > 1:
            closing_lines.insert(0, body_lines.pop())

        composed_lines: list[ScriptLine] = []
        if len(briefs) == 1:
            b0 = briefs[0]
            s0 = stores[0] if (stores and len(stores) > 0) else None
            target_ch = script.chapters[0].chapter_id if script.chapters else "ch_hire"
            story_lines = _compose_story_with_llm(
                b0,
                s0,
                llm,
                chapter_id=target_ch,
                position="first",
                profile=prof,
                include_greeting=has_intro,
                extra_allowed_text=extra_allowed_text,
                allow_ugc_sources=allow_ugc_sources,
            )
            composed_lines.extend(story_lines if story_lines is not None else body_lines)
        else:
            lines_by_ch: dict[str, list[ScriptLine]] = {}
            for ln in body_lines:
                lines_by_ch.setdefault(ln.chapter_id, []).append(ln)
            for t_idx, brief in enumerate(briefs):
                ch_id = (
                    script.chapters[t_idx].chapter_id
                    if t_idx < len(script.chapters)
                    else f"ep_t{t_idx + 1}"
                )
                fallback_lines = lines_by_ch.get(ch_id, [])
                st = stores[t_idx] if (stores and t_idx < len(stores)) else None
                pos: Literal["first", "subsequent", "last"] = (
                    "first" if t_idx == 0 else ("last" if t_idx == len(briefs) - 1 and len(briefs) >= 3 else "subsequent")
                )
                story_lines = _compose_story_with_llm(
                    brief,
                    st,
                    llm,
                    chapter_id=ch_id,
                    position=pos,
                    profile=prof,
                    include_greeting=(t_idx == 0 and has_intro),
                    extra_allowed_text=extra_allowed_text,
                    allow_ugc_sources=allow_ugc_sources,
                )
                composed_lines.extend(story_lines if story_lines is not None else fallback_lines)

        composed_lines.extend(closing_lines)
        renumbered = [ln.model_copy(update={"line_id": i}) for i, ln in enumerate(composed_lines)]
        return VideoScript(
            topic_id=script.topic_id,
            title=script.title,
            chapters=script.chapters,
            lines=renumbered,
        )

    claims_by_id = {c.claim_id: c for c in claims}
    # Group lines by (chapter_id, claim_id) so each claim keeps its evidence binding
    groups: list[tuple[str, Optional[str], list[ScriptLine]]] = []
    for ln in script.lines:
        if groups and groups[-1][0] == ln.chapter_id and groups[-1][1] == ln.claim_id:
            groups[-1][2].append(ln)
        else:
            groups.append((ln.chapter_id, ln.claim_id, [ln]))

    payload_items: list[dict[str, Any]] = []
    skip_indices: set[int] = set()
    for idx, (ch_id, cid, grp_lines) in enumerate(groups):
        draft_txt = "，".join(x.display_text for x in grp_lines)
        # Preserve fixed show intro/outro/topic-opener lines untouched
        if grp_lines[0].shot_type == "host_center" or draft_txt.startswith(("欢迎收看本期", "好的，本期", "再来看下一条")):
            skip_indices.add(idx)
            continue
        payload_items.append(
            {
                "idx": idx,
                "chapter": ch_id,
                "claim_id": cid or "",
                "source_statement": claims_by_id[cid].statement if (cid and cid in claims_by_id) else "",
                "draft": draft_txt,
            }
        )

    if not payload_items:
        return script

    sys_prompt = (
        "你是《参考信息》风格专业新闻读报节目的资深口播编导。"
        "下面是一整期多条新闻的口播初稿，请你逐条润色，使其听起来像专业新闻主播在自然、流畅、克制地讲新闻：\n"
        "1. 去公文腔：把“旨在”“予以保障”“延续总体平稳向新向优态势”等僵硬书面语改写成干脆利落的播报口语；\n"
        "2. 补自然连线：在同章节相邻条目间适当加入轻量衔接词（如“具体来看”“其中”“对此”“值得留意的是”），消灭碎纸条拼接感；\n"
        "3. 气口自然：单条控制在 15–46 字，绝不切出“发帖称。”这类半截断气句；\n"
        "4. 零幻觉红线：严禁新增、修改或省略原文中的任何数字、百分比、金额、年份、日期、人名或机构名，严禁主观煽情；\n"
        "5. 严格输出 JSON: {\"items\": [{\"idx\": 0, \"text\": \"...\"}]}。"
    )
    user_prompt = json.dumps({"items": payload_items}, ensure_ascii=False)
    try:
        res = llm.complete_json(system_prompt=sys_prompt, user_prompt=user_prompt)
    except Exception:
        return script

    rewritten_map: dict[int, str] = {}
    for entry in res.get("items") or []:
        if isinstance(entry, dict) and "idx" in entry and isinstance(entry.get("text"), str):
            rewritten_map[int(entry["idx"])] = entry["text"].strip()

    new_lines: list[ScriptLine] = []
    next_id = 0
    for idx, (ch_id, cid, grp_lines) in enumerate(groups):
        if idx in skip_indices:
            for orig in grp_lines:
                new_lines.append(orig.model_copy(update={"line_id": next_id}))
                next_id += 1
            continue
        template = grp_lines[0]
        cand_text = rewritten_map.get(idx, "")
        scoped_claims = [claims_by_id[cid]] if (cid and cid in claims_by_id) else claims
        if cand_text and verify_no_hallucinated_facts(
            scoped_claims,
            cand_text,
            extra_allowed_text=extra_allowed_text + "\n" + "，".join(x.display_text for x in grp_lines),
        ):
            clauses = _split_subtitle_clauses(cand_text)
        else:
            clauses = [x.display_text for x in grp_lines]

        for c_i, clause in enumerate(clauses):
            eff_shot = template.shot_type if c_i == 0 else (
                grp_lines[min(c_i, len(grp_lines) - 1)].shot_type
            )
            new_lines.append(
                ScriptLine(
                    line_id=next_id,
                    chapter_id=ch_id,
                    claim_id=cid,
                    display_text=clause,
                    spoken_text=_normalize_spoken_text(clause),
                    evidence_item_id=template.evidence_item_id,
                    highlight_quote=template.highlight_quote,
                    depth_level=template.depth_level,
                    actor=template.actor,
                    event_time=template.event_time,
                    source_name=template.source_name,
                    shot_type=eff_shot,
                    visual_card_id=template.visual_card_id,
                )
            )
            next_id += 1

    return VideoScript(
        topic_id=script.topic_id,
        title=script.title,
        chapters=script.chapters,
        lines=new_lines,
    )


def build_episode_script(
    briefs_and_stores: list[tuple[InvestigationBrief, ArchiveStore]],
    *,
    episode_id: Optional[str] = None,
    episode_title: Optional[str] = None,
    max_claims_per_topic: Optional[int] = None,
    profile: Optional[ShowProfile] = None,
    allow_ugc_sources: bool = False,
) -> VideoScript:
    """Compose 1-N verified InvestigationBriefs into one cohesive episode driven by ShowProfile."""
    prof = profile or REFERENCE_PROFILE
    if not briefs_and_stores:
        raise ValueError("At least one (brief, store) pair is required.")
    if len(briefs_and_stores) == 1:
        brief, store = briefs_and_stores[0]
        return build_video_script(
            brief,
            store,
            max_claims=max_claims_per_topic or prof.feature_max_claims,
            profile=prof,
            allow_ugc_sources=allow_ugc_sources,
        )

    cn_ordinals = ["一", "二", "三", "四", "五"]
    titles = [b.title for b, _ in briefs_and_stores]
    ep_id = episode_id or ("ep_" + "_".join(b.topic_id[:10] for b, _ in briefs_and_stores[:3]))
    ep_title = episode_title or "；".join(t[:18] for t in titles)

    chapters: list[ChapterSpec] = []
    lines: list[ScriptLine] = []
    line_id = 0

    def _emit(
        chapter_id: str,
        sentence: str,
        *,
        claim: Optional[FactClaim] = None,
        item_id: Optional[str] = None,
        quote: Optional[str] = None,
        source_name: Optional[str] = None,
        shot_type: Literal["host_center", "news_photo", "editorial_clipping"] = "editorial_clipping",
        rest_shot_type: Optional[Literal["host_center", "news_photo", "editorial_clipping"]] = None,
    ) -> None:
        nonlocal line_id
        for c_idx, clause in enumerate(_split_subtitle_clauses(sentence)):
            eff_shot = shot_type if (c_idx == 0 or rest_shot_type is None) else rest_shot_type
            lines.append(
                ScriptLine(
                    line_id=line_id,
                    chapter_id=chapter_id,
                    claim_id=claim.claim_id if claim else None,
                    display_text=clause,
                    spoken_text=_normalize_spoken_text(clause),
                    evidence_item_id=item_id,
                    highlight_quote=quote,
                    depth_level=claim.depth_level.value if claim else None,
                    actor=claim.actor if claim else None,
                    event_time=claim.event_time.strftime("%Y-%m-%d") if (claim and claim.event_time) else None,
                    source_name=source_name,
                    shot_type=eff_shot,
                )
            )
            line_id += 1

    for t_idx, (brief, store) in enumerate(briefs_and_stores):
        if max_claims_per_topic is not None:
            topic_cap = max_claims_per_topic
        elif t_idx == 0 or brief.editorial_role == "feature":
            topic_cap = prof.feature_max_claims
        else:
            topic_cap = prof.brief_max_claims

        sub_script = build_video_script(
            brief,
            store,
            max_claims=topic_cap,
            include_intro_outro=False,
            profile=prof,
            allow_ugc_sources=allow_ugc_sources,
        )
        ch_id = f"ep_t{t_idx + 1}"
        ord_label = cn_ordinals[t_idx] if t_idx < len(cn_ordinals) else str(t_idx + 1)
        short_name = make_clean_short_label(brief)
        chapters.append(
            ChapterSpec(
                chapter_id=ch_id,
                label=f"{ord_label}·{short_name}",
                title=brief.title,
            )
        )

        first_ln = sub_script.lines[0]
        spoken_title = _clean_spoken_title(brief.title)
        if t_idx == 0:
            _emit(
                ch_id,
                prof.episode_opening_template.format(
                    show_name=prof.show_name,
                    spoken_title=spoken_title,
                ),
                item_id=first_ln.evidence_item_id,
                quote=first_ln.highlight_quote,
                source_name=first_ln.source_name,
                shot_type="host_center",
                rest_shot_type="news_photo",
            )
        else:
            if prof.topic_transition_template == REFERENCE_PROFILE.topic_transition_template:
                if t_idx == len(briefs_and_stores) - 1 and len(briefs_and_stores) >= 3:
                    trans_sentence = f"最后来看，{spoken_title}。"
                elif t_idx % 2 == 1:
                    trans_sentence = f"接着来看，{spoken_title}。"
                else:
                    trans_sentence = f"再关注另一条消息，{spoken_title}。"
            else:
                trans_sentence = prof.topic_transition_template.format(
                    show_name=prof.show_name,
                    spoken_title=spoken_title,
                )
            _emit(
                ch_id,
                trans_sentence,
                item_id=first_ln.evidence_item_id,
                quote=first_ln.highlight_quote,
                source_name=first_ln.source_name,
                shot_type="news_photo",
            )

        if prof.include_core_question and brief.core_question:
            _emit(
                ch_id,
                brief.core_question,
                item_id=first_ln.evidence_item_id,
                quote=first_ln.highlight_quote,
                source_name=first_ln.source_name,
                shot_type="news_photo",
            )

        for ln in sub_script.lines:
            # Keep news_photo strictly on the 3-5s topic headline establisher; cut immediately to
            # authoritative editorial_clipping / official release cards as soon as Claim 1 begins.
            lines.append(ln.model_copy(update={"line_id": line_id, "chapter_id": ch_id}))
            line_id += 1

    last_ln = lines[-1]
    _emit(
        chapters[-1].chapter_id,
        prof.closing_template.format(show_name=prof.show_name),
        item_id=last_ln.evidence_item_id,
        quote=last_ln.highlight_quote,
        source_name=last_ln.source_name,
        shot_type="host_center",
    )

    return VideoScript(
        topic_id=ep_id,
        title=ep_title,
        chapters=chapters,
        lines=lines,
    )


def write_vo_lines(
    script: VideoScript,
    out_path: Path,
    *,
    merge_sentences: bool = True,
    max_tts_chars: int = 56,
) -> Path:
    """Write dual-track `display_text || spoken_text` file for OmniVoice TTS.

    When ``merge_sentences=True``, consecutive clauses sharing the same
    ``(chapter_id, claim_id)`` are merged into natural complete sentences (up to
    ``max_tts_chars``) so OmniVoice speaks in one continuous breath, while
    ``ln.tts_group`` records the exact mapping back to single-line subtitles.
    """
    out_path.parent.mkdir(parents=True, exist_ok=True)
    buf: list[str] = [f"# topic: {script.topic_id}", f"# title: {script.title}"]

    if not merge_sentences:
        last_ch: Optional[str] = None
        for idx, ln in enumerate(script.lines):
            ln.tts_group = idx
            if ln.chapter_id != last_ch:
                buf.append(f"# chapter: {ln.chapter_id}")
                last_ch = ln.chapter_id
            buf.append(f"{ln.display_text} || {ln.spoken_text}")
        out_path.write_text("\n".join(buf) + "\n", encoding="utf-8")
        return out_path

    groups: list[list[ScriptLine]] = []
    for ln in script.lines:
        if groups:
            prev = groups[-1]
            same_scope = prev[0].chapter_id == ln.chapter_id and prev[0].claim_id == ln.claim_id
            cur_len = sum(len(x.display_text) for x in prev) + len(prev)
            if same_scope and (cur_len + len(ln.display_text) <= max_tts_chars):
                prev.append(ln)
                continue
            # Never end a spoken TTS sentence with a hanging quote verb (e.g. "发帖称。") or dangling temporal clause ("结束后。")
            prev_tail = prev[-1].display_text.rstrip("，。；！？：")
            if same_scope and prev_tail.endswith(_HANGING_QUOTE_SUFFIXES):
                if len(prev) >= 2:
                    moved = prev.pop()
                    groups.append([moved, ln])
                else:
                    prev.append(ln)
                continue
            if (
                same_scope
                and len(prev) == 1
                and prev_tail.endswith(("结束后", "之后", "以后", "以来", "期间", "当天", "近日", "日前"))
                and cur_len + len(ln.display_text) <= max_tts_chars + 18
            ):
                prev.append(ln)
                continue
        groups.append([ln])

    last_ch = None
    for g_idx, grp in enumerate(groups):
        ch_id = grp[0].chapter_id
        if ch_id != last_ch:
            buf.append(f"# chapter: {ch_id}")
            last_ch = ch_id
        for ln in grp:
            ln.tts_group = g_idx
        disp_joined = "，".join(x.display_text.rstrip("，。；！？") for x in grp) + "。"
        spk_joined = "，".join(x.spoken_text.rstrip("，。；！？") for x in grp) + "。"
        buf.append(f"{disp_joined} || {spk_joined}")

    out_path.write_text("\n".join(buf) + "\n", encoding="utf-8")
    return out_path


def _parse_vo_lines(vo_lines_path: Path) -> list[tuple[str, str]]:
    """Return [(display_text, spoken_text), ...] from a vo_lines.txt file."""
    entries: list[tuple[str, str]] = []
    for raw in vo_lines_path.read_text(encoding="utf-8").splitlines():
        s = raw.strip()
        if not s or s.startswith("#"):
            continue
        if "||" in s:
            disp, spk = s.split("||", 1)
            entries.append((disp.strip(), spk.strip()))
        else:
            entries.append((s, s))
    return entries


def _tts_utterance_key(voice_name: str, speed: float, spoken_text: str) -> str:
    payload = f"{voice_name}|{speed:.3f}|{spoken_text.strip()}".encode("utf-8")
    return hashlib.sha1(payload).hexdigest()[:16]


def _read_pcm_wav(path: Path) -> Optional[tuple[int, int, int, bytes]]:
    """Read a PCM WAV file -> (nchannels, sampwidth, framerate, raw_frames) or None if invalid."""
    try:
        with wave.open(str(path), "rb") as wf:
            return (wf.getnchannels(), wf.getsampwidth(), wf.getframerate(), wf.readframes(wf.getnframes()))
    except Exception:
        return None


def _write_pcm_wav(path: Path, nchannels: int, sampwidth: int, framerate: int, frames: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(nchannels)
        wf.setsampwidth(sampwidth)
        wf.setframerate(framerate)
        wf.writeframes(frames)


def synthesize_voiceover(
    vo_lines_path: Path,
    out_audio_path: Path,
    timeline_path: Path,
    *,
    tts_python: Optional[str] = None,
    tts_script: Optional[str] = None,
    voice: Optional[str] = None,
    speed: float = 0.84,
    pause_ms: int = 260,
    cache_dir: Optional[Path] = None,
) -> tuple[Path, Path]:
    """Run local OmniVoice TTS CLI with per-utterance incremental WAV caching."""
    py_exe = tts_python or os.getenv("CITELINE_TTS_PYTHON")
    script_file = tts_script or os.getenv("CITELINE_TTS_SCRIPT")
    voice_name = voice or os.getenv("CITELINE_TTS_VOICE", "male_young_low")

    if not py_exe or not script_file:
        raise RuntimeError(
            "TTS engine not configured. Set CITELINE_TTS_PYTHON and CITELINE_TTS_SCRIPT "
            "or pass --tts-python and --tts-script."
        )
    if not Path(py_exe).exists():
        raise FileNotFoundError(f"TTS python executable not found: {py_exe}")
    if not Path(script_file).exists():
        raise FileNotFoundError(f"TTS script not found: {script_file}")

    out_audio_path.parent.mkdir(parents=True, exist_ok=True)
    timeline_path.parent.mkdir(parents=True, exist_ok=True)

    entries = _parse_vo_lines(vo_lines_path)
    effective_cache = cache_dir if cache_dir is not None else (out_audio_path.parent / "tts_cache")
    effective_cache.mkdir(parents=True, exist_ok=True)

    # Identify only uncached utterances so editing 1 line re-synthesizes only 1 line
    keys = [_tts_utterance_key(voice_name, speed, spk) for _, spk in entries]
    missing_unique: list[tuple[str, str, str]] = []
    seen_missing: set[str] = set()
    for key, (disp, spk) in zip(keys, entries):
        wav_file = effective_cache / f"{key}.wav"
        if not wav_file.is_file() or _read_pcm_wav(wav_file) is None:
            if key not in seen_missing:
                seen_missing.add(key)
                missing_unique.append((key, disp, spk))

    def _run_tts_cli(text_file: Path, out_wav: Path, out_tl: Path, pause: int) -> None:
        cmd = [
            py_exe,
            script_file,
            "--text-file",
            str(text_file),
            "--voice",
            voice_name,
            "--speed",
            str(speed),
            "--pause-ms",
            str(pause),
            "--out",
            str(out_wav),
            "--timeline",
            str(out_tl),
        ]
        res = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")
        if res.returncode != 0:
            raise RuntimeError(f"OmniVoice TTS failed (code={res.returncode}): {res.stderr or res.stdout}")
        if not out_wav.exists() or not out_tl.exists():
            raise RuntimeError("TTS exited 0 but output audio or timeline.json was not created.")

    if missing_unique and entries:
        with tempfile.TemporaryDirectory(prefix="citeline_tts_delta_") as tmp_dir:
            tmp_root = Path(tmp_dir)
            delta_txt = tmp_root / "delta_vo.txt"
            delta_wav = tmp_root / "delta.wav"
            delta_tl = tmp_root / "delta_timeline.json"
            delta_txt.write_text(
                "\n".join(f"{disp} || {spk}" for _, disp, spk in missing_unique) + "\n",
                encoding="utf-8",
            )
            _run_tts_cli(delta_txt, delta_wav, delta_tl, pause=120)

            pcm = _read_pcm_wav(delta_wav)
            if pcm is None:
                # Graceful fallback for non-WAV mock TTS scripts in tests
                _run_tts_cli(vo_lines_path, out_audio_path, timeline_path, pause=pause_ms)
                return out_audio_path, timeline_path

            nch, sw, sr, raw_bytes = pcm
            frame_bytes = nch * sw
            total_samples = len(raw_bytes) // frame_bytes
            tl_data = json.loads(delta_tl.read_text(encoding="utf-8"))
            sents = tl_data.get("sentences") or []
            if len(sents) != len(missing_unique):
                _run_tts_cli(vo_lines_path, out_audio_path, timeline_path, pause=pause_ms)
                return out_audio_path, timeline_path

            for (key, _, _), sent in zip(missing_unique, sents):
                a_idx = max(0, int(round(float(sent["a"]) * sr)))
                b_idx = min(total_samples, int(round(float(sent["b"]) * sr)))
                if b_idx <= a_idx:
                    b_idx = min(total_samples, a_idx + max(1, int(0.05 * sr)))
                slice_bytes = raw_bytes[a_idx * frame_bytes : b_idx * frame_bytes]
                _write_pcm_wav(effective_cache / f"{key}.wav", nch, sw, sr, slice_bytes)

    # Stitch all cached utterances in exact order with pause_ms silence
    if entries:
        stitched_chunks: list[bytes] = []
        timeline_sents: list[dict[str, Any]] = []
        ref_fmt: Optional[tuple[int, int, int]] = None
        cursor_samples = 0

        for idx, (key, (disp, _)) in enumerate(zip(keys, entries)):
            pcm = _read_pcm_wav(effective_cache / f"{key}.wav")
            if pcm is None:
                _run_tts_cli(vo_lines_path, out_audio_path, timeline_path, pause=pause_ms)
                return out_audio_path, timeline_path
            nch, sw, sr, raw_bytes = pcm
            if ref_fmt is None:
                ref_fmt = (nch, sw, sr)
            frame_bytes = nch * sw
            n_samples = len(raw_bytes) // frame_bytes
            a_sec = cursor_samples / sr
            b_sec = (cursor_samples + n_samples) / sr
            timeline_sents.append({"i": idx, "a": round(a_sec, 4), "b": round(b_sec, 4), "text": disp})
            stitched_chunks.append(raw_bytes)
            cursor_samples += n_samples
            if idx < len(entries) - 1 and pause_ms > 0:
                pause_samples = int(round(sr * pause_ms / 1000.0))
                stitched_chunks.append(b"\x00" * (pause_samples * frame_bytes))
                cursor_samples += pause_samples

        assert ref_fmt is not None
        nch, sw, sr = ref_fmt
        _write_pcm_wav(out_audio_path, nch, sw, sr, b"".join(stitched_chunks))
        total_dur = round(cursor_samples / sr, 4)
        timeline_path.write_text(
            json.dumps({"duration": total_dur, "sentences": timeline_sents}, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        return out_audio_path, timeline_path

    _run_tts_cli(vo_lines_path, out_audio_path, timeline_path, pause=pause_ms)
    return out_audio_path, timeline_path


def audit_audio_wpm(
    vo_lines_path: Path,
    timeline_path: Path,
    *,
    profile: Optional[ShowProfile] = None,
) -> dict[str, Any]:
    """Audit synthesized voiceover speaking rate (WPM) against ShowProfile targets."""
    prof = profile or REFERENCE_PROFILE
    lines = [
        ln.split("||", 1)[0].strip()
        for ln in vo_lines_path.read_text(encoding="utf-8").splitlines()
        if ln.strip() and not ln.strip().startswith("#")
    ]
    chars = sum(len(re.sub(r"[，。；！？、：“”‘’《》\s]", "", x)) for x in lines)
    tl = json.loads(timeline_path.read_text(encoding="utf-8"))
    dur = float(tl.get("duration") or 0.0)
    wpm = round((chars / dur) * 60.0, 1) if dur > 0 else 0.0
    within = prof.target_wpm_min <= wpm <= prof.target_wpm_max
    warning = None
    if dur > 0 and not within:
        warning = (
            f"实际语速 {wpm} 字/分钟超出 {prof.profile_id} 目标区间 "
            f"[{prof.target_wpm_min}, {prof.target_wpm_max}]，建议微调 tts_speed 或 tts_pause_ms。"
        )
    return {
        "chars": chars,
        "duration_sec": round(dur, 2),
        "wpm": wpm,
        "target_range": [prof.target_wpm_min, prof.target_wpm_max],
        "within_target": within,
        "warning": warning,
    }
