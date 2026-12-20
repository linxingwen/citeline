"""Audio QC helpers: calibrated RMS dead-air dropout detection & toneless-pinyin ASR audit."""

from __future__ import annotations

import difflib
import re
import wave
from pathlib import Path
from typing import Any, Optional, Union

import numpy as np

PcmTuple = tuple[int, int, int, bytes]  # (nch, sampwidth, framerate, raw_bytes)

_INTERNAL_PUNCT_RE = re.compile(r"[，。；！？：、]")
_TOKEN_RE = re.compile(r"[\u4e00-\u9fff]|[A-Za-z0-9]+")


def _decode_pcm_mono_float(wav_or_pcm: Union[Path, str, PcmTuple]) -> Optional[tuple[int, np.ndarray]]:
    """Decode a PCM WAV file or raw PCM tuple into `(sample_rate, mono_float32_in_[-1,1])`."""
    try:
        if isinstance(wav_or_pcm, tuple):
            nch, sw, sr, raw = wav_or_pcm
        else:
            with wave.open(str(wav_or_pcm), "rb") as wf:
                nch = wf.getnchannels()
                sw = wf.getsampwidth()
                sr = wf.getframerate()
                raw = wf.readframes(wf.getnframes())
        if not raw or sr <= 0 or nch <= 0:
            return None
        if sw == 2:
            arr = np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768.0
        elif sw == 4:
            arr = np.frombuffer(raw, dtype=np.int32).astype(np.float32) / 2147483648.0
        elif sw == 1:
            arr = (np.frombuffer(raw, dtype=np.uint8).astype(np.float32) - 128.0) / 128.0
        else:
            return None
        if nch > 1:
            arr = arr[: (arr.size // nch) * nch].reshape(-1, nch).mean(axis=1)
        return sr, arr
    except Exception:
        return None


def detect_audio_dropout(
    wav_or_pcm: Union[Path, str, PcmTuple],
    spoken_text: str,
    *,
    dead_air_rms: float = 0.002,
    speech_rms: float = 0.01,
    excess_gap_sec: float = 0.20,
    max_gap_sec: float = 0.55,
    frame_sec: float = 0.01,
) -> dict[str, Any]:
    """Detect abnormal interior dead-air dropouts inside a synthesized TTS utterance.

    Default thresholds are calibrated against all 28 normal yinxian7 slices (where interior
    punctuation-adjusted excess dead-air max=0.090s and overall max=0.320s).

    Known boundary: when a sentence contains commas whose real pauses are shorter than
    ``0.11s`` dead-air AND ``n_punct >= 1``, a single mid-word ``0.25s`` dropout could fall
    into a punctuation slot. The comma-only outlier heuristic catches the common case where
    ``excess_gap >= 0.11s`` and ``max_gap >= 0.22s`` (0/28 false positives on yinxian7), while
    keeping the rule lightweight without running forced alignment on every slice.
    """
    decoded = _decode_pcm_mono_float(wav_or_pcm)
    if decoded is None:
        return {
            "ok": False,
            "flagged": False,
            "reason": "unreadable_audio",
            "max_dead_air_sec": 0.0,
            "excess_dead_air_sec": 0.0,
            "n_punct": 0,
            "runs_sec": [],
        }
    sr, arr = decoded
    hop = max(1, int(round(sr * frame_sec)))
    n_fr = arr.size // hop
    if n_fr < 10:
        return {
            "ok": True,
            "flagged": False,
            "reason": "too_short",
            "max_dead_air_sec": 0.0,
            "excess_dead_air_sec": 0.0,
            "n_punct": 0,
            "runs_sec": [],
        }
    frames = arr[: n_fr * hop].reshape(n_fr, hop)
    rms = np.sqrt(np.mean(frames ** 2, axis=1))
    speech_idx = np.where(rms > speech_rms)[0]
    if speech_idx.size < 2:
        return {
            "ok": True,
            "flagged": True,
            "reason": "no_speech_energy",
            "max_dead_air_sec": round(n_fr * frame_sec, 3),
            "excess_dead_air_sec": round(n_fr * frame_sec, 3),
            "n_punct": 0,
            "runs_sec": [round(n_fr * frame_sec, 3)],
        }

    inner = rms[int(speech_idx[0]) : int(speech_idx[-1]) + 1] <= dead_air_rms
    runs: list[float] = []
    cur = 0
    for is_silent in inner:
        if is_silent:
            cur += 1
        elif cur > 0:
            runs.append(round(cur * frame_sec, 3))
            cur = 0
    if cur > 0:
        runs.append(round(cur * frame_sec, 3))
    runs.sort(reverse=True)

    trimmed_text = (spoken_text or "").strip().rstrip("。！？!?")
    n_punct = len(_INTERNAL_PUNCT_RE.findall(trimmed_text))
    n_major_punct = len(re.findall(r"[。；！？：]", trimmed_text))
    max_gap = runs[0] if runs else 0.0
    excess_gap = runs[n_punct] if len(runs) > n_punct else 0.0
    comma_slot_outlier = (
        n_major_punct == 0
        and n_punct >= 1
        and len(runs) > n_punct
        and max_gap >= 0.22
        and excess_gap >= 0.11
    )
    flagged = (excess_gap >= excess_gap_sec) or (max_gap >= max_gap_sec) or comma_slot_outlier
    reason = ""
    if excess_gap >= excess_gap_sec:
        reason = f"excess_dead_air={excess_gap:.2f}s>={excess_gap_sec:.2f}s"
    elif max_gap >= max_gap_sec:
        reason = f"max_dead_air={max_gap:.2f}s>={max_gap_sec:.2f}s"
    elif comma_slot_outlier:
        reason = f"comma_slot_outlier(max={max_gap:.2f}s,excess={excess_gap:.2f}s)"

    return {
        "ok": True,
        "flagged": bool(flagged),
        "reason": reason,
        "max_dead_air_sec": round(max_gap, 3),
        "excess_dead_air_sec": round(excess_gap, 3),
        "n_punct": n_punct,
        "runs_sec": runs[:8],
    }


def text_to_pinyin_tokens(text: str, *, normalize_numbers: bool = True) -> list[tuple[str, str]]:
    """Convert text into `(surface_token, toneless_pinyin)` tuples using pypinyin."""
    from pypinyin import Style, lazy_pinyin  # type: ignore[import-not-found]

    src = (text or "").strip()
    if normalize_numbers and src:
        from citeline.produce.scriptwriter import _normalize_spoken_text

        src = _normalize_spoken_text(src)
    tokens: list[tuple[str, str]] = []
    for tok in _TOKEN_RE.findall(src):
        if "\u4e00" <= tok[0] <= "\u9fff":
            py_list = lazy_pinyin(tok, style=Style.NORMAL)
            py = (py_list[0] if py_list else tok).lower()
            tokens.append((tok, py))
        else:
            low = tok.lower()
            tokens.append((tok, low))
    return tokens


def diff_pinyin_sequences(expected_text: str, asr_text: str) -> dict[str, Any]:
    """Compare expected text and ASR transcript by toneless pinyin (avoids homophone false positives).

    IMPORTANT LIMITATION: toneless pinyin (``Style.NORMAL``) cannot detect pure tone misreads
    with identical syllables (e.g. 还 hái/huán, 行 xíng/háng, 差 chā/chà, 没 méi/mò, 应 yīng/yìng).
    Human spot-checking of ``high_risk_pronunciations`` remains mandatory.
    """
    exp_toks = text_to_pinyin_tokens(expected_text, normalize_numbers=True)
    asr_toks = text_to_pinyin_tokens(asr_text, normalize_numbers=True)
    exp_py = [t[1] for t in exp_toks]
    asr_py = [t[1] for t in asr_toks]

    sm = difflib.SequenceMatcher(None, exp_py, asr_py)
    mismatches: list[dict[str, str]] = []
    for tag, i1, i2, j1, j2 in sm.get_opcodes():
        if tag == "equal":
            continue
        mismatches.append(
            {
                "tag": tag,
                "expected_chars": "".join(t[0] for t in exp_toks[i1:i2]),
                "expected_py": " ".join(exp_py[i1:i2]),
                "asr_chars": "".join(t[0] for t in asr_toks[j1:j2]),
                "asr_py": " ".join(asr_py[j1:j2]),
            }
        )
    ratio = sm.ratio() if (exp_py or asr_py) else 1.0
    return {
        "level": "定向抽听提示",
        "flagged": bool(mismatches),
        "similarity": round(ratio, 4),
        "mismatch_ratio": round(1.0 - ratio, 4),
        "expected_pinyin": " ".join(exp_py),
        "asr_pinyin": " ".join(asr_py),
        "asr_text": asr_text,
        "mismatches": mismatches,
    }


def audit_utterance_asr_pinyin(
    wav_path: Path,
    expected_text: str,
    *,
    whisper_model: Any = None,
    model_size: str = "base",
    device: str = "auto",
) -> dict[str, Any]:
    """Transcribe a single PCM WAV with Faster-Whisper and compare against expected text by toneless pinyin.

    Note: toneless pinyin diff catches syllable/word drops and vowel/consonant misreads (e.g. 应→因),
    NOT same-syllable tone flips; keep the human ``high_risk_pronunciations`` checklist mandatory.
    """
    decoded = _decode_pcm_mono_float(wav_path)
    if decoded is None:
        return {"ok": False, "flagged": False, "reason": "unreadable_audio", "level": "定向抽听提示", "mismatches": []}
    sr, arr = decoded
    if sr != 16000 and arr.size > 0:
        new_len = int(round(arr.size * 16000.0 / sr))
        arr = np.interp(
            np.linspace(0.0, arr.size - 1, new_len, dtype=np.float32),
            np.arange(arr.size, dtype=np.float32),
            arr,
        ).astype(np.float32)

    model = whisper_model
    if model is None:
        try:
            from faster_whisper import WhisperModel
        except ImportError:
            return {"ok": False, "flagged": False, "reason": "faster_whisper_not_installed", "level": "定向抽听提示", "mismatches": []}
        if device == "auto":
            for dev, ctype in (("cuda", "float16"), ("cpu", "int8")):
                try:
                    model = WhisperModel(model_size, device=dev, compute_type=ctype)
                    break
                except Exception:
                    continue
        else:
            ctype = "float16" if device == "cuda" else "int8"
            model = WhisperModel(model_size, device=device, compute_type=ctype)
        if model is None:
            return {"ok": False, "flagged": False, "reason": "model_init_failed", "level": "定向抽听提示", "mismatches": []}

    segments, _ = model.transcribe(arr, language="zh", vad_filter=False)
    asr_text = "".join(str(seg.text or "") for seg in segments).strip()
    res = diff_pinyin_sequences(expected_text, asr_text)
    res["ok"] = True
    return res
