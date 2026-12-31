"""Stateless audio, pronunciation dictionary, watchword scanning, and EBU R128 helpers.

Shared across 《引线简报》 (`produce/`) and 《引线观察》 (`commentary/`).
"""

from __future__ import annotations

import hashlib
import json
import math
import re
from pathlib import Path
from typing import Any, Optional, Sequence

import yaml

DEFAULT_TTS_PRONUNCIATION_PATH = Path("config/tts_pronunciation.yaml")
DEFAULT_GLOBAL_PRON_YAML = Path(__file__).resolve().parents[3] / "config" / "tts_pronunciation.yaml"

DEFAULT_TTS_PRONUNCIATION_MAP: dict[str, str] = {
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

DEFAULT_TTS_WATCHWORDS: tuple[str, ...] = (
    "重创", "调拨", "行长", "单于", "胴体", "倒损", "互扇", "秘鲁", "两重",
    "罚没", "莒县", "已退还", "未退还", "差额", "应国内", "佛山", "混剪",
    "从价计征", "鸿蒙智行", "飞行检查",
)

_PRONUNCIATION_CACHE: dict[str, tuple[str, dict[str, str]]] = {}
_PINYIN_OVERRIDE_CACHE: dict[str, tuple[str, dict[str, dict[str, str]]]] = {}
_INLINE_PRON_RE = re.compile(r"<([^|>\n]+)\|[^>\n]+>")
_CN_SMALL_DIGITS = ("零", "一", "二", "三", "四", "五", "六", "七", "八", "九")
_ASCII_CODE_RE = re.compile(r"\b(?:[A-Za-z]{2,}|\d+[A-Za-z]|[A-Za-z]\d+)(?:-[A-Za-z0-9]+)?\b")
_LOUDNORM_JSON_RE = re.compile(r"\{[^{}]*\"input_i\"[^{}]*\}", re.DOTALL)
_EBUR128_I_RE = re.compile(r"Integrated loudness:\s*[\r\n]+\s*I:\s*(-?\d+(?:\.\d+)?)\s*LUFS", re.IGNORECASE)

# Broadcast EBU R128 spoken-word loudness-range (LRA) targets and soft-warning thresholds
DEFAULT_LOUDNORM_LRA_COMMENTARY = 6.0
DEFAULT_LOUDNORM_LRA_BRIEF = 5.0
LRA_WARN_COMMENTARY = 6.0
LRA_WARN_BRIEF = 4.5
ROOM_TONE_MIN_DBFS = -68.0
ROOM_TONE_MAX_DBFS = -56.0
ROOM_TONE_DEFAULT_DBFS = -64.0
_EBUR128_LRA_RE = re.compile(r"Loudness range:\s*[\r\n]+\s*LRA:\s*(-?\d+(?:\.\d+)?)\s*LU", re.IGNORECASE)
_EBUR128_TP_RE = re.compile(r"True peak:\s*[\r\n]+\s*Peak:\s*(-?\d+(?:\.\d+)?)\s*dBFS", re.IGNORECASE)


def resolve_pronunciation_dict_path(dict_path: Optional[str | Path] = None) -> Optional[Path]:
    """Resolve a pronunciation YAML path (relative to CWD or repo root)."""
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


def load_pronunciation_dict_file(path: Optional[Path]) -> dict[str, str]:
    """Load optional pronunciation overrides from JSON or YAML (supports ``replacements`` wrapper)."""
    if path is None or not path.is_file():
        return {}
    raw = path.read_text(encoding="utf-8")
    data = json.loads(raw) if path.suffix.lower() == ".json" else (yaml.safe_load(raw) or {})
    if not isinstance(data, dict):
        raise ValueError(f"Pronunciation dictionary must be a key-value mapping: {path}")
    if "replacements" in data and isinstance(data["replacements"], dict):
        data = data["replacements"]
    return {str(k): str(v) for k, v in data.items() if isinstance(v, (str, int, float))}


def load_merged_pronunciation_dict(
    episode_pron_path: Optional[Path] = None,
    *,
    global_pron_path: Optional[Path] = DEFAULT_GLOBAL_PRON_YAML,
) -> dict[str, str]:
    """Load global ``config/tts_pronunciation.yaml`` and layer episode overrides on top."""
    merged: dict[str, str] = {}
    if global_pron_path is not None and global_pron_path.is_file():
        merged.update(load_pronunciation_dict_file(global_pron_path))
    if episode_pron_path is not None and episode_pron_path.is_file():
        merged.update(load_pronunciation_dict_file(episode_pron_path))
    return merged


def load_tts_pronunciation_map(dict_path: Optional[str | Path] = None) -> dict[str, str]:
    """Load configurable TTS polyphone/term replacement dictionary from YAML (cached by content SHA-1)."""
    resolved = resolve_pronunciation_dict_path(dict_path)
    if resolved is None:
        return dict(DEFAULT_TTS_PRONUNCIATION_MAP)
    cache_key = str(resolved.resolve())
    try:
        raw_bytes = resolved.read_bytes()
        content_sha = hashlib.sha1(raw_bytes).hexdigest()
    except OSError:
        return dict(DEFAULT_TTS_PRONUNCIATION_MAP)
    cached = _PRONUNCIATION_CACHE.get(cache_key)
    if cached is not None and cached[0] == content_sha:
        return dict(cached[1])

    merged = dict(DEFAULT_TTS_PRONUNCIATION_MAP)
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


def load_tts_watchwords(dict_path: Optional[str | Path] = None) -> tuple[str, ...]:
    """Merge built-in watchwords with YAML ``replacements`` keys and ``watchwords`` list."""
    words: list[str] = list(DEFAULT_TTS_WATCHWORDS)
    seen = set(words)

    def _add(w: str) -> None:
        ws = str(w or "").strip()
        if ws and ws not in seen:
            seen.add(ws)
            words.append(ws)

    resolved = resolve_pronunciation_dict_path(dict_path)
    if resolved is not None:
        try:
            raw = yaml.safe_load(resolved.read_bytes().decode("utf-8")) or {}
            if isinstance(raw, dict):
                repl = raw.get("replacements")
                if isinstance(repl, dict):
                    for k in repl.keys():
                        _add(str(k))
                py_ov = raw.get("pinyin_overrides")
                if isinstance(py_ov, dict):
                    for k in py_ov.keys():
                        _add(str(k))
                wl = raw.get("watchwords")
                if isinstance(wl, list):
                    for item in wl:
                        _add(str(item))
        except Exception:
            pass
    return tuple(words)


def load_pronunciation_meta(
    pron_yaml_path: Optional[Path] = None,
    episode_pron_path: Optional[Path] = None,
) -> tuple[list[str], list[str]]:
    """Return ``(watchwords, replacement_keys)`` from global YAML + optional episode JSON dict."""
    p = pron_yaml_path or DEFAULT_GLOBAL_PRON_YAML
    watchwords: list[str] = []
    repl_keys: list[str] = []
    if p.is_file():
        try:
            data = yaml.safe_load(p.read_text(encoding="utf-8")) or {}
            watchwords = [str(w).strip() for w in (data.get("watchwords") or []) if str(w).strip()]
            py_ov = data.get("pinyin_overrides") or {}
            if isinstance(py_ov, dict):
                watchwords.extend(str(k).strip() for k in py_ov.keys() if str(k).strip())
            repl = data.get("replacements") or {}
            if isinstance(repl, dict):
                repl_keys.extend(str(k).strip() for k in repl.keys() if str(k).strip())
        except Exception:
            pass
    if episode_pron_path is not None and episode_pron_path.is_file():
        try:
            ep_data = json.loads(episode_pron_path.read_text(encoding="utf-8"))
            if isinstance(ep_data, dict):
                for k in ep_data.keys():
                    ks = str(k).strip()
                    if ks and not re.fullmatch(r"[\d,.\-%]+", ks):
                        repl_keys.append(ks)
        except Exception:
            pass
    return list(dict.fromkeys(watchwords)), list(dict.fromkeys(repl_keys))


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


def _small_int_to_cn_term(n: int) -> str:
    """Convert 0..99 integer to natural Chinese (e.g. 10 -> 十年期, 30 -> 三十年期)."""
    if n < 10:
        return _CN_SMALL_DIGITS[n]
    tens, rem = divmod(n, 10)
    if tens == 1:
        return "十" if rem == 0 else f"十{_CN_SMALL_DIGITS[rem]}"
    return f"{_CN_SMALL_DIGITS[tens]}十" + ("" if rem == 0 else _CN_SMALL_DIGITS[rem])


def strip_tts_inline_pronunciation(text: str) -> str:
    """Restore inline `<字|PINYIN>` annotations back to surface Chinese text."""
    return _INLINE_PRON_RE.sub(r"\1", text or "")


def load_tts_pinyin_overrides(dict_path: Optional[str | Path] = None) -> dict[str, dict[str, str]]:
    """Load structured native `pinyin_overrides` mapping from YAML (cached by content SHA-1)."""
    resolved = resolve_pronunciation_dict_path(dict_path)
    if resolved is None:
        return {}
    cache_key = str(resolved.resolve())
    try:
        raw_bytes = resolved.read_bytes()
        content_sha = hashlib.sha1(raw_bytes).hexdigest()
    except OSError:
        return {}
    cached = _PINYIN_OVERRIDE_CACHE.get(cache_key)
    if cached is not None and cached[0] == content_sha:
        return {k: dict(v) for k, v in cached[1].items()}

    out: dict[str, dict[str, str]] = {}
    try:
        raw = yaml.safe_load(raw_bytes.decode("utf-8")) or {}
        entries = raw.get("pinyin_overrides") if isinstance(raw, dict) else None
        if isinstance(entries, dict):
            for word, spec in entries.items():
                ws = str(word or "").strip()
                if not ws or not isinstance(spec, dict):
                    continue
                target = str(spec.get("target") or "").strip()
                pinyin = str(spec.get("pinyin") or "").strip().upper()
                if target and pinyin and target in ws:
                    out[ws] = {"target": target, "pinyin": pinyin}
    except Exception:
        pass
    _PINYIN_OVERRIDE_CACHE[cache_key] = (content_sha, out)
    return {k: dict(v) for k, v in out.items()}


def _apply_indextts_pinyin_overrides(text: str, overrides: dict[str, dict[str, str]]) -> str:
    """Inject IndexTTS `<字|PINYIN>` tags longest-word-first without touching existing tags."""
    if not text or not overrides:
        return text
    ordered = sorted(overrides.items(), key=lambda kv: len(kv[0]), reverse=True)
    # Split out already-tagged `<...|...>` spans so nested tags can never occur
    parts = re.split(r"(<[^|>\n]+\|[^>\n]+>)", text)
    for idx in range(0, len(parts), 2):
        seg = parts[idx]
        if not seg:
            continue
        for word, spec in ordered:
            if word in seg:
                target = spec["target"]
                pinyin = spec["pinyin"]
                # Replace only the target char inside this specific word occurrence
                annotated = word.replace(target, f"<{target}|{pinyin}>", 1)
                # Guard against double-annotating if a shorter word overlaps an annotated span
                sub_parts = re.split(r"(<[^|>\n]+\|[^>\n]+>)", seg)
                for s_idx in range(0, len(sub_parts), 2):
                    if word in sub_parts[s_idx]:
                        sub_parts[s_idx] = sub_parts[s_idx].replace(word, annotated)
                seg = "".join(sub_parts)
        parts[idx] = seg
    return "".join(parts)


def normalize_indextts_dunhao(text: str) -> str:
    """Reduce IndexTTS-2.5 excessive pauses caused by Chinese enumeration comma ``、``.

    IndexTTS-2.5's frontend maps ``、`` unconditionally to ``,``, creating comma-length pauses.
    - Arabic digit lists (e.g. ``12、13日``) become ``12和13日`` so numbers never glue together.
    - Drops ``、`` when either adjacent span is short (<= 6 chars) and both sides contain CJK.
    - Keeps ``、`` only when both adjacent parallel phrases are long (>= 7 chars) for breathing.
    """
    if not text or "、" not in text:
        return text
    s = re.sub(r"(?<=\d)、(?=\d)", "和", text)
    if "、" not in s:
        return s

    out: list[str] = []
    n = len(s)
    boundary = set("，。；！？：、,.;!?:\n\r ")
    for idx, ch in enumerate(s):
        if ch != "、":
            out.append(ch)
            continue
        # Extract left token span back to nearest boundary
        l_start = idx
        while l_start > 0 and s[l_start - 1] not in boundary:
            l_start -= 1
        # Extract right token span forward to nearest boundary
        r_end = idx + 1
        while r_end < n and s[r_end] not in boundary:
            r_end += 1
        left_plain = strip_tts_inline_pronunciation(s[l_start:idx]).strip()
        right_plain = strip_tts_inline_pronunciation(s[idx + 1 : r_end]).strip()
        left_cjk = re.findall(r"[\u4e00-\u9fff]", left_plain)
        right_cjk = re.findall(r"[\u4e00-\u9fff]", right_plain)
        # Drop enumeration comma whenever either side is a short phrase (<=6 chars);
        # keep it only when both adjacent parallel phrases are long (>=7 chars).
        if left_cjk and right_cjk and (len(left_plain) <= 6 or len(right_plain) <= 6):
            continue
        out.append(ch)
    return "".join(out)


def compile_tts_spoken_text(
    text: str,
    *,
    engine: str = "omnivoice",
    pronunciation_dict_path: Optional[str | Path] = None,
    pronunciation_map: Optional[dict[str, str]] = None,
    pinyin_overrides: Optional[dict[str, dict[str, str]]] = None,
) -> str:
    """Compile spoken text for a specific TTS engine without cross-engine hacks.

    - ``indextts25``: normalizes ``10年期`` -> ``十年期`` (avoids wetext '一零年期') and
      injects native ``<字|PINYIN>`` tags from ``pinyin_overrides`` (never homophone typos),
      and normalizes short Chinese enumeration commas (``、``) to eliminate excessive pauses.
    - ``qwen3_tts``: normalizes ``10年期`` -> ``十年期`` and leaves clean Chinese text.
    - ``omnivoice``: preserves legacy ``replacements`` homophone map compatibility.
    """
    s = text or ""
    if not s:
        return s
    eff_engine = (engine or "omnivoice").strip().lower()
    if eff_engine == "omnivoice":
        return apply_tts_pronunciation_map(
            s,
            pronunciation_dict_path=pronunciation_dict_path,
            pronunciation_map=pronunciation_map,
        )

    # Modern engines: fix wetext reading "10年期" as "一零年期" without touching 4-digit years
    s = re.sub(
        r"(?<![\dA-Za-z])(\d{1,2})年期",
        lambda m: f"{_small_int_to_cn_term(int(m.group(1)))}年期",
        s,
    )
    if eff_engine == "indextts25":
        # Strip quotes/book-title marks for IndexTTS-2.5 to prevent 0.3s quote pauses
        # and trailing EOS 'K' bursts after closing quotes (e.g. '”。').
        s = re.sub(r"[“”‘’「」『』《》]", "", s)
        s = normalize_indextts_dunhao(s)
        ov = (
            dict(pinyin_overrides)
            if pinyin_overrides is not None
            else load_tts_pinyin_overrides(pronunciation_dict_path)
        )
        return _apply_indextts_pinyin_overrides(s, ov)
    if eff_engine == "qwen3_tts":
        s = strip_tts_inline_pronunciation(s)
        return apply_tts_pronunciation_map(
            s,
            pronunciation_dict_path=pronunciation_dict_path,
            pronunciation_map=pronunciation_map,
        )
    return s


def scan_watchwords_in_text(
    text: str,
    watchwords: Sequence[str],
    *,
    replacement_keys: Optional[Sequence[str]] = None,
    max_rows: int = 24,
) -> list[dict[str, Any]]:
    """Scan text for high-risk polyphone watchwords, dict replacements, and ASCII codes."""
    if not text:
        return []
    hits: list[dict[str, Any]] = []
    seen: set[str] = set()
    for w in watchwords:
        cnt = text.count(w)
        if cnt > 0 and w not in seen:
            seen.add(w)
            hits.append({"term": w, "count": cnt, "kind": "watchword", "note": "高危多音词 · 核对声调与连读"})
    for rk in replacement_keys or ():
        cnt = text.count(rk)
        if cnt > 0 and rk not in seen:
            seen.add(rk)
            hits.append({"term": rk, "count": cnt, "kind": "replacement", "note": "词典替字 · 核对替换自然度"})
    code_counts: dict[str, int] = {}
    for m in _ASCII_CODE_RE.finditer(text):
        tok = m.group(0)
        if tok in seen:
            continue
        code_counts[tok] = code_counts.get(tok, 0) + 1
    for tok, cnt in sorted(code_counts.items(), key=lambda kv: (-kv[1], kv[0])):
        if len(hits) >= max_rows:
            break
        hits.append({"term": tok, "count": cnt, "kind": "ascii_code", "note": "英文/代号 · 核对字母发音"})
    return hits[:max_rows]


def build_loudnorm_pass1_filter(
    *,
    target_lufs: float = -16.0,
    true_peak: float = -1.5,
    lra: float = DEFAULT_LOUDNORM_LRA_COMMENTARY,
) -> str:
    """Build FFmpeg EBU R128 pass-1 loudnorm measurement filter string."""
    return f"loudnorm=I={target_lufs:.2f}:TP={true_peak:.2f}:LRA={lra:.2f}:print_format=json"


def build_loudnorm_pass2_filter(
    metrics: dict[str, float],
    *,
    target_lufs: float = -16.0,
    true_peak: float = -1.5,
    lra: float = DEFAULT_LOUDNORM_LRA_COMMENTARY,
) -> str:
    """Build FFmpeg EBU R128 pass-2 linear loudnorm filter string from pass-1 metrics."""
    return (
        f"loudnorm=I={target_lufs:.2f}:TP={true_peak:.2f}:LRA={lra:.2f}:"
        f"measured_I={float(metrics['input_i']):.4f}:"
        f"measured_TP={float(metrics['input_tp']):.4f}:"
        f"measured_LRA={float(metrics['input_lra']):.4f}:"
        f"measured_thresh={float(metrics['input_thresh']):.4f}:"
        f"offset={float(metrics['target_offset']):.4f}:linear=true:print_format=summary"
    )


def parse_loudnorm_pass1_json(stderr_text: str) -> Optional[dict[str, float]]:
    """Parse FFmpeg pass-1 loudnorm JSON metrics from stderr (returns None on invalid/NaN/Inf)."""
    m = _LOUDNORM_JSON_RE.search(stderr_text or "")
    if not m:
        return None
    try:
        data = json.loads(m.group(0))
        metrics = {
            "input_i": float(data["input_i"]),
            "input_tp": float(data["input_tp"]),
            "input_lra": float(data["input_lra"]),
            "input_thresh": float(data["input_thresh"]),
            "target_offset": float(data["target_offset"]),
        }
        if any(math.isnan(v) or math.isinf(v) for v in metrics.values()):
            return None
        return metrics
    except Exception:
        return None


def parse_ebur128_summary(stderr_text: str, *, target_lufs: float = -16.0) -> Optional[dict[str, Any]]:
    """Parse final FFmpeg ``ebur128=peak=true`` Summary block into structured loudness metrics."""
    txt = stderr_text or ""
    idx = txt.rfind("Summary:")
    block = txt[idx:] if idx != -1 else txt
    m_i = _EBUR128_I_RE.search(block)
    m_lra = _EBUR128_LRA_RE.search(block)
    m_tp = _EBUR128_TP_RE.search(block)
    if not m_i:
        return None
    val_i = float(m_i.group(1))
    val_lra = float(m_lra.group(1)) if m_lra else 0.0
    val_tp = float(m_tp.group(1)) if m_tp else 0.0
    if any(math.isnan(v) or math.isinf(v) for v in (val_i, val_lra, val_tp)):
        return None
    return {
        "integrated_lufs": round(val_i, 2),
        "lra_lu": round(val_lra, 2),
        "true_peak_dbfs": round(val_tp, 2),
        "target_lufs": round(float(target_lufs), 2),
        "within_1lu": abs(val_i - float(target_lufs)) <= 1.0,
    }


def normalize_active_rms_for_tail_check(
    wave: Any,
    sr: int,
    *,
    frame_ms: float = 10.0,
    active_rms_floor: float = 0.005,
    percentile: float = 75.0,
    target_rms: float = 0.12,
    max_gain: float = 6.0,
) -> Any:
    """Scale quiet raw TTS waveforms up to post-loudnorm RMS scale for tail-cliff inspection.

    Preserves waveforms whose active-frame RMS percentile is already at or above ``target_rms``.
    Returns a float32 1D numpy array clipped to ``[-1.0, 1.0]``.
    """
    import numpy as np

    arr = np.asarray(wave, dtype=np.float32).squeeze()
    if arr.size == 0 or sr <= 0:
        return arr
    hop = max(1, int(round(sr * frame_ms / 1000.0)))
    n_fr = arr.size // hop
    if n_fr >= 3:
        frame_rms = np.sqrt(np.mean(arr[: n_fr * hop].reshape(n_fr, hop) ** 2, axis=1))
        active_frames = frame_rms[frame_rms > active_rms_floor]
        if active_frames.size > 0:
            active_rms = float(np.percentile(active_frames, percentile))
            if 0.0 < active_rms < target_rms:
                gain = min(float(max_gain), float(target_rms) / active_rms)
                return np.clip(arr * gain, -1.0, 1.0).astype(np.float32)
    return arr


def detect_tail_cutoff(
    wave: Any,
    sr: int,
    *,
    frame_ms: float = 10.0,
    hot_rms: float = 0.05,
    drop_rms: float = 0.005,
    min_tail_pad_ms: float = 40.0,
    weak_rms: float = 0.02,
    weak_drop_rms: float = 0.002,
    weak_drop_ratio: float = 14.0,
    weak_max_decay_ms: float = 80.0,
) -> dict[str, Any]:
    """Detect abrupt trailing waveform cutoffs where active speech drops sharply to silence.

    Returns ``flagged=True`` when:
    - High-energy speech (RMS >= ``hot_rms``) ends with less than ``min_tail_pad_ms`` of
      natural decay buffer and drops sharply to ``<= drop_rms`` within ~30ms;
    - High-energy speech (RMS >= ``max(hot_rms, 0.05)``) crashes to ``<= drop_rms`` within
      ~20ms with no decay (``tail_cliff``);
    - A weaker final syllable (RMS >= ``weak_rms``, e.g. ``tì`` at ~0.03) drops on the
      immediate next frame (``rms[last_active + 1]``) by ``>= weak_drop_ratio`` (14x) to
      ``<= weak_drop_rms`` with less than ``weak_max_decay_ms`` of trailing buffer
      (``weak_tail_cliff``), avoiding false positives on smooth multi-frame decays.
    Artificial trailing exact-zero padding (e.g. ``120ms`` safety cushions) is stripped
    down to at most 2 trailing frames before computing ``*_tail_pad_ms`` so added silence
    cannot blind cliff detection.
    """
    import numpy as np

    arr = np.asarray(wave, dtype=np.float32).squeeze()
    if arr.size == 0 or sr <= 0:
        return {
            "ok": True,
            "flagged": False,
            "reason": "",
            "tail_pad_ms": 0.0,
            "last_hot_rms": 0.0,
            "last_active_rms": 0.0,
            "drop_ratio": 0.0,
            "end_rms": 0.0,
        }
    hop = max(1, int(round(sr * frame_ms / 1000.0)))
    n_fr = arr.size // hop
    if n_fr < 6:
        return {
            "ok": True,
            "flagged": False,
            "reason": "",
            "tail_pad_ms": 0.0,
            "last_hot_rms": 0.0,
            "last_active_rms": 0.0,
            "drop_ratio": 0.0,
            "end_rms": 0.0,
        }
    rms = np.sqrt(np.mean(arr[: n_fr * hop].reshape(n_fr, hop) ** 2, axis=1))
    raw_n_fr = n_fr
    # Strip artificial exact-zero trailing cushions (keep up to 2 frames for slope/end_rms)
    # so post-AF 120ms zero padding never masks an abrupt cut at the end of the utterance.
    nz_fr = np.where(rms > 1e-5)[0]
    if nz_fr.size > 0:
        eff_n_fr = min(n_fr, int(nz_fr[-1]) + 3)
        if eff_n_fr < n_fr:
            rms = rms[:eff_n_fr]
            n_fr = eff_n_fr
            end_rms = float(np.sqrt(np.mean(arr[(eff_n_fr - 2) * hop : eff_n_fr * hop] ** 2)))
        else:
            end_rms = float(np.sqrt(np.mean(arr[-min(arr.size, 2 * hop) :] ** 2)))
    else:
        end_rms = float(np.sqrt(np.mean(arr[-min(arr.size, 2 * hop) :] ** 2)))

    hot_idx = np.where(rms >= hot_rms)[0]
    active_idx = np.where(rms >= weak_rms)[0]

    last_hot = int(hot_idx[-1]) if hot_idx.size > 0 else -1
    last_hot_rms = float(rms[last_hot]) if last_hot >= 0 else 0.0
    hot_tail_pad_ms = max(0, n_fr - 1 - last_hot) * frame_ms if last_hot >= 0 else 0.0
    raw_hot_tail_pad_ms = max(0, raw_n_fr - 1 - last_hot) * frame_ms if last_hot >= 0 else 0.0

    last_active = int(active_idx[-1]) if active_idx.size > 0 else -1
    last_active_rms = float(rms[last_active]) if last_active >= 0 else 0.0
    active_tail_pad_ms = max(0, n_fr - 1 - last_active) * frame_ms if last_active >= 0 else 0.0

    # Compute drop ratio after last hot / active frame (over next 20ms window)
    hot_min_next = 0.0
    hot_drop_ratio = 0.0
    drop_after_hot = False
    if last_hot >= 0 and last_hot + 1 < n_fr:
        next_slice = rms[last_hot + 1 : min(n_fr, last_hot + 3)]
        if next_slice.size > 0:
            hot_min_next = float(np.min(next_slice))
            hot_drop_ratio = last_hot_rms / max(hot_min_next, 1e-6)
            if hot_min_next <= drop_rms:
                drop_after_hot = True

    active_min_next = 0.0
    active_drop_ratio = 0.0
    drop_after_active = False
    drop_2frame_hard = False
    next_2frame_rms = 0.0
    if last_active >= 0 and last_active + 1 < n_fr:
        # Check the IMMEDIATE next frame only so smooth multi-frame decays
        # (e.g. 0.031 -> 0.011 -> 0.004 -> 0.0007 -> 0.0) are not skipped over.
        active_min_next = float(rms[last_active + 1])
        active_drop_ratio = last_active_rms / max(active_min_next, 1e-6)
        if active_min_next <= weak_drop_rms and active_drop_ratio >= weak_drop_ratio:
            drop_after_active = True
        elif (
            last_active_rms >= 0.030
            and last_active + 2 < n_fr
            and active_min_next <= 0.018
            and float(rms[last_active + 2]) <= 0.0022
            and (last_active_rms / max(float(rms[last_active + 2]), 1e-6)) >= 15.0
            and active_tail_pad_ms <= weak_max_decay_ms
        ):
            # Tight 2-frame hard drop (catches line[19] and yinxian14 g=19/g=64)
            # without flagging smooth decays (e.g. a73b68b1: rms[+2] = 0.004 > 0.0022).
            drop_2frame_hard = True
            next_2frame_rms = float(rms[last_active + 2])

    if hot_idx.size == 0 and active_idx.size == 0:
        return {
            "ok": True,
            "flagged": False,
            "reason": "",
            "tail_pad_ms": 0.0,
            "last_hot_rms": 0.0,
            "last_active_rms": 0.0,
            "drop_ratio": 0.0,
            "end_rms": round(end_rms, 5),
        }

    flagged = False
    reason = ""
    reported_pad_ms = hot_tail_pad_ms if last_hot >= 0 else active_tail_pad_ms
    reported_ratio = max(hot_drop_ratio, active_drop_ratio)

    if last_hot >= 0 and raw_hot_tail_pad_ms <= min_tail_pad_ms and end_rms <= drop_rms:
        flagged = True
        reported_ratio = max(hot_drop_ratio, last_hot_rms / max(end_rms, 1e-6))
        reason = f"tail_cutoff(last_hot_rms={last_hot_rms:.3f},end_rms={end_rms:.4f},pad={hot_tail_pad_ms:.0f}ms)"
    elif last_hot >= 0 and drop_after_hot and last_hot_rms >= max(hot_rms, 0.05):
        flagged = True
        reported_ratio = hot_drop_ratio
        reason = f"tail_cliff(last_hot_rms={last_hot_rms:.3f}->next_rms={hot_min_next:.4f},pad={hot_tail_pad_ms:.0f}ms)"
    elif last_active >= 0 and drop_after_active and active_tail_pad_ms < weak_max_decay_ms:
        flagged = True
        reported_pad_ms = active_tail_pad_ms
        reported_ratio = active_drop_ratio
        reason = (
            f"weak_tail_cliff(last_active_rms={last_active_rms:.3f}->next_rms={active_min_next:.4f},"
            f"ratio={active_drop_ratio:.1f}x,pad={active_tail_pad_ms:.0f}ms)"
        )
    elif last_active >= 0 and drop_2frame_hard:
        flagged = True
        reported_pad_ms = active_tail_pad_ms
        reported_ratio = last_active_rms / max(next_2frame_rms, 1e-6)
        reason = (
            f"weak_tail_cliff(last_active_rms={last_active_rms:.3f}->mid={active_min_next:.4f}"
            f"->next2={next_2frame_rms:.4f},ratio={reported_ratio:.1f}x,pad={active_tail_pad_ms:.0f}ms)"
        )

    return {
        "ok": True,
        "flagged": flagged,
        "reason": reason,
        "tail_pad_ms": round(reported_pad_ms, 1),
        "last_hot_rms": round(last_hot_rms, 4),
        "last_active_rms": round(last_active_rms, 4),
        "drop_ratio": round(reported_ratio, 1),
        "end_rms": round(end_rms, 5),
    }


def evaluate_lra_health(
    lra: float | None,
    *,
    mode: str = "commentary",
) -> dict[str, Any]:
    """Evaluate measured EBU R128 LRA (LU) against spoken-word broadcast guidelines."""
    norm_mode = (mode or "commentary").strip().lower()
    if norm_mode == "brief":
        limit = LRA_WARN_BRIEF
    else:
        norm_mode = "commentary"
        limit = LRA_WARN_COMMENTARY
    if lra is None or not math.isfinite(float(lra)):
        return {
            "lra": None,
            "mode": norm_mode,
            "limit_lu": limit,
            "status": "UNKNOWN",
            "warning": "",
        }
    val = float(lra)
    if val > limit:
        return {
            "lra": round(val, 2),
            "mode": norm_mode,
            "limit_lu": limit,
            "status": "WARN",
            "warning": f"LRA {val:.2f} LU 超过 {norm_mode} 建议上限 {limit:.1f} LU",
        }
    return {
        "lra": round(val, 2),
        "mode": norm_mode,
        "limit_lu": limit,
        "status": "OK",
        "warning": "",
    }


def carve_vocal_presence_band(
    wave_arr: Any,
    sample_rate: int,
    *,
    low_hz: float = 1500.0,
    high_hz: float = 3500.0,
    dip_db: float = -4.5,
    transition_hz: float = 350.0,
) -> Any:
    """Apply a smooth raised-cosine FFT dip across the vocal presence band (`low_hz..high_hz`).

    Designed for editorial micro-SFX (paper turns, marker sweeps) so they sit cleanly around
    spoken dialogue without masking consonant onset clarity in the 1-4 kHz presence region.
    """
    import numpy as np

    arr = np.asarray(wave_arr, dtype=np.float32)
    if arr.size == 0 or dip_db >= 0.0:
        return arr.copy()
    sr = max(1, int(sample_rate))
    n = arr.shape[0]
    freqs = np.fft.rfftfreq(n, d=1.0 / float(sr))
    lo = max(0.0, float(low_hz))
    hi = max(lo, float(high_hz))
    tw = max(1.0, float(transition_hz))

    # Build smooth weight in [0, 1]: 1 inside [lo, hi], raised-cosine skirts on [lo-tw, lo] and [hi, hi+tw]
    weight = np.zeros_like(freqs, dtype=np.float32)
    inside = (freqs >= lo) & (freqs <= hi)
    weight[inside] = 1.0
    left = (freqs >= max(0.0, lo - tw)) & (freqs < lo)
    if np.any(left):
        x = (freqs[left] - (lo - tw)) / tw
        weight[left] = (0.5 - 0.5 * np.cos(np.pi * np.clip(x, 0.0, 1.0))).astype(np.float32)
    right = (freqs > hi) & (freqs <= hi + tw)
    if np.any(right):
        x = (hi + tw - freqs[right]) / tw
        weight[right] = (0.5 - 0.5 * np.cos(np.pi * np.clip(x, 0.0, 1.0))).astype(np.float32)

    gain_db = float(dip_db) * weight
    gain_lin = np.power(10.0, gain_db / 20.0).astype(np.float32)
    if arr.ndim == 2:
        gain_lin = gain_lin.reshape(-1, 1)
    spec = np.fft.rfft(arr, axis=0)
    out = np.fft.irfft(spec * gain_lin, n=n, axis=0)
    return out.astype(np.float32)


def generate_room_tone_bed(
    num_samples: int,
    sample_rate: int = 24000,
    *,
    level_dbfs: float = ROOM_TONE_DEFAULT_DBFS,
    seed: int = 20261231,
) -> Any:
    """Generate a deterministic, subtle low-passed studio room-tone noise floor.

    Prevents dry-voice edits from dropping to sterile digital zero (-inf dBFS) between
    sentences while staying comfortably below speech trimming thresholds (-54..-50 dB).
    """
    import numpy as np

    n = int(num_samples)
    if n <= 0:
        return np.zeros(0, dtype=np.float32)
    sr = max(8000, int(sample_rate))
    clamped_db = max(ROOM_TONE_MIN_DBFS, min(ROOM_TONE_MAX_DBFS, float(level_dbfs)))
    target_rms = float(10.0 ** (clamped_db / 20.0))

    rng = np.random.default_rng(int(seed))
    white = rng.standard_normal(n).astype(np.float32)
    # Warm low-pass (< ~450 Hz) via two cascaded moving-average passes
    k = max(5, int(round(sr / 450.0)))
    kernel = np.ones(k, dtype=np.float32) / float(k)
    bed = np.convolve(white, kernel, mode="same").astype(np.float32)[:n]
    bed = np.convolve(bed, kernel, mode="same").astype(np.float32)[:n]
    bed -= float(np.mean(bed))

    rms = float(np.sqrt(np.mean(np.square(bed)))) if bed.size else 0.0
    if rms > 1e-9:
        bed = bed * (target_rms / rms)

    fade_n = min(n // 2, max(1, int(round(sr * 0.010))))
    if fade_n > 1:
        ramp = np.linspace(0.0, 1.0, fade_n, dtype=np.float32)
        bed[:fade_n] *= ramp
        bed[-fade_n:] *= ramp[::-1]
    return bed.astype(np.float32)


def apply_room_tone_floor(
    audio: Any,
    sample_rate: int = 24000,
    *,
    level_dbfs: float = ROOM_TONE_DEFAULT_DBFS,
    seed: int = 20261231,
) -> Any:
    """Add a subtle continuous room-tone floor to mono (N,) or multi-channel (N, C) float32 audio."""
    import numpy as np

    arr = np.asarray(audio, dtype=np.float32)
    if arr.size == 0:
        return arr.copy()
    bed = generate_room_tone_bed(arr.shape[0], sample_rate=sample_rate, level_dbfs=level_dbfs, seed=seed)
    if arr.ndim == 2:
        mixed = arr + bed.reshape(-1, 1)
    else:
        mixed = arr + bed
    return np.clip(mixed, -0.99, 0.99).astype(np.float32)
