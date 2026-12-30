"""Deterministic pre-TTS quantitative evaluator for 《引线观察》 dual-host scripts.

Evaluates five dimensions (100 points total) before committing GPU TTS synthesis:
1. ``speaker_balance`` (20): Dual-host (沈清 × 小夏) turn alternation balance and
   ultra-long single-turn monologue detection.
2. ``rhythm_cv`` (20): Sentence-length coefficient of variation (CV) and spoken
   clause pacing distribution (calibrated against 《睡前消息》 144-episode baseline
   and 《引线观察》 ep03 de-AI final).
3. ``cross_chapter_repeat`` (20): Cross-chapter repeated argument / verbatim
   sentence and redundant numeric-cluster detection.
4. ``unbound_numbers`` (20): Bare numeric literals not bound to ``verified_facts.json``
   (``facts[*].numbers`` / ``allowed_spoken_numbers``).
5. ``ai_slop`` (20): Chinese AI-ism cliché density and template stacking, directly
   reusing ``citeline.produce.script_eval.lint_chinese_ai_slop``.

Zero external LLM calls. Zero hardcoded absolute paths.
"""
from __future__ import annotations

import argparse
import json
import math
import re
import statistics
import sys
from pathlib import Path
from typing import Any

from citeline.produce.script_eval import lint_chinese_ai_slop

_DEFAULT_SCRIPT_CANDIDATES = ("script_final_deai.md", "script_final.md", "script.md")

_REFS_HEADING_RE = re.compile(r"^##\s*参考文献\b.*$", re.M)
_CHAPTER_MARKER_RE = re.compile(r"<!--\s*CHAPTER:\s*(.+?)\s*-->")
_HTML_COMMENT_RE = re.compile(r"<!--.*?-->", re.S)
_SPEAKER_LINE_RE = re.compile(r"^\*\*([^*]{1,16})\*\*[：:]\s*(.*)$")
_CITATION_TAG_RE = re.compile(r"\[\d+\]")
_TIME_TOKEN_RE = re.compile(r"\b(\d{1,2}):(\d{2})\b")
_NUM_TOKEN_RE = re.compile(r"(?<![A-Za-z0-9.])\d+(?:,\d{3})*(?:\.\d+)?(?![A-Za-z0-9.])")
_STAT_WITH_UNIT_RE = re.compile(
    r"(?<![A-Za-z0-9.])(\d+(?:,\d{3})*(?:\.\d+)?\s*(?:%|‰|万亿元|亿元|万元|万人|亿人|万|亿|小时|公里|分钟|天|岁|名|所|家|个|项|条))"
)
_SENT_SPLIT_RE = re.compile(r"(?<=[。！？；?])\s*|\n+")
_CLAUSE_SPLIT_RE = re.compile(r"[，,、；;：:。！？!?]+|\n+")
_CORE_CHAR_RE = re.compile(r"[\u4e00-\u9fffA-Za-z0-9]")
_NORM_PHRASE_RE = re.compile(r"[^\u4e00-\u9fffA-Za-z0-9]+")
_SIGNOFF_RE = re.compile(r"感谢收看(?:本期)?《引线观察》[^。！？\n]*[。！？]?\s*$")

DEFAULT_PASS_THRESHOLD = 75.0

# ---------------------------------------------------------------------------
# 《引线观察》 18–25 分钟体量口径（对标《睡前消息》；与 docs/yinxian_guancha_charter.md 同步）
# 仅产生非阻断告警/提示，绝不改变 5 维 100 分制与既有阻断门禁。
# ---------------------------------------------------------------------------
COMMENTARY_TARGET_MINUTES: tuple[float, float] = (18.0, 25.0)
COMMENTARY_EXTENDED_MAX_MINUTES = 30.0
COMMENTARY_CHARS_PER_MIN = 335.0  # 校准至真实干声含标点语速（约 335 字/分）
COMMENTARY_CHAR_RANGE: tuple[int, int] = (7500, 10500)
COMMENTARY_HARD_CHAR_RANGE: tuple[int, int] = (6500, 12500)
COMMENTARY_TURN_RANGE: tuple[int, int] = (16, 24)
COMMENTARY_TURN_SOFT_MARGIN = 2
_SECONDARY_TOPIC_RE = re.compile(r"副题|回旋镖|往期|关联议题|关联副题")
DEFAULT_MAX_MONOLOGUE_CHARS = 950
DEFAULT_SEVERE_MONOLOGUE_CHARS = 1200


def _strip_citations_and_ws(text: str) -> str:
    s = _CITATION_TAG_RE.sub("", text)
    return re.sub(r"\s+", "", s)


def _normalize_number(raw: str) -> str:
    clean = raw.replace(",", "").strip()
    if "." in clean:
        clean = clean.rstrip("0").rstrip(".")
    return clean or "0"


def _percentile(values: list[int], pct: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    if len(ordered) == 1:
        return float(ordered[0])
    pos = (len(ordered) - 1) * pct
    lo = math.floor(pos)
    hi = math.ceil(pos)
    if lo == hi:
        return float(ordered[lo])
    return ordered[lo] + (ordered[hi] - ordered[lo]) * (pos - lo)


def resolve_episode_script(episode_dir: Path, script_path: Path | None = None) -> Path | None:
    """Resolve the active commentary script Markdown inside an episode directory."""
    if script_path is not None:
        return script_path if script_path.is_file() else None
    if not episode_dir.is_dir():
        return None
    for cand in _DEFAULT_SCRIPT_CANDIDATES:
        p = episode_dir / cand
        if p.is_file():
            return p
    return None


def resolve_episode_facts(episode_dir: Path | None, facts_path: Path | None = None) -> Path | None:
    """Resolve verified_facts.json path if present."""
    if facts_path is not None:
        return facts_path if facts_path.is_file() else None
    if episode_dir is not None and episode_dir.is_dir():
        p = episode_dir / "verified_facts.json"
        if p.is_file():
            return p
    return None


def parse_commentary_script(script_text: str) -> dict[str, Any]:
    """Parse a dual-host 《引线观察》 Markdown script into chapters and speaker turns."""
    body = _REFS_HEADING_RE.split(script_text, maxsplit=1)[0]
    chapters: list[dict[str, Any]] = []
    turns: list[dict[str, Any]] = []

    current_chapter: dict[str, Any] | None = None
    current_turn: dict[str, Any] | None = None

    def _ensure_chapter(title: str = "01 正文") -> dict[str, Any]:
        nonlocal current_chapter
        if current_chapter is None:
            current_chapter = {
                "index": len(chapters) + 1,
                "title": title.strip() or f"{len(chapters) + 1:02d} 正文",
                "paragraphs": [],
                "turns": [],
            }
            chapters.append(current_chapter)
        return current_chapter

    def _flush_turn() -> None:
        nonlocal current_turn
        if current_turn is not None:
            joined = "".join(current_turn["paragraphs"]).strip()
            current_turn["text"] = joined
            current_turn["char_count"] = len(_strip_citations_and_ws(joined))
            turns.append(current_turn)
            current_turn = None

    for raw_line in body.splitlines():
        line = raw_line.strip()
        if not line:
            continue

        ch_match = _CHAPTER_MARKER_RE.search(line)
        if ch_match:
            _flush_turn()
            current_chapter = {
                "index": len(chapters) + 1,
                "title": ch_match.group(1).strip(),
                "paragraphs": [],
                "turns": [],
            }
            chapters.append(current_chapter)
            continue

        cleaned_line = _HTML_COMMENT_RE.sub("", line).strip()
        if not cleaned_line:
            continue
        if cleaned_line.startswith(("#", ">")) or re.fullmatch(r"-{3,}", cleaned_line):
            continue

        spk_match = _SPEAKER_LINE_RE.match(cleaned_line)
        if spk_match:
            _flush_turn()
            ch = _ensure_chapter()
            speaker = spk_match.group(1).strip()
            first_text = spk_match.group(2).strip()
            current_turn = {
                "turn_index": len(turns) + 1,
                "chapter_index": ch["index"],
                "chapter_title": ch["title"],
                "speaker": speaker,
                "paragraphs": [first_text] if first_text else [],
            }
            ch["turns"].append(speaker)
            if first_text:
                ch["paragraphs"].append(first_text)
        elif current_turn is not None:
            ch = _ensure_chapter()
            current_turn["paragraphs"].append(cleaned_line)
            ch["paragraphs"].append(cleaned_line)

    _flush_turn()

    clean_full = "\n".join(
        _CITATION_TAG_RE.sub("", t["text"]).strip() for t in turns if t["text"].strip()
    )
    return {
        "chapters": chapters,
        "turns": turns,
        "clean_text": clean_full,
    }


def _collect_allowed_numbers(facts_obj: dict[str, Any]) -> set[str]:
    allowed: set[str] = set()
    for x in facts_obj.get("allowed_spoken_numbers") or []:
        if x is not None:
            allowed.add(_normalize_number(str(x)))
    for fact in facts_obj.get("facts") or []:
        if not isinstance(fact, dict):
            continue
        for x in fact.get("numbers") or []:
            if x is not None:
                allowed.add(_normalize_number(str(x)))
        for quote in fact.get("exact_quotes") or []:
            for m in _NUM_TOKEN_RE.findall(str(quote)):
                allowed.add(_normalize_number(m))
        src_text = str(fact.get("source") or "")
        for m in _NUM_TOKEN_RE.findall(src_text):
            allowed.add(_normalize_number(m))
    return allowed


def _resolve_monologue_thresholds(
    turns: list[dict[str, Any]],
    *,
    max_monologue_chars: int = DEFAULT_MAX_MONOLOGUE_CHARS,
    severe_monologue_chars: int = DEFAULT_SEVERE_MONOLOGUE_CHARS,
) -> tuple[int, int]:
    """Dynamically adapt monologue limits for long-form (18-25 min) 85:15 dual-host scripts."""
    char_by_spk: dict[str, int] = {}
    turns_by_spk: dict[str, int] = {}
    for t in turns:
        spk = t["speaker"]
        char_by_spk[spk] = char_by_spk.get(spk, 0) + int(t["char_count"])
        turns_by_spk[spk] = turns_by_spk.get(spk, 0) + 1

    total_chars = sum(char_by_spk.values())
    if (
        max_monologue_chars == DEFAULT_MAX_MONOLOGUE_CHARS
        and len(char_by_spk) >= 2
        and total_chars >= COMMENTARY_HARD_CHAR_RANGE[0]
    ):
        primary_spk = max(char_by_spk, key=lambda k: char_by_spk[k])
        host_turns = max(1, turns_by_spk.get(primary_spk, 1))
        host_budget_per_turn = char_by_spk[primary_spk] / host_turns
        eff_max = max(max_monologue_chars, int(host_budget_per_turn * 1.35))
        eff_severe = max(severe_monologue_chars, int(eff_max * 1.25))
        return eff_max, eff_severe
    return max_monologue_chars, severe_monologue_chars


def _eval_speaker_balance(
    turns: list[dict[str, Any]],
    *,
    max_monologue_chars: int = DEFAULT_MAX_MONOLOGUE_CHARS,
    severe_monologue_chars: int = DEFAULT_SEVERE_MONOLOGUE_CHARS,
) -> dict[str, Any]:
    max_score = 20.0
    score = max_score
    issues: list[dict[str, Any]] = []

    eff_max, eff_severe = _resolve_monologue_thresholds(
        turns,
        max_monologue_chars=max_monologue_chars,
        severe_monologue_chars=severe_monologue_chars,
    )

    char_by_spk: dict[str, int] = {}
    max_turn_by_spk: dict[str, int] = {}
    long_turns: list[dict[str, Any]] = []

    for t in turns:
        spk = t["speaker"]
        n = int(t["char_count"])
        char_by_spk[spk] = char_by_spk.get(spk, 0) + n
        if n > max_turn_by_spk.get(spk, 0):
            max_turn_by_spk[spk] = n
        if n > eff_max:
            severity = "error" if n > eff_severe else "warning"
            long_turns.append(
                {
                    "turn_index": t["turn_index"],
                    "chapter_index": t["chapter_index"],
                    "chapter_title": t["chapter_title"],
                    "speaker": spk,
                    "char_count": n,
                    "severity": severity,
                }
            )

    total_chars = sum(char_by_spk.values())
    ratios = {
        spk: round((cnt / total_chars), 4) if total_chars > 0 else 0.0
        for spk, cnt in char_by_spk.items()
    }

    if total_chars == 0 or not turns:
        score = 0.0
        issues.append(
            {
                "dimension": "speaker_balance",
                "severity": "error",
                "message": "未解析到任何双人发言段落（期望格式：**小夏**：…… / **沈清**：……）",
            }
        )
    elif len(char_by_spk) < 2:
        score -= 12.0
        only_spk = next(iter(char_by_spk))
        issues.append(
            {
                "dimension": "speaker_balance",
                "severity": "error",
                "message": f"仅检测到单人发言（{only_spk}），缺少双人（沈清 × 小夏）轮替互动",
            }
        )
    else:
        min_spk = min(ratios, key=lambda k: ratios[k])
        min_ratio = ratios[min_spk]
        max_spk = max(ratios, key=lambda k: ratios[k])
        max_ratio = ratios[max_spk]
        if min_ratio < 0.06:
            score -= 10.0
            issues.append(
                {
                    "dimension": "speaker_balance",
                    "severity": "error",
                    "message": (
                        f"双人轮替严重失衡：{min_spk} 占比仅 {min_ratio:.1%}（< 6%），"
                        f"{max_spk} 占比 {max_ratio:.1%}"
                    ),
                }
            )
        elif min_ratio < 0.10:
            score -= 4.0
            issues.append(
                {
                    "dimension": "speaker_balance",
                    "severity": "warning",
                    "message": (
                        f"副主持发言偏少：{min_spk} 占比 {min_ratio:.1%}（建议 >= 10% 以保持节奏呼吸）"
                    ),
                }
            )
        if max_ratio > 0.92:
            score -= 4.0
            issues.append(
                {
                    "dimension": "speaker_balance",
                    "severity": "warning",
                    "message": f"主讲 {max_spk} 占比过高（{max_ratio:.1%} > 92%），建议增加追问或反打切口",
                }
            )

    if total_chars >= 800 and len(turns) < 4:
        score -= 4.0
        issues.append(
            {
                "dimension": "speaker_balance",
                "severity": "warning",
                "message": f"全文 {total_chars} 字仅 {len(turns)} 轮切换，轮替偏少（建议 >= 4 轮）",
            }
        )

    if long_turns:
        penalty = 0.0
        for lt in long_turns:
            penalty += 5.0 if lt["severity"] == "error" else 3.0
            issues.append(
                {
                    "dimension": "speaker_balance",
                    "severity": lt["severity"],
                    "message": (
                        f"第 {lt['turn_index']} 轮（{lt['chapter_title']} / {lt['speaker']}）"
                        f"单段独白过长：{lt['char_count']} 字（阈值 {eff_max} 字）"
                    ),
                }
            )
        score -= min(10.0, penalty)

    score = max(0.0, round(score, 2))
    return {
        "name": "双人轮替均衡度与独白长度",
        "score": score,
        "max_score": max_score,
        "passed": not any(i["severity"] == "error" for i in issues),
        "details": {
            "total_chars": total_chars,
            "turn_count": len(turns),
            "speaker_chars": char_by_spk,
            "speaker_ratios": ratios,
            "max_turn_chars": max_turn_by_spk,
            "long_turns": long_turns,
            "max_monologue_chars": eff_max,
            "severe_monologue_chars": eff_severe,
        },
        "issues": issues,
    }


def _eval_rhythm_cv(clean_text: str) -> dict[str, Any]:
    max_score = 20.0
    score = max_score
    issues: list[dict[str, Any]] = []

    raw_sents = [s.strip() for s in _SENT_SPLIT_RE.split(clean_text) if s.strip()]
    sent_lens = [len(_CORE_CHAR_RE.findall(s)) for s in raw_sents]
    sent_lens = [n for n in sent_lens if n >= 6]

    raw_clauses = [c.strip() for c in _CLAUSE_SPLIT_RE.split(clean_text) if c.strip()]
    clause_lens = [len(_CORE_CHAR_RE.findall(c)) for c in raw_clauses]
    clause_lens = [n for n in clause_lens if n >= 2]

    mean_sent = statistics.mean(sent_lens) if sent_lens else 0.0
    stdev_sent = statistics.stdev(sent_lens) if len(sent_lens) >= 2 else 0.0
    cv_sent = (stdev_sent / mean_sent) if (len(sent_lens) >= 2 and mean_sent > 0) else None

    mean_clause = statistics.mean(clause_lens) if clause_lens else 0.0
    p90_clause = _percentile(clause_lens, 0.90)

    if len(sent_lens) >= 6 and cv_sent is not None:
        if cv_sent < 0.22:
            score -= 10.0
            issues.append(
                {
                    "dimension": "rhythm_cv",
                    "severity": "error",
                    "message": (
                        f"句长变异系数过低：CV={cv_sent:.3f}（< 0.22），共 {len(sent_lens)} 句，"
                        "机械均质感明显，建议混入短句断拍与长句展开"
                    ),
                }
            )
        elif cv_sent < 0.30:
            score -= 4.0
            issues.append(
                {
                    "dimension": "rhythm_cv",
                    "severity": "warning",
                    "message": (
                        f"句长起伏偏弱：CV={cv_sent:.3f}（建议 >= 0.30；参考基线 0.45–0.66）"
                    ),
                }
            )

    if len(sent_lens) >= 4:
        if mean_sent > 50.0:
            score -= 6.0
            issues.append(
                {
                    "dimension": "rhythm_cv",
                    "severity": "warning",
                    "message": f"平均句长过长：{mean_sent:.1f} 字（> 50 字），口播断句吃力",
                }
            )
        elif mean_sent > 42.0:
            score -= 3.0
            issues.append(
                {
                    "dimension": "rhythm_cv",
                    "severity": "warning",
                    "message": f"平均句长偏长：{mean_sent:.1f} 字（建议 <= 42 字）",
                }
            )

    if len(clause_lens) >= 10 and p90_clause > 22.0:
        score -= 4.0
        issues.append(
            {
                "dimension": "rhythm_cv",
                "severity": "warning",
                "message": (
                    f"P90 分句长度偏长：{p90_clause:.1f} 字（建议 <= 22 字，利于单行字幕与 TTS 气口）"
                ),
            }
        )

    score = max(0.0, round(score, 2))
    return {
        "name": "句长 CV 与口语节奏分布",
        "score": score,
        "max_score": max_score,
        "passed": not any(i["severity"] == "error" for i in issues),
        "details": {
            "sentence_count": len(sent_lens),
            "mean_sentence_len": round(mean_sent, 2),
            "stdev_sentence_len": round(stdev_sent, 2),
            "sentence_len_cv": round(cv_sent, 3) if cv_sent is not None else None,
            "clause_count": len(clause_lens),
            "mean_clause_len": round(mean_clause, 2),
            "p90_clause_len": round(p90_clause, 2),
        },
        "issues": issues,
    }


def _eval_cross_chapter_repeat(chapters: list[dict[str, Any]]) -> dict[str, Any]:
    max_score = 20.0
    score = max_score
    issues: list[dict[str, Any]] = []

    if len(chapters) < 2:
        return {
            "name": "跨章重复论据检测",
            "score": score,
            "max_score": max_score,
            "passed": True,
            "details": {
                "chapter_count": len(chapters),
                "repeated_sentences": [],
                "repeated_stat_clusters": [],
                "repeated_stats": [],
            },
            "issues": [],
        }

    # 1. Exact repeated long sentences/clauses (>= 14 core chars) across distinct chapters
    sent_to_chapters: dict[str, dict[str, Any]] = {}
    # 2. Specific stats with units (ignoring bare years & tiny generic counts)
    stat_to_chapters: dict[str, set[int]] = {}
    chapter_stats: dict[int, set[str]] = {}

    for ch in chapters:
        idx = int(ch["index"])
        joined = "\n".join(ch["paragraphs"])
        cleaned = _CITATION_TAG_RE.sub("", joined)
        stats_here: set[str] = set()

        for m in _STAT_WITH_UNIT_RE.findall(cleaned):
            norm_stat = re.sub(r"[,\s]+", "", m)
            num_part = re.match(r"\d+(?:\.\d+)?", norm_stat)
            if not num_part:
                continue
            val = float(num_part.group(0))
            if norm_stat.endswith(("个", "天", "名", "项", "条", "家", "所")) and val <= 5 and "." not in norm_stat:
                continue
            stats_here.add(norm_stat)
            stat_to_chapters.setdefault(norm_stat, set()).add(idx)
        chapter_stats[idx] = stats_here

        for s in _SENT_SPLIT_RE.split(cleaned):
            s_clean = s.strip()
            if _SIGNOFF_RE.search(s_clean):
                continue
            norm = _NORM_PHRASE_RE.sub("", s_clean)
            if len(norm) >= 14:
                entry = sent_to_chapters.setdefault(norm, {"sample": s_clean[:60], "chapters": set()})
                entry["chapters"].add(idx)

    repeated_sentences = [
        {"sentence": v["sample"], "chapters": sorted(v["chapters"])}
        for v in sent_to_chapters.values()
        if len(v["chapters"]) >= 2
    ]
    repeated_sentences.sort(key=lambda x: (-len(x["chapters"]), x["sentence"]))

    repeated_stats = [
        {"stat": st, "chapters": sorted(chs)}
        for st, chs in stat_to_chapters.items()
        if len(chs) >= 3
    ]
    repeated_stats.sort(key=lambda x: (-len(x["chapters"]), x["stat"]))

    # Pairwise stat overlap >= 3 distinct stats between two chapters signals redundant arguing
    ch_indices = sorted(chapter_stats)
    repeated_stat_clusters: list[dict[str, Any]] = []
    for i in range(len(ch_indices)):
        for j in range(i + 1, len(ch_indices)):
            a, b = ch_indices[i], ch_indices[j]
            overlap = sorted(chapter_stats[a] & chapter_stats[b])
            if len(overlap) >= 3:
                repeated_stat_clusters.append(
                    {"chapters": [a, b], "shared_stats": overlap}
                )

    for rs in repeated_sentences[:5]:
        score -= 5.0
        issues.append(
            {
                "dimension": "cross_chapter_repeat",
                "severity": "warning",
                "message": (
                    f"跨章逐字重复句（第 {'/'.join(map(str, rs['chapters']))} 章）："
                    f"「{rs['sentence']}」"
                ),
            }
        )

    for st in repeated_stats[:5]:
        score -= 2.0
        issues.append(
            {
                "dimension": "cross_chapter_repeat",
                "severity": "warning",
                "message": (
                    f"同一数据指标在 {len(st['chapters'])} 个章节重复出现"
                    f"（第 {'/'.join(map(str, st['chapters']))} 章）：{st['stat']}"
                ),
            }
        )

    for cl in repeated_stat_clusters[:4]:
        score -= 4.0
        issues.append(
            {
                "dimension": "cross_chapter_repeat",
                "severity": "warning",
                "message": (
                    f"第 {cl['chapters'][0]} 与第 {cl['chapters'][1]} 章重复堆叠多组相同数据："
                    f"{'、'.join(cl['shared_stats'][:5])}"
                ),
            }
        )

    score = max(0.0, round(score, 2))
    return {
        "name": "跨章重复论据检测",
        "score": score,
        "max_score": max_score,
        "passed": not any(i["severity"] == "error" for i in issues),
        "details": {
            "chapter_count": len(chapters),
            "repeated_sentences": repeated_sentences,
            "repeated_stats": repeated_stats,
            "repeated_stat_clusters": repeated_stat_clusters,
        },
        "issues": issues,
    }


def _eval_unbound_numbers(
    turns: list[dict[str, Any]],
    verified_facts: dict[str, Any] | None,
) -> dict[str, Any]:
    max_score = 20.0
    if verified_facts is None:
        return {
            "name": "未绑定 verified_facts 的裸数字检测",
            "score": max_score,
            "max_score": max_score,
            "passed": True,
            "skipped": True,
            "details": {
                "skipped": True,
                "total_numeric_tokens": 0,
                "unbound_numbers": [],
            },
            "issues": [
                {
                    "dimension": "unbound_numbers",
                    "severity": "info",
                    "message": "未提供 verified_facts.json，已跳过裸数字事实绑定核验",
                }
            ],
        }

    allowed = _collect_allowed_numbers(verified_facts)
    unbound: list[dict[str, Any]] = []
    seen_unbound: set[str] = set()
    total_tokens = 0

    for t in turns:
        cleaned = _CITATION_TAG_RE.sub("", t["text"])
        # Normalize HH:MM clock times so `:00` is not misread as a bare numeric token
        for m in _TIME_TOKEN_RE.finditer(cleaned):
            hh, mm = _normalize_number(m.group(1)), _normalize_number(m.group(2))
            total_tokens += 1
            if hh not in allowed and hh not in seen_unbound:
                seen_unbound.add(hh)
                unbound.append(
                    {
                        "number": m.group(0),
                        "turn_index": t["turn_index"],
                        "chapter_index": t["chapter_index"],
                        "speaker": t["speaker"],
                        "context": cleaned[max(0, m.start() - 12) : m.end() + 12],
                    }
                )
            if mm != "0" and mm not in allowed and f"{hh}:{mm}" not in seen_unbound:
                seen_unbound.add(f"{hh}:{mm}")
                unbound.append(
                    {
                        "number": m.group(0),
                        "turn_index": t["turn_index"],
                        "chapter_index": t["chapter_index"],
                        "speaker": t["speaker"],
                        "context": cleaned[max(0, m.start() - 12) : m.end() + 12],
                    }
                )

        cleaned_no_time = _TIME_TOKEN_RE.sub(" ", cleaned)
        for m in _NUM_TOKEN_RE.finditer(cleaned_no_time):
            raw = m.group(0)
            norm = _normalize_number(raw)
            total_tokens += 1
            if norm not in allowed and norm not in seen_unbound:
                seen_unbound.add(norm)
                unbound.append(
                    {
                        "number": raw,
                        "turn_index": t["turn_index"],
                        "chapter_index": t["chapter_index"],
                        "speaker": t["speaker"],
                        "context": cleaned_no_time[max(0, m.start() - 12) : m.end() + 12].strip(),
                    }
                )

    score = max(0.0, round(max_score - min(20.0, len(unbound) * 3.0), 2))
    issues: list[dict[str, Any]] = []
    for ub in unbound[:10]:
        issues.append(
            {
                "dimension": "unbound_numbers",
                "severity": "error" if len(unbound) >= 3 else "warning",
                "message": (
                    f"未绑定 verified_facts 的裸数字「{ub['number']}」"
                    f"（第 {ub['chapter_index']} 章 / 第 {ub['turn_index']} 轮 {ub['speaker']}："
                    f"…{ub['context']}…）"
                ),
            }
        )
    if len(unbound) > 10:
        issues.append(
            {
                "dimension": "unbound_numbers",
                "severity": "warning",
                "message": f"……另有 {len(unbound) - 10} 个未绑定裸数字",
            }
        )

    return {
        "name": "未绑定 verified_facts 的裸数字检测",
        "score": score,
        "max_score": max_score,
        "passed": len(unbound) == 0,
        "skipped": False,
        "details": {
            "skipped": False,
            "total_numeric_tokens": total_tokens,
            "allowed_number_count": len(allowed),
            "unbound_count": len(unbound),
            "unbound_numbers": unbound,
        },
        "issues": issues,
    }


def _eval_ai_slop(clean_text: str, total_chars: int) -> dict[str, Any]:
    max_score = 20.0
    score = max_score
    issues: list[dict[str, Any]] = []

    body_for_ending = _SIGNOFF_RE.sub("", clean_text).strip()
    lint_res = lint_chinese_ai_slop(body_for_ending, check_ending=True)
    hits = lint_res.get("hits") or {}
    filler_hits = list(hits.get("filler_cliches") or [])
    four_char_hits = list(hits.get("four_char_stacking") or [])
    ending_hits = list(hits.get("ending_rhetorical_or_elevation") or [])
    variance_hit = hits.get("low_sentence_variance")

    cliche_count = sum(int(h.get("count", 1)) for h in filler_hits)
    cliche_per_1k = round((cliche_count / max(1, total_chars)) * 1000.0, 3)

    if filler_hits:
        score -= min(12.0, cliche_count * 3.0)
    if four_char_hits:
        score -= min(6.0, len(four_char_hits) * 3.0)
    if ending_hits:
        score -= min(6.0, len(ending_hits) * 3.0)
    if variance_hit:
        score -= 4.0

    for w in lint_res.get("warnings") or []:
        issues.append(
            {
                "dimension": "ai_slop",
                "severity": "warning",
                "message": w,
            }
        )

    score = max(0.0, round(score, 2))
    return {
        "name": "AI 腔密度与套语检测",
        "score": score,
        "max_score": max_score,
        "passed": bool(lint_res.get("passed", False)),
        "details": {
            "ai_cliche_count": cliche_count,
            "ai_cliche_per_1k": cliche_per_1k,
            "warning_count": int(lint_res.get("warning_count", 0)),
            "hits": hits,
            "stats": lint_res.get("stats") or {},
        },
        "issues": issues,
    }


def _eval_duration_structure(
    turns: list[dict[str, Any]],
    chapters: list[dict[str, Any]],
    total_chars: int,
) -> dict[str, Any]:
    """Non-blocking 18–25 min volume gate: chars (7,500–10,500), turns (16–24), main + secondary topic."""
    warnings: list[str] = []
    notices: list[str] = []
    est_min = round(total_chars / COMMENTARY_CHARS_PER_MIN, 1) if total_chars else 0.0
    soft_lo, soft_hi = COMMENTARY_CHAR_RANGE
    hard_lo, hard_hi = COMMENTARY_HARD_CHAR_RANGE
    lo_min, hi_min = COMMENTARY_TARGET_MINUTES
    secondary = [str(c.get("title", "")) for c in chapters if _SECONDARY_TOPIC_RE.search(str(c.get("title", "")))]

    if total_chars < hard_lo:
        warnings.append(
            f"全文 {total_chars} 字（估算 {est_min:.1f} 分钟）低于下限 {hard_lo} 字，体量偏短："
            f"《引线观察》定位 {lo_min:g}–{hi_min:g} 分钟（{soft_lo}–{soft_hi} 字），请补一手证据、算账与反方对照，严禁注水"
        )
    elif total_chars > hard_hi:
        warnings.append(
            f"全文 {total_chars} 字（估算 {est_min:.1f} 分钟）超过延展上限 {hard_hi} 字（约 {COMMENTARY_EXTENDED_MAX_MINUTES:g} 分钟），"
            "体量超长：请拆分为两期或压缩副题"
        )
    elif total_chars < soft_lo:
        notices.append(
            f"全文 {total_chars} 字（估算 {est_min:.1f} 分钟）低于 {soft_lo} 字常规下限，贴近 {lo_min:g} 分钟下沿"
        )
    elif total_chars > soft_hi:
        notices.append(
            f"全文 {total_chars} 字（估算 {est_min:.1f} 分钟）进入 {hi_min:g}–{COMMENTARY_EXTENDED_MAX_MINUTES:g} 分钟深度大题延展区，"
            "请确认为「1 主深题 + 1 关联副题/往期回旋镖」结构且无重复论据"
        )
        if not secondary:
            notices.append("延展体量下未检测到关联副题/回旋镖章节（章节标题含「副题」「回旋镖」「往期」）")

    t_lo, t_hi = COMMENTARY_TURN_RANGE
    margin = COMMENTARY_TURN_SOFT_MARGIN
    n_turns = len(turns)
    if n_turns < t_lo - margin:
        warnings.append(f"共 {n_turns} 轮，低于 {t_lo}–{t_hi} 轮建议区间（硬下限 {t_lo - margin}）：双人交锋偏少")
    elif n_turns > t_hi + margin:
        warnings.append(f"共 {n_turns} 轮，超出 {t_lo}–{t_hi} 轮建议区间（硬上限 {t_hi + margin}）：切换过碎")
    elif n_turns < t_lo:
        notices.append(f"共 {n_turns} 轮，略低于 {t_lo}–{t_hi} 轮建议区间")
    elif n_turns > t_hi:
        notices.append(f"共 {n_turns} 轮，略高于 {t_lo}–{t_hi} 轮建议区间")

    return {
        "estimated_minutes": est_min,
        "total_chars": total_chars,
        "turn_count": n_turns,
        "has_secondary_topic": bool(secondary),
        "secondary_topic_chapters": secondary,
        "target_minutes": list(COMMENTARY_TARGET_MINUTES),
        "target_chars": list(COMMENTARY_CHAR_RANGE),
        "target_turns": list(COMMENTARY_TURN_RANGE),
        "warnings": warnings,
        "notices": notices,
    }


def evaluate_commentary_script(
    script_text_or_path: str | Path,
    *,
    verified_facts: dict[str, Any] | Path | None = None,
    pass_threshold: float = DEFAULT_PASS_THRESHOLD,
    max_monologue_chars: int = DEFAULT_MAX_MONOLOGUE_CHARS,
) -> dict[str, Any]:
    """Run quantitative pre-TTS quality evaluation on a 《引线观察》 Markdown script."""
    script_path_str: str | None = None
    if isinstance(script_text_or_path, Path):
        script_path_str = str(script_text_or_path)
        raw_text = script_text_or_path.read_text(encoding="utf-8")
    else:
        raw_text = str(script_text_or_path)

    facts_obj: dict[str, Any] | None = None
    facts_path_str: str | None = None
    if isinstance(verified_facts, Path):
        if verified_facts.is_file():
            facts_path_str = str(verified_facts)
            facts_obj = json.loads(verified_facts.read_text(encoding="utf-8"))
    elif isinstance(verified_facts, dict):
        facts_obj = verified_facts

    parsed = parse_commentary_script(raw_text)
    chapters = parsed["chapters"]
    turns = parsed["turns"]
    clean_text = parsed["clean_text"]

    dim_balance = _eval_speaker_balance(turns, max_monologue_chars=max_monologue_chars)
    total_chars = int(dim_balance["details"]["total_chars"])
    dim_rhythm = _eval_rhythm_cv(clean_text)
    dim_repeat = _eval_cross_chapter_repeat(chapters)
    dim_numbers = _eval_unbound_numbers(turns, facts_obj)
    dim_slop = _eval_ai_slop(clean_text, total_chars)

    dimensions = {
        "speaker_balance": dim_balance,
        "rhythm_cv": dim_rhythm,
        "cross_chapter_repeat": dim_repeat,
        "unbound_numbers": dim_numbers,
        "ai_slop": dim_slop,
    }

    total_score = round(sum(float(d["score"]) for d in dimensions.values()), 2)
    all_issues: list[dict[str, Any]] = []
    for d in dimensions.values():
        all_issues.extend(d["issues"])

    duration_check = _eval_duration_structure(turns, chapters, total_chars)
    for msg in duration_check["warnings"]:
        all_issues.append({"dimension": "duration", "severity": "warning", "message": msg})
    for msg in duration_check["notices"]:
        all_issues.append({"dimension": "duration", "severity": "info", "message": msg})

    blocking_issues = [i["message"] for i in all_issues if i["severity"] == "error"]
    passed = (total_score >= pass_threshold) and (len(blocking_issues) == 0)

    return {
        "ok": True,
        "script_path": script_path_str,
        "facts_path": facts_path_str,
        "total_score": total_score,
        "max_score": 100.0,
        "pass_threshold": pass_threshold,
        "passed": passed,
        "blocking_issues": blocking_issues,
        "issues": all_issues,
        "stats": {
            "total_chars": total_chars,
            "chapter_count": len(chapters),
            "turn_count": len(turns),
            "estimated_minutes": duration_check["estimated_minutes"],
            "speaker_chars": dim_balance["details"]["speaker_chars"],
            "speaker_ratios": dim_balance["details"]["speaker_ratios"],
            "max_turn_chars": dim_balance["details"]["max_turn_chars"],
            "sentence_count": dim_rhythm["details"]["sentence_count"],
            "mean_sentence_len": dim_rhythm["details"]["mean_sentence_len"],
            "sentence_len_cv": dim_rhythm["details"]["sentence_len_cv"],
            "mean_clause_len": dim_rhythm["details"]["mean_clause_len"],
            "p90_clause_len": dim_rhythm["details"]["p90_clause_len"],
            "ai_cliche_count": dim_slop["details"]["ai_cliche_count"],
            "ai_cliche_per_1k": dim_slop["details"]["ai_cliche_per_1k"],
            "unbound_number_count": dim_numbers["details"].get("unbound_count", 0),
            "cross_chapter_repeat_count": (
                len(dim_repeat["details"]["repeated_sentences"])
                + len(dim_repeat["details"]["repeated_stat_clusters"])
            ),
        },
        "duration_check": duration_check,
        "dimensions": dimensions,
    }


def evaluate_commentary_episode(
    *,
    episode_dir: Path | None = None,
    script_path: Path | None = None,
    facts_path: Path | None = None,
    pass_threshold: float = DEFAULT_PASS_THRESHOLD,
    max_monologue_chars: int = DEFAULT_MAX_MONOLOGUE_CHARS,
) -> dict[str, Any]:
    """Convenience wrapper that auto-resolves script and verified_facts.json from an episode dir."""
    ep_dir = episode_dir or (script_path.parent if script_path is not None else None)
    if ep_dir is None:
        raise ValueError("必须提供 episode_dir 或 script_path")
    resolved_script = resolve_episode_script(ep_dir, script_path)
    if resolved_script is None:
        raise FileNotFoundError(f"未找到可用文稿文件（episode_dir={ep_dir}, script={script_path}）")
    resolved_facts = resolve_episode_facts(ep_dir, facts_path)
    return evaluate_commentary_script(
        resolved_script,
        verified_facts=resolved_facts,
        pass_threshold=pass_threshold,
        max_monologue_chars=max_monologue_chars,
    )


def main(argv: list[str] | None = None) -> int:
    """Standalone CLI entrypoint: ``python -m citeline.commentary.script_eval``."""
    parser = argparse.ArgumentParser(
        prog="python -m citeline.commentary.script_eval",
        description="《引线观察》配音前置量化门禁评估器",
    )
    parser.add_argument("--episode-dir", type=Path, default=None, help="期次目录路径")
    parser.add_argument("--script", type=Path, default=None, help="双人评述文稿 Markdown 路径")
    parser.add_argument("--facts", type=Path, default=None, help="verified_facts.json 路径")
    parser.add_argument("--out", type=Path, default=None, help="可选 JSON 报告输出路径")
    parser.add_argument(
        "--pass-threshold",
        type=float,
        default=DEFAULT_PASS_THRESHOLD,
        help=f"通过总分阈值（默认 {DEFAULT_PASS_THRESHOLD}）",
    )
    parser.add_argument(
        "--max-monologue-chars",
        type=int,
        default=DEFAULT_MAX_MONOLOGUE_CHARS,
        help=f"单轮独白字数软上限（默认 {DEFAULT_MAX_MONOLOGUE_CHARS}）",
    )
    args = parser.parse_args(argv)

    try:
        report = evaluate_commentary_episode(
            episode_dir=args.episode_dir,
            script_path=args.script,
            facts_path=args.facts,
            pass_threshold=args.pass_threshold,
            max_monologue_chars=args.max_monologue_chars,
        )
    except (ValueError, FileNotFoundError) as exc:
        print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False, indent=2))
        return 2

    payload = json.dumps(report, ensure_ascii=False, indent=2)
    if args.out is not None:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(payload, encoding="utf-8")
    print(payload)
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
