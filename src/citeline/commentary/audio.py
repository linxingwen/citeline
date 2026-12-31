"""Dual-host broadcast audio synthesis, RMS loudness normalization, and Whisper alignment
for Citeline commentary (《引线观察》).

Zero case-specific hardcoding:
- Speaker voices, speeds, pauses, and loudness targets come from a YAML profile (default:
  profiles/yinxian_guancha.yaml).
- Episode-specific foreign/clinical/legal pronunciations can be supplied via --pron-dict JSON/YAML.
- OmniVoice executable paths are injected via CLI flags or environment variables
  (CITELINE_OMNIVOICE_PYTHON / CITELINE_OMNIVOICE_TTS).
"""
from __future__ import annotations

import copy
import json
import logging
import os
import re
import subprocess
import wave
from pathlib import Path
from typing import Any

import numpy as np
import yaml

from citeline.shared.audio_utils import (
    DEFAULT_LOUDNORM_LRA_COMMENTARY,
    ROOM_TONE_DEFAULT_DBFS,
    apply_room_tone_floor,
    carve_vocal_presence_band,
    evaluate_lra_health,
)
from .approval_gate import require_approval
from .subtitles import rebuild_single_line_manifest, split_semantic_clauses

logger = logging.getLogger(__name__)

# Audio QA severity thresholds (aligned with commentary 02_video_review.md B-column gate)
DEAD_AIR_BLOCKING_SEC = 0.55
PROSODY_SPLIT_BLOCKING_GAP_SEC = 0.20

# Self-heal: automatic seed re-synthesis budget per TTS chunk (bounded, never loops forever)
DEFAULT_MAX_RESYNTH_RETRIES = 2
RESYNTH_SEED_STRIDE = 1009

# Restrained editorial micro-SFX bounds (zero body BGM)
MICRO_SFX_MIN_DB = -24.0
MICRO_SFX_MAX_DB = -20.0
MICRO_SFX_DEFAULT_DB = -22.0
MICRO_SFX_KINDS: tuple[str, ...] = ("page_turn", "highlight", "data_pop", "chapter_thump")
MICRO_SFX_DEFAULT_COOLDOWN_SEC = 4.0
MICRO_SFX_DEFAULT_KIND_OFFSETS_DB: dict[str, float] = {
    "page_turn": -0.5,
    "highlight": 0.0,
    "data_pop": -1.0,
    "chapter_thump": 1.0,
}

YEAR_DIGITS = str.maketrans("0123456789", "零一二三四五六七八九")

DEFAULT_PROFILE: dict[str, Any] = {
    "hosts": {
        "left": {
            "id": "xiaoxia",
            "name": "小夏",
            "voice": "xiaoxia_p1_ref",
            "speed": 1.00,
            "pause_ms": 280,
            "target_rms_db": -18.5,
        },
        "right": {
            "id": "shenqing",
            "name": "沈清",
            "voice": "shenqing_w4",
            "speed": 1.00,
            "pause_ms": 280,
            "target_rms_db": -18.5,
        },
    },
    "audio": {
        "max_tts_chunk_len": 72,
        "intro_pad_sec": 0.35,
        "pause_chapter_sec": 0.95,
        "pause_rhetorical_beat_sec": 0.60,
        "pause_speaker_switch_sec": 0.42,
        "pause_paragraph_sec": 0.36,
        "pause_sentence_sec": 0.28,
        "pause_intra_sentence_sec": 0.11,
        "trim_silence_db": -50.0,
        "trim_pad_ms": 85.0,
        "edge_fade_ms": 22.0,
        "min_cps_guard": 2.1,
        "max_cps_guard": 8.5,
        "align_backend": "qwen3",
        "whisper_model_size": "base",
        "whisper_onset_lead_sec": 0.12,
        "peak_ceiling_db": -1.0,
        "room_tone_enabled": True,
        "room_tone_dbfs": ROOM_TONE_DEFAULT_DBFS,
        "micro_sfx_enabled": True,
        "bgm_enabled": False,
        "max_resynth_retries": 2,
        "micro_sfx_gain_db": -22.0,
        "micro_sfx_min_spacing_sec": MICRO_SFX_DEFAULT_COOLDOWN_SEC,
        "micro_sfx_kind_offsets_db": dict(MICRO_SFX_DEFAULT_KIND_OFFSETS_DB),
        "micro_sfx_events": {
            "page_turn": True,
            "highlight": True,
            "data_pop": True,
            "chapter_thump": True,
        },
    },
    "subtitles": {
        "max_clause_len": 29,
    },
}


def load_commentary_profile(profile_path: Path | None = None) -> dict[str, Any]:
    """Load commentary profile YAML with safe fallback to built-in defaults."""
    merged = json.loads(json.dumps(DEFAULT_PROFILE))
    candidates = [profile_path] if profile_path is not None else [Path("profiles/yinxian_guancha.yaml")]
    for p in candidates:
        if p is not None and p.is_file():
            raw = yaml.safe_load(p.read_text(encoding="utf-8")) or {}
            for section in ("hosts", "audio", "subtitles", "cover", "palette"):
                if isinstance(raw.get(section), dict):
                    if section == "hosts":
                        for side in ("left", "right"):
                            if isinstance(raw["hosts"].get(side), dict):
                                merged["hosts"][side].update(raw["hosts"][side])
                    else:
                        merged.setdefault(section, {}).update(raw[section])
            break
    return merged


from citeline.shared.audio_utils import (
    DEFAULT_GLOBAL_PRON_YAML as DEFAULT_GLOBAL_PRON_DICT,
    detect_tail_cutoff,
    load_merged_pronunciation_dict,
    load_pronunciation_dict_file as load_pronunciation_dict,
    normalize_active_rms_for_tail_check,
)


def _float_wave_to_pcm16(wave: np.ndarray) -> bytes:
    clipped = np.clip(np.asarray(wave, dtype=np.float32), -1.0, 1.0)
    return (clipped * 32767.0).astype("<i2").tobytes()


_ZH_DIGITS = "零一二三四五六七八九"
_ZH_SMALL_UNITS = ("", "十", "百", "千")
_ZH_BIG_UNITS = ("", "万", "亿", "兆")


def int_to_zh(n: int) -> str:
    """Convert a non-negative integer to natural spoken Mandarin Chinese."""
    if n < 0:
        return "负" + int_to_zh(-n)
    if n == 0:
        return "零"
    if n < 10:
        return _ZH_DIGITS[n]

    def _four_digits_to_zh(num: int) -> str:
        out: list[str] = []
        zero_pending = False
        for pos in range(3, -1, -1):
            d = (num // (10**pos)) % 10
            if d == 0:
                if out:
                    zero_pending = True
            else:
                if zero_pending:
                    out.append("零")
                    zero_pending = False
                out.append(_ZH_DIGITS[d] + _ZH_SMALL_UNITS[pos])
        return "".join(out)

    groups: list[int] = []
    rem = n
    while rem > 0:
        groups.append(rem % 10000)
        rem //= 10000

    parts: list[str] = []
    need_zero = False
    for idx in range(len(groups) - 1, -1, -1):
        g = groups[idx]
        if g == 0:
            if parts:
                need_zero = True
            continue
        seg = _four_digits_to_zh(g)
        if parts and (need_zero or g < 1000):
            parts.append("零")
        need_zero = False
        parts.append(seg + _ZH_BIG_UNITS[idx])

    res = "".join(parts)
    # Natural Mandarin drops leading '一' for 10..19 (e.g. 12 -> 十二, not 一十二)
    if res.startswith("一十"):
        res = res[1:]
    return res


def num_str_to_zh(num_str: str) -> str:
    """Convert an Arabic integer/decimal string (optional leading '-' and commas) to spoken Chinese."""
    clean = num_str.replace(",", "").strip()
    if not clean:
        return ""
    neg = False
    if clean.startswith("-"):
        neg = True
        clean = clean[1:]
    if "." in clean:
        int_part, frac_part = clean.split(".", 1)
        int_zh = int_to_zh(int(int_part)) if int_part else "零"
        frac_zh = frac_part.translate(YEAR_DIGITS)
        res = f"{int_zh}点{frac_zh}"
    else:
        res = int_to_zh(int(clean))
    return ("负" + res) if neg else res


def to_pronunciation(text: str, extra_replacements: dict[str, str] | None = None) -> str:
    """Convert display sentence to pure-Chinese spoken TTS pronunciation track.

    Proactively eliminates mixed Chinese+Arabic script boundaries (e.g. `百分之100` -> `百分之一百`,
    `50%增值税` -> `百分之五十增值税`) that trigger stutters or mid-phrase pauses in zero-shot
    TTS models like OmniVoice.
    """
    s = text

    # 1. Remove spaces between CJK characters and ASCII/digits first
    s = re.sub(r"(?<=[\u4e00-\u9fff])\s+(?=[\dA-Za-z])", "", s)
    s = re.sub(r"(?<=[\dA-Za-z])\s+(?=[\u4e00-\u9fff])", "", s)

    # 2. Apply episode-specific pronunciation overrides early so custom terms/acronyms always win
    if extra_replacements:
        for old, new in extra_replacements.items():
            s = s.replace(old, new)

    # 3. Strip thousands commas inside numbers (e.g. 87,051 -> 87051, 1,494.8 -> 1494.8)
    while True:
        new_s = re.sub(r"(\d),(\d{3})(?!\d)", r"\1\2", s)
        if new_s == s:
            break
        s = new_s

    # 4. Normalize numeric ranges before digit conversion (e.g. 2023—2025年, 5–8米, 10%–15%, 1000亿–1500亿元)
    s = re.sub(
        r"(\d+(?:\.\d+)?(?:[%‰万亿元年米辆家个岁月日])?)\s*[–—\-~～]\s*(\d+(?:\.\d+)?)",
        r"\1到\2",
        s,
    )

    # 5. Four-digit years -> digit-by-digit Mandarin (e.g. 2027年 -> 二零二七年, 2023到2025年 -> 二零二三到二零二五年)
    s = re.sub(
        r"(?<!\d)(19\d{2}|20\d{2})(?=\s*(?:年|到(?:19\d{2}|20\d{2})年))",
        lambda m: m.group(1).translate(YEAR_DIGITS),
        s,
    )

    # 6. Ratios (e.g. 85:15 -> 八十五比十五) and simple fractions (e.g. 3/4 -> 四分之三)
    s = re.sub(
        r"(?<!\d)(\d{1,3})\s*[:：]\s*(\d{1,3})(?!\d)",
        lambda m: f"{int_to_zh(int(m.group(1)))}比{int_to_zh(int(m.group(2)))}",
        s,
    )
    s = re.sub(
        r"(?<!\d)(\d{1,2})\s*/\s*(\d{1,2})(?!\d)",
        lambda m: f"{int_to_zh(int(m.group(2)))}分之{int_to_zh(int(m.group(1)))}",
        s,
    )

    # 7. Percentages and per-mille -> PURE Chinese spoken words (never '百分之100')
    s = re.sub(
        r"(-?\d+(?:\.\d+)?)\s*%",
        lambda m: (
            f"负百分之{num_str_to_zh(m.group(1)[1:])}"
            if m.group(1).startswith("-")
            else f"百分之{num_str_to_zh(m.group(1))}"
        ),
        s,
    )
    s = re.sub(
        r"(-?\d+(?:\.\d+)?)\s*‰",
        lambda m: (
            f"负千分之{num_str_to_zh(m.group(1)[1:])}"
            if m.group(1).startswith("-")
            else f"千分之{num_str_to_zh(m.group(1))}"
        ),
        s,
    )

    # 8. Spoken Mandarin quantifier rule: standalone '2' + quantifier -> '两' (excludes 2月, 2.0, 第2)
    s = re.sub(
        r"(?<![\d\.第])2\s*(岁|点|万|亿|个|名|条|次|年|项|类|种|家|所|起|倍|套|笔|道|轮|成|位|米|辆|艘|元)",
        r"两\1",
        s,
    )

    # 9. Insert light pause between quantifier + immediate date digit (e.g. 362只7日 -> 362只，7日)
    s = re.sub(r"([只名所例条元项])\s*(\d+日)", r"\1，\2", s)

    # 10. Convert all remaining Arabic integers/decimals to pure spoken Chinese
    s = re.sub(
        r"(?<![A-Za-z0-9])(-?\d+(?:\.\d+)?)(?![A-Za-z0-9])",
        lambda m: num_str_to_zh(m.group(1)),
        s,
    )

    # 11. Universal punctuation & symbol normalization for smooth zero-shot TTS prosody
    s = s.replace("×", "和")
    s = s.replace("——", "，")
    s = s.replace("：", "，")
    # Convert parenthetical notes into smooth comma clauses
    s = re.sub(r"[（(]([^（）()]+)[）)]", r"，\1，", s)
    # Strip quotation and book-title brackets that cause subtle token-boundary pauses
    s = re.sub(r"[“”‘’《》【】「」『』]", "", s)
    # Collapse repeated commas/pauses and tidy boundary punctuation
    s = re.sub(r"[，,]{2,}", "，", s)
    s = re.sub(r"，([。！？；])", r"\1", s)
    s = re.sub(r"^，+", "", s)
    return s.strip()


_TTS_LEADING_CONJUNCTIONS = ("但", "而", "而且", "以及", "不过", "或者")
_TTS_MERGE_CONJUNCTIONS = ("但", "而", "而且", "以及", "不过")


def _starts_with_tts_conjunction(text: str, conj_tuple: tuple[str, ...]) -> bool:
    s = (text or "").strip().lstrip("“‘\"'（(")
    return any(s.startswith(c) for c in conj_tuple)


def _balanced_comma_split(text: str, max_len: int) -> list[str]:
    """Split an overly long clause at the comma closest to its midpoint (recursively)
    so zero-shot TTS never receives an imbalanced 50+6 stub. Penalizes splits right
    before conjunctions (`但/而/而且/以及/不过/或者`) to keep prosodic flow intact.
    """
    text = text.strip()
    if len(text) <= max_len:
        return [text] if text else []
    comma_positions = [m.end() for m in re.finditer(r"，", text)]
    if not comma_positions:
        return [text]
    mid = len(text) / 2.0

    def _score(pos: int) -> float:
        right_seg = text[pos:].strip()
        penalty = 18.0 if _starts_with_tts_conjunction(right_seg, _TTS_LEADING_CONJUNCTIONS) else 0.0
        return abs(pos - mid) + penalty

    best_pos = min(comma_positions, key=_score)
    left = text[:best_pos].strip()
    right = text[best_pos:].strip()
    if not left or not right:
        return [text]
    return _balanced_comma_split(left, max_len) + _balanced_comma_split(right, max_len)


def split_prosodic_chunks(paragraph: str, max_tts_len: int = 72) -> list[tuple[str, list[int]]]:
    """Split a paragraph into prosody-safe TTS chunks (target <= max_tts_len, default 72).

    Key rules:
    - Never hard-split on colon `：` (keeps lead-in + payload in one natural breath).
    - Prefer keeping full sentences intact when <= max_tts_len.
    - When splitting long sentences, split on `；` first, then balanced midpoint commas
      avoiding conjunction boundaries (`但/而/而且/以及/不过/或者`).
    - Absorb short leading/trailing fragments (<= 12 chars) and conjunction-led chunks
      within the same paragraph (never across speaker/paragraph/card anchors, which are
      already flushed upstream by `parse_dual_host_script`).
    """
    raw_chunks = re.findall(r"[^。！？]+[。！？]+(?:[”’])?(?:\[\d+\])*", paragraph)
    if not raw_chunks:
        raw_chunks = [paragraph]
    out: list[tuple[str, list[int]]] = []
    for ch in raw_chunks:
        ch = ch.strip()
        if not ch:
            continue
        cites = [int(x) for x in re.findall(r"\[(\d+)\]", ch)]
        clean = re.sub(r"\[\d+\]", "", ch).replace("**", "").strip()
        if not clean:
            continue

        if len(clean) <= max_tts_len:
            sub_parts = [clean]
        else:
            # Split on semicolon first (never on colon `:`), then balanced midpoint commas
            major = [s.strip() for s in re.split(r"(?<=；)", clean) if s.strip()]
            sub_parts = []
            for mseg in major:
                if len(mseg) <= max_tts_len:
                    sub_parts.append(mseg)
                else:
                    sub_parts.extend(_balanced_comma_split(mseg, max_tts_len))

        merged_subs: list[str] = []
        for sp in sub_parts:
            if merged_subs and len(sp) <= 12:
                merged_subs[-1] += sp
            else:
                merged_subs.append(sp)

        for sp in merged_subs:
            out.append((sp, sorted(set(cites))))

    # Intra-paragraph trailing short-fragment merge (legacy safeguard)
    back_merged: list[tuple[str, list[int]]] = []
    for txt, cs in out:
        if back_merged and len(txt) <= 12:
            prev_txt, prev_cites = back_merged[-1]
            back_merged[-1] = (prev_txt + txt, sorted(set(prev_cites + cs)))
        else:
            back_merged.append((txt, cs))

    lead_cap = (max_tts_len + 12) if max_tts_len >= 60 else (max_tts_len + 4)
    conj_cap = (max_tts_len + 13) if max_tts_len >= 60 else (max_tts_len + 4)

    # Forward-absorb short leading signpost chunks (<= 12 chars) into next chunk
    i = 0
    while i < len(back_merged) - 1:
        cur_txt, cur_cites = back_merged[i]
        nxt_txt, nxt_cites = back_merged[i + 1]
        if len(cur_txt) <= 12 and (len(cur_txt) + len(nxt_txt) <= lead_cap):
            back_merged[i] = (cur_txt + nxt_txt, sorted(set(cur_cites + nxt_cites)))
            back_merged.pop(i + 1)
            continue
        i += 1

    # Absorb conjunction-led chunks backward when within prosodic ceiling
    final_out: list[tuple[str, list[int]]] = []
    for txt, cs in back_merged:
        if (
            final_out
            and _starts_with_tts_conjunction(txt, _TTS_MERGE_CONJUNCTIONS)
            and (len(final_out[-1][0]) + len(txt) <= conj_cap)
        ):
            prev_txt, prev_cites = final_out[-1]
            final_out[-1] = (prev_txt + txt, sorted(set(prev_cites + cs)))
        else:
            final_out.append((txt, cs))

    return final_out


_ANCHOR_LINE_RE = re.compile(r"^\s*<!--\s*(CARD|CHAPTER)\s*:\s*(.*?)\s*-->\s*$", re.IGNORECASE)
_ANCHOR_FOCUS_RE = re.compile(r"\bfocus\s*=\s*(true|false)\b", re.IGNORECASE)


def parse_anchor_line(line: str) -> tuple[str, str, bool | None] | None:
    """Parse ``<!-- CARD: id [focus=true|false] -->`` or ``<!-- CHAPTER: label -->``."""
    m = _ANCHOR_LINE_RE.match(line or "")
    if not m:
        return None
    kind = m.group(1).upper()
    payload = m.group(2).strip()
    if kind == "CHAPTER":
        return ("CHAPTER", payload, None)
    focus_override: bool | None = None
    fm = _ANCHOR_FOCUS_RE.search(payload)
    if fm:
        focus_override = fm.group(1).lower() == "true"
        payload = _ANCHOR_FOCUS_RE.sub("", payload).strip()
    card_id = payload.split()[0].strip() if payload else ""
    if not card_id:
        return None
    return ("CARD", card_id, focus_override)


def strip_script_anchors(text: str) -> str:
    """Remove standalone ``<!-- CARD/CHAPTER: ... -->`` anchor lines while keeping body text intact."""
    kept = [ln for ln in (text or "").splitlines() if not _ANCHOR_LINE_RE.match(ln)]
    return "\n".join(kept)


def parse_dual_host_script(
    script_md: Path,
    *,
    left_name: str = "小夏",
    right_name: str = "沈清",
    left_id: str = "xiaoxia",
    right_id: str = "shenqing",
    max_tts_len: int = 72,
    extra_replacements: dict[str, str] | None = None,
) -> list[dict[str, Any]]:
    """Parse a Markdown dual-host script (`**沈清**：...` / `**小夏**：...`) into TTS chunks.

    Standalone HTML anchor comments (``<!-- CARD: id [focus=true|false] -->`` and
    ``<!-- CHAPTER: label -->``) are stripped cleanly before TTS/subtitle/char-count
    processing, while preserving the active speaker across mid-monologue card switches.
    Also preserves backward compatibility for legacy ``**大维**：`` archive scripts.
    """
    raw = script_md.read_text(encoding="utf-8").split("## 参考文献")[0]
    speaker_name_to_id: dict[str, str] = {
        right_name: right_id,
        left_name: left_id,
    }
    if "大维" not in speaker_name_to_id:
        speaker_name_to_id["大维"] = "dawei"
    name_pattern = "|".join(re.escape(n) for n in speaker_name_to_id)
    turn_header_re = re.compile(rf"^\*\*({name_pattern})\*\*：(.*)$")

    items: list[dict[str, Any]] = []
    sent_global_idx = 0
    turn_idx = 0
    cur_spk_cn = ""
    cur_speaker = ""
    para_idx = -1
    buf_lines: list[str] = []

    active_card = ""
    active_focus: bool | None = None
    active_chapter = ""
    # Pending anchors inside a blank-line paragraph break apply to the next chunk
    pending_card: str | None = None
    pending_focus: bool | None = None
    pending_chapter: str | None = None

    def _flush_paragraph() -> None:
        nonlocal buf_lines, sent_global_idx, para_idx
        nonlocal active_card, active_focus, active_chapter
        nonlocal pending_card, pending_focus, pending_chapter
        text = "\n".join(buf_lines).strip()
        buf_lines = []
        if not text or not cur_spk_cn:
            return
        para_idx += 1
        for disp, cites in split_prosodic_chunks(text, max_tts_len=max_tts_len):
            sent_global_idx += 1
            items.append(
                {
                    "id": f"S{sent_global_idx:03d}",
                    "turn_idx": turn_idx,
                    "speaker": cur_speaker,
                    "speaker_cn": cur_spk_cn,
                    "para_idx": para_idx,
                    "display": disp,
                    "pron": to_pronunciation(disp, extra_replacements=extra_replacements),
                    "citations": cites,
                    "card_id": active_card,
                    "card_focus": active_focus,
                    "chapter_label": active_chapter,
                }
            )
        if pending_chapter is not None:
            active_chapter = pending_chapter
            pending_chapter = None
        if pending_card is not None:
            active_card = pending_card
            active_focus = pending_focus
            pending_card = None
            pending_focus = None

    for raw_ln in raw.splitlines():
        stripped = raw_ln.strip()
        if stripped == "---":
            _flush_paragraph()
            continue

        anc = parse_anchor_line(raw_ln)
        if anc is not None:
            kind, val, f_ovr = anc
            # Flush preceding spoken lines so the anchor cleanly starts on the NEXT sentence
            if buf_lines:
                _flush_paragraph()
            if kind == "CHAPTER":
                active_chapter = val
                pending_chapter = None
            else:
                active_card = val
                active_focus = f_ovr
                pending_card = None
                pending_focus = None
            continue

        tm = turn_header_re.match(raw_ln)
        if tm:
            _flush_paragraph()
            turn_idx += 1
            cur_spk_cn = tm.group(1)
            cur_speaker = speaker_name_to_id[cur_spk_cn]
            para_idx = -1
            rest = tm.group(2).strip()
            if rest:
                buf_lines.append(rest)
            continue

        if not stripped:
            _flush_paragraph()
            continue

        if cur_spk_cn:
            buf_lines.append(stripped)

    _flush_paragraph()
    return items


def trim_edge_silence(
    samples: np.ndarray,
    sr: int,
    *,
    threshold_db: float = -40.0,
    pad_ms: float = 22.0,
    frame_ms: float = 10.0,
) -> np.ndarray:
    """Trim unpredictable leading/trailing dead air from a TTS chunk using RMS frames
    while keeping `pad_ms` natural breath margin on both ends.
    """
    if len(samples) == 0:
        return samples.astype(np.float32)
    frame_len = max(1, int(round(sr * frame_ms / 1000.0)))
    thresh = 10.0 ** (threshold_db / 20.0)
    n_frames = max(1, len(samples) // frame_len)
    active_frames: list[int] = []
    for i in range(n_frames):
        seg = samples[i * frame_len : (i + 1) * frame_len]
        rms = float(np.sqrt(np.mean(seg**2)))
        if rms >= thresh:
            active_frames.append(i)
    if not active_frames:
        return samples.astype(np.float32)
    pad_samples = int(round(sr * pad_ms / 1000.0))
    start = max(0, active_frames[0] * frame_len - pad_samples)
    end = min(len(samples), (active_frames[-1] + 1) * frame_len + pad_samples)
    if end <= start:
        return samples.astype(np.float32)
    return samples[start:end].astype(np.float32)


def apply_edge_fade(
    samples: np.ndarray,
    sr: int,
    *,
    fade_ms: float = 12.0,
) -> np.ndarray:
    """Apply gentle linear fade-in and fade-out at chunk boundaries to prevent splice clicks."""
    if len(samples) == 0 or fade_ms <= 0:
        return samples.astype(np.float32)
    out = samples.astype(np.float32, copy=True)
    fade_n = min(len(out) // 2, int(round(sr * fade_ms / 1000.0)))
    if fade_n > 1:
        ramp = np.linspace(0.0, 1.0, fade_n, dtype=np.float32)
        out[:fade_n] *= ramp
        out[-fade_n:] *= ramp[::-1]
    return out


def count_spoken_chars(pron_text: str) -> int:
    """Count meaningful spoken Chinese/alphanumeric units for speech-rate sanity checks."""
    return len(re.findall(r"[\u4e00-\u9fffA-Za-z0-9]", pron_text))


def check_chunk_speech_rate(
    pron_text: str,
    dur_sec: float,
    *,
    min_cps: float = 2.1,
    max_cps: float = 8.5,
) -> tuple[bool, float, str]:
    """Check whether a synthesized chunk's speech rate is within natural broadcast bounds.

    Returns (is_anomaly, cps, reason).
    - cps > max_cps: likely swallowed/dropped words.
    - cps < min_cps: likely hallucinated repetition or long trailing stall.
    """
    chars = count_spoken_chars(pron_text)
    if chars < 6 or dur_sec <= 0.05:
        return False, round(chars / max(dur_sec, 0.05), 2), "ok"
    cps = round(chars / dur_sec, 2)
    if cps > max_cps:
        return True, cps, f"too_fast_dropped_words ({cps} cps > {max_cps})"
    if cps < min_cps:
        return True, cps, f"too_slow_stutter_or_stall ({cps} cps < {min_cps})"
    return False, cps, "ok"


def normalize_speaker_wave(
    samples: np.ndarray,
    target_rms_db: float = -18.0,
    peak_ceiling_db: float = -1.0,
) -> np.ndarray:
    """Normalize active speech RMS to target_rms_db with gentle tanh soft-limiting."""
    active = samples[np.abs(samples) > 0.01]
    if len(active) == 0:
        return samples.astype(np.float32)
    cur_rms = float(np.sqrt(np.mean(active**2)) + 1e-9)
    target_rms = 10.0 ** (target_rms_db / 20.0)
    out = samples * (target_rms / cur_rms)
    ceiling = 10.0 ** (peak_ceiling_db / 20.0)
    over = np.abs(out) > ceiling
    if np.any(over):
        out = np.where(over, np.sign(out) * (ceiling * np.tanh(np.abs(out) / ceiling)), out)
    return out.astype(np.float32)


def read_wav_mono(path: Path) -> tuple[int, np.ndarray]:
    with wave.open(str(path), "rb") as wf:
        sr = wf.getframerate()
        nch = wf.getnchannels()
        sw = wf.getsampwidth()
        frames = wf.readframes(wf.getnframes())
    dtype = np.int16 if sw == 2 else np.int32
    arr = np.frombuffer(frames, dtype=dtype).astype(np.float32)
    if nch > 1:
        arr = arr.reshape(-1, nch).mean(axis=1)
    scale = 32768.0 if sw == 2 else 2147483648.0
    return sr, arr / scale


def write_wav_mono(path: Path, sr: int, samples: np.ndarray) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    clipped = np.clip(samples, -1.0, 1.0)
    pcm = (clipped * 32767.0).astype(np.int16)
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sr)
        wf.writeframes(pcm.tobytes())


def _resolve_omnivoice_paths(
    omnivoice_python: str | None,
    omnivoice_tts: str | None,
) -> tuple[str, str]:
    py = omnivoice_python or os.environ.get("CITELINE_OMNIVOICE_PYTHON", "")
    tts = omnivoice_tts or os.environ.get("CITELINE_OMNIVOICE_TTS", "")
    if not py or not tts:
        raise RuntimeError(
            "OmniVoice paths not configured. Pass --omnivoice-python and --omnivoice-tts, "
            "or set CITELINE_OMNIVOICE_PYTHON and CITELINE_OMNIVOICE_TTS in environment."
        )
    return py, tts


def _compute_item_cache_key(it: dict[str, Any], host_cfg: dict[str, Any]) -> str:
    """Compute a deterministic per-sentence TTS cache key for `it` under `host_cfg`."""
    from citeline.audio.tts_backend import make_tts_cache_key

    engine = str(host_cfg.get("tts_engine") or "omnivoice").strip().lower()
    if engine in ("qwen3_tts", "indextts25"):
        voice_or_ref = str(host_cfg.get("ref_wav") or "").strip()
    else:
        voice_or_ref = str(host_cfg.get("voice") or "").strip()
    eff_speed = float(it["speed_override"]) if it.get("speed_override") is not None else float(host_cfg.get("speed", 1.0))
    return make_tts_cache_key(
        engine=engine,
        voice_or_ref=voice_or_ref,
        speed=eff_speed,
        spoken_text=str(it.get("pron") or ""),
        duration_factor=host_cfg.get("duration_factor"),
        blend_ref_wav=str(host_cfg.get("blend_ref_wav") or "").strip() or None,
        blend_weight=float(host_cfg.get("blend_weight") or 0.0),
        temperature=float(host_cfg["temperature"]) if host_cfg.get("temperature") is not None else 0.45,
        subtalker_temperature=(
            float(host_cfg["subtalker_temperature"])
            if host_cfg.get("subtalker_temperature") is not None
            else 0.40
        ),
        ref_text=str(host_cfg.get("ref_text") or "").strip(),
        x_vector_only=bool(host_cfg.get("x_vector_only", False)),
        top_p=float(host_cfg["top_p"]) if host_cfg.get("top_p") is not None else None,
        blend_ref_text=str(host_cfg.get("blend_ref_text") or "").strip(),
        seed=int(host_cfg.get("seed", 42)),
    )


def _resynth_seed(base_seed: int, attempt: int) -> int:
    """Deterministic seed for the ``attempt``-th re-synthesis (attempt 0 = original seed)."""
    if int(attempt) <= 0:
        return int(base_seed)
    return int(base_seed) + RESYNTH_SEED_STRIDE * int(attempt)


def _resynth_score(
    rec: dict[str, Any],
    pron: str,
    *,
    min_cps: float = 2.1,
    max_cps: float = 8.5,
    dead_air_sec: float = DEAD_AIR_BLOCKING_SEC,
    target_cps: float = 4.6,
) -> tuple[int, float, int, int, float]:
    """Severity key of a synthesized candidate (lower is better, compared lexicographically).

    ``(blocking_dead_air, blocking_gap_sec, tail_cutoff_flagged, cps_anomaly, cps_distance_to_target)``:
    a clean take always beats a hard break; among hard breaks the shorter gap wins; then a clean
    trailing waveform beats a tail cliff; only then does speech rate matter.
    """
    gap = float(rec.get("max_dead_air_sec") or 0.0)
    wave_arr = rec.get("wave")
    dur = rec.get("dur")
    if dur is None and wave_arr is not None and rec.get("sr"):
        dur = len(wave_arr) / float(rec["sr"])
    dur = float(dur or 0.0)
    cps = rec.get("cps")
    if cps is None:
        cps = count_spoken_chars(pron) / max(dur, 0.05)
    cps = float(cps)
    blocking = gap >= dead_air_sec
    tail_info = rec.get("tail_cutoff")
    tail_bad = bool(
        rec.get("is_tail_cliff")
        or (isinstance(tail_info, dict) and tail_info.get("flagged"))
    )
    cps_bad = check_chunk_speech_rate(pron, dur, min_cps=min_cps, max_cps=max_cps)[0] if dur > 0 else False
    return (
        int(blocking),
        round(gap, 3) if blocking else 0.0,
        int(tail_bad),
        int(cps_bad),
        round(abs(cps - target_cps), 3),
    )


def _new_selfheal_record(base_seed: int, max_retries: int) -> dict[str, Any]:
    return {
        "auto_retried": False,
        "retry_count": 0,
        "max_resynth_retries": int(max_retries),
        "selected_attempt": 0,
        "selected_seed": int(base_seed),
        "exhausted": False,
        "attempts": [],
    }


def _vary_pron_for_retry(it: dict[str, Any], attempt: int, *, seed_is_effective: bool) -> dict[str, Any]:
    """Return a retry copy of ``it``; engines that ignore ``--seed`` get gently varied trailing punctuation."""
    r_it = dict(it)
    if not seed_is_effective:
        pron_clean = str(it["pron"]).rstrip("。！？，")
        r_it["pron"] = pron_clean + ("。" if attempt % 2 == 1 else "！")
    return r_it


def _synth_speaker_batch(
    speaker: str,
    speaker_items: list[dict[str, Any]],
    *,
    host_cfg: dict[str, Any],
    audio_dir: Path,
    cache_dir: Path,
    omnivoice_python: str,
    omnivoice_tts: str,
    peak_ceiling_db: float = -1.0,
    trim_silence_db: float = -40.0,
    trim_pad_ms: float = 22.0,
    edge_fade_ms: float = 12.0,
    min_cps_guard: float = 2.1,
    max_cps_guard: float = 8.5,
    batch_tag: str = "",
    allow_retry: bool = True,
    max_retries: int = DEFAULT_MAX_RESYNTH_RETRIES,
    dead_air_retry_sec: float = DEAD_AIR_BLOCKING_SEC,
    max_resynth_retries: int | None = None,
) -> tuple[dict[str, dict[str, Any]], list[dict[str, Any]]]:
    """Synthesize one speaker's chunks with a bounded seed-swapping self-heal loop.

    Chunks whose take shows a hard dead-air break (``>= dead_air_retry_sec``, default 0.55s) or an
    abnormal speech rate are re-synthesized with a different deterministic seed at most
    ``max_resynth_retries`` times (alias ``max_retries``). Every candidate is ranked by severity and the
    best take is kept; a retry only replaces the incumbent when it is strictly better.
    """
    from citeline.produce.audio_audit import detect_audio_dropout

    if max_resynth_retries is not None:
        max_retries = int(max_resynth_retries)
    max_retries = max(0, int(max_retries))
    base_seed = int(host_cfg.get("seed", 42))

    suffix = f"_{batch_tag}" if batch_tag else ""
    host_engine = str(host_cfg.get("tts_engine") or "").strip().lower()
    host_ref_wav = str(host_cfg.get("ref_wav") or "").strip()
    use_per_sentence_cache = host_engine in ("qwen3_tts", "indextts25") and bool(host_ref_wav)

    out_map: dict[str, dict[str, Any]] = {}
    anomalies: list[dict[str, Any]] = []
    pending_retries: list[dict[str, Any]] = []
    item_by_id: dict[str, dict[str, Any]] = {it["id"]: it for it in speaker_items}
    anom_by_id: dict[str, dict[str, Any]] = {}

    def _register_segment(
        it: dict[str, Any],
        sr_val: int,
        seg_wave: np.ndarray,
        *,
        seg_path: Path | None = None,
        cache_hit: bool = False,
        cache_key: str = "",
    ) -> None:
        dur = len(seg_wave) / sr_val
        is_cps_bad, cps, reason = check_chunk_speech_rate(
            it["pron"],
            dur,
            min_cps=min_cps_guard,
            max_cps=max_cps_guard,
        )
        try:
            drop = detect_audio_dropout(
                (1, 2, sr_val, _float_wave_to_pcm16(seg_wave)),
                it["pron"],
                engine=host_engine or "omnivoice",
            )
        except Exception as exc:
            logger.warning("detect_audio_dropout failed for %s: %s", it.get("id"), exc)
            drop = {"flagged": False, "max_dead_air_sec": 0.0, "reason": ""}
        try:
            det_arr = normalize_active_rms_for_tail_check(seg_wave, sr_val)
            tail_info = detect_tail_cutoff(det_arr, sr_val)
        except Exception as exc:
            logger.warning("detect_tail_cutoff failed for %s: %s", it.get("id"), exc)
            tail_info = {"ok": True, "flagged": False, "reason": "", "drop_ratio": 0.0, "end_rms": 0.0}
        is_tail_bad = bool(tail_info.get("flagged"))
        max_dead_air = float(drop.get("max_dead_air_sec", 0.0) or 0.0)
        is_dead_air_bad = max_dead_air >= dead_air_retry_sec

        out_map[it["id"]] = {
            "sr": sr_val,
            "wave": seg_wave,
            "dur": dur,
            "cps": cps,
            "max_dead_air_sec": max_dead_air,
            "dropout": drop,
            "tail_cutoff": tail_info,
            "is_tail_cliff": is_tail_bad,
            "path": str(seg_path) if seg_path is not None else None,
            "cache_hit": cache_hit,
            "cache_key": cache_key,
            "seed": base_seed,
            "attempt": 0,
            "engine": host_engine or "omnivoice",
        }
        sh_rec = _new_selfheal_record(base_seed, max_retries)
        sh_rec["attempts"].append(
            {
                "attempt": 0,
                "seed": base_seed,
                "phase": "synth",
                "max_dead_air_sec": round(max_dead_air, 3),
                "tail_cutoff_flagged": is_tail_bad,
                "tail_cutoff_reason": str(tail_info.get("reason") or ""),
                "tail_drop_ratio": float(tail_info.get("drop_ratio") or 0.0),
                "cps": cps,
                "blocking": bool(is_dead_air_bad),
                "selected": True,
            }
        )
        out_map[it["id"]]["selfheal"] = sh_rec
        if is_cps_bad or is_dead_air_bad or is_tail_bad:
            reason_parts: list[str] = []
            if is_cps_bad:
                reason_parts.append(reason)
            if is_dead_air_bad:
                reason_parts.append(f"dead_air={max_dead_air:.2f}s>={dead_air_retry_sec:.2f}s")
            if is_tail_bad:
                reason_parts.append(str(tail_info.get("reason") or "tail_cutoff"))
            full_reason = "; ".join(reason_parts)
            trigger = "dead_air" if is_dead_air_bad else ("tail_cutoff" if is_tail_bad else "cps")
            anom = {
                "id": it["id"],
                "speaker": speaker,
                "cps": cps,
                "dur_sec": round(dur, 3),
                "max_dead_air_sec": round(max_dead_air, 3),
                "tail_cutoff_flagged": is_tail_bad,
                "tail_cutoff": tail_info,
                "trigger": trigger,
                "reason": full_reason,
                "pron": it["pron"],
                "retried": False,
                "retry_attempts": 0,
                "retry_count": 0,
                "auto_retried": False,
                "selected_attempt": 0,
                "selected_seed": base_seed,
            }
            anomalies.append(anom)
            anom_by_id[it["id"]] = anom
            if allow_retry and max_retries > 0:
                pending_retries.append(dict(it))

    items_to_synth: list[dict[str, Any]] = []
    item_cache_keys: dict[str, str] = {}
    if use_per_sentence_cache:
        cache_dir.mkdir(parents=True, exist_ok=True)
        for it in speaker_items:
            ck = _compute_item_cache_key(it, host_cfg)
            item_cache_keys[it["id"]] = ck
            cached_wav = cache_dir / f"{ck}.wav"
            if not it.get("skip_cache_override") and cached_wav.is_file():
                try:
                    c_sr, c_wave = read_wav_mono(cached_wav)
                    if len(c_wave) > 0:
                        _register_segment(
                            it,
                            c_sr,
                            c_wave.astype(np.float32, copy=False),
                            seg_path=cached_wav,
                            cache_hit=True,
                            cache_key=ck,
                        )
                        continue
                except Exception:
                    pass
            items_to_synth.append(it)
    else:
        items_to_synth = list(speaker_items)

    def _run_tts_subbatch(sub_items: list[dict[str, Any]], *, eff_speed: float, tag_suffix: str) -> None:
        if not sub_items:
            return
        sub_tag = f"{suffix}{tag_suffix}"
        txt_path = audio_dir / f"batch_{speaker}{sub_tag}.txt"
        wav_path = audio_dir / f"batch_{speaker}{sub_tag}.wav"
        tl_path = audio_dir / f"batch_{speaker}{sub_tag}_timeline.json"

        lines = [f"{it['display']} || {it['pron']}" for it in sub_items]
        txt_path.write_text("\n".join(lines) + "\n", encoding="utf-8")

        if host_engine == "qwen3_tts" and host_ref_wav:
            from citeline.audio.tts_backend import build_tts_cli_command, resolve_tts_backend_config

            q3_cfg = resolve_tts_backend_config(
                engine="qwen3_tts",
                tts_ref_wav=host_ref_wav,
                tts_ref_text=str(host_cfg.get("ref_text") or "").strip(),
                tts_blend_ref_wav=str(host_cfg.get("blend_ref_wav") or "").strip() or None,
                tts_blend_ref_text=str(host_cfg.get("blend_ref_text") or "").strip() or None,
                tts_blend_weight=float(host_cfg.get("blend_weight") or 0.0),
                temperature=float(host_cfg["temperature"]) if host_cfg.get("temperature") is not None else 0.45,
                subtalker_temperature=float(host_cfg["subtalker_temperature"]) if host_cfg.get("subtalker_temperature") is not None else 0.40,
                tts_x_vector_only=bool(host_cfg.get("x_vector_only", False)),
                tts_top_p=float(host_cfg["top_p"]) if host_cfg.get("top_p") is not None else None,
                speed=eff_speed,
                pause_ms=int(host_cfg.get("pause_ms", 280)),
                seed=base_seed,
            )
            cmd = build_tts_cli_command(q3_cfg, text_file=txt_path, out_wav=wav_path, out_tl=tl_path)
        elif host_engine == "indextts25" and host_ref_wav:
            from citeline.audio.tts_backend import build_tts_cli_command, resolve_tts_backend_config

            idx_cfg = resolve_tts_backend_config(
                engine="indextts25",
                tts_ref_wav=host_ref_wav,
                speed=eff_speed,
                duration_factor=host_cfg.get("duration_factor"),
                pause_ms=int(host_cfg.get("pause_ms", 160)),
            )
            cmd = build_tts_cli_command(idx_cfg, text_file=txt_path, out_wav=wav_path, out_tl=tl_path)
        else:
            cmd = [
                omnivoice_python,
                omnivoice_tts,
                "--text-file",
                str(txt_path),
                "--voice",
                str(host_cfg["voice"]),
                "--speed",
                str(eff_speed),
                "--pause-ms",
                str(host_cfg["pause_ms"]),
                "--cache-dir",
                str(cache_dir),
                "--out",
                str(wav_path),
                "--timeline",
                str(tl_path),
            ]
        log_path = audio_dir / f"tts_{speaker}{sub_tag}.log"
        with log_path.open("w", encoding="utf-8") as lf:
            proc = subprocess.run(cmd, stdout=lf, stderr=subprocess.STDOUT, check=False)
        if proc.returncode != 0:
            raise RuntimeError(f"TTS ({host_engine or 'omnivoice'}) failed for {speaker} (exit {proc.returncode}), see {log_path}")

        tl_raw = json.loads(tl_path.read_text(encoding="utf-8"))
        entries = (
            tl_raw
            if isinstance(tl_raw, list)
            else tl_raw.get("items") or tl_raw.get("lines") or tl_raw.get("sentences") or []
        )
        if len(entries) != len(sub_items):
            raise RuntimeError(f"Timeline length mismatch for {speaker}: {len(entries)} vs {len(sub_items)}")

        sr, full_wave = read_wav_mono(wav_path)
        full_wave = normalize_speaker_wave(
            full_wave,
            target_rms_db=float(host_cfg.get("target_rms_db", -18.0)),
            peak_ceiling_db=peak_ceiling_db,
        )

        for it, ent in zip(sub_items, entries):
            a = float(ent.get("start", ent.get("a", 0.0)))
            b = float(ent.get("end", ent.get("b", a)))
            i0 = max(0, int(round(a * sr)))
            i1 = min(len(full_wave), int(round(b * sr)))
            # qwen3_tts_cli.py already pads before studio AF and trims with relaxed breath/tail margins.
            # Skip aggressive legacy re-trimming so natural trailing decay and pre-speech breath are preserved.
            if host_engine == "qwen3_tts":
                seg = full_wave[i0:i1].astype(np.float32, copy=True)
            else:
                seg = trim_edge_silence(
                    full_wave[i0:i1],
                    sr,
                    threshold_db=trim_silence_db,
                    pad_ms=trim_pad_ms,
                )
                seg = apply_edge_fade(seg, sr, fade_ms=edge_fade_ms)

            saved_path: Path | None = None
            ck = item_cache_keys.get(it["id"], "")
            if use_per_sentence_cache and ck:
                saved_path = cache_dir / f"{ck}.wav"
                write_wav_mono(saved_path, sr, seg)

            _register_segment(
                it,
                sr,
                seg,
                seg_path=saved_path,
                cache_hit=False,
                cache_key=ck,
            )

    if items_to_synth:
        if use_per_sentence_cache:
            speed_groups: dict[float, list[dict[str, Any]]] = {}
            for it in items_to_synth:
                eff_sp = round(
                    float(it["speed_override"])
                    if it.get("speed_override") is not None
                    else float(host_cfg.get("speed", 1.0)),
                    3,
                )
                speed_groups.setdefault(eff_sp, []).append(it)
            for g_idx, (eff_sp, grp) in enumerate(speed_groups.items()):
                gtag = "" if len(speed_groups) == 1 else f"_sp{g_idx}"
                _run_tts_subbatch(grp, eff_speed=eff_sp, tag_suffix=gtag)
        else:
            _run_tts_subbatch(
                items_to_synth,
                eff_speed=float(host_cfg.get("speed", 1.0)),
                tag_suffix="",
            )

    # Bounded seed-swapping self-heal (at most ``max_retries`` rounds) in isolated cache dirs.
    # Candidates are ranked by severity (see ``_resynth_score``); a retry is only adopted when strictly
    # better than the incumbent, so the loop can never make a chunk worse and always terminates.
    if allow_retry and max_retries > 0 and pending_retries:
        seed_is_effective = host_engine == "qwen3_tts"

        def _score_of(rec: dict[str, Any], pron: str) -> tuple[int, float, int, int, float]:
            return _resynth_score(
                rec,
                pron,
                min_cps=min_cps_guard,
                max_cps=max_cps_guard,
                dead_air_sec=dead_air_retry_sec,
            )

        for attempt in range(1, max_retries + 1):
            if not pending_retries:
                break
            seed = _resynth_seed(base_seed, attempt)
            retry_cfg = dict(host_cfg)
            retry_cfg["seed"] = seed
            retry_top_p = min(1.0, float(host_cfg.get("top_p") if host_cfg.get("top_p") is not None else 0.9) + 0.05 * attempt)
            retry_cfg["top_p"] = round(retry_top_p, 3)
            retry_batch = [
                _vary_pron_for_retry(base_it, attempt, seed_is_effective=seed_is_effective)
                for base_it in pending_retries
            ]
            retry_cache = cache_dir / f"_retry_{attempt}"
            retry_cache.mkdir(parents=True, exist_ok=True)
            retry_map, _ = _synth_speaker_batch(
                speaker,
                retry_batch,
                host_cfg=retry_cfg,
                audio_dir=audio_dir,
                cache_dir=retry_cache,
                omnivoice_python=omnivoice_python,
                omnivoice_tts=omnivoice_tts,
                peak_ceiling_db=peak_ceiling_db,
                trim_silence_db=trim_silence_db,
                trim_pad_ms=trim_pad_ms,
                edge_fade_ms=edge_fade_ms,
                min_cps_guard=min_cps_guard,
                max_cps_guard=max_cps_guard,
                batch_tag=f"retry_{attempt}",
                allow_retry=False,
                max_retries=0,
                dead_air_retry_sec=dead_air_retry_sec,
            )

            next_pending: list[dict[str, Any]] = []
            for base_it in pending_retries:
                cid = base_it["id"]
                anom = anom_by_id[cid]
                if cid not in retry_map:
                    next_pending.append(base_it)
                    continue
                orig = out_map[cid]
                cand = retry_map[cid]
                sh = orig["selfheal"]
                orig_score = _score_of(orig, base_it["pron"])
                cand_score = _score_of(cand, base_it["pron"])
                adopted = cand_score < orig_score
                cand_tail = cand.get("tail_cutoff") or {}
                cand_tail_bad = bool(cand.get("is_tail_cliff") or cand_tail.get("flagged"))

                sh["auto_retried"] = True
                sh["retry_count"] = attempt
                sh["attempts"].append(
                    {
                        "attempt": attempt,
                        "seed": seed,
                        "top_p": retry_cfg["top_p"],
                        "phase": "synth",
                        "max_dead_air_sec": round(float(cand.get("max_dead_air_sec", 0.0)), 3),
                        "tail_cutoff_flagged": cand_tail_bad,
                        "tail_cutoff_reason": str(cand_tail.get("reason") or ""),
                        "tail_drop_ratio": float(cand_tail.get("drop_ratio") or 0.0),
                        "cps": cand.get("cps"),
                        "blocking": bool(cand_score[0]),
                        "selected": adopted,
                    }
                )
                anom["retried"] = True
                anom["auto_retried"] = True
                anom["retry_attempts"] = attempt
                anom["retry_count"] = attempt
                anom["retry_cps"] = cand["cps"]
                anom["retry_max_dead_air_sec"] = round(float(cand.get("max_dead_air_sec", 0.0)), 3)
                anom["retry_tail_cutoff_flagged"] = cand_tail_bad
                anom["adopted_retry"] = bool(anom.get("adopted_retry", False) or adopted)
                if adopted:
                    for prev_att in sh["attempts"][:-1]:
                        prev_att["selected"] = False
                    sh["selected_attempt"] = attempt
                    sh["selected_seed"] = seed
                    cand["selfheal"] = sh
                    cand["seed"] = seed
                    cand["attempt"] = attempt
                    out_map[cid] = cand
                    anom["selected_attempt"] = attempt
                    anom["selected_seed"] = seed

                best_score = _score_of(out_map[cid], base_it["pron"])
                anom["final_max_dead_air_sec"] = round(float(out_map[cid].get("max_dead_air_sec", 0.0)), 3)
                anom["final_tail_cutoff_flagged"] = bool(
                    out_map[cid].get("is_tail_cliff")
                    or (out_map[cid].get("tail_cutoff") or {}).get("flagged")
                )
                if best_score[0] or best_score[2] or best_score[3]:
                    next_pending.append(base_it)
            pending_retries = next_pending

        for base_it in pending_retries:
            cid = base_it["id"]
            if cid in out_map and cid in anom_by_id and anom_by_id[cid].get("retry_count", 0) >= max_retries:
                out_map[cid]["selfheal"]["exhausted"] = True
                anom_by_id[cid]["exhausted"] = True

    return out_map, anomalies


def _load_external_audio_mono(external_audio_path: Path, out_wav: Path, *, target_sr: int = 24000, target_rms_db: float = -18.0, peak_ceiling_db: float = -1.0) -> tuple[int, np.ndarray]:
    """Decode any user-recorded WAV/MP3/M4A into mono normalized float32 WAV for human-voice relay."""
    src = Path(external_audio_path)
    if not src.is_file():
        raise FileNotFoundError(f"External audio not found: {src}")
    out_wav.parent.mkdir(parents=True, exist_ok=True)
    if src.suffix.lower() != ".wav":
        tmp_wav = out_wav.with_suffix(".ext_tmp.wav")
        subprocess.run(
            ["ffmpeg", "-y", "-hide_banner", "-loglevel", "error", "-i", str(src), "-ac", "1", "-ar", str(target_sr), "-c:a", "pcm_s16le", str(tmp_wav)],
            check=True,
        )
        wav_src = tmp_wav
    else:
        wav_src = src

    with wave.open(str(wav_src), "rb") as wf:
        sr = wf.getframerate()
        nch = wf.getnchannels()
        sw = wf.getsampwidth()
        raw = wf.readframes(wf.getnframes())
    if wav_src != src and wav_src.is_file():
        wav_src.unlink(missing_ok=True)

    if sw == 2:
        arr = np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768.0
    else:
        arr = np.frombuffer(raw, dtype=np.int32).astype(np.float32) / 2147483648.0
    if nch > 1:
        arr = arr.reshape(-1, nch).mean(axis=1)
    normed = normalize_speaker_wave(arr, target_rms_db=target_rms_db, peak_ceiling_db=peak_ceiling_db)
    write_wav_mono(out_wav, sr, normed)
    return sr, normed


_RARE_UNIT_OR_FOREIGN_RE = re.compile(
    r"(?<![A-Za-z])(?:GW|TWh|GWh|MWh|bps|PISA|hagwon|juku|OECD|GDP|CPI|PPI|WTO|IMF|Suneung)(?![A-Za-z])"
)
_COMMON_POLYPHONE_TERMS: tuple[str, ...] = (
    "银行", "世行", "央行", "行长", "调拨", "供给侧", "重创", "两重", "少子化",
    "罚没", "稽查", "泊位", "着陆", "藏匿", "押解", "返还", "转炉", "吃空饷",
    "角色", "模范", "处理", "处分", "差别", "参差", "弹劾", "债券", "折旧",
    "复辟", "强制", "勉强", "倔强", "重新", "重叠", "重复", "承担", "承受",
    "数额", "数学", "数落", "假期", "放假", "暑假", "寒假", "请假", "年假",
    "休假", "调休", "差额", "差异", "落差", "出差", "转嫁", "转让", "转移",
    "转化", "长远", "长期", "增长", "长大", "家长", "校长", "班长",
    "中小学", "初中", "高中", "当中", "集中", "县中",
    "教导", "教育", "教师", "教书", "提供", "供需", "供给",
    "给予", "给付", "应享", "应该", "回应", "相应", "对应",
    "省市", "节省", "反省", "重排", "重构", "权重",
)


def scan_high_risk_pronunciations(
    items: list[dict[str, Any]],
    pron_dict_path: Path | None = None,
) -> list[dict[str, Any]]:
    """Pre-TTS / post-TTS scanner flagging chunks containing polyphones, watchwords, or foreign terms."""
    low_noise_skip = {"教育", "教师", "提供", "应该", "回应", "相应", "对应", "增长", "长期", "长远", "家长", "小学", "初中", "高中", "中小学", "假期", "放假", "暑假", "寒假", "请假", "年假", "休假", "处理", "集中", "当中", "县中", "省市"}
    watch_terms: set[str] = {t for t in _COMMON_POLYPHONE_TERMS if t not in low_noise_skip}
    for dict_p in (DEFAULT_GLOBAL_PRON_DICT, pron_dict_path):
        if dict_p is None or not Path(dict_p).is_file():
            continue
        try:
            raw = yaml.safe_load(Path(dict_p).read_text(encoding="utf-8")) or {}
            if isinstance(raw, dict):
                for section in ("replacements", "pinyin_overrides"):
                    sec = raw.get(section)
                    if isinstance(sec, dict):
                        watch_terms.update(str(k) for k in sec.keys() if k)
                ww = raw.get("watchwords")
                if isinstance(ww, list):
                    watch_terms.update(str(x) for x in ww if x)
                elif isinstance(ww, dict):
                    watch_terms.update(str(k) for k in ww.keys() if k)
        except Exception:
            pass

    active_terms = sorted((t for t in watch_terms if t), key=len, reverse=True)

    flagged: list[dict[str, Any]] = []
    for it in items:
        disp = str(it.get("display") or it.get("text") or "")
        if not disp:
            continue
        matched: list[str] = []
        for term in active_terms:
            if term in disp and term not in matched:
                matched.append(term)
        for m in _RARE_UNIT_OR_FOREIGN_RE.finditer(disp):
            tok = m.group(0)
            if tok not in matched:
                matched.append(tok)
        if matched:
            flagged.append(
                {
                    "key": str(it.get("id") or ""),
                    "speaker": str(it.get("speaker") or ""),
                    "speaker_cn": str(it.get("speaker_cn") or ""),
                    "text": disp[:64],
                    "full_sentence": disp,
                    "matched_terms": matched[:8],
                    "reason": "high_risk_term",
                }
            )
    return flagged


def build_pronunciation_review_reel(
    out_dir: Path,
    items: list[dict[str, Any]],
    wav_map: dict[str, dict[str, Any]],
    sr: int,
    *,
    high_risk_items: list[dict[str, Any]] | None = None,
    asr_anomalies: list[dict[str, Any]] | None = None,
    audio_audit_items: list[dict[str, Any]] | None = None,
    item_bounds: dict[str, tuple[float, float]] | None = None,
    max_reel_sec: float = 75.0,
    gap_sec: float = 0.45,
) -> dict[str, Any]:
    """Concatenate unique risky/flagged utterance WAVs into one short review reel for rapid ear QA."""
    from citeline.shared.review_reel import (
        build_pronunciation_review_reel as _shared_build_pronunciation_review_reel,
    )

    return _shared_build_pronunciation_review_reel(
        out_dir,
        items,
        wav_map,
        sr,
        high_risk_items=high_risk_items,
        asr_anomalies=asr_anomalies,
        audio_audit_items=audio_audit_items,
        item_bounds=item_bounds,
        max_reel_sec=max_reel_sec,
        gap_sec=gap_sec,
        write_empty_index=True,
    )


def classify_dead_air_issue(dropout: dict[str, Any] | None) -> dict[str, Any]:
    """Classify an RMS dropout finding into blocking hard-break vs minor pause hint.

    Hard breaks with ``max_dead_air_sec >= 0.55s`` are marked ``BLOCKING`` (must resynthesize);
    shorter flagged gaps are downgraded to ``MINOR`` hints.
    """
    drop = dropout or {}
    flagged = bool(drop.get("flagged"))
    reason = str(drop.get("reason") or "")
    max_gap = float(drop.get("max_dead_air_sec") or 0.0)
    if max_gap >= DEAD_AIR_BLOCKING_SEC:
        return {
            "severity": "BLOCKING",
            "must_resynth": True,
            "label": "硬断拍（必须重配）",
            "max_dead_air_sec": round(max_gap, 3),
            "reason": reason or f"max_dead_air={max_gap:.2f}s>={DEAD_AIR_BLOCKING_SEC:.2f}s",
        }
    if flagged:
        return {
            "severity": "MINOR",
            "must_resynth": False,
            "label": "轻微停顿提示",
            "max_dead_air_sec": round(max_gap, 3),
            "reason": reason or "RMS 轻微停顿",
        }
    return {
        "severity": "OK",
        "must_resynth": False,
        "label": "正常",
        "max_dead_air_sec": round(max_gap, 3),
        "reason": reason,
    }


def classify_prosody_split(split: dict[str, Any] | None) -> dict[str, Any]:
    """Classify an intra-word prosody split into blocking (must resynth) vs minor hint."""
    sp = split or {}
    gap_sec = float(sp.get("gap_sec") or 0.0)
    if gap_sec >= PROSODY_SPLIT_BLOCKING_GAP_SEC:
        return {
            "severity": "BLOCKING",
            "must_resynth": True,
            "label": "句内劈词（必须重配）",
            "gap_sec": round(gap_sec, 3),
        }
    return {
        "severity": "MINOR",
        "must_resynth": False,
        "label": "轻微词内停顿提示",
        "gap_sec": round(gap_sec, 3),
    }


def _clamp_micro_sfx_gain_db(gain_db: float) -> float:
    return max(MICRO_SFX_MIN_DB, min(MICRO_SFX_MAX_DB, float(gain_db)))


def resolve_micro_sfx_gain_db(
    kind: str,
    base_gain_db: float = MICRO_SFX_DEFAULT_DB,
    *,
    kind_offsets_db: dict[str, float] | None = None,
    kind_gains_db: dict[str, float] | None = None,
    event_gain_db: float | None = None,
) -> float:
    """Resolve effective dB gain for a micro-SFX cue, strictly clamped within [-24.0, -20.0] dB."""
    if event_gain_db is not None:
        return _clamp_micro_sfx_gain_db(float(event_gain_db))
    norm_kind = (kind or "").strip().lower()
    if kind_gains_db and norm_kind in kind_gains_db and kind_gains_db[norm_kind] is not None:
        return _clamp_micro_sfx_gain_db(float(kind_gains_db[norm_kind]))
    offset = 0.0
    if kind_offsets_db and norm_kind in kind_offsets_db and kind_offsets_db[norm_kind] is not None:
        offset = float(kind_offsets_db[norm_kind])
    return _clamp_micro_sfx_gain_db(float(base_gain_db) + offset)


def synthesize_editorial_micro_sfx(
    kind: str,
    *,
    sample_rate: int = 24000,
    gain_db: float = MICRO_SFX_DEFAULT_DB,
) -> np.ndarray:
    """Synthesize a deterministic, restrained editorial micro-SFX cue (-24..-20 dBFS peak).

    Supported ``kind`` values:
    - ``page_turn``: soft airy paper flick for evidence card turns
    - ``highlight``: brief muted marker/underline sweep
    - ``data_pop``: understated short tone tick for data callouts
    - ``chapter_thump``: subtle low-frequency chapter transition pulse
    """
    norm_kind = (kind or "").strip().lower()
    if norm_kind not in MICRO_SFX_KINDS:
        raise ValueError(f"Unsupported micro-SFX kind: {kind!r} (expected one of {MICRO_SFX_KINDS})")

    sr = max(8000, int(sample_rate))
    target_peak = 10.0 ** (_clamp_micro_sfx_gain_db(gain_db) / 20.0)

    if norm_kind == "page_turn":
        from citeline.produce.audio_sfx import synthesize_page_turn_sfx

        wave_arr = synthesize_page_turn_sfx(sample_rate=sr, duration_s=0.28).astype(np.float32)
    elif norm_kind == "highlight":
        dur = 0.16
        n = max(1, int(round(sr * dur)))
        t = np.arange(n, dtype=np.float32) / float(sr)
        p = t / dur
        rng = np.random.default_rng(20261230)
        noise = rng.standard_normal(n).astype(np.float32)
        k_fast = max(3, int(sr / 3600))
        k_slow = max(7, int(sr / 900))
        lp_fast = np.convolve(noise, np.ones(k_fast, dtype=np.float32) / k_fast, mode="same")
        lp_slow = np.convolve(noise, np.ones(k_slow, dtype=np.float32) / k_slow, mode="same")
        env = np.sin(np.pi * np.clip(p, 0.0, 1.0)) ** 1.4
        wave_arr = ((lp_fast - 0.8 * lp_slow) * env).astype(np.float32)
        wave_arr = carve_vocal_presence_band(
            wave_arr,
            sample_rate=sr,
            low_hz=1500.0,
            high_hz=3500.0,
            dip_db=-4.5,
        )
    elif norm_kind == "data_pop":
        dur = 0.09
        n = max(1, int(round(sr * dur)))
        t = np.arange(n, dtype=np.float32) / float(sr)
        freq = 580.0 + 300.0 * np.exp(-t * 28.0)
        phase = 2.0 * np.pi * np.cumsum(freq) / float(sr)
        env = np.exp(-t * 34.0) * np.minimum(1.0, t / 0.005)
        wave_arr = (np.sin(phase) * env).astype(np.float32)
    else:  # chapter_thump
        dur = 0.30
        n = max(1, int(round(sr * dur)))
        t = np.arange(n, dtype=np.float32) / float(sr)
        freq = 115.0 * np.exp(-t * 3.8) + 52.0
        phase = 2.0 * np.pi * np.cumsum(freq) / float(sr)
        env = np.exp(-t * 9.0) * np.minimum(1.0, t / 0.015)
        wave_arr = (np.sin(phase) * env).astype(np.float32)

    peak = float(np.max(np.abs(wave_arr))) if wave_arr.size else 0.0
    if peak > 1e-6:
        wave_arr = wave_arr / peak * target_peak
    return np.clip(wave_arr, -target_peak, target_peak).astype(np.float32)


def apply_editorial_micro_sfx(
    audio: np.ndarray,
    sr: int,
    events: list[dict[str, Any]] | None,
    *,
    enabled: bool = True,
    gain_db: float = MICRO_SFX_DEFAULT_DB,
    enabled_kinds: dict[str, bool] | None = None,
    kind_offsets_db: dict[str, float] | None = None,
    kind_gains_db: dict[str, float] | None = None,
    min_spacing_sec: float = 0.0,
    chapter_min_gap_sec: float = 0.0,
) -> tuple[np.ndarray, int]:
    """Mix restrained micro-SFX cues (default ON, explicit ``enabled=False`` disables) onto a voiceover track (zero body BGM).

    Each event dict expects ``{"time_sec": float, "kind": str}``. Returns ``(mixed_audio, applied_count)``.
    When ``enabled=False``, returns the input array unchanged with ``applied_count=0``.
    Optional ``min_spacing_sec`` enforces density cooldown between consecutive non-chapter cues
    (``chapter_thump`` is exempt from non-chapter cooldown and obeys ``chapter_min_gap_sec`` instead).
    Optional ``kind_offsets_db`` / ``kind_gains_db`` apply per-kind dB tuning, strictly clamped within
    ``[-24.0, -20.0]`` dB.
    """
    out = np.asarray(audio, dtype=np.float32)
    if out.ndim > 1:
        if out.ndim == 2 and out.shape[1] <= 8:
            out = out.mean(axis=1)
        elif out.ndim == 2 and out.shape[0] <= 8:
            out = out.mean(axis=0)
        else:
            raise ValueError(f"apply_editorial_micro_sfx expects 1D mono audio, got shape {out.shape}")
    if not enabled or not events or out.size == 0:
        return out, 0

    valid_events: list[tuple[float, int, dict[str, Any]]] = []
    for idx, ev in enumerate(events):
        if not isinstance(ev, dict):
            continue
        try:
            t_sec = max(0.0, float(ev.get("time_sec", 0.0)))
        except (TypeError, ValueError):
            continue
        valid_events.append((t_sec, idx, ev))
    if min_spacing_sec > 0.0 or chapter_min_gap_sec > 0.0:
        valid_events.sort(key=lambda item: (item[0], item[1]))

    mixed = out.copy()
    applied = 0
    cache: dict[str, np.ndarray] = {}
    last_non_chapter_t = -1e9
    last_any_t = -1e9
    eff_spacing = max(0.0, float(min_spacing_sec))
    eff_chapter_gap = max(0.0, float(chapter_min_gap_sec))

    for t_sec, _idx, ev in valid_events:
        kind = str(ev.get("kind") or "").strip().lower()
        if kind not in MICRO_SFX_KINDS:
            continue
        if enabled_kinds is not None and not enabled_kinds.get(kind, True):
            continue
        if kind == "chapter_thump":
            if eff_chapter_gap > 0.0 and (t_sec - last_any_t) < eff_chapter_gap:
                continue
        else:
            if eff_spacing > 0.0 and (t_sec - last_non_chapter_t) < eff_spacing:
                continue
        start = int(round(t_sec * sr))
        if start >= mixed.size:
            continue
        raw_ev_gain = float(ev["gain_db"]) if ev.get("gain_db") is not None else None
        ev_db = resolve_micro_sfx_gain_db(
            kind,
            gain_db,
            kind_offsets_db=kind_offsets_db,
            kind_gains_db=kind_gains_db,
            event_gain_db=raw_ev_gain,
        )
        cache_key = f"{kind}:{ev_db:.2f}"
        cue = cache.get(cache_key)
        if cue is None:
            cue = synthesize_editorial_micro_sfx(kind, sample_rate=sr, gain_db=ev_db)
            cache[cache_key] = cue
        end = min(mixed.size, start + cue.size)
        if end > start:
            mixed[start:end] += cue[: end - start]
            applied += 1
            last_any_t = t_sec
            if kind != "chapter_thump":
                last_non_chapter_t = t_sec

    # Soft-limit peaks above knee with C1-continuous tanh curve (zero distortion below knee, no hard clipping)
    knee = 0.90
    peak = float(np.max(np.abs(mixed))) if mixed.size else 0.0
    if peak > knee:
        headroom = 1.0 - knee
        excess = np.maximum(0.0, np.abs(mixed) - knee)
        limited = np.sign(mixed) * (knee + headroom * np.tanh(excess / headroom))
        mixed = np.where(np.abs(mixed) > knee, limited, mixed)
    return mixed.astype(np.float32), applied


_DATA_CARD_HINT_RE = re.compile(r"(chart|data|bar|stat|num|table|图表|数据|统计|账)", re.IGNORECASE)


def derive_micro_sfx_events(
    items: list[dict[str, Any]],
    item_starts: list[float],
    *,
    lead_sec: float = 0.12,
    min_gap_sec: float = 1.5,
    min_spacing_sec: float | None = None,
    chapter_exempt: bool = True,
    chapter_min_gap_sec: float | None = None,
) -> list[dict[str, Any]]:
    """Derive deterministic, restrained micro-SFX cue points from chapter / card anchors.

    - chapter label change -> ``chapter_thump`` (takes priority when a card also switches)
    - card switch -> ``highlight`` (focus card), ``data_pop`` (data/chart-like id) or ``page_turn``
    Cues sit ``lead_sec`` before the first word of the anchored sentence.
    Non-chapter cues obey ``max(min_gap_sec, min_spacing_sec)`` cooldown from the previous
    non-chapter cue (and ``min_gap_sec`` from any cue). When ``chapter_exempt=True``,
    ``chapter_thump`` only obeys ``chapter_min_gap_sec`` (default ``min_gap_sec``).
    """
    events: list[dict[str, Any]] = []
    prev_chapter = ""
    prev_card = ""
    last_t = -1e9
    last_non_chapter_t = -1e9
    eff_non_chapter_spacing = (
        float(min_gap_sec)
        if min_spacing_sec is None
        else max(float(min_gap_sec), float(min_spacing_sec))
    )
    eff_chapter_gap = float(min_gap_sec) if chapter_min_gap_sec is None else max(0.0, float(chapter_min_gap_sec))
    for it, start in zip(items, item_starts):
        chapter = str(it.get("chapter_label") or "")
        card = str(it.get("card_id") or "")
        kind = ""
        anchor = ""
        ref = ""
        if chapter and chapter != prev_chapter:
            kind, anchor, ref = "chapter_thump", "chapter", chapter
        elif card and card != prev_card:
            anchor, ref = "card", card
            if it.get("card_focus") is True:
                kind = "highlight"
            elif _DATA_CARD_HINT_RE.search(card):
                kind = "data_pop"
            else:
                kind = "page_turn"
        prev_chapter = chapter or prev_chapter
        prev_card = card or prev_card
        if not kind:
            continue
        t_cue = max(0.0, float(start) - lead_sec)
        if kind == "chapter_thump" and chapter_exempt:
            if t_cue - last_t < eff_chapter_gap:
                continue
        else:
            if t_cue - last_t < float(min_gap_sec):
                continue
            if kind != "chapter_thump" and (t_cue - last_non_chapter_t) < eff_non_chapter_spacing:
                continue
        events.append({"time_sec": round(t_cue, 3), "kind": kind, "anchor": anchor, "ref": ref})
        last_t = t_cue
        if kind != "chapter_thump":
            last_non_chapter_t = t_cue
    return events


def resolve_item_pause_sec(
    item: dict[str, Any],
    next_item: dict[str, Any] | None,
    aud_cfg: dict[str, Any],
) -> tuple[float, str]:
    """Resolve the inter-item broadcast pause duration (seconds) and its tier label.

    Hierarchy (without per-paragraph ``atempo`` modulation):
    1. Explicit ``pause_after_sec_override``
    2. Track outro tail (``0.60s``)
    3. Chapter boundary (``chapter_label`` change) -> ``pause_chapter_sec`` (default ``0.95s``)
    4. Rhetorical beat (``pause_role == "rhetorical_beat"`` or ``rhetorical_beat=True``)
    5. Speaker switch -> ``pause_speaker_switch_sec``
    6. Paragraph break -> ``pause_paragraph_sec``
    7. Sentence end vs intra-sentence comma pause
    """
    if item.get("pause_after_sec_override") is not None:
        return max(0.0, float(item["pause_after_sec_override"])), "override"

    display = str(item.get("display") or "")
    ends_sentence = bool(display and display[-1] in "。！？”’")
    base_pause = (
        float(aud_cfg.get("pause_sentence_sec", 0.28))
        if ends_sentence
        else float(aud_cfg.get("pause_intra_sentence_sec", 0.11))
    )
    tier = "sentence" if ends_sentence else "intra_sentence"

    if next_item is None:
        return 0.60, "outro"

    cur_ch = str(item.get("chapter_label") or "").strip()
    nxt_ch = str(next_item.get("chapter_label") or "").strip()
    if cur_ch and nxt_ch and nxt_ch != cur_ch:
        return max(0.0, float(aud_cfg.get("pause_chapter_sec", 0.95))), "chapter"

    is_rhetorical_beat = (
        str(item.get("pause_role") or "").strip().lower() == "rhetorical_beat"
        or bool(item.get("rhetorical_beat"))
    )
    if next_item.get("turn_idx") != item.get("turn_idx"):
        pause = float(aud_cfg.get("pause_speaker_switch_sec", 0.42))
        tier = "speaker_switch"
    elif next_item.get("para_idx") != item.get("para_idx"):
        pause = float(aud_cfg.get("pause_paragraph_sec", 0.36))
        tier = "paragraph"
    else:
        pause = base_pause

    if is_rhetorical_beat:
        beat_sec = max(0.0, float(aud_cfg.get("pause_rhetorical_beat_sec", 0.60)))
        if beat_sec >= pause:
            return beat_sec, "rhetorical_beat"
    return pause, tier


def _prosody_group_scores(align_stats: dict[str, Any] | None) -> dict[str, float]:
    """Sum of blocking prosody-split gaps per ``tts_group`` (only groups that must be re-synthesized)."""
    scores: dict[str, float] = {}
    for sp in (align_stats or {}).get("prosody_splits") or []:
        if not isinstance(sp, dict):
            continue
        if classify_prosody_split(sp)["must_resynth"]:
            gid = str(sp.get("tts_group") or "")
            if gid:
                scores[gid] = scores.get(gid, 0.0) + float(sp.get("gap_sec") or 0.0)
    return scores


def _build_selfheal_summary(
    items: list[dict[str, Any]],
    wav_map: dict[str, dict[str, Any]],
    max_resynth_retries: int,
) -> dict[str, Any]:
    rows: list[dict[str, Any]] = []
    tail_cutoff_retry_count = 0
    for it in items:
        sh = (wav_map.get(it["id"]) or {}).get("selfheal")
        if not isinstance(sh, dict) or int(sh.get("retry_count") or 0) <= 0:
            continue
        attempts = copy.deepcopy(sh.get("attempts") or [])
        if any(bool(a.get("tail_cutoff_flagged")) for a in attempts if int(a.get("attempt") or 0) == 0):
            tail_cutoff_retry_count += sum(
                1 for a in attempts if int(a.get("attempt") or 0) > 0 and str(a.get("phase") or "") == "synth"
            )
        rows.append(
            {
                "id": it["id"],
                "speaker": it.get("speaker"),
                "auto_retried": bool(sh.get("auto_retried")),
                "retry_count": int(sh.get("retry_count") or 0),
                "selected_attempt": int(sh.get("selected_attempt") or 0),
                "selected_seed": sh.get("selected_seed"),
                "exhausted": bool(sh.get("exhausted")),
                "attempts": attempts,
            }
        )
    return {
        "enabled": int(max_resynth_retries) > 0,
        "max_resynth_retries": int(max_resynth_retries),
        "auto_retried": bool(rows),
        "retry_count": sum(r["retry_count"] for r in rows),
        "tail_cutoff_retry_count": tail_cutoff_retry_count,
        "retried_item_count": len(rows),
        "exhausted_count": sum(1 for r in rows if r["exhausted"]),
        "items": rows,
    }


def _assemble_tts_track(
    *,
    items: list[dict[str, Any]],
    wav_map: dict[str, dict[str, Any]],
    out_dir: Path,
    vo_full_path: Path,
    aud_cfg: dict[str, Any],
    max_clause_len: int,
    enable_asr_audit: bool,
    asr_auditor: Any,
    asr_model_size: str,
    sfx_enabled: bool,
    sfx_gain_db: float,
    sfx_kinds_cfg: dict[str, bool] | None,
    sfx_min_spacing_sec: float = MICRO_SFX_DEFAULT_COOLDOWN_SEC,
    sfx_kind_offsets_db: dict[str, float] | None = None,
    sfx_kind_gains_db: dict[str, float] | None = None,
    explicit_sfx_events: list[dict[str, Any]] | None,
    max_resynth_retries: int,
) -> dict[str, Any]:
    """Stitch the per-chunk takes in ``wav_map`` into ``vo_full.wav`` and (re)write ``audio_audit.json``.

    Idempotent: can be re-run after a take in ``wav_map`` has been swapped by the self-heal loop.
    """
    from citeline.produce.audio_audit import detect_audio_dropout

    sr = next(iter(wav_map.values()))["sr"]
    stitched: list[np.ndarray] = []
    intro_pad = float(aud_cfg["intro_pad_sec"])
    cursor = 0.0
    if intro_pad > 0:
        stitched.append(np.zeros(int(sr * intro_pad), dtype=np.float32))
        cursor += intro_pad

    audio_audit_items: list[dict[str, Any]] = []
    asr_anomalies: list[dict[str, Any]] = []
    manifest_sentences: list[dict[str, Any]] = []
    item_starts: list[float] = []
    for idx, it in enumerate(items):
        seg = wav_map[it["id"]]["wave"]
        dur = len(seg) / sr
        a = round(cursor, 3)
        b = round(cursor + dur, 3)
        item_starts.append(a)
        stitched.append(seg)
        cursor += dur

        try:
            pcm_bytes = _float_wave_to_pcm16(seg)
            drop = detect_audio_dropout(
                (1, 2, sr, pcm_bytes),
                it["pron"],
                engine=str(wav_map[it["id"]].get("engine") or "omnivoice"),
            )
        except Exception as exc:
            logger.warning("detect_audio_dropout failed for %s: %s", it.get("id"), exc)
            drop = {"flagged": False, "reason": ""}
        n_chars = count_spoken_chars(it["pron"])
        cps = round(n_chars / max(0.05, dur), 2)
        cps_bad = n_chars >= 10 and (
            cps < float(aud_cfg.get("min_cps_guard", 2.1))
            or cps > float(aud_cfg.get("max_cps_guard", 8.5))
        )
        asr_res: dict[str, Any] | None = None
        if enable_asr_audit or asr_auditor is not None:
            try:
                wav_path = wav_map[it["id"]].get("path")
                if wav_path is None:
                    tmp_wav = out_dir / "_asr_tmp.wav"
                    write_wav_mono(tmp_wav, sr, seg)
                    cand_wav = tmp_wav
                else:
                    cand_wav = Path(wav_path)
                if asr_auditor is not None:
                    asr_res = asr_auditor(cand_wav, it["pron"])
                else:
                    from citeline.produce.audio_audit import audit_utterance_asr_pinyin

                    asr_res = audit_utterance_asr_pinyin(cand_wav, it["pron"], model_size=asr_model_size)
                if asr_res and asr_res.get("flagged"):
                    asr_anomalies.append(
                        {
                            "key": it["id"],
                            "speaker": it["speaker"],
                            "speaker_cn": it["speaker_cn"],
                            "text": it["display"][:60],
                            "full_sentence": it["display"],
                            "a": a,
                            "b": b,
                            "asr": asr_res,
                        }
                    )
            except Exception:
                asr_res = None
        if drop.get("flagged") or cps_bad:
            drop_cls = classify_dead_air_issue(drop)
            sh = wav_map[it["id"]].get("selfheal") or {}
            entry_item: dict[str, Any] = {
                "key": it["id"],
                "speaker": it["speaker"],
                "speaker_cn": it["speaker_cn"],
                "text": it["display"][:60],
                "full_sentence": it["display"],
                "cps": cps,
                "dropout": drop,
                "severity": drop_cls["severity"] if drop_cls["severity"] == "BLOCKING" else ("WARN" if cps_bad else drop_cls["severity"]),
                "must_resynth": bool(drop_cls["must_resynth"]),
                "auto_retried": bool(sh.get("auto_retried")),
                "retry_count": int(sh.get("retry_count") or 0),
                "selected_attempt": int(sh.get("selected_attempt") or 0),
                "selected_seed": sh.get("selected_seed"),
                "a": a,
                "b": b,
            }
            if asr_res is not None:
                entry_item["asr"] = asr_res
            audio_audit_items.append(entry_item)

        nxt_item = items[idx + 1] if idx + 1 < len(items) else None
        pause, _pause_tier = resolve_item_pause_sec(it, nxt_item, aud_cfg)
        stitched.append(np.zeros(int(sr * pause), dtype=np.float32))
        cursor += pause

        clauses = split_semantic_clauses(it["display"], max_len=max_clause_len)
        weights = [max(1.0, len(c) + 0.6 * c.count("，")) for c in clauses]
        w_sum = sum(weights)
        c_cur = a
        for c_idx, (cl_txt, w) in enumerate(zip(clauses, weights)):
            c_dur = dur * (w / w_sum)
            c_end = b if c_idx == len(clauses) - 1 else round(c_cur + c_dur, 3)
            manifest_sentences.append(
                {
                    "id": f"{it['id']}_{c_idx + 1}",
                    "tts_group": it["id"],
                    "turn_idx": it["turn_idx"],
                    "speaker": it["speaker"],
                    "speaker_cn": it["speaker_cn"],
                    "text": cl_txt,
                    "full_sentence": it["display"],
                    "citations": it["citations"],
                    "a": round(c_cur, 3),
                    "b": round(c_end, 3),
                }
            )
            c_cur = c_end

    full_audio = np.concatenate(stitched)
    sfx_info: dict[str, Any] = {
        "enabled": bool(sfx_enabled),
        "source": "disabled",
        "applied_count": 0,
        "event_count": 0,
        "event_kinds": {},
    }
    if sfx_enabled:
        if explicit_sfx_events is not None:
            sfx_events = list(explicit_sfx_events)
            sfx_info["source"] = "explicit"
        else:
            sfx_events = derive_micro_sfx_events(
                items,
                item_starts,
                min_spacing_sec=sfx_min_spacing_sec,
            )
            sfx_info["source"] = "auto_anchors"
        kinds: dict[str, int] = {}
        for ev in sfx_events:
            k = str((ev or {}).get("kind") or "") if isinstance(ev, dict) else ""
            if k:
                kinds[k] = kinds.get(k, 0) + 1
        sfx_info["event_count"] = len(sfx_events)
        sfx_info["event_kinds"] = kinds
        if sfx_events:
            full_audio, sfx_info["applied_count"] = apply_editorial_micro_sfx(
                full_audio,
                sr,
                sfx_events,
                enabled=True,
                gain_db=sfx_gain_db,
                enabled_kinds=sfx_kinds_cfg,
                kind_offsets_db=sfx_kind_offsets_db,
                kind_gains_db=sfx_kind_gains_db,
                min_spacing_sec=sfx_min_spacing_sec,
            )
    room_tone_enabled = bool(aud_cfg.get("room_tone_enabled", True))
    room_tone_dbfs = float(aud_cfg.get("room_tone_dbfs", ROOM_TONE_DEFAULT_DBFS))
    if room_tone_enabled:
        full_audio = apply_room_tone_floor(full_audio, sr, level_dbfs=room_tone_dbfs)
    write_wav_mono(vo_full_path, sr, full_audio)
    # Apply 2-pass linear EBU R128 loudness normalization so vo_full.wav and final MP4 match -16 LUFS
    lra_health: dict[str, Any] = evaluate_lra_health(None, mode="commentary")
    try:
        from citeline.produce.audio_sfx import measure_ebur128_loudness, normalize_wav_loudness

        norm_out = normalize_wav_loudness(
            vo_full_path,
            vo_full_path,
            target_lufs=-16.0,
            true_peak=-1.5,
            lra=DEFAULT_LOUDNORM_LRA_COMMENTARY,
        )
        if norm_out.is_file():
            sr, full_audio = read_wav_mono(vo_full_path)
            measured = measure_ebur128_loudness(vo_full_path, target_lufs=-16.0, mode="commentary")
            if isinstance(measured, dict) and isinstance(measured.get("lra_health"), dict):
                lra_health = measured["lra_health"]
    except Exception as exc:
        logger.warning("EBU R128 loudness normalization failed for %s: %s", vo_full_path, exc)
    audit_path = out_dir / "audio_audit.json"
    try:
        blocking_dead_air_cnt = sum(
            1 for x in audio_audit_items if bool(x.get("must_resynth")) or float((x.get("dropout") or {}).get("max_dead_air_sec") or 0.0) >= DEAD_AIR_BLOCKING_SEC
        )
        summary = _build_selfheal_summary(items, wav_map, max_resynth_retries)
        audit_path.write_text(
            json.dumps(
                {
                    "flagged_count": len(audio_audit_items),
                    "blocking_count": blocking_dead_air_cnt,
                    "blocking_dead_air_count": blocking_dead_air_cnt,
                    "blocking_prosody_count": 0,
                    "asr_flagged_count": len(asr_anomalies),
                    "auto_retried": summary["auto_retried"],
                    "retry_count": summary["retry_count"],
                    "tail_cutoff_retry_count": summary["tail_cutoff_retry_count"],
                    "tail_cutoff_flagged_count": sum(
                        1
                        for it in items
                        if bool((wav_map.get(it["id"]) or {}).get("is_tail_cliff"))
                    ),
                    "max_resynth_retries": summary["max_resynth_retries"],
                    "selfheal_items": summary["items"],
                    "items": audio_audit_items,
                    "asr_anomalies": asr_anomalies,
                    "prosody_splits": [],
                    "room_tone": {
                        "enabled": room_tone_enabled,
                        "level_dbfs": room_tone_dbfs,
                    },
                    "pause_hierarchy": {
                        "chapter_sec": float(aud_cfg.get("pause_chapter_sec", 0.95)),
                        "rhetorical_beat_sec": float(aud_cfg.get("pause_rhetorical_beat_sec", 0.60)),
                        "speaker_switch_sec": float(aud_cfg.get("pause_speaker_switch_sec", 0.42)),
                        "paragraph_sec": float(aud_cfg.get("pause_paragraph_sec", 0.36)),
                    },
                    "lra_health": lra_health,
                },
                ensure_ascii=False,
                indent=2,
            ),
            encoding="utf-8",
        )
    except Exception as exc:
        logger.warning("Failed to write audio_audit.json to %s: %s", audit_path, exc)

    return {
        "sr": sr,
        "full_audio": full_audio,
        "manifest_sentences": manifest_sentences,
        "audio_audit_items": audio_audit_items,
        "asr_anomalies": asr_anomalies,
        "sfx_info": sfx_info,
    }


def produce_commentary_audio(
    script_md: Path,
    out_dir: Path,
    *,
    profile_path: Path | None = None,
    pron_dict_path: Path | None = None,
    overrides_path: Path | None = None,
    omnivoice_python: str | None = None,
    omnivoice_tts: str | None = None,
    topic: str = "",
    preview_sec: float = 60.0,
    run_whisper: bool = True,
    align_backend: str | None = None,
    external_audio_path: Path | None = None,
    skip_approval_check: bool = False,
    enable_asr_audit: bool = False,
    asr_auditor: Any = None,
    asr_model_size: str = "base",
    micro_sfx_events: list[dict[str, Any]] | None = None,
    micro_sfx_enabled: bool | None = None,
    max_resynth_retries: int | None = None,
) -> dict[str, Any]:
    """Run end-to-end dual-host commentary TTS (or human-audio relay), RMS normalization,
    stitching, forced/Whisper alignment, and strict single-line subtitle manifest rebuild.

    Self-heal: chunks with a hard dead-air break (>= 0.55s) or a blocking intra-word prosody split
    (gap >= 0.20s) are automatically re-synthesized with a different seed (at most
    ``max_resynth_retries`` per chunk, default 2); the least severe take is kept and the outcome is
    recorded as ``auto_retried`` / ``retry_count`` in ``audio_audit.json`` and ``vo_manifest.json``.

    Micro-SFX: restrained editorial cues at chapter/card anchors are ON by default (-24..-20 dB,
    zero BGM); pass ``micro_sfx_enabled=False`` (or profile ``micro_sfx_enabled: false``) to disable.
    """
    from .overrides import apply_sentence_overrides, has_active_overrides, load_overrides

    require_approval(script_md.parent, stage="script", script_path=script_md, skip_check=skip_approval_check)
    profile = load_commentary_profile(profile_path)
    left_cfg = profile["hosts"]["left"]
    right_cfg = profile["hosts"]["right"]
    aud_cfg = profile["audio"]
    sub_cfg = profile["subtitles"]
    max_resynth = max(
        0,
        int(
            max_resynth_retries
            if max_resynth_retries is not None
            else aud_cfg.get("max_resynth_retries", DEFAULT_MAX_RESYNTH_RETRIES)
        ),
    )
    sfx_enabled = (
        bool(micro_sfx_enabled)
        if micro_sfx_enabled is not None
        else bool(aud_cfg.get("micro_sfx_enabled", True))
    )
    sfx_gain_db = _clamp_micro_sfx_gain_db(float(aud_cfg.get("micro_sfx_gain_db", MICRO_SFX_DEFAULT_DB)))
    sfx_min_spacing_sec = max(0.0, float(aud_cfg.get("micro_sfx_min_spacing_sec", MICRO_SFX_DEFAULT_COOLDOWN_SEC)))
    sfx_kind_offsets_db = (
        dict(aud_cfg["micro_sfx_kind_offsets_db"])
        if isinstance(aud_cfg.get("micro_sfx_kind_offsets_db"), dict)
        else dict(MICRO_SFX_DEFAULT_KIND_OFFSETS_DB)
    )
    sfx_kind_gains_db = (
        dict(aud_cfg["micro_sfx_kind_gains_db"])
        if isinstance(aud_cfg.get("micro_sfx_kind_gains_db"), dict)
        else None
    )
    sfx_kinds_cfg = aud_cfg.get("micro_sfx_events") if isinstance(aud_cfg.get("micro_sfx_events"), dict) else None
    lead_sec = float(aud_cfg["whisper_onset_lead_sec"])
    sfx_info: dict[str, Any] = {
        "enabled": False,
        "source": "external_audio",
        "applied_count": 0,
        "event_count": 0,
        "event_kinds": {},
    }
    prealigned: tuple[list[dict[str, Any]], dict[str, Any]] | None = None
    wav_map: dict[str, dict[str, Any]] = {}

    overrides = load_overrides(overrides_path)
    overrides_applied = has_active_overrides(overrides)

    extra_pron = load_merged_pronunciation_dict(pron_dict_path)
    items = parse_dual_host_script(
        script_md,
        left_name=str(left_cfg["name"]),
        right_name=str(right_cfg["name"]),
        left_id=str(left_cfg["id"]),
        right_id=str(right_cfg["id"]),
        max_tts_len=int(aud_cfg["max_tts_chunk_len"]),
        extra_replacements=extra_pron,
    )
    if not items:
        raise ValueError(f"No dual-host turns found in {script_md}")
    if overrides_applied:
        items = apply_sentence_overrides(items, overrides)

    out_dir.mkdir(parents=True, exist_ok=True)
    max_clause_len = int(sub_cfg["max_clause_len"])
    vo_full_path = out_dir / "vo_full.wav"
    qa_anomalies: list[dict[str, Any]] = []
    manifest_sentences: list[dict[str, Any]] = []

    if external_audio_path is not None:
        # Human-recorded voice relay: skip TTS and distribute initial slots by character weight before alignment
        sr, full_audio = _load_external_audio_mono(
            external_audio_path,
            vo_full_path,
            peak_ceiling_db=float(aud_cfg["peak_ceiling_db"]),
        )
        total_dur = max(0.2, len(full_audio) / sr)
        item_weights = [max(1.0, len(it["display"]) + 0.6 * it["display"].count("，")) for it in items]
        tot_w = sum(item_weights)
        cursor = 0.0
        for idx, (it, iw) in enumerate(zip(items, item_weights)):
            dur = (total_dur - cursor) if idx == len(items) - 1 else total_dur * (iw / tot_w)
            a = round(cursor, 3)
            b = round(cursor + dur, 3)
            cursor += dur
            clauses = split_semantic_clauses(it["display"], max_len=max_clause_len)
            weights = [max(1.0, len(c) + 0.6 * c.count("，")) for c in clauses]
            w_sum = sum(weights)
            c_cur = a
            for c_idx, (cl_txt, w) in enumerate(zip(clauses, weights)):
                c_dur = dur * (w / w_sum)
                c_end = b if c_idx == len(clauses) - 1 else round(c_cur + c_dur, 3)
                manifest_sentences.append(
                    {
                        "id": f"{it['id']}_{c_idx + 1}",
                        "tts_group": it["id"],
                        "turn_idx": it["turn_idx"],
                        "speaker": it["speaker"],
                        "speaker_cn": it["speaker_cn"],
                        "text": cl_txt,
                        "full_sentence": it["display"],
                        "citations": it["citations"],
                        "a": round(c_cur, 3),
                        "b": round(c_end, 3),
                    }
                )
                c_cur = c_end
    else:
        host_engines = {
            str(c.get("tts_engine") or "omnivoice").strip().lower()
            for c in (left_cfg, right_cfg)
        }
        needs_omnivoice = any(eng in ("", "omnivoice") for eng in host_engines)
        if needs_omnivoice:
            py_exe, tts_script = _resolve_omnivoice_paths(omnivoice_python, omnivoice_tts)
        else:
            py_exe, tts_script = "", ""
        cache_dir = out_dir / "tts_cache"
        cache_dir.mkdir(parents=True, exist_ok=True)

        host_cfgs = {str(left_cfg["id"]): left_cfg, str(right_cfg["id"]): right_cfg}
        by_spk: dict[str, list[dict[str, Any]]] = {str(left_cfg["id"]): [], str(right_cfg["id"]): []}
        for it in items:
            by_spk[it["speaker"]].append(it)

        for spk, spk_items in by_spk.items():
            if not spk_items:
                continue
            spk_map, spk_anoms = _synth_speaker_batch(
                spk,
                spk_items,
                host_cfg=host_cfgs[spk],
                audio_dir=out_dir,
                cache_dir=cache_dir,
                omnivoice_python=py_exe,
                omnivoice_tts=tts_script,
                peak_ceiling_db=float(aud_cfg["peak_ceiling_db"]),
                trim_silence_db=float(aud_cfg.get("trim_silence_db", -40.0)),
                trim_pad_ms=float(aud_cfg.get("trim_pad_ms", 22.0)),
                edge_fade_ms=float(aud_cfg.get("edge_fade_ms", 12.0)),
                min_cps_guard=float(aud_cfg.get("min_cps_guard", 2.1)),
                max_cps_guard=float(aud_cfg.get("max_cps_guard", 8.5)),
                allow_retry=max_resynth > 0,
                max_retries=max_resynth,
                dead_air_retry_sec=DEAD_AIR_BLOCKING_SEC,
            )
            wav_map.update(spk_map)
            qa_anomalies.extend(spk_anoms)

        item_by_id = {it["id"]: it for it in items}

        def _assemble() -> dict[str, Any]:
            return _assemble_tts_track(
                items=items,
                wav_map=wav_map,
                out_dir=out_dir,
                vo_full_path=vo_full_path,
                aud_cfg=aud_cfg,
                max_clause_len=max_clause_len,
                enable_asr_audit=enable_asr_audit,
                asr_auditor=asr_auditor,
                asr_model_size=asr_model_size,
                sfx_enabled=sfx_enabled,
                sfx_gain_db=sfx_gain_db,
                sfx_kinds_cfg=sfx_kinds_cfg,
                sfx_min_spacing_sec=sfx_min_spacing_sec,
                sfx_kind_offsets_db=sfx_kind_offsets_db,
                sfx_kind_gains_db=sfx_kind_gains_db,
                explicit_sfx_events=micro_sfx_events,
                max_resynth_retries=max_resynth,
            )

        def _align_sentences(sents: list[dict[str, Any]], dur_sec: float, sr_val: int) -> tuple[list[dict[str, Any]], dict[str, Any]]:
            tmp_manifest = {
                "topic": topic or script_md.stem,
                "sample_rate": sr_val,
                "duration_sec": round(dur_sec, 3),
                "sentences": copy.deepcopy(sents),
            }
            try:
                from citeline.produce.subtitle_align import align_manifest_subtitles

                eff_backend = align_backend or str(aud_cfg.get("align_backend") or "auto")
                aligned_m, stats = align_manifest_subtitles(
                    tmp_manifest,
                    vo_full_path,
                    backend=eff_backend,
                    model_size=str(aud_cfg["whisper_model_size"]),
                    device="auto",
                    lead_sec=lead_sec,
                )
                return list(aligned_m["sentences"]), stats
            except Exception as exc:
                return copy.deepcopy(sents), {"aligned": False, "reason": str(exc)}

        track = _assemble()

        # Phase 2 self-heal: blocking intra-word prosody splits (gap >= 0.20s) are only visible after
        # forced alignment. Re-synthesize the offending chunk with a new seed, re-stitch, re-align and
        # keep the take only if its blocking split gap strictly shrank (otherwise revert).
        if run_whisper and max_resynth > 0:
            al_sents, al_stats = _align_sentences(
                track["manifest_sentences"], len(track["full_audio"]) / track["sr"], track["sr"]
            )
            scores = _prosody_group_scores(al_stats)
            heal_failed = False
            for _round in range(max_resynth):
                if not al_stats.get("aligned") or not scores:
                    break
                groups: dict[tuple[str, int], list[str]] = {}
                for gid in scores:
                    if gid not in wav_map or gid not in item_by_id:
                        continue
                    sh = wav_map[gid].setdefault(
                        "selfheal", _new_selfheal_record(int(host_cfgs[item_by_id[gid]["speaker"]].get("seed", 42)), max_resynth)
                    )
                    if int(sh.get("retry_count") or 0) >= max_resynth:
                        sh["exhausted"] = True
                        continue
                    spk = item_by_id[gid]["speaker"]
                    attempt = int(sh.get("retry_count") or 0) + 1
                    seed = _resynth_seed(int(host_cfgs[spk].get("seed", 42)), attempt)
                    groups.setdefault((spk, seed), []).append(gid)
                if not groups:
                    break

                prev_recs: dict[str, dict[str, Any]] = {}
                swapped: dict[str, tuple[int, int, dict[str, Any]]] = {}
                for (spk, seed), gids in groups.items():
                    retry_cfg = dict(host_cfgs[spk])
                    retry_cfg["seed"] = seed
                    sub_cache = cache_dir / f"_prosody_retry_s{seed}"
                    sub_cache.mkdir(parents=True, exist_ok=True)
                    seed_effective = str(retry_cfg.get("tts_engine") or "").strip().lower() == "qwen3_tts"
                    attempts_by_gid = {g: int(wav_map[g]["selfheal"]["retry_count"]) + 1 for g in gids}
                    cand_map, _ = _synth_speaker_batch(
                        spk,
                        [
                            _vary_pron_for_retry(item_by_id[g], attempts_by_gid[g], seed_is_effective=seed_effective)
                            for g in gids
                        ],
                        host_cfg=retry_cfg,
                        audio_dir=out_dir,
                        cache_dir=sub_cache,
                        omnivoice_python=py_exe,
                        omnivoice_tts=tts_script,
                        peak_ceiling_db=float(aud_cfg["peak_ceiling_db"]),
                        trim_silence_db=float(aud_cfg.get("trim_silence_db", -40.0)),
                        trim_pad_ms=float(aud_cfg.get("trim_pad_ms", 22.0)),
                        edge_fade_ms=float(aud_cfg.get("edge_fade_ms", 12.0)),
                        min_cps_guard=float(aud_cfg.get("min_cps_guard", 2.1)),
                        max_cps_guard=float(aud_cfg.get("max_cps_guard", 8.5)),
                        batch_tag=f"prosody_retry_s{seed}",
                        allow_retry=False,
                        max_retries=0,
                        dead_air_retry_sec=DEAD_AIR_BLOCKING_SEC,
                    )
                    for gid in gids:
                        sh = wav_map[gid]["selfheal"]
                        attempt = attempts_by_gid[gid]
                        cand = cand_map.get(gid)
                        entry: dict[str, Any] = {
                            "attempt": attempt,
                            "seed": seed,
                            "phase": "prosody",
                            "prosody_gap_before": round(scores.get(gid, 0.0), 3),
                            "selected": False,
                        }
                        sh["auto_retried"] = True
                        sh["retry_count"] = attempt
                        sh["attempts"].append(entry)
                        if cand is None:
                            entry["rejected_reason"] = "synth_failed"
                            continue
                        pron = item_by_id[gid]["pron"]
                        cur_key = _resynth_score(wav_map[gid], pron, dead_air_sec=DEAD_AIR_BLOCKING_SEC)
                        cand_key = _resynth_score(cand, pron, dead_air_sec=DEAD_AIR_BLOCKING_SEC)
                        entry["max_dead_air_sec"] = round(float(cand.get("max_dead_air_sec") or 0.0), 3)
                        if cand_key[:2] > cur_key[:2]:
                            entry["rejected_reason"] = "dead_air_worse"
                            continue
                        prev_recs[gid] = wav_map[gid]
                        cand["selfheal"] = sh
                        cand["seed"] = seed
                        cand["attempt"] = attempt
                        wav_map[gid] = cand
                        swapped[gid] = (seed, attempt, entry)

                if not swapped:
                    continue

                track = _assemble()
                al_sents, al_stats = _align_sentences(
                    track["manifest_sentences"], len(track["full_audio"]) / track["sr"], track["sr"]
                )
                if not al_stats.get("aligned"):
                    for gid, (_seed, _att, entry) in swapped.items():
                        wav_map[gid] = prev_recs[gid]
                        entry["rejected_reason"] = "alignment_failed"
                    track = _assemble()
                    heal_failed = True
                    break
                new_scores = _prosody_group_scores(al_stats)
                reverted = False
                for gid, (seed, attempt, entry) in swapped.items():
                    before = scores.get(gid, 0.0)
                    after = new_scores.get(gid, 0.0)
                    entry["prosody_gap_after"] = round(after, 3)
                    if after < before - 1e-9:
                        sh = wav_map[gid]["selfheal"]
                        for a_ in sh["attempts"]:
                            a_["selected"] = False
                        entry["selected"] = True
                        sh["selected_attempt"] = attempt
                        sh["selected_seed"] = seed
                    else:
                        wav_map[gid] = prev_recs[gid]
                        entry["rejected_reason"] = "prosody_not_better"
                        reverted = True
                if reverted:
                    track = _assemble()
                    al_sents, al_stats = _align_sentences(
                        track["manifest_sentences"], len(track["full_audio"]) / track["sr"], track["sr"]
                    )
                    new_scores = _prosody_group_scores(al_stats)
                scores = new_scores

            for gid in scores:
                sh = (wav_map.get(gid) or {}).get("selfheal")
                if isinstance(sh, dict) and int(sh.get("retry_count") or 0) >= max_resynth:
                    sh["exhausted"] = True
            if not heal_failed and al_stats.get("aligned"):
                prealigned = (al_sents, al_stats)

        sr = track["sr"]
        full_audio = track["full_audio"]
        manifest_sentences = track["manifest_sentences"]
        audio_audit_items = track["audio_audit_items"]
        asr_anomalies = track["asr_anomalies"]
        sfx_info = track["sfx_info"]

    preview_path = out_dir / f"preview_{int(preview_sec)}s.wav"
    if preview_sec > 0:
        write_wav_mono(preview_path, sr, full_audio[: int(sr * preview_sec)])

    high_risk_items = scan_high_risk_pronunciations(items, pron_dict_path=pron_dict_path)
    review_reel_info: dict[str, Any] | None = None
    if external_audio_path is None:
        item_bounds_map: dict[str, tuple[float, float]] = {}
        for ms in manifest_sentences:
            gk = str(ms.get("tts_group") or "")
            ma, mb = float(ms.get("a", 0.0)), float(ms.get("b", 0.0))
            if gk not in item_bounds_map:
                item_bounds_map[gk] = (ma, mb)
            else:
                item_bounds_map[gk] = (min(item_bounds_map[gk][0], ma), max(item_bounds_map[gk][1], mb))
        try:
            review_reel_info = build_pronunciation_review_reel(
                out_dir,
                items,
                wav_map,
                sr,
                high_risk_items=high_risk_items,
                asr_anomalies=asr_anomalies,
                audio_audit_items=audio_audit_items,
                item_bounds=item_bounds_map,
            )
            audit_path = out_dir / "audio_audit.json"
            existing_audit = (
                json.loads(audit_path.read_text(encoding="utf-8"))
                if audit_path.is_file()
                else {"flagged_count": 0, "items": []}
            )
            existing_audit["high_risk_count"] = len(high_risk_items)
            existing_audit["high_risk_items"] = high_risk_items
            existing_audit["review_reel_wav"] = review_reel_info.get("reel_wav")
            existing_audit["review_reel_json"] = review_reel_info.get("reel_json")
            existing_audit["review_reel_duration_sec"] = review_reel_info.get("duration_sec")
            audit_path.write_text(json.dumps(existing_audit, ensure_ascii=False, indent=2), encoding="utf-8")
        except Exception as exc:
            logger.warning("Failed to build review reel or update audio_audit.json in %s: %s", out_dir, exc)
            review_reel_info = None

    tts_cache_hits = 0
    tts_cache_misses = 0
    if external_audio_path is None:
        tts_cache_hits = sum(1 for v in wav_map.values() if v.get("cache_hit") is True)
        tts_cache_misses = sum(1 for v in wav_map.values() if v.get("cache_hit") is False)
        selfheal_summary = _build_selfheal_summary(items, wav_map, max_resynth)
    else:
        selfheal_summary = {
            "enabled": False,
            "max_resynth_retries": 0,
            "auto_retried": False,
            "retry_count": 0,
            "retried_item_count": 0,
            "exhausted_count": 0,
            "items": [],
        }

    manifest: dict[str, Any] = {
        "topic": topic or script_md.stem,
        "sample_rate": sr,
        "duration_sec": round(len(full_audio) / sr, 3),
        "overrides_applied": overrides_applied,
        "micro_sfx": {
            "enabled": bool(sfx_info.get("enabled")) if external_audio_path is None else False,
            "bgm_enabled": False,
            "gain_db": sfx_gain_db,
            "min_spacing_sec": sfx_min_spacing_sec,
            "kind_offsets_db": sfx_kind_offsets_db,
            "source": sfx_info.get("source"),
            "event_count": int(sfx_info.get("event_count") or 0),
            "event_kinds": dict(sfx_info.get("event_kinds") or {}),
            "applied_count": int(sfx_info.get("applied_count") or 0) if external_audio_path is None else 0,
        },
        "auto_retried": bool(selfheal_summary["auto_retried"]),
        "retry_count": int(selfheal_summary["retry_count"]),
        "selfheal": selfheal_summary,
        "audio_qa_report": {
            "total_chunks": len(items),
            "anomaly_count": len(qa_anomalies),
            "anomalies": qa_anomalies,
            "tts_cache_hits": tts_cache_hits,
            "tts_cache_misses": tts_cache_misses,
        },
        "sentences": manifest_sentences,
    }

    # Sync final self-heal outcome (including prosody-phase retries) into audio_audit.json
    if external_audio_path is None:
        try:
            audit_path = out_dir / "audio_audit.json"
            if audit_path.is_file():
                sync_audit = json.loads(audit_path.read_text(encoding="utf-8"))
                sync_audit["auto_retried"] = bool(selfheal_summary["auto_retried"])
                sync_audit["retry_count"] = int(selfheal_summary["retry_count"])
                sync_audit["tail_cutoff_retry_count"] = int(selfheal_summary["tail_cutoff_retry_count"])
                sync_audit["max_resynth_retries"] = int(selfheal_summary["max_resynth_retries"])
                sync_audit["selfheal_items"] = selfheal_summary["items"]
                for row in sync_audit.get("items") or []:
                    sh_row = (wav_map.get(str(row.get("key") or "")) or {}).get("selfheal") or {}
                    row["auto_retried"] = bool(sh_row.get("auto_retried"))
                    row["retry_count"] = int(sh_row.get("retry_count") or 0)
                    row["selected_attempt"] = int(sh_row.get("selected_attempt") or 0)
                    row["selected_seed"] = sh_row.get("selected_seed")
                audit_path.write_text(json.dumps(sync_audit, ensure_ascii=False, indent=2), encoding="utf-8")
        except Exception as exc:
            logger.warning("Failed to sync selfheal summary to %s: %s", out_dir / "audio_audit.json", exc)

    if run_whisper and prealigned is not None:
        manifest["sentences"] = prealigned[0]
        manifest["whisper_align_stats"] = prealigned[1]
        manifest["align_stats"] = prealigned[1]
    elif run_whisper:
        try:
            from citeline.produce.subtitle_align import align_manifest_subtitles

            eff_backend = align_backend or str(aud_cfg.get("align_backend") or "auto")
            manifest, align_stats = align_manifest_subtitles(
                manifest,
                vo_full_path,
                backend=eff_backend,
                model_size=str(aud_cfg["whisper_model_size"]),
                device="auto",
                lead_sec=lead_sec,
            )
            manifest["whisper_align_stats"] = align_stats
            manifest["align_stats"] = align_stats
        except Exception as exc:
            err_stats = {"aligned": False, "reason": str(exc)}
            manifest["whisper_align_stats"] = err_stats
            manifest["align_stats"] = err_stats

    # Global onset lead: when forced alignment succeeded, idx >= 1 group starts ALREADY received
    # lead_sec inside align_manifest_subtitles; only apply lead_sec to idx == 0 to avoid double-shifting.
    aligned_ok = bool((manifest.get("align_stats") or {}).get("aligned"))
    sents = manifest["sentences"]
    for idx, s in enumerate(sents):
        is_group_start = (idx == 0) or (sents[idx - 1]["tts_group"] != s["tts_group"])
        if is_group_start and lead_sec > 0 and (not aligned_ok or idx == 0):
            min_allowed = 0.0 if idx == 0 else sents[idx - 1]["b"] + 0.02
            s["a"] = round(max(min_allowed, s["a"] - lead_sec), 3)

    # Merge Qwen3 character-level intra-word prosody split alerts into audio_audit.json
    align_prosody = list((manifest.get("align_stats") or {}).get("prosody_splits") or [])
    if align_prosody:
        annotated_prosody: list[dict[str, Any]] = []
        for sp in align_prosody:
            if not isinstance(sp, dict):
                continue
            p_cls = classify_prosody_split(sp)
            annotated_prosody.append(
                {
                    **sp,
                    "severity": p_cls["severity"],
                    "must_resynth": bool(p_cls["must_resynth"]),
                    "auto_retried": bool(
                        ((wav_map.get(str(sp.get("tts_group") or "")) or {}).get("selfheal") or {}).get("auto_retried")
                    ),
                    "retry_count": int(
                        ((wav_map.get(str(sp.get("tts_group") or "")) or {}).get("selfheal") or {}).get("retry_count") or 0
                    ),
                }
            )
        audit_path = out_dir / "audio_audit.json"
        try:
            existing_audit = (
                json.loads(audit_path.read_text(encoding="utf-8"))
                if audit_path.is_file()
                else {"flagged_count": 0, "items": []}
            )
            existing_audit["prosody_splits"] = annotated_prosody
            blocking_dead = sum(
                1
                for x in (existing_audit.get("items") or [])
                if bool(x.get("must_resynth"))
                or float((x.get("dropout") or {}).get("max_dead_air_sec") or 0.0) >= DEAD_AIR_BLOCKING_SEC
            )
            blocking_prosody = sum(1 for x in annotated_prosody if bool(x.get("must_resynth")))
            existing_audit["blocking_dead_air_count"] = blocking_dead
            existing_audit["blocking_prosody_count"] = blocking_prosody
            existing_audit["blocking_count"] = blocking_dead + blocking_prosody
            audit_path.write_text(
                json.dumps(existing_audit, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
        except Exception as exc:
            logger.warning("Failed to merge prosody_splits into %s: %s", audit_path, exc)

    manifest_path = out_dir / "vo_manifest.json"
    loudness_audit = None
    try:
        from citeline.produce.audio_sfx import measure_ebur128_loudness

        loudness_audit = measure_ebur128_loudness(vo_full_path, target_lufs=-16.0, mode="commentary")
    except Exception as exc:
        logger.warning("EBU R128 loudness measurement failed for %s: %s", vo_full_path, exc)
        loudness_audit = None
    if loudness_audit is not None:
        manifest["loudness_audit"] = loudness_audit
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")

    # Apply strict single-line broadcast subtitle polish immediately
    sub_stats = rebuild_single_line_manifest(manifest_path, manifest_path, max_len=max_clause_len)
    return {
        "ok": True,
        "vo_full": str(vo_full_path),
        "preview": str(preview_path) if preview_sec > 0 else None,
        "manifest": str(manifest_path),
        "duration_sec": manifest["duration_sec"],
        "tts_chunks": len(items),
        "subtitle_clauses": sub_stats["new_count"],
        "whisper_align_stats": manifest.get("whisper_align_stats"),
        "high_risk_count": len(high_risk_items),
        "review_reel_wav": review_reel_info.get("reel_wav") if review_reel_info else None,
        "review_reel_json": review_reel_info.get("reel_json") if review_reel_info else None,
        "overrides_applied": overrides_applied,
        "tts_cache_hits": tts_cache_hits,
        "tts_cache_misses": tts_cache_misses,
        "auto_retried": bool(selfheal_summary["auto_retried"]),
        "retry_count": int(selfheal_summary["retry_count"]),
    }
