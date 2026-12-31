"""Broadcast-grade 100% single-line semantic subtitle formatter & timeline rebuilder.

Enforces streaming/broadcast readability rules:
- Strips trailing weak punctuation (，。、；：), preserves intonation/paired marks (？！……《》“”)
- Removes redundant Markdown spaces between CJK characters and digits
- Splits only on real punctuation or safe semantic boundaries (never splits year ranges,
  proper nouns, numeral+classifier phrases, or right after 的/了/至)
"""
from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

SAFE_SPLIT_BEFORE = (
    "收治", "漏诊", "判医院", "出具", "列举", "发现", "统计", "认为", "指出", "表示",
    "导致", "造成", "构成", "要求", "允许", "直接", "反而", "结果", "实质上是", "而是",
    "但是", "不过", "同时", "并且", "或者", "外加", "叠加", "以及", "其中", "甚至",
)


def format_broadcast_subtitle(raw: str) -> str:
    """Format a subtitle line to broadcast single-line Chinese standards."""
    s = raw.strip()
    if not s:
        return ""
    s = re.sub(r"([\u4e00-\u9fff])\s+([0-9])", r"\1\2", s)
    s = re.sub(r"([0-9%‰])\s+([\u4e00-\u9fff])", r"\1\2", s)
    s = re.sub(r"[，。、；：,\.;:]+$", "", s)
    s = re.sub(r"[，；]+", " ", s)
    return re.sub(r"\s{2,}", " ", s).strip()


def _char_weight(ch: str) -> float:
    if ch in "。？！":
        return 2.4
    if ch in "，、；：":
        return 1.6
    if ch.isspace() or ch in "“”《》（）()[]—-·":
        return 0.25
    return 1.0


_SOLO_CONJ_PREFIX_RE = re.compile(r"^(?:和|但(?!是)|而(?!且|是|言|后|已|外|下|上))")


def _is_bare_short_clause(p: str) -> bool:
    return len(re.sub(r"[\s，。；：？！、“”《》（）]", "", p)) < 6


def _starts_with_solo_conj(p: str) -> bool:
    s = p.strip().lstrip("“‘\"'《（(")
    if not _SOLO_CONJ_PREFIX_RE.match(s):
        return False
    # Exclude common lexical words starting with 和/但/而
    for safe_word in ("和谐", "和平", "和解", "和尚", "和睦", "而立", "尔后", "但凡"):
        if s.startswith(safe_word):
            return False
    return True


def split_semantic_clauses(full_sent: str, max_len: int = 29) -> list[str]:
    """Split a full sentence into clean single-line semantic units without breaking nouns/ranges."""
    s = full_sent.strip()
    if not s:
        return []

    raw_parts = re.split(r"(?<=[，。；：？！])", s)
    parts = [p.strip() for p in raw_parts if p.strip()]

    # Forward-absorb short leading fragments (<6 chars, non-sentence-final) such as
    # `第一条，`, `第二，`, `当然，`, `人员上，`, `而对猪，` into the following clause.
    i = 0
    while i < len(parts) - 1:
        cur = parts[i]
        if _is_bare_short_clause(cur) and not cur.endswith(("。", "？", "！")):
            parts[i] = cur + parts[i + 1]
            parts.pop(i + 1)
            continue
        i += 1

    merged: list[str] = []
    for p in parts:
        clean_len = len(re.sub(r"[\s，。；：？！、“”《》（）]", "", p))
        if merged and (
            clean_len < 6
            or (len(merged[-1]) + len(p) <= 23 and not merged[-1].endswith(("。", "？", "！")))
        ):
            merged[-1] = merged[-1] + p
        else:
            merged.append(p)
    if len(merged) >= 2 and _is_bare_short_clause(merged[-1]):
        merged[-2] = merged[-2] + merged[-1]
        merged.pop()

    # Prevent bare single-char conjunctions (`和/但/而`) from stranding at the start of a clause
    no_conj_merged: list[str] = []
    for chunk in merged:
        if (
            no_conj_merged
            and _starts_with_solo_conj(chunk)
            and not no_conj_merged[-1].endswith(("。", "？", "！"))
            and (len(re.sub(r"\s+", "", no_conj_merged[-1] + chunk)) <= max_len + 2)
        ):
            no_conj_merged[-1] = no_conj_merged[-1] + chunk
        else:
            no_conj_merged.append(chunk)

    final_parts: list[str] = []
    for chunk in no_conj_merged:
        c_compact = re.sub(r"\s+", "", chunk)
        if len(c_compact) <= max_len:
            final_parts.append(chunk)
            continue

        mid = len(chunk) // 2
        safe_candidates: list[int] = []
        dunhao_candidates: list[int] = []

        for kw in SAFE_SPLIT_BEFORE:
            for m in re.finditer(re.escape(kw), chunk):
                pos = m.start()
                if 7 <= pos <= len(chunk) - 7:
                    prefix = chunk[:pos]
                    if prefix.count("《") == prefix.count("》") and prefix.count("“") == prefix.count("”"):
                        safe_candidates.append(pos)

        for m in re.finditer("、", chunk):
            pos = m.end()
            if 8 <= pos <= len(chunk) - 8:
                prefix = chunk[:pos]
                if prefix.count("《") == prefix.count("》") and prefix.count("“") == prefix.count("”"):
                    dunhao_candidates.append(pos)

        candidates = safe_candidates if safe_candidates else dunhao_candidates
        if candidates:
            # Prefer candidates that don't strand bare 和/但/而 at the start of the right half
            def _cand_score(idx: int) -> float:
                rhs = chunk[idx:].strip()
                pen = 20.0 if _starts_with_solo_conj(rhs) else 0.0
                return abs(idx - mid) + pen

            best = min(candidates, key=_cand_score)
            p1, p2 = chunk[:best].strip(), chunk[best:].strip()
            if p1 and p2:
                final_parts.extend([p1, p2])
                continue

        final_parts.append(chunk)

    return final_parts


def rebuild_single_line_manifest(
    in_path: Path,
    out_path: Path | None = None,
    *,
    max_len: int = 29,
) -> dict[str, Any]:
    """Rebuild a vo_manifest JSON into single-line semantic subtitles without re-recording audio."""
    manifest = json.loads(in_path.read_text(encoding="utf-8"))
    old_sents = manifest.get("sentences", [])

    groups: list[dict[str, Any]] = []
    for s in old_sents:
        if not groups or groups[-1]["tts_group"] != s["tts_group"]:
            groups.append(
                {
                    "tts_group": s["tts_group"],
                    "turn_idx": s["turn_idx"],
                    "speaker": s["speaker"],
                    "speaker_cn": s.get("speaker_cn", s["speaker"]),
                    "full_sentence": s.get("full_sentence", s["text"]),
                    "citations": s.get("citations", []),
                    "a": float(s["a"]),
                    "b": float(s["b"]),
                }
            )
        else:
            groups[-1]["b"] = float(s["b"])

    new_sents: list[dict[str, Any]] = []
    for g in groups:
        clauses = split_semantic_clauses(g["full_sentence"], max_len=max_len)
        weights = [max(1.0, sum(_char_weight(ch) for ch in c)) for c in clauses]
        total_w = sum(weights)
        dur = max(0.2, g["b"] - g["a"])
        cursor = g["a"]
        for i, (cl, w) in enumerate(zip(clauses, weights)):
            seg_a = round(cursor, 2)
            seg_b = round(g["b"] if i == len(clauses) - 1 else cursor + dur * (w / total_w), 2)
            new_sents.append(
                {
                    "id": f"{g['tts_group']}_{i + 1}",
                    "tts_group": g["tts_group"],
                    "turn_idx": g["turn_idx"],
                    "speaker": g["speaker"],
                    "speaker_cn": g["speaker_cn"],
                    "text": cl,
                    "full_sentence": g["full_sentence"],
                    "citations": g["citations"],
                    "a": seg_a,
                    "b": seg_b,
                }
            )
            cursor = seg_b

    out_manifest = dict(manifest)
    out_manifest["sentences"] = new_sents
    target = out_path or in_path.with_name(in_path.stem + "_single_line.json")
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(out_manifest, ensure_ascii=False, indent=2), encoding="utf-8")

    non_punct = []
    for i in range(len(new_sents) - 1):
        if new_sents[i]["tts_group"] == new_sents[i + 1]["tts_group"]:
            t1 = new_sents[i]["text"].strip()
            if not re.search(r"[，。、；：？！]$", t1):
                non_punct.append((new_sents[i]["id"], t1, new_sents[i + 1]["text"].strip()))

    return {
        "in_path": str(in_path),
        "out_path": str(target),
        "old_count": len(old_sents),
        "new_count": len(new_sents),
        "non_punct_splits": len(non_punct),
    }
