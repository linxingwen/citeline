"""Scriptwriter and OmniVoice TTS bridge for 03_produce."""

from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
import wave
from pathlib import Path
from typing import Any, Callable, Literal, Optional

import yaml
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
    r"^(?:【[^】]{1,10}】\s*|\[[^\]]{1,10}\]\s*|真实信源|事实核查|关于|[\u4e00-\u9fff]{2,8}(?:早报|晚报|快讯|午报|电报|聚焦)\s*[｜|：:]\s*|"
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
    s = re.sub(r"[《》“”\"'：:｜|【】\[\]]", "", s)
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


ShotType = Literal["host_center", "news_photo", "editorial_clipping", "context_clean"]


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
    shot_type: ShotType = Field(
        default="editorial_clipping",
        description="Broadcast visual shot grammar: host_center (intro/outro), news_photo (lead photo), editorial_clipping, or context_clean.",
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


DEFAULT_TTS_PRONUNCIATION_PATH = Path("config/tts_pronunciation.yaml")

_DEFAULT_TTS_PRONUNCIATION_MAP: dict[str, str] = {
    "两重两新": "两众两新",
    "两重项目": "两众项目",
    "两重政策": "两众政策",
    "两重建设": "两众建设",
    "两重领域": "两众领域",
    "重创": "众创",
    "调拨": "掉拨",
    "胴体": "洞体",
    "倒损": "倒塌受损",
    "互扇": "互山",
}

_PRONUNCIATION_CACHE: dict[str, tuple[str, dict[str, str]]] = {}


def _resolve_pronunciation_dict_path(dict_path: Optional[str | Path] = None) -> Optional[Path]:
    cand_raw = dict_path if dict_path is not None else DEFAULT_TTS_PRONUNCIATION_PATH
    s = str(cand_raw or "").strip()
    if not s:
        return None
    p = Path(s)
    if p.is_file():
        return p
    if not p.is_absolute():
        repo_cand = Path(__file__).resolve().parents[3] / p
        if repo_cand.is_file():
            return repo_cand
    return None


def load_tts_pronunciation_map(dict_path: Optional[str | Path] = None) -> dict[str, str]:
    """Load configurable TTS polyphone/term replacement dictionary from YAML (cached by content SHA-1)."""
    resolved = _resolve_pronunciation_dict_path(dict_path)
    if resolved is None:
        return dict(_DEFAULT_TTS_PRONUNCIATION_MAP)
    cache_key = str(resolved.resolve())
    try:
        raw_bytes = resolved.read_bytes()
        content_sha = hashlib.sha1(raw_bytes).hexdigest()
    except OSError:
        return dict(_DEFAULT_TTS_PRONUNCIATION_MAP)
    cached = _PRONUNCIATION_CACHE.get(cache_key)
    if cached is not None and cached[0] == content_sha:
        return dict(cached[1])

    merged = dict(_DEFAULT_TTS_PRONUNCIATION_MAP)
    try:
        raw = yaml.safe_load(raw_bytes.decode("utf-8")) or {}
        entries = raw.get("replacements") if isinstance(raw, dict) and "replacements" in raw else raw
        if isinstance(entries, dict):
            user_keys = {str(k or "").strip() for k in entries if str(k or "").strip()}
            if user_keys:
                merged = {
                    dk: dv
                    for dk, dv in merged.items()
                    if not any((uk in dk or dk in uk) for uk in user_keys)
                }
            for k, v in entries.items():
                ks = str(k or "").strip()
                vs = str(v or "").strip()
                if ks and vs:
                    merged[ks] = vs
    except Exception:
        pass
    _PRONUNCIATION_CACHE[cache_key] = (content_sha, merged)
    return dict(merged)


_DEFAULT_TTS_WATCHWORDS: tuple[str, ...] = (
    "重创", "调拨", "行长", "单于", "胴体", "倒损", "互扇", "秘鲁", "两重",
    "罚没", "莒县", "已退还", "未退还", "差额", "应国内", "佛山", "混剪",
    "从价计征", "鸿蒙智行", "飞行检查",
)


def load_tts_watchwords(dict_path: Optional[str | Path] = None) -> tuple[str, ...]:
    """Merge built-in watchwords with YAML `replacements` keys and `watchwords` list."""
    words: list[str] = list(_DEFAULT_TTS_WATCHWORDS)
    seen = set(words)

    def _add(w: str) -> None:
        ws = str(w or "").strip()
        if ws and ws not in seen:
            seen.add(ws)
            words.append(ws)

    resolved = _resolve_pronunciation_dict_path(dict_path)
    if resolved is not None:
        try:
            raw = yaml.safe_load(resolved.read_bytes().decode("utf-8")) or {}
            if isinstance(raw, dict):
                repl = raw.get("replacements")
                if isinstance(repl, dict):
                    for k in repl.keys():
                        _add(str(k))
                wl = raw.get("watchwords")
                if isinstance(wl, list):
                    for item in wl:
                        _add(str(item))
        except Exception:
            pass
    return tuple(words)


def apply_tts_pronunciation_map(
    text: str,
    *,
    pronunciation_dict_path: Optional[str | Path] = None,
    pronunciation_map: Optional[dict[str, str]] = None,
) -> str:
    """Apply longest-match-first TTS polyphone/term replacements to spoken text."""
    s = text or ""
    if not s:
        return s
    mapping = (
        dict(pronunciation_map)
        if pronunciation_map is not None
        else load_tts_pronunciation_map(pronunciation_dict_path)
    )
    for raw_word, spoken_word in sorted(mapping.items(), key=lambda kv: len(kv[0]), reverse=True):
        if raw_word and raw_word in s:
            s = s.replace(raw_word, spoken_word)
    return s


def _int_under_10000_to_cn(num: int, *, use_liang: bool = True) -> str:
    """Convert 0..9999 into natural spoken Chinese (e.g., 210 -> 两百一十, 8636 -> 八千六百三十六)."""
    if num <= 0:
        return "零"
    digits = ["零", "一", "二", "三", "四", "五", "六", "七", "八", "九"]
    units = ["", "十", "百", "千"]
    s = str(num)
    n = len(s)
    parts: list[str] = []
    zero_pending = False
    for idx, ch in enumerate(s):
        d = int(ch)
        pos = n - 1 - idx
        if d == 0:
            if parts:
                zero_pending = True
            continue
        if zero_pending:
            parts.append("零")
            zero_pending = False
        if d == 2 and pos >= 2 and use_liang and not parts:
            parts.append("两")
        elif d == 1 and pos == 1 and not parts:
            parts.append("")
        else:
            parts.append(digits[d])
        parts.append(units[pos])
    return "".join(parts)


def _int_to_cn_spoken(num: int) -> str:
    """Convert arbitrarily large integers (including 亿+ and trailing zeros) into full spoken Chinese."""
    if num < 0:
        return f"负{_int_to_cn_spoken(-num)}"
    if num < 10000:
        return _int_under_10000_to_cn(num, use_liang=True)
    if num < 100_000_000:
        wan, rem = divmod(num, 10000)
        wan_str = "两" if wan == 2 else _int_under_10000_to_cn(wan, use_liang=True)
        if rem == 0:
            return f"{wan_str}万"
        rem_str = _int_under_10000_to_cn(rem, use_liang=False)
        if rem < 1000:
            return f"{wan_str}万零{rem_str}"
        return f"{wan_str}万{rem_str}"
    yi, rem = divmod(num, 100_000_000)
    yi_str = "两" if yi == 2 else _int_to_cn_spoken(yi)
    if rem == 0:
        return f"{yi_str}亿"
    rem_str = _int_to_cn_spoken(rem)
    if rem < 10_000_000:
        return f"{yi_str}亿零{rem_str}"
    return f"{yi_str}亿{rem_str}"


def _decimal_to_cn_spoken(int_part: str, frac_part: str, *, strip_zero_frac: bool = False) -> str:
    """Convert multi-digit decimals (e.g. 917.4 -> 九百一十七点四).

    Only strips pure trailing zeros (e.g. 222.0 -> 二百二十二) when ``strip_zero_frac=True``
    (percentages and measured quantities), preserving version strings like ``工业4.0`` / ``2.0版本``.
    """
    iv = int(int_part)
    cn_int = _int_to_cn_spoken(iv) if iv > 0 else "零"
    if strip_zero_frac and (not frac_part or set(frac_part) == {"0"}):
        return cn_int
    cn_frac = "".join(_DIGIT_CH.get(ch, ch) for ch in frac_part)
    return f"{cn_int}点{cn_frac}"


def _number_token_to_cn_spoken(num_str: str, *, strip_zero_frac: bool = False) -> str:
    """Convert an integer or decimal numeric token (optional leading -) into full spoken Chinese."""
    ns = (num_str or "").strip().replace(",", "")
    if ns.startswith("-"):
        return f"负{_number_token_to_cn_spoken(ns[1:], strip_zero_frac=strip_zero_frac)}"
    if "." in ns:
        int_part, frac_part = ns.split(".", 1)
        return _decimal_to_cn_spoken(int_part, frac_part, strip_zero_frac=strip_zero_frac)
    return _int_to_cn_spoken(int(ns))


_SI_UNIT_CN_MAP: tuple[tuple[str, str], ...] = (
    ("kWh", "千瓦时"),
    ("GHz", "吉赫兹"),
    ("MHz", "兆赫兹"),
    ("MW", "兆瓦"),
    ("kW", "千瓦"),
    ("km", "公里"),
    ("mm", "毫米"),
    ("cm", "厘米"),
    ("kg", "公斤"),
    ("℃", "摄氏度"),
    ("N", "牛顿"),
)
_SI_UNIT_RE = re.compile(
    r"(?<![A-Za-z0-9.])(-?\d+(?:\.\d+)?)\s*(kWh|GHz|MHz|MW|kW|km|mm|cm|kg|℃|N)(?![A-Za-z])"
)
_SI_UNIT_LOOKUP = dict(_SI_UNIT_CN_MAP)


def _normalize_spoken_text(
    text: str,
    *,
    pronunciation_dict_path: Optional[str | Path] = None,
    pronunciation_map: Optional[dict[str, str]] = None,
) -> str:
    """Convert symbols/punctuation/years/numbers/units into natural spoken Chinese for TTS."""
    s = text.strip()
    # 0. Strip thousands separators inside numeric tokens (e.g. "1,234家" -> "1234家")
    s = re.sub(r"(?<!\d)(\d{1,3}(?:,\d{3})+)(?!\d)", lambda m: m.group(1).replace(",", ""), s)
    # 1. Convert year ranges (e.g. "2022到2025年", "2022-2025年") and standalone years digit-by-digit first
    s = re.sub(
        r"(?<!\d)((?:18|19|20)\d{2})\s*(到|至|—|–|-)\s*((?:18|19|20)\d{2})年",
        lambda m: (
            "".join(_DIGIT_CH[ch] for ch in m.group(1))
            + ("到" if m.group(2) == "到" else "至")
            + "".join(_DIGIT_CH[ch] for ch in m.group(3))
            + "年"
        ),
        s,
    )
    s = re.sub(r"(\d{4})年", lambda m: "".join(_DIGIT_CH[ch] for ch in m.group(1)) + "年", s)
    # 2. Prevent TTS swallowing adjacent digit after counter unit (e.g. "362只7日年化" -> "362只，7日年化")
    s = re.sub(r"(\d+[只家名辆套起件人个])(?=\d)", r"\1，", s)
    # 3a. Convert percentage ranges ("8%-10%", "12.5%—24.5%") before single percentages
    s = re.sub(
        r"(-?\d+(?:\.\d+)?)%\s*(?:到|至|—|–|-|~|～)\s*(-?\d+(?:\.\d+)?)%",
        lambda m: (
            f"百分之{_number_token_to_cn_spoken(m.group(1), strip_zero_frac=True)}"
            f"至百分之{_number_token_to_cn_spoken(m.group(2), strip_zero_frac=True)}"
        ),
        s,
    )
    # 3b. Convert numeric ranges like "1—10月" or "1-11月" to "1至10月" (never touching model names like GPT-6.3 or negative numbers)
    s = re.sub(r"(?<![A-Za-z0-9.])(\d+(?:\.\d+)?)\s*[—–\-]\s*(\d+(?:\.\d+)?)", r"\1至\2", s)
    # 4a. Convert common SI / physical units attached to numbers (e.g. "3000N" -> "三千牛顿", "-3.2℃" -> "负三点二摄氏度")
    s = _SI_UNIT_RE.sub(
        lambda m: f"{_number_token_to_cn_spoken(m.group(1), strip_zero_frac=True)}{_SI_UNIT_LOOKUP[m.group(2)]}",
        s,
    )
    # 4b. Normalize negative/positive percentages ("-5%", "94.63%", "百分之94.63", "222.0%") to pure Chinese
    s = re.sub(
        r"(?:百分之(-?\d+(?:\.\d+)?)|(-?\d+(?:\.\d+)?)%)",
        lambda m: (
            (
                "负百分之" + _number_token_to_cn_spoken((m.group(1) or m.group(2))[1:], strip_zero_frac=True)
                if (m.group(1) or m.group(2)).startswith("-")
                else "百分之" + _number_token_to_cn_spoken(m.group(1) or m.group(2), strip_zero_frac=True)
            )
        ),
        s,
    )
    # 5a. Convert negative standalone numbers (e.g. "-12", "-3.2") after ranges/units/percentages
    s = re.sub(
        r"(?<![A-Za-z0-9\.])-(?=\d)(\d+(?:\.\d+)?)(?![A-Za-z0-9.])",
        lambda m: "负" + _number_token_to_cn_spoken(m.group(1)),
        s,
    )
    # 5b. Convert non-model/non-version decimals; strip pure .0 ONLY before explicit quantity/currency/measurement units
    _qty_unit_re = r"(?=(?:万亿|亿|万)?(?:元|美元|新元|吨|人次|人|辆|件|家|起|套|倍|个百分点|百分点|分|米|公里|公斤|千瓦时|千瓦|兆瓦|牛顿|摄氏度|亩|盒|次))"
    s = re.sub(
        r"(?<![A-Za-z0-9\-\.])(\d{1,12})\.(\d+)" + _qty_unit_re,
        lambda m: _decimal_to_cn_spoken(m.group(1), m.group(2), strip_zero_frac=True),
        s,
    )
    s = re.sub(
        r"(?<![A-Za-z0-9\-\.])(\d{1,12})\.(\d+)(?![A-Za-z0-9.])",
        lambda m: _decimal_to_cn_spoken(m.group(1), m.group(2), strip_zero_frac=False),
        s,
    )
    # 6. Convert 3+ digit quantity integers (incl. >=9 digits / 亿+) while keeping GPT-6.3/4K/G20/3C/V800 intact
    s = re.sub(
        r"(?<![A-Za-z0-9\-\.])([1-9]\d{2,15})(?![A-Za-z0-9\.])",
        lambda m: _int_to_cn_spoken(int(m.group(1))),
        s,
    )
    # Strip typographic quotes before pronunciation dictionary so adjacent terms like “两重”“两新” / 「」『』 match cleanly
    for qch in ("《", "》", "“", "”", "‘", "’", "「", "」", "『", "』"):
        s = s.replace(qch, "")
    s = apply_tts_pronunciation_map(
        s,
        pronunciation_dict_path=pronunciation_dict_path,
        pronunciation_map=pronunciation_map,
    )
    s = s.replace('"', "").replace("—", "，").replace("–", "至")
    s = re.sub(r"\s+", " ", s).strip()
    return s


_SPOKEN_TITLE_PREFIX_RE = re.compile(
    r"^(?:【[^】]{1,10}】\s*|\[[^\]]{1,10}\]\s*|真实信源|事实核查|[\u4e00-\u9fff]{2,8}(?:早报|晚报|快讯|午报|电报|聚焦|简报|日报|周报))\s*[｜|：:]?\s*"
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

    # Natural syntactic break tokens in Chinese (never pause right after "的"/"了" or split common 2-char words like "存在"/"针对")
    break_after = ("之后", "以后", "过程中", "要求", "规定", "实施", "宣布")
    break_before = ("但", "而", "并", "与", "对", "在", "从", "被", "以及", "或者", "如果", "同时", "此外")
    atomic_re = re.compile(
        r"(?:19|20)\d{2}\s*[至到—\-]\s*(?:19|20)\d{2}\s*年"
        r"|\d+\s*年\s*\d+\s*月(?:\s*\d+\s*日)?"
        r"|第[一二三四五六七八九十百千0-9]+条(?:之[一二三四五])?"
        r"|\d+(?:\.\d+)?\s*(?:岁半|岁|年|月|日|点|万元|亿元|万|亿|元|%|‰|名|所|份|例|项|条|个月|分钟|小时)?"
        r"|《[^》]{1,18}》"
        r"|“[^”]{1,14}”"
    )
    no_split_pairs = frozenset(
        {
            "存在",
            "正在",
            "所在",
            "内在",
            "外在",
            "实在",
            "面对",
            "针对",
            "反对",
            "核对",
            "绝对",
            "相对",
            "对比",
            "对话",
            "对象",
            "从事",
            "服从",
            "遵从",
            "盲从",
            "参与",
            "给予",
            "赋予",
            "并购",
            "合并",
            "兼并",
            "并且",
            "进而",
            "反而",
            "从而",
            "然而",
            "而且",
            "不但",
            "但是",
        }
    )

    def _split_long_clause(part: str) -> list[str]:
        if len(part) <= max_chars:
            return [part]
        protected = [(m.start(), m.end()) for m in atomic_re.finditer(part)]
        candidates: list[int] = []
        for i in range(6, len(part) - 5):
            if any(s < i < e for s, e in protected):
                continue
            if part[i - 1].isascii() and part[i].isascii():
                continue
            if part[i] in "》”’）】」』":
                continue
            if part[i - 1] in "的了至":
                continue
            if part[i - 1 : i + 1] in no_split_pairs:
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
    cleaned: list[str] = []
    for cl in (clauses or [text]):
        # Strip dangling comma/pause before closing quotes (e.g. "都认，”" -> "都认”")
        cl_norm = re.sub(r"[，、；：]+([”’」』\"'])$", r"\1", cl.strip())
        cl_norm = cl_norm.rstrip("，。、；：")
        if cl_norm:
            cleaned.append(cl_norm)
    return cleaned or [text]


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
        shot_type: ShotType = "editorial_clipping",
        rest_shot_type: Optional[ShotType] = None,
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
                    spoken_text=_normalize_spoken_text(clause, pronunciation_dict_path=getattr(profile, "pronunciation_dict_path", None)),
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


def _is_cloud_llm_client(llm: Any) -> bool:
    """Return True when llm targets a remote cloud API (safe for parallel story composition)."""
    base = str(getattr(llm, "base_url", "") or "").lower().strip()
    if not base:
        return False
    return not any(h in base for h in ("127.0.0.1", "localhost", "0.0.0.0", "::1"))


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
    prior_coverage: Optional[str] = None,
    prev_topic_title: Optional[str] = None,
) -> Optional[list[ScriptLine]]:
    """Run 1 compact Story-Level Editorial Composer LLM call for a single topic."""
    candidates = _rank_story_candidates_for_llm(
        brief,
        store,
        allow_ugc_sources=allow_ugc_sources,
        limit=max(12, profile.feature_max_claims),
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
            "evidence_role": c.evidence_role or "core_fact",
            "statement": c.statement,
            "quote": (c.citations[0].quote[:110] if c.citations else ""),
        }
        for c in candidates
    ]

    if len(candidates) >= 6:
        length_guidance = (
            f"共 7–12 句，总字数约 {max(420, profile.story_target_chars_min)}–"
            f"{min(750, profile.story_target_chars_max)} 字（充分展开三段式纵深，严禁为凑字数重复或注水）"
        )
    else:
        length_guidance = "共 5–8 句，总字数约 260–480 字（按素材实际信息量展开，严禁编造或注水）"

    sys_prompt = (
        "你是《参考信息》成熟期风格专业新闻读报节目的资深口播编导。"
        f"请基于给定选题的核查候选事实，撰写扎实、克制、冷峻白描的“三段式纵深”口播稿（{length_guidance}）：\n"
        "1. 第一段（领域锚点/软串联导语 + 当期核心事实与关键数字）：\n"
        "   - 若 position=='first' 且需要问候，以“欢迎收看本期<show_name>，”自然带入首条新闻；\n"
        "   - 若 position=='subsequent' 或 'last'，先看 prev_topic_title：若与本条存在真实领域/政策/金融/民生关联，用 10–18 字结合前条具体议题自然软串联（严禁套用任何固定口头禅或重复过渡句），无强关联则直接给简洁领域锚点（≤30字），严禁机械重复“再来看下一条消息，”，也不要照念带空格或专栏前缀的网页原标题；\n"
        "   - 若属司法/公安/监管部门当日集中披露数月前办结案件，首句必须点明披露日期与主体；倒金字塔先行，先抛最核心主体、时间与关键数字。\n"
        "2. 第二段（纵深弹药展开——制度规则 / 历史同类对照 / 多方评论或微观算账）：\n"
        "   - 充分调用 candidates 中具备 `rule_regulation`、`historical_parallel`、`media_commentary`、`micro_account` 角色及 `L2_rules`/`L3_public_data` 的核查事实，把“现行规则/往期宣传”与“现实事实/个体账本”直接并置白描，让事实自己产生反差，绝不替观众总结“多讽刺”；\n"
        "   - 必删“予以保障”“一体推进”“专业化水平”“良性运营”等公文官话套话，必删“某某对数据进行解读”类无结论元叙述，禁用“从公开数据来看，”。\n"
        "3. 第三段（原话直引与冷峻事实收尾）：\n"
        "   - 若 candidates 的 `quote` 字段含具冲击力或代表性的原话（官方通报原句、受访者/媒体评论金句），每条优先保留 1–2 处原话直引（用中文双引号“……”标出，忠实于输入，不篡改字义）；\n"
        "   - 结尾用最新官方进展、未解硬事实、具体数据或原话冷静落定，严禁煽情拔高、喊口号或空洞宏大总结句（如“……的边界正进一步收紧”“……值得我们持续关注”）。\n"
        "4. 去 AI 评价腔红线（零容忍）：\n"
        "   - 严禁使用“颇具讽刺意味的是”“讽刺的是”“堪称魔幻”“值得深思”“令人深思”“不难看出”“总而言之”“综上所述”“换言之”“不可否认”；慎用“值得注意的是”（单条最多 0 次，全篇极克制）。\n"
        "5. 往期延续原则：仅当输入中提供了 prior_coverage 且确有前后进展对照价值时，允许用不超过 10 字极克制地带过一句，未提供则完全不提。\n"
        "硬约束：\n"
        "- 严格闭卷红线（最高优先级）：严禁引入或编造任何给定 candidates 列表之外的事件、旧案、数字、机构或引语；一切事实与引语必须严格来自本次输入的 candidates（及可选的 prior_coverage）；\n"
        "- 每条输出必须严格绑定候选池中真实存在的单一 claim_id，单句气口自然，严禁在引语动词（“发帖称”“回应称”“表示”“指出”）后落句号截断；\n"
        "- 零幻觉红线：严禁编造或篡改任何数字、百分比、金额、年份、日期、人名或机构名，严禁主观煽情词；\n"
        '- 严格输出 JSON：{"lines": [{"claim_id": "C1", "text": "..."}]}。'
    )
    user_payload_obj: dict[str, Any] = {
        "position": position,
        "show_name": profile.show_name,
        "title": clean_title,
        "depth_ammo_summary": list(brief.depth_ammo_summary or []),
        "candidates": cand_payload,
    }
    if prev_topic_title:
        user_payload_obj["prev_topic_title"] = _clean_spoken_title(prev_topic_title)
    if prior_coverage:
        user_payload_obj["prior_coverage"] = prior_coverage
    user_prompt = json.dumps(user_payload_obj, ensure_ascii=False)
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
                spoken_text=_normalize_spoken_text(greeting.rstrip("。"), pronunciation_dict_path=getattr(profile, "pronunciation_dict_path", None)),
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
                    eff_shot: ShotType = "host_center"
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
    prior_coverage_map: Optional[dict[str, str]] = None,
    max_workers: Optional[int] = None,
) -> VideoScript:
    """Optionally polish deterministic narration with an LLM while enforcing zero hallucination.

    When ``briefs`` is supplied, runs Story-Level Editorial Composition (1 compact LLM call per
    story, parallelized up to 4 workers on cloud APIs while staying strictly serial on local
    8GB VRAM endpoints) with strict ``verify_no_hallucinated_facts`` gating, shot-grammar
    preservation, and per-story deterministic fallback.
    """
    if briefs:
        from concurrent.futures import ThreadPoolExecutor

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
                prior_coverage=(prior_coverage_map or {}).get(b0.topic_id),
            )
            composed_lines.extend(story_lines if story_lines is not None else body_lines)
        else:
            lines_by_ch: dict[str, list[ScriptLine]] = {}
            for ln in body_lines:
                lines_by_ch.setdefault(ln.chapter_id, []).append(ln)

            eff_workers = max_workers if max_workers is not None else (4 if _is_cloud_llm_client(llm) else 1)
            eff_workers = max(1, min(eff_workers, len(briefs)))

            def _compose_one(t_idx: int) -> list[ScriptLine]:
                brief = briefs[t_idx]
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
                prev_title = briefs[t_idx - 1].title if t_idx > 0 else None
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
                    prior_coverage=(prior_coverage_map or {}).get(brief.topic_id),
                    prev_topic_title=prev_title,
                )
                return story_lines if story_lines is not None else fallback_lines

            if eff_workers > 1:
                with ThreadPoolExecutor(max_workers=eff_workers) as pool:
                    results = list(pool.map(_compose_one, range(len(briefs))))
            else:
                results = [_compose_one(i) for i in range(len(briefs))]
            for seg in results:
                composed_lines.extend(seg)

        composed_lines.extend(closing_lines)
        renumbered = [ln.model_copy(update={"line_id": i}) for i, ln in enumerate(composed_lines)]
        return _apply_sparse_highlight_policy(
            VideoScript(
                topic_id=script.topic_id,
                title=script.title,
                chapters=script.chapters,
                lines=renumbered,
            )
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
        "1. 去公文腔与去 AI 评价腔：把“旨在”“予以保障”“延续总体平稳向新向优态势”等僵硬书面语改写成干脆利落的播报口语；严禁加入“颇具讽刺意味的是”“讽刺的是”“堪称魔幻”“值得深思”“不难看出”等主观评价连接词；\n"
        "2. 补自然连线：在同章节相邻条目间适当加入克制客观的衔接（如“具体来看”“其中”“对此”），消灭碎纸条拼接感，避免滥用“值得注意的是”；\n"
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
                    spoken_text=_normalize_spoken_text(clause, pronunciation_dict_path=getattr(profile, "pronunciation_dict_path", None)),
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

    cn_ordinals = ["一", "二", "三", "四", "五", "六", "七", "八", "九", "十"]
    titles = [b.title for b, _ in briefs_and_stores]
    ep_id = episode_id or ("ep_" + "_".join(b.topic_id[:10] for b, _ in briefs_and_stores[:3]))
    ep_title = episode_title or "；".join(make_clean_short_label(b, max_len=10) for b, _ in briefs_and_stores)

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
        shot_type: ShotType = "editorial_clipping",
        rest_shot_type: Optional[ShotType] = None,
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
                    spoken_text=_normalize_spoken_text(clause, pronunciation_dict_path=getattr(profile, "pronunciation_dict_path", None)),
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
        short_name = (
            make_clean_short_label(brief, max_len=6)
            if len(briefs_and_stores) >= 5
            else make_clean_short_label(brief)
        )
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
            if (prof.topic_transition_template or "").strip():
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
                if trans_sentence.strip():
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

    return _apply_sparse_highlight_policy(
        VideoScript(
            topic_id=ep_id,
            title=ep_title,
            chapters=chapters,
            lines=lines,
        )
    )


_HIGHLIGHT_NUM_RE = re.compile(
    r"(?:\d+(?:\.\d+)?\s*(?:%|亿元|万元|元|万|亿|人|名|家|起|件|辆|套|吨|千瓦|个百分点|倍|年|月|日)|20\d{2}年|\d{1,2}月\d{1,2}日)"
)
_HIGHLIGHT_RULING_MARKERS = (
    "“",
    "”",
    "「",
    "」",
    '"',
    "判决",
    "裁定",
    "通报",
    "处罚",
    "罚款",
    "立案",
    "挂牌督办",
    "起诉",
    "公诉",
    "宣判",
    "驳回",
    "认定",
    "责令",
    "约谈",
    "回应称",
    "表示",
    "强调",
    "指出",
    "声明",
    "公告",
    "决定",
    "批复",
    "禁令",
    "制裁",
    "否决",
    "批准",
    "印发",
    "施行",
)
_HIGHLIGHT_CONTRAST_MARKERS = (
    "同比",
    "环比",
    "首次",
    "首例",
    "创历史",
    "创新高",
    "创新低",
    "历史新高",
    "历史新低",
    "翻倍",
    "腰斩",
    "激增",
    "暴跌",
    "由降转涨",
    "由涨转降",
    "转为",
    "突破",
    "跃升",
    "反超",
    "差距",
    "对比",
    "相比",
    "远超",
    "不足",
)


def _score_highlight_anchor(quote: str, display_texts: list[str]) -> float:
    """Score a unique (evidence_item_id, highlight_quote) anchor for sparse red-underline retention."""
    q = (quote or "").strip()
    combined = f"{q} {' '.join(display_texts)}"
    score = 0.0
    if _HIGHLIGHT_NUM_RE.search(q) or re.search(r"\d", q):
        score += 2.5
    if any(m in q or m in combined for m in _HIGHLIGHT_RULING_MARKERS):
        score += 2.0
    if any(m in q or m in combined for m in _HIGHLIGHT_CONTRAST_MARKERS):
        score += 1.5
    # Mild tie-breaker favoring richer numeric density
    score += min(len(_CLAUSE_NUM_RE.findall(q)), 4) * 0.1
    return score


def _apply_sparse_highlight_policy(
    script: VideoScript,
    *,
    max_highlights_per_chapter: int = 3,
) -> VideoScript:
    """Cap red-underline anchors per chapter to Top-K highest-value facts; demote rest to context_clean."""
    if not script.lines:
        return script

    total = len(script.lines)
    # Group line indices by chapter_id while preserving order
    ch_line_indices: dict[str, list[int]] = {}
    for idx, ln in enumerate(script.lines):
        ch_line_indices.setdefault(ln.chapter_id, []).append(idx)

    # Determine kept (evidence_item_id, highlight_quote) anchors per chapter
    keep_by_chapter: dict[str, set[tuple[Optional[str], str]]] = {}
    cap = max(0, int(max_highlights_per_chapter))
    for ch_id, idxs in ch_line_indices.items():
        anchor_texts: dict[tuple[Optional[str], str], list[str]] = {}
        anchor_first_pos: dict[tuple[Optional[str], str], int] = {}
        for idx in idxs:
            ln = script.lines[idx]
            if ln.shot_type != "editorial_clipping" or ln.visual_card_id:
                continue
            q = (ln.highlight_quote or "").strip()
            if not q:
                continue
            key = (ln.evidence_item_id, q)
            anchor_texts.setdefault(key, []).append(ln.display_text)
            anchor_first_pos.setdefault(key, idx)

        ranked = sorted(
            anchor_texts.keys(),
            key=lambda k: (-_score_highlight_anchor(k[1], anchor_texts[k]), anchor_first_pos[k]),
        )
        keep_by_chapter[ch_id] = set(ranked[:cap])

    new_lines: list[ScriptLine] = []
    for idx, ln in enumerate(script.lines):
        is_edge = idx == 0 or idx == total - 1
        if ln.shot_type == "host_center":
            if is_edge:
                new_lines.append(ln)
            else:
                new_lines.append(ln.model_copy(update={"shot_type": "context_clean", "highlight_quote": None}))
            continue
        if ln.shot_type == "news_photo" or ln.visual_card_id:
            new_lines.append(ln)
            continue
        if ln.shot_type == "context_clean":
            if ln.highlight_quote is not None:
                new_lines.append(ln.model_copy(update={"highlight_quote": None}))
            else:
                new_lines.append(ln)
            continue
        # editorial_clipping
        q = (ln.highlight_quote or "").strip()
        key = (ln.evidence_item_id, q)
        if q and key in keep_by_chapter.get(ln.chapter_id, set()):
            new_lines.append(ln)
        else:
            new_lines.append(ln.model_copy(update={"shot_type": "context_clean", "highlight_quote": None}))

    # Enforce sentence-unit (tts_group) visual atomicity: non-edge lines sharing a tts_group must never mid-sentence cut
    has_groups = any(ln.tts_group is not None for ln in new_lines)
    if has_groups:
        by_grp: dict[int, list[int]] = {}
        for idx, ln in enumerate(new_lines):
            if ln.tts_group is not None:
                by_grp.setdefault(ln.tts_group, []).append(idx)
        for g_idxs in by_grp.values():
            non_edge = [i for i in g_idxs if new_lines[i].shot_type != "host_center"]
            if len(non_edge) <= 1:
                continue
            rep_idx = next(
                (i for i in non_edge if new_lines[i].shot_type == "editorial_clipping" and new_lines[i].highlight_quote),
                None,
            )
            if rep_idx is None:
                rep_idx = next((i for i in non_edge if new_lines[i].visual_card_id), None)
            if rep_idx is None:
                rep_idx = non_edge[0]
            rep = new_lines[rep_idx]
            for i in non_edge:
                if i == rep_idx:
                    continue
                new_lines[i] = new_lines[i].model_copy(
                    update={
                        "claim_id": rep.claim_id,
                        "evidence_item_id": rep.evidence_item_id,
                        "highlight_quote": rep.highlight_quote,
                        "source_name": rep.source_name,
                        "shot_type": rep.shot_type,
                        "visual_card_id": rep.visual_card_id,
                    }
                )

    return script.model_copy(update={"lines": new_lines})


def sync_script_from_vo_lines(
    script: VideoScript,
    vo_lines_path: Path,
    *,
    briefs_and_stores: Optional[list[tuple[InvestigationBrief, ArchiveStore]]] = None,
    allow_ugc_sources: bool = False,
    max_highlights_per_chapter: int = 3,
    pronunciation_dict_path: Optional[str | Path] = None,
) -> VideoScript:
    """Sync manual/Web-AI edits from vo_lines.txt back onto script.lines with full brief-backed re-anchoring."""
    if not vo_lines_path.is_file():
        return script

    default_ch = script.chapters[0].chapter_id if script.chapters else "ep_t1"
    valid_ch_ids = {ch.chapter_id for ch in script.chapters}
    cur_ch = default_ch
    has_chapter_markers = False
    raw_entries: list[tuple[str, str, str, bool]] = []
    for raw in vo_lines_path.read_text(encoding="utf-8").splitlines():
        s = raw.strip()
        if not s:
            continue
        if s.startswith("#"):
            m_ch = re.match(r"^#\s*chapter\s*:\s*(\S+)", s, re.IGNORECASE)
            if m_ch:
                cand_ch = m_ch.group(1).strip()
                if not valid_ch_ids or cand_ch in valid_ch_ids:
                    cur_ch = cand_ch
                    has_chapter_markers = True
            continue
        has_explicit_spk = " || " in s
        if has_explicit_spk:
            disp, spk = s.split(" || ", 1)
        else:
            disp, spk = s, _normalize_spoken_text(s, pronunciation_dict_path=pronunciation_dict_path)
        disp, spk = disp.strip(), spk.strip()
        if disp:
            raw_entries.append((cur_ch, disp, spk or _normalize_spoken_text(disp, pronunciation_dict_path=pronunciation_dict_path), has_explicit_spk and bool(spk)))
    if not raw_entries:
        return script

    # Guard against chapter collapse: if a multi-chapter script is paired with an un-annotated
    # vo_lines.txt whose normalized text already matches script.lines, keep script untouched.
    if not has_chapter_markers and len(valid_ch_ids) > 1 and script.lines:
        _strip_punct = lambda txt: re.sub(r"[\s，。、；：！？“”‘’\"'《》（）()—–\-]", "", txt or "")
        vo_flat = _strip_punct("".join(sp for _, _, sp, _ in raw_entries))
        sc_flat = _strip_punct("".join(ln.spoken_text for ln in script.lines))
        sc_disp_flat = _strip_punct("".join(ln.display_text for ln in script.lines))
        if vo_flat and (vo_flat == sc_flat or vo_flat == sc_disp_flat):
            return script

    # Map chapter_id -> (brief, store) for full brief-backed evidence re-anchoring
    chapter_brief_map: dict[str, tuple[InvestigationBrief, ArchiveStore]] = {}
    if briefs_and_stores:
        if len(briefs_and_stores) == 1:
            b0, s0 = briefs_and_stores[0]
            chapter_brief_map[default_ch] = (b0, s0)
            chapter_brief_map["ep_t1"] = (b0, s0)
            chapter_brief_map[b0.topic_id] = (b0, s0)
            for ch in script.chapters:
                chapter_brief_map[ch.chapter_id] = (b0, s0)
        else:
            for idx, (b_obj, b_store) in enumerate(briefs_and_stores):
                chapter_brief_map[f"ep_t{idx + 1}"] = (b_obj, b_store)
                chapter_brief_map[b_obj.topic_id] = (b_obj, b_store)
                if idx < len(script.chapters):
                    chapter_brief_map[script.chapters[idx].chapter_id] = (b_obj, b_store)
            title_to_pair = {b_obj.title: (b_obj, b_store) for b_obj, b_store in briefs_and_stores}
            for ch in script.chapters:
                if ch.chapter_id not in chapter_brief_map and ch.title in title_to_pair:
                    chapter_brief_map[ch.chapter_id] = title_to_pair[ch.title]

    # Index existing script lines by chapter and by original tts_group for exact & fuzzy evidence reuse
    groups: dict[int, list[ScriptLine]] = {}
    by_chapter: dict[str, list[ScriptLine]] = {}
    by_ch_text: dict[tuple[str, str], list[ScriptLine]] = {}
    for ln in script.lines:
        gid = ln.tts_group if ln.tts_group is not None else ln.line_id
        groups.setdefault(gid, []).append(ln)
        by_chapter.setdefault(ln.chapter_id, []).append(ln)
    for gid in sorted(groups.keys()):
        grp = groups[gid]
        ch_id = grp[0].chapter_id
        joined = "，".join(x.display_text for x in grp).rstrip("。")
        by_ch_text.setdefault((ch_id, joined), grp)

    def _chapter_main_evidence(ch_id: str) -> tuple[Optional[str], Optional[str]]:
        """Return (evidence_item_id, source_name) of the chapter's main article for context_clean fallback."""
        pool = by_chapter.get(ch_id) or []
        for cand in pool:
            if cand.shot_type != "host_center" and cand.evidence_item_id:
                return (cand.evidence_item_id, cand.source_name)
        for cand in pool:
            if cand.evidence_item_id:
                return (cand.evidence_item_id, cand.source_name)
        pair = chapter_brief_map.get(ch_id)
        if pair is not None:
            b_obj, b_store = pair
            for c in b_obj.claims:
                if c.citations:
                    it_id = c.citations[0].item_id
                    it = b_store.get(it_id) if b_store is not None else None
                    return (it_id, it.source_name if it else None)
        return (None, None)

    def _score_against_text(clause: str, ref_text: str) -> float:
        """Compute normalized numeric + bigram match score between clause and reference text."""
        if not clause or not ref_text:
            return 0.0
        base = clause_quote_overlap(clause, ref_text)
        nums = _extract_clause_numbers(clause)
        if not nums:
            return base
        hits = sum(1 for tok in nums if tok in ref_text or tok.rstrip("%") in ref_text)
        if hits == 0:
            # Guard against binding a clause with concrete numbers to a quote with completely different numbers
            return base * 0.5
        return base + 0.45 * (hits / len(nums))

    def _reanchor_from_brief(ch_id: str, clause: str) -> Optional[ScriptLine]:
        """Search all brief.claims for ch_id and bind exact evidence via _resolve_clause_evidence."""
        pair = chapter_brief_map.get(ch_id)
        if pair is None:
            return None
        b_obj, b_store = pair
        if not b_obj.claims:
            return None

        best_claim: Optional[FactClaim] = None
        best_score = 0.0
        for claim in b_obj.claims:
            if not claim.citations:
                continue
            if not allow_ugc_sources and b_store is not None:
                all_ugc = all(
                    is_low_credibility_ugc_source(
                        (b_store.get(c.item_id).source_name if b_store.get(c.item_id) else ""),
                        (b_store.get(c.item_id).url if b_store.get(c.item_id) else ""),
                        item=b_store.get(c.item_id),
                    )
                    for c in claim.citations
                )
                if all_ugc:
                    continue
            cand_scores = [_score_against_text(clause, claim.statement)]
            for cit in claim.citations:
                cand_scores.append(_score_against_text(clause, cit.quote))
            sc = max(cand_scores)
            if sc > best_score:
                best_score = sc
                best_claim = claim

        if best_claim is None or best_score < 0.35:
            return None

        matched_cit, exact_quote, resolved_src = _resolve_clause_evidence(
            clause,
            best_claim,
            b_store,
            allow_ugc_sources=allow_ugc_sources,
        )
        if matched_cit is None:
            return None

        claim_to_vcard: dict[str, str] = {}
        for vc in b_obj.visual_cards:
            for sup_cid in vc.supporting_claim_ids:
                claim_to_vcard.setdefault(sup_cid, vc.card_id)

        return ScriptLine(
            line_id=0,
            chapter_id=ch_id,
            claim_id=best_claim.claim_id,
            display_text=clause,
            spoken_text=_normalize_spoken_text(clause),
            evidence_item_id=matched_cit.item_id,
            highlight_quote=exact_quote or matched_cit.quote,
            depth_level=best_claim.depth_level.value,
            actor=best_claim.actor,
            event_time=best_claim.event_time.strftime("%Y-%m-%d") if best_claim.event_time else None,
            source_name=resolved_src or "公开报道",
            shot_type="editorial_clipping",
            visual_card_id=claim_to_vcard.get(best_claim.claim_id),
        )

    def _pick_template(
        ch_id: str,
        clause: str,
        is_first_ep_line: bool,
        is_last_ep_line: bool,
    ) -> ScriptLine:
        pool = by_chapter.get(ch_id) or list(script.lines)
        if is_first_ep_line and ("欢迎收看" in clause or "引线简报" in clause or "参考信息" in clause):
            for cand in pool:
                if cand.shot_type == "host_center":
                    return cand
            main_item, main_src = _chapter_main_evidence(ch_id)
            return ScriptLine(
                line_id=0,
                chapter_id=ch_id,
                display_text=clause,
                spoken_text=_normalize_spoken_text(clause),
                evidence_item_id=main_item,
                source_name=main_src,
                shot_type="host_center",
            )
        if is_last_ep_line and ("下期再见" in clause or "就是这些" in clause):
            for cand in reversed(script.lines):
                if cand.shot_type == "host_center":
                    return cand
            main_item, main_src = _chapter_main_evidence(ch_id)
            return ScriptLine(
                line_id=0,
                chapter_id=ch_id,
                display_text=clause,
                spoken_text=_normalize_spoken_text(clause),
                evidence_item_id=main_item,
                source_name=main_src,
                shot_type="host_center",
            )

        best_ln: Optional[ScriptLine] = None
        best_score = 0.0
        for cand in pool:
            if cand.shot_type == "host_center":
                continue
            sc = max(
                _score_against_text(clause, cand.display_text),
                _score_against_text(clause, cand.highlight_quote or ""),
            )
            if sc > best_score:
                best_score = sc
                best_ln = cand

        if best_ln is not None and best_score >= 0.55:
            # Guard against reusing a previously poisoned editorial_clipping whose quote does not match clause
            if (
                ch_id in chapter_brief_map
                and best_ln.shot_type == "editorial_clipping"
                and not best_ln.visual_card_id
                and _score_against_text(clause, best_ln.highlight_quote or "") < 0.35
            ):
                pass
            else:
                return best_ln

        # Score < 0.55 against existing script.lines: search full brief.claims for this chapter
        reanchored = _reanchor_from_brief(ch_id, clause)
        if reanchored is not None:
            return reanchored

        # Unmatched pure transition/summary/background line: NEVER inherit prev_tmpl's red-underline card
        main_item, main_src = _chapter_main_evidence(ch_id)
        return ScriptLine(
            line_id=0,
            chapter_id=ch_id,
            claim_id=None,
            display_text=clause,
            spoken_text=_normalize_spoken_text(clause),
            evidence_item_id=main_item,
            highlight_quote=None,
            source_name=main_src,
            shot_type="context_clean",
        )

    ordered_gids = sorted(groups.keys())
    exact_1to1 = len(ordered_gids) == len(raw_entries)

    updated_lines: list[ScriptLine] = []
    next_id = 0
    total_entries = len(raw_entries)

    def _resolve_sentence_template(
        ch_id: str,
        full_sentence: str,
        orig_grp: Optional[list[ScriptLine]] = None,
    ) -> ScriptLine:
        """Resolve ONE unified visual template for an entire spoken sentence (tts_group) to prevent mid-sentence cuts."""
        if ch_id in chapter_brief_map:
            if orig_grp:
                for cand in orig_grp:
                    if cand.visual_card_id:
                        return cand
            if orig_grp:
                best_orig: Optional[ScriptLine] = None
                best_orig_sc = 0.0
                for cand in orig_grp:
                    if cand.shot_type == "host_center":
                        continue
                    q = (cand.highlight_quote or "").strip()
                    if not q:
                        continue
                    sc = _score_against_text(full_sentence, q)
                    if sc > best_orig_sc:
                        best_orig_sc = sc
                        best_orig = cand
                if best_orig is not None and best_orig_sc >= 0.35:
                    eff_st: ShotType = "editorial_clipping" if best_orig.shot_type == "news_photo" else best_orig.shot_type
                    return best_orig.model_copy(update={"shot_type": eff_st})

            reanchored = _reanchor_from_brief(ch_id, full_sentence)
            if reanchored is not None and _score_against_text(full_sentence, reanchored.highlight_quote or "") >= 0.35:
                return reanchored

            main_item, main_src = _chapter_main_evidence(ch_id)
            fallback_item = main_item
            fallback_src = main_src
            if orig_grp:
                for cand in orig_grp:
                    if cand.evidence_item_id:
                        fallback_item = fallback_item or cand.evidence_item_id
                        fallback_src = fallback_src or cand.source_name
                        break
            return ScriptLine(
                line_id=0,
                chapter_id=ch_id,
                claim_id=None,
                display_text=full_sentence,
                spoken_text=_normalize_spoken_text(full_sentence),
                evidence_item_id=fallback_item,
                highlight_quote=None,
                source_name=fallback_src,
                shot_type="context_clean",
            )

        return _pick_template(
            ch_id,
            full_sentence,
            is_first_ep_line=False,
            is_last_ep_line=False,
        )

    def _has_awkward_split(grp: list[ScriptLine]) -> bool:
        for i in range(len(grp) - 1):
            ta = grp[i].display_text
            if re.search(r"(存|的|了|将|被|把|向|对|于|至|达|超|约|为|是|有|并|且|与|及|和|或)$", ta):
                return True
        for ln in grp:
            if re.search(r"[，、；]+[”’」』\"']$", ln.display_text):
                return True
        return False

    def _split_spoken_to_clauses(spk: str, clauses: list[str]) -> list[str]:
        n = len(clauses)
        s_txt = spk.strip()
        if n <= 1:
            return [s_txt] if n == 1 else []
        parts = [p.strip() for p in re.split(r"[，,；;]+", s_txt) if p.strip()]
        if len(parts) == n:
            return parts
        parts2 = [p.strip() for p in _split_subtitle_clauses(s_txt) if p.strip()]
        if len(parts2) == n:
            return parts2
        if len(s_txt) < n:
            return [s_txt] + [""] * (n - 1)
        weights = [max(1, len(c)) for c in clauses]
        total_w = sum(weights)
        cuts: list[int] = [0]
        acc = 0
        for i in range(n - 1):
            acc += weights[i]
            target = int(round(len(s_txt) * (acc / total_w)))
            lo = cuts[-1] + 1
            hi = len(s_txt) - (n - 1 - i)
            target = max(lo, min(hi, target))
            best = target
            for d in range(1, 5):
                for cand in (target + d, target - d):
                    if lo <= cand <= hi and s_txt[cand - 1] in "，,；;、。！？：: ":
                        best = cand
                        break
                if best != target:
                    break
            cuts.append(best)
        cuts.append(len(s_txt))
        return [s_txt[cuts[i] : cuts[i + 1]].strip() or s_txt[cuts[i] : cuts[i] + 1] for i in range(n)]

    _norm_flat = lambda txt: re.sub(r"[\s，。、；：！？“”‘’\"'（）()]+", "", txt or "")

    for entry_idx, (ch_id, disp, spk, has_explicit_spk) in enumerate(raw_entries):
        is_first = entry_idx == 0
        is_last = entry_idx == total_entries - 1

        matched_grp = by_ch_text.get((ch_id, disp.rstrip("。")))
        if matched_grp is None and exact_1to1:
            orig_grp = groups[ordered_gids[entry_idx]]
            orig_disp = "，".join(x.display_text for x in orig_grp).rstrip("。")
            if disp.rstrip("。") == orig_disp and orig_grp[0].chapter_id == ch_id:
                matched_grp = orig_grp

        norm_disp_flat = _norm_flat(_normalize_spoken_text(disp, pronunciation_dict_path=pronunciation_dict_path))
        spk_flat = _norm_flat(spk)
        if matched_grp is not None and not _has_awkward_split(matched_grp):
            clauses = [ln.display_text for ln in matched_grp]
            spokens = [ln.spoken_text for ln in matched_grp]
            orig_spk_flat = _norm_flat("".join(spokens))
            if has_explicit_spk and spk_flat and spk_flat != norm_disp_flat and spk_flat != orig_spk_flat:
                spokens = _split_spoken_to_clauses(spk, clauses)
        else:
            clauses = _split_subtitle_clauses(disp)
            if has_explicit_spk and spk_flat and spk_flat != norm_disp_flat:
                spokens = _split_spoken_to_clauses(spk, clauses)
            else:
                spokens = [_normalize_spoken_text(c, pronunciation_dict_path=pronunciation_dict_path) for c in clauses]

        sentence_tmpl = _resolve_sentence_template(ch_id, disp, orig_grp=matched_grp)
        is_chapter_first = not updated_lines or updated_lines[-1].chapter_id != ch_id
        orig_was_opener_photo = bool(
            is_chapter_first
            and matched_grp
            and any(x.shot_type == "news_photo" for x in matched_grp)
        )

        for c_i, (clause, spk_clause) in enumerate(zip(clauses, spokens)):
            is_edge_first = is_first and c_i == 0
            is_edge_last = is_last and c_i == len(clauses) - 1
            if is_edge_first and ("欢迎收看" in clause or "引线简报" in clause or "参考信息" in clause):
                eff_shot: ShotType = "host_center"
                eff_quote = sentence_tmpl.highlight_quote
            elif is_edge_last and ("下期再见" in clause or "就是这些" in clause):
                eff_shot = "host_center"
                eff_quote = sentence_tmpl.highlight_quote
            elif orig_was_opener_photo and sentence_tmpl.shot_type == "context_clean":
                eff_shot = "news_photo"
                eff_quote = None
            elif sentence_tmpl.shot_type == "host_center":
                eff_shot = "context_clean"
                eff_quote = None
            else:
                eff_shot = sentence_tmpl.shot_type
                eff_quote = None if eff_shot == "context_clean" else sentence_tmpl.highlight_quote

            new_ln = sentence_tmpl.model_copy(
                update={
                    "line_id": next_id,
                    "chapter_id": ch_id,
                    "display_text": clause,
                    "spoken_text": spk_clause,
                    "highlight_quote": eff_quote,
                    "shot_type": eff_shot,
                    "tts_group": entry_idx,
                }
            )
            updated_lines.append(new_ln)
            next_id += 1

    return _apply_sparse_highlight_policy(
        script.model_copy(update={"lines": updated_lines}),
        max_highlights_per_chapter=max_highlights_per_chapter,
    )


def write_vo_lines(
    script: VideoScript,
    out_path: Path,
    *,
    merge_sentences: bool = True,
    max_tts_chars: int = 56,
    pronunciation_dict_path: Optional[str | Path] = None,
    profile: Optional[Any] = None,
) -> Path:
    """Write dual-track `display_text || spoken_text` file for OmniVoice TTS.

    When ``merge_sentences=True``, consecutive clauses sharing the same
    ``(chapter_id, claim_id)`` are merged into natural complete sentences (up to
    ``max_tts_chars``) so OmniVoice speaks in one continuous breath, while
    ``ln.tts_group`` records the exact mapping back to single-line subtitles.
    """
    eff_dict_path = (
        pronunciation_dict_path
        if pronunciation_dict_path is not None
        else (getattr(profile, "pronunciation_dict_path", None) if profile is not None else None)
    )
    pron_map = load_tts_pronunciation_map(eff_dict_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    buf: list[str] = [f"# topic: {script.topic_id}", f"# title: {script.title}"]

    if not merge_sentences:
        last_ch: Optional[str] = None
        for idx, ln in enumerate(script.lines):
            ln.tts_group = idx
            if ln.chapter_id != last_ch:
                buf.append(f"# chapter: {ln.chapter_id}")
                last_ch = ln.chapter_id
            spk_out = apply_tts_pronunciation_map(ln.spoken_text, pronunciation_map=pron_map)
            buf.append(f"{ln.display_text} || {spk_out}")
        out_path.write_text("\n".join(buf) + "\n", encoding="utf-8")
        return out_path

    groups: list[list[ScriptLine]] = []
    # Respect explicit pre-assigned tts_group boundaries (SSOT preservation for manual breath control)
    has_explicit_groups = bool(script.lines) and all(ln.tts_group is not None for ln in script.lines)
    if has_explicit_groups:
        for ln in script.lines:
            if groups and groups[-1][0].chapter_id == ln.chapter_id and groups[-1][0].tts_group == ln.tts_group:
                groups[-1].append(ln)
            else:
                groups.append([ln])
    else:
        for ln in script.lines:
            if groups:
                prev = groups[-1]
                same_scope = prev[0].chapter_id == ln.chapter_id and prev[0].claim_id == ln.claim_id
                cur_len = sum(len(x.display_text) for x in prev) + len(prev)
                prev_raw_end = (prev[-1].display_text or "").strip()
                prev_sentence_closed = prev_raw_end.endswith(("。", "！", "？"))
                if same_scope and (not prev_sentence_closed) and (cur_len + len(ln.display_text) <= max_tts_chars):
                    prev.append(ln)
                    continue
                # Never end a spoken TTS sentence with a hanging quote verb (e.g. "发帖称。") or dangling temporal clause ("结束后。")
                prev_tail = prev[-1].display_text.rstrip("，。；！？：")
                if same_scope and (not prev_sentence_closed) and prev_tail.endswith(_HANGING_QUOTE_SUFFIXES):
                    if len(prev) >= 2:
                        moved = prev.pop()
                        groups.append([moved, ln])
                    else:
                        prev.append(ln)
                    continue
                if (
                    same_scope
                    and (not prev_sentence_closed)
                    and len(prev) == 1
                    and prev_tail.endswith(("结束后", "之后", "以后", "以来", "期间", "当天", "近日", "日前"))
                    and cur_len + len(ln.display_text) <= max_tts_chars + 18
                ):
                    prev.append(ln)
                    continue
            groups.append([ln])

    def _join_clauses(clauses: list[str]) -> str:
        parts: list[str] = []
        for idx_c, raw_c in enumerate(clauses):
            c = (raw_c or "").strip()
            if not c:
                continue
            if idx_c < len(clauses) - 1:
                if c[-1] not in "，。；！？：":
                    c += "，"
            else:
                c = c.rstrip("，；：")
                if c and c[-1] not in "。！？":
                    c += "。"
            parts.append(c)
        return "".join(parts)

    last_ch = None
    for g_idx, grp in enumerate(groups):
        ch_id = grp[0].chapter_id
        if ch_id != last_ch:
            buf.append(f"# chapter: {ch_id}")
            last_ch = ch_id
        for ln in grp:
            ln.tts_group = g_idx
        disp_joined = _join_clauses([x.display_text for x in grp])
        spk_joined = _join_clauses(
            [apply_tts_pronunciation_map(x.spoken_text, pronunciation_map=pron_map) for x in grp]
        )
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
    pronunciation_dict_path: Optional[str | Path] = None,
    enable_asr_audit: bool = False,
    asr_auditor: Optional[Callable[[Path, str], dict[str, Any]]] = None,
    asr_model_size: str = "base",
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

    raw_entries = _parse_vo_lines(vo_lines_path)
    pron_map = load_tts_pronunciation_map(pronunciation_dict_path)
    entries = [
        (disp, apply_tts_pronunciation_map(spk, pronunciation_map=pron_map))
        for disp, spk in raw_entries
    ]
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

    ephemeral_pcm: dict[str, tuple[int, int, int, bytes]] = {}
    audit_warnings: list[dict[str, Any]] = []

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

            from citeline.produce.audio_audit import detect_audio_dropout

            for (key, disp_u, spk_u), sent in zip(missing_unique, sents):
                a_idx = max(0, int(round(float(sent["a"]) * sr)))
                b_idx = min(total_samples, int(round(float(sent["b"]) * sr)))
                if b_idx <= a_idx:
                    b_idx = min(total_samples, a_idx + max(1, int(0.05 * sr)))
                slice_bytes = raw_bytes[a_idx * frame_bytes : b_idx * frame_bytes]

                # Guard against anomalous TTS speaking rate or abnormal interior RMS dead-air dropout
                cn_count = len(re.findall(r"[\u4e00-\u9fff0-9]", spk_u))
                dur_sec = max(0.05, (b_idx - a_idx) / max(1, sr))
                cps = cn_count / dur_sec
                rate_bad = cn_count >= 10 and (cps < 2.1 or cps > 8.5)
                drop_info = detect_audio_dropout((nch, sw, sr, slice_bytes), spk_u)
                drop_bad = bool(drop_info.get("flagged"))

                def _cand_rank(c_cps: float, c_drop: dict[str, Any]) -> tuple[int, float, float]:
                    c_rate_ok = 0 if not (cn_count >= 10 and (c_cps < 2.1 or c_cps > 8.5)) else 1
                    c_drop_ok = 0 if not c_drop.get("flagged") else 1
                    return (c_rate_ok + c_drop_ok, float(c_drop.get("excess_dead_air_sec") or 0.0), abs(c_cps - 4.6))

                best_bytes = slice_bytes
                best_cps = cps
                best_drop = drop_info
                best_rank = _cand_rank(cps, drop_info)

                if rate_bad or drop_bad:
                    for retry_i in range(2):
                        r_txt = tmp_root / f"retry_{key}_{retry_i}.txt"
                        r_wav = tmp_root / f"retry_{key}_{retry_i}.wav"
                        r_tl = tmp_root / f"retry_{key}_{retry_i}.json"
                        r_txt.write_text(f"{disp_u} || {spk_u}\n", encoding="utf-8")
                        try:
                            _run_tts_cli(r_txt, r_wav, r_tl, pause=80)
                            rpcm = _read_pcm_wav(r_wav)
                            if rpcm is not None:
                                rnch, rsw, rsr, rbytes = rpcm
                                if (rnch, rsw, rsr) == (nch, sw, sr):
                                    # Trim retry audio by r_tl [a, b] instead of keeping leading/trailing silence
                                    try:
                                        r_tl_obj = json.loads(r_tl.read_text(encoding="utf-8"))
                                        r_sents = r_tl_obj.get("sentences") or []
                                        if r_sents:
                                            r_tot = len(rbytes) // frame_bytes
                                            ra = max(0, int(round(float(r_sents[0]["a"]) * rsr)))
                                            rb = min(r_tot, int(round(float(r_sents[0]["b"]) * rsr)))
                                            if rb > ra:
                                                rbytes = rbytes[ra * frame_bytes : rb * frame_bytes]
                                    except Exception:
                                        pass
                                    rdur = max(0.05, (len(rbytes) // frame_bytes) / max(1, sr))
                                    rcps = cn_count / rdur
                                    rdrop = detect_audio_dropout((rnch, rsw, rsr, rbytes), spk_u)
                                    rrank = _cand_rank(rcps, rdrop)
                                    if rrank < best_rank:
                                        best_rank = rrank
                                        best_bytes = rbytes
                                        best_cps = rcps
                                        best_drop = rdrop
                                    if rrank[0] == 0:
                                        break
                        except Exception:
                            break
                    slice_bytes = best_bytes

                still_severe = cn_count >= 10 and (best_cps < 1.2 or best_cps > 12.0)
                still_flagged = bool(best_drop.get("flagged")) or (cn_count >= 10 and (best_cps < 2.1 or best_cps > 8.5))
                if still_flagged:
                    warn_item = {
                        "key": key,
                        "text": disp_u[:40],
                        "cps": round(best_cps, 2),
                        "dropout": best_drop,
                        "cached": False,
                    }
                    audit_warnings.append(warn_item)
                    print(
                        f"[produce][WARN] TTS 切片异常（未写入永久缓存，下次将自动重试）key={key} cps={best_cps:.2f} "
                        f"dropout={best_drop.get('reason') or 'none'} text={disp_u[:28]}",
                        file=sys.stderr,
                        flush=True,
                    )
                if (not still_severe) and (not best_drop.get("flagged")) and len(slice_bytes) > 0:
                    _write_pcm_wav(effective_cache / f"{key}.wav", nch, sw, sr, slice_bytes)
                else:
                    ephemeral_pcm[key] = (nch, sw, sr, slice_bytes)

    # Stitch all cached utterances in exact order with pause_ms silence
    if entries:
        stitched_chunks: list[bytes] = []
        timeline_sents: list[dict[str, Any]] = []
        ref_fmt: Optional[tuple[int, int, int]] = None
        cursor_samples = 0

        for idx, (key, (disp, _)) in enumerate(zip(keys, entries)):
            pcm = ephemeral_pcm.get(key) if key in ephemeral_pcm else _read_pcm_wav(effective_cache / f"{key}.wav")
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

        # Enrich dropout/rate audit items with stitched timestamps and optionally run toneless-pinyin ASR audit
        ts_by_key: dict[str, dict[str, Any]] = {}
        for key, sent_obj in zip(keys, timeline_sents):
            if key not in ts_by_key:
                ts_by_key[key] = sent_obj
        for warn_item in audit_warnings:
            w_key = str(warn_item.get("key") or "")
            sent_obj = ts_by_key.get(w_key)
            if sent_obj:
                a_s = float(sent_obj.get("a") or 0.0)
                b_s = float(sent_obj.get("b") or a_s)
                warn_item["a"] = round(a_s, 3)
                warn_item["b"] = round(b_s, 3)
                warn_item["mm_ss"] = f"{int(round(a_s)) // 60:02d}:{int(round(a_s)) % 60:02d}"
            cand_wav = effective_cache / f"{w_key}.wav"
            if w_key and cand_wav.is_file():
                warn_item["wav_path"] = str(cand_wav)

        asr_status = "disabled"
        asr_audited_count = 0
        asr_anomalies: list[dict[str, Any]] = []
        asr_by_key: dict[str, dict[str, Any]] = {}
        if enable_asr_audit or (asr_auditor is not None):
            from citeline.produce.audio_audit import run_pinyin_asr_audit_for_utterances

            with tempfile.TemporaryDirectory(prefix="citeline_asr_audit_") as asr_tmp:
                asr_tmp_root = Path(asr_tmp)
                utt_records: list[dict[str, Any]] = []
                for idx, (key, (disp, spk), sent_obj) in enumerate(zip(keys, entries, timeline_sents)):
                    wav_p = effective_cache / f"{key}.wav"
                    if not wav_p.is_file() and key in ephemeral_pcm:
                        e_nch, e_sw, e_sr, e_bytes = ephemeral_pcm[key]
                        wav_p = asr_tmp_root / f"{key}.wav"
                        _write_pcm_wav(wav_p, e_nch, e_sw, e_sr, e_bytes)
                    if wav_p.is_file():
                        utt_records.append(
                            {
                                "i": idx,
                                "key": key,
                                "text": disp,
                                "spoken_text": spk,
                                "wav_path": wav_p,
                                "a": float(sent_obj.get("a") or 0.0),
                                "b": float(sent_obj.get("b") or 0.0),
                            }
                        )
                asr_res = run_pinyin_asr_audit_for_utterances(
                    utt_records,
                    asr_auditor=asr_auditor,
                    model_size=asr_model_size,
                )
                asr_status = str(asr_res.get("status") or "completed")
                asr_audited_count = int(asr_res.get("audited_count") or 0)
                asr_anomalies = list(asr_res.get("asr_anomalies") or [])
                asr_by_key = dict(asr_res.get("by_key") or {})
                for row in asr_anomalies:
                    # Keep cache wav path when present; avoid leaking deleted temp dir paths
                    r_key = str(row.get("key") or "")
                    cache_wav = effective_cache / f"{r_key}.wav"
                    if r_key and cache_wav.is_file():
                        row["wav_path"] = str(cache_wav)
                        row["wav_name"] = cache_wav.name
                    elif r_key:
                        row["wav_name"] = f"{r_key}.wav"
                for warn_item in audit_warnings:
                    w_key = str(warn_item.get("key") or "")
                    if w_key in asr_by_key:
                        warn_item["asr"] = asr_by_key[w_key]

        audit_path = out_audio_path.parent / "audio_audit.json"
        if missing_unique or enable_asr_audit or (asr_auditor is not None) or not audit_path.is_file():
            try:
                existing_prosody: list[dict[str, Any]] = []
                if audit_path.is_file():
                    prev_obj = json.loads(audit_path.read_text(encoding="utf-8"))
                    if isinstance(prev_obj, dict) and isinstance(prev_obj.get("prosody_splits"), list):
                        existing_prosody = prev_obj["prosody_splits"]
                audit_payload: dict[str, Any] = {
                    "flagged_count": len(audit_warnings),
                    "items": audit_warnings,
                    "asr_status": asr_status,
                    "asr_audited_count": asr_audited_count,
                    "asr_flagged_count": len(asr_anomalies),
                    "asr_anomalies": asr_anomalies,
                }
                if existing_prosody:
                    audit_payload["prosody_splits"] = existing_prosody
                audit_path.write_text(
                    json.dumps(audit_payload, ensure_ascii=False, indent=2),
                    encoding="utf-8",
                )
            except Exception:
                pass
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


_CLOSING_QUOTE_CHARS = "”’）」』》】\"'"


def _locate_source_excerpt(
    raw_text: str,
    spoken_segment: str,
    highlight_quote: Optional[str] = None,
    *,
    used_chunks: Optional[set[str]] = None,
) -> str:
    """Locate the exact matching paragraph/sentence slice in raw_text for a spoken segment."""
    clean_raw = (raw_text or "").strip()
    if not clean_raw:
        return ""
    if highlight_quote:
        q = highlight_quote.strip()
        idx = clean_raw.find(q)
        if idx != -1:
            start = max(0, idx - 45)
            end = min(len(clean_raw), idx + len(q) + 55)
            # Pick the CLOSEST sentence/paragraph boundary on the left (never let distant \n or title lines drag in)
            left_candidates = [
                pos for sep in ("\n", "。", "！", "？")
                if (pos := clean_raw.rfind(sep, 0, idx)) != -1 and pos >= max(0, start - 40)
            ]
            if left_candidates:
                best_left = max(left_candidates)
                start = best_left + 1
                while start < idx and clean_raw[start] in _CLOSING_QUOTE_CHARS + " \t":
                    start += 1
            if end < len(clean_raw):
                right_candidates = [
                    pos for sep in ("\n", "。", "！", "？")
                    if (pos := clean_raw.find(sep, idx + len(q))) != -1 and pos <= end + 60
                ]
                if right_candidates:
                    best_right = min(right_candidates)
                    end = best_right + (0 if clean_raw[best_right] == "\n" else 1)
                    while end < len(clean_raw) and clean_raw[end] in _CLOSING_QUOTE_CHARS:
                        end += 1
            excerpt = re.sub(r"\s*\n+\s*", " ", clean_raw[start:end].strip())
            if used_chunks is not None:
                used_chunks.add(excerpt[:80])
            return excerpt.replace(q, f"**{q}**", 1)

    # Split into paragraphs first so short-chunk padding never crosses into unrelated subtopics
    paras = [p.strip() for p in re.split(r"\n+", clean_raw) if p.strip()]
    chunk_records: list[tuple[int, str]] = []
    for p_idx, para in enumerate(paras):
        # Keep closing quotes attached to the sentence they terminate (fixes orphan leading ”他写道：)
        for part in re.split(r"(?<=[。！？])(?![”’）」』》】\"'])", para):
            s = part.strip()
            if len(s) >= 8:
                chunk_records.append((p_idx, s))
    if not chunk_records:
        return re.sub(r"\s*\n+\s*", " ", clean_raw)[:220]

    def _num_weight(tok: str) -> float:
        if "." in tok:
            return 4.5
        if len(tok) == 4 and tok[:2] in ("18", "19", "20"):
            return 0.6
        if len(tok) <= 2:
            return 0.5
        return 3.5

    seg_nums = set(re.findall(r"\d+(?:\.\d+)?", spoken_segment))
    seg_clean = re.sub(r"[\s，。、；：！？“”‘’《》()（）]", "", spoken_segment)
    seg_bi = {seg_clean[i : i + 2] for i in range(max(0, len(seg_clean) - 1))}

    best_idx = 0
    best_score = -1.0
    for i, (_p_idx, ch) in enumerate(chunk_records):
        ch_nums = set(re.findall(r"\d+(?:\.\d+)?", ch))
        num_score = sum(_num_weight(n) for n in (seg_nums & ch_nums))
        ch_clean = re.sub(r"[\s，。、；：！？“”‘’《》()（）]", "", ch)
        ch_bi = {ch_clean[j : j + 2] for j in range(max(0, len(ch_clean) - 1))}
        bi_hit = len(seg_bi & ch_bi)
        score = num_score + bi_hit * 0.6
        if used_chunks is not None and (ch[:80] in used_chunks or any(ch[:40] in u for u in used_chunks)):
            score *= 0.25
        if score > best_score:
            best_score = score
            best_idx = i

    if best_score <= 0:
        return chunk_records[0][1][:220]
    best_p, picked = chunk_records[best_idx]
    if len(picked) < 55 and best_idx + 1 < len(chunk_records) and chunk_records[best_idx + 1][0] == best_p:
        picked = picked + " " + chunk_records[best_idx + 1][1]
    if used_chunks is not None:
        used_chunks.add(picked[:80])
    return picked[:260]


def write_review_pack(
    script: VideoScript,
    briefs_and_stores: list[tuple[InvestigationBrief, ArchiveStore]],
    out_path: Path,
    *,
    eval_report: Optional[Any] = None,
) -> Path:
    """Write a segment-by-segment Markdown review pack pairing each spoken beat with its exact source excerpt & URL."""
    out_path.parent.mkdir(parents=True, exist_ok=True)
    stores_by_ch: dict[str, ArchiveStore] = {}
    all_stores: list[ArchiveStore] = []
    for idx, (_brief, store) in enumerate(briefs_and_stores):
        all_stores.append(store)
        ch_id = script.chapters[idx].chapter_id if idx < len(script.chapters) else f"ep_t{idx + 1}"
        stores_by_ch[ch_id] = store

    def _get_item(ch_id: str, item_id: Optional[str]) -> Optional[UnifiedItem]:
        if not item_id:
            return None
        st0 = stores_by_ch.get(ch_id)
        if st0 is not None:
            it = st0.get(item_id)
            if it is not None:
                return it
        for st in all_stores:
            it = st.get(item_id)
            if it is not None:
                return it
        return None

    # Group lines by chapter -> tts_group preserving order
    ch_groups: dict[str, list[list[ScriptLine]]] = {}
    for ln in script.lines:
        g_list = ch_groups.setdefault(ln.chapter_id, [])
        gid = ln.tts_group if ln.tts_group is not None else ln.line_id
        if g_list and (g_list[-1][0].tts_group if g_list[-1][0].tts_group is not None else g_list[-1][0].line_id) == gid:
            g_list[-1].append(ln)
        else:
            g_list.append([ln])

    shot_labels = {
        "host_center": "主播居中",
        "news_photo": "定锚图/首卡",
        "editorial_clipping": "红线证据卡",
        "context_clean": "无红线洁净卡",
    }

    md: list[str] = [
        f"# {script.title} 审稿稿（完整连贯正文 + 按条角标原文片段）\n",
        "> 审稿方式：每条新闻上方为**完整不截断的连贯口播稿**（句末角标 `[1]`、`[2]` 仅用于审稿溯源，配音自动剥离）；下方紧跟该条各角标对应的**原始链接与原文精确片段**（加粗处为画面红线高亮句）。\n",
    ]
    if eval_report is not None:
        blocking = list(getattr(eval_report, "blocking_issues", []) or [])
        compliance = list(getattr(eval_report, "compliance_warnings", []) or [])
        photo_warns = list(getattr(eval_report, "news_photo_warnings", []) or [])
        pron_risks = list(getattr(eval_report, "high_risk_pronunciations", []) or [])
        top_iss = list(getattr(eval_report, "top_issues", []) or [])
        score = getattr(eval_report, "total_score", 0.0)
        grade = getattr(eval_report, "grade", "-")
        md.append(f"## 自动质检摘要：**{score:.1f}/100（{grade}级）**\n")
        if blocking:
            md.append(f"- **阻断项（{len(blocking)} 项，须修复后方可渲染）**：")
            for b_iss in blocking:
                md.append(f"  - `[BLOCK]` {b_iss}")
        else:
            md.append("- **阻断项**：0 项（结构合规，可放行）")
        if compliance:
            md.append(f"- **高优先级合规告警（{len(compliance)} 项）**：**存在B站高敏展示信源，不建议直接投稿**")
            for c_iss in compliance:
                md.append(f"  - `[COMPLIANCE]` {c_iss}")
        if photo_warns:
            md.append(f"- **开场实景图选源告警（{len(photo_warns)} 项）**：")
            for p_iss in photo_warns:
                md.append(f"  - `[PHOTO]` {p_iss}")
        if pron_risks:
            md.append(f"- **高危读音抽听清单（{len(pron_risks)} 组，配音后优先抽听对应 tts_cache 切片）**：")
            for pr in pron_risks:
                md.append(f"  - `{pr}`")
        full_iss = list(getattr(eval_report, "all_issues", None) or top_iss or [])
        non_blocking = [x for x in full_iss if x not in blocking and x not in compliance and x not in photo_warns]
        if non_blocking:
            _high_re = re.compile(r"疑似未锚定|点名媒体|弱信源|口径复核|直接引语|news_photo")
            high_iss = [x for x in non_blocking if _high_re.search(x)]
            rhythm_iss = [x for x in non_blocking if "分句节奏异常" in x and x not in high_iss]
            med_iss = [x for x in non_blocking if x not in high_iss and x not in rhythm_iss]
            md.append(
                f"- **建议优化项（共 {len(non_blocking)} 项，分层全量列出：高优 {len(high_iss)} / 中优 {len(med_iss)} / 低优节奏 {len(rhythm_iss)}）**："
            )
            if high_iss:
                md.append(f"  - **高优先级核查（事实/信源/口径，{len(high_iss)} 项）**：")
                for w_iss in high_iss:
                    md.append(f"    - `[HIGH]` {w_iss}")
            if med_iss:
                md.append(f"  - **中优先级结构提示（导语/纵深/平衡/字数，{len(med_iss)} 项）**：")
                for w_iss in med_iss:
                    md.append(f"    - `[WARN]` {w_iss}")
            if rhythm_iss:
                md.append(f"\n<details>\n<summary>低优先级节奏提示（分句字数，共 {len(rhythm_iss)} 项，点击展开）</summary>\n")
                for w_iss in rhythm_iss:
                    md.append(f"- `[RHYTHM]` {w_iss}")
                md.append("\n</details>")
        md.append("")
    for ch in script.chapters:
        md.append(f"---\n\n## {ch.label}\n")
        groups = ch_groups.get(ch.chapter_id, [])
        body_parts: list[str] = []
        refs: list[str] = []
        ref_idx = 0
        used_chunks_by_item: dict[str, set[str]] = {}
        for grp in groups:
            parts: list[str] = []
            for x in grp:
                dt = (x.display_text or "").strip()
                if not dt:
                    continue
                if parts and parts[-1][-1] not in "，。、；：！？“”‘’）》」』":
                    parts.append("，")
                parts.append(dt)
            text = "".join(parts).strip()
            if not text:
                continue
            non_host = [x for x in grp if x.shot_type != "host_center"]
            if not non_host:
                body_parts.append(text)
                continue

            # Collect distinct (evidence_item_id, highlight_quote) pairs across ALL lines in the group (never grp[0]-only)
            ev_entries: list[tuple[str, Optional[str], str]] = []
            seen_ev: set[tuple[str, str]] = set()
            by_eid_idx: dict[str, int] = {}
            for x in non_host:
                if not x.evidence_item_id:
                    continue
                hq = (x.highlight_quote or "").strip() or None
                if x.evidence_item_id in by_eid_idx and hq is None:
                    continue
                if x.evidence_item_id in by_eid_idx and ev_entries[by_eid_idx[x.evidence_item_id]][1] is None:
                    prev_eid, _, _ = ev_entries[by_eid_idx[x.evidence_item_id]]
                    ev_entries[by_eid_idx[x.evidence_item_id]] = (prev_eid, hq, x.shot_type)
                    seen_ev.add((prev_eid, hq or ""))
                    continue
                ekey = (x.evidence_item_id, hq or "")
                if ekey in seen_ev:
                    continue
                seen_ev.add(ekey)
                by_eid_idx.setdefault(x.evidence_item_id, len(ev_entries))
                ev_entries.append((x.evidence_item_id, hq, x.shot_type))

            tags: list[str] = []
            from citeline.produce.evidence_shot import clean_media_source_name

            for eid, hq, stype in ev_entries:
                item = _get_item(ch.chapter_id, eid)
                if item is None:
                    continue
                ref_idx += 1
                tag = f"[{ref_idx}]"
                tags.append(tag)
                src = clean_media_source_name(item.source_name or "公开信源")
                pub = item.published_at.strftime("%Y-%m-%d") if item.published_at else ""
                used_set = used_chunks_by_item.setdefault(eid, set())
                excerpt = _locate_source_excerpt(item.raw_text or "", text, hq, used_chunks=used_set)
                shot_note = " · 红线卡" if stype == "editorial_clipping" and hq else ""
                refs.append(f"- `{tag}` **[{src} · {pub}]({item.url})**{shot_note}：{excerpt}")

            if tags:
                tag_str = "".join(tags)
                if text[-1] in "。！？":
                    body_parts.append(f"{text[:-1]}{tag_str}{text[-1]}")
                elif len(text) >= 2 and text[-1] in _CLOSING_QUOTE_CHARS and text[-2] in "。！？":
                    body_parts.append(f"{text[:-2]}{tag_str}{text[-2:]}")
                elif text[-1] in _CLOSING_QUOTE_CHARS:
                    body_parts.append(f"{text}{tag_str}。")
                else:
                    body_parts.append(f"{text}{tag_str}。")
            else:
                body_parts.append(text)

        md.append("".join(body_parts) + "\n")
        if refs:
            md.append("**本条出处与原文片段**\n")
            md.extend(refs)
            md.append("")

    out_path.write_text("\n".join(md), encoding="utf-8")
    return out_path


APPROVAL_HASH_VERSION = 2


def compute_script_approval_hash(script: VideoScript) -> str:
    """Compute a stable SHA-256 digest (v2) covering chapters, lines, shot types, and card/source bindings."""
    import hashlib

    payload = {
        "hash_version": APPROVAL_HASH_VERSION,
        "chapters": [
            {
                "chapter_id": ch.chapter_id,
                "label": ch.label,
                "title": ch.title,
            }
            for ch in script.chapters
        ],
        "lines": [
            {
                "chapter_id": ln.chapter_id,
                "tts_group": ln.tts_group,
                "shot_type": ln.shot_type,
                "claim_id": ln.claim_id,
                "evidence_item_id": ln.evidence_item_id,
                "source_name": ln.source_name,
                "visual_card_id": ln.visual_card_id,
                "highlight_quote": ln.highlight_quote,
                "display_text": ln.display_text,
                "spoken_text": ln.spoken_text,
            }
            for ln in script.lines
        ],
    }
    raw = json.dumps(payload, ensure_ascii=False, sort_keys=True).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def write_script_approval(out_dir: Path, script: VideoScript, *, reviewer: str = "user") -> Path:
    """Persist approval.json (v2) bound to the current script's SHA-256 digest."""
    from datetime import datetime, timezone

    out_dir.mkdir(parents=True, exist_ok=True)
    approval_path = out_dir / "approval.json"
    record = {
        "hash_version": APPROVAL_HASH_VERSION,
        "topic_id": script.topic_id,
        "stage": "script",
        "approved": True,
        "reviewer": reviewer,
        "script_sha256": compute_script_approval_hash(script),
        "approved_at": datetime.now(timezone.utc).isoformat(),
    }
    approval_path.write_text(json.dumps(record, ensure_ascii=False, indent=2), encoding="utf-8")
    return approval_path


def check_script_approval(out_dir: Path, script: VideoScript) -> tuple[bool, str]:
    """Verify approval.json exists, uses current hash_version, and matches the current script SHA-256."""
    approval_path = out_dir / "approval.json"
    if not approval_path.is_file():
        return False, f"未找到文稿审批记录 ({approval_path})，请先审阅 review_pack.md 并执行 --approve-script 放行后再渲染。"
    try:
        data = json.loads(approval_path.read_text(encoding="utf-8"))
    except Exception:
        return False, f"文稿审批记录损坏 ({approval_path})，请重新执行 --approve-script。"
    if not data.get("approved"):
        return False, "文稿尚未审批通过，请先确认文稿并执行 --approve-script。"
    if int(data.get("hash_version") or 1) < APPROVAL_HASH_VERSION:
        return (
            False,
            "文稿审批记录版本过旧（v1 → v2，已纳入分镜与图卡绑定校验），请重新审阅 review_pack.md 并执行 --approve-script 升级放行。",
        )
    expected = compute_script_approval_hash(script)
    actual = str(data.get("script_sha256") or "")
    if actual != expected:
        return False, "文稿自上次审批后已发生修改（SHA-256 不匹配），请重新审阅 review_pack.md 并执行 --approve-script 放行。"
    return True, "ok"
