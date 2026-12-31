"""Audio QC helpers: calibrated RMS dead-air dropout detection & toneless-pinyin ASR audit."""

from __future__ import annotations

import difflib
import re
import wave
from pathlib import Path
from typing import Any, Callable, Optional, Union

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
    dead_air_rms: Optional[float] = None,
    speech_rms: float = 0.01,
    excess_gap_sec: float = 0.20,
    max_gap_sec: float = 0.55,
    exact_zero_gap_sec: float = 0.18,
    frame_sec: float = 0.01,
    engine: str = "omnivoice",
) -> dict[str, Any]:
    """Detect abnormal interior dead-air dropouts inside a synthesized TTS utterance.

    Default thresholds are calibrated against all 28 normal yinxian7 slices (where interior
    punctuation-adjusted excess dead-air max=0.090s and overall max=0.320s).
    For ``indextts25``, ``dead_air_rms`` defaults to ``0.005`` to account for BigVGAN's
    higher noise floor (``0.0025-0.0045``), and an interior exact-zero gap detector
    catches injected hard-zero chunk boundaries (``|sample| <= 1e-6`` for ``>= 0.18s``,
    above the 120ms intentional intra-sentence stitch pause).
    """
    eff_dead_air_rms = (
        float(dead_air_rms)
        if dead_air_rms is not None
        else (0.005 if (engine or "").strip().lower() == "indextts25" else 0.002)
    )
    decoded = _decode_pcm_mono_float(wav_or_pcm)
    if decoded is None:
        return {
            "ok": False,
            "flagged": False,
            "reason": "unreadable_audio",
            "max_dead_air_sec": 0.0,
            "excess_dead_air_sec": 0.0,
            "exact_zero_gap_sec": 0.0,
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
            "exact_zero_gap_sec": 0.0,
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
            "exact_zero_gap_sec": 0.0,
            "n_punct": 0,
            "runs_sec": [round(n_fr * frame_sec, 3)],
        }

    s_start_fr = int(speech_idx[0])
    s_end_fr = int(speech_idx[-1])
    inner = rms[s_start_fr : s_end_fr + 1] <= eff_dead_air_rms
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

    # Exact-zero silence gap detection inside active speech span (catches chunked zero-padding)
    inner_samples = arr[s_start_fr * hop : min(arr.size, (s_end_fr + 1) * hop)]
    is_zero = np.abs(inner_samples) <= 1e-6
    max_zero_samples = 0
    if is_zero.size > 0 and np.any(is_zero):
        # Fast run-length computation via padded diff
        padded = np.concatenate(([False], is_zero, [False]))
        diffs = np.diff(padded.astype(np.int8))
        starts = np.where(diffs == 1)[0]
        ends = np.where(diffs == -1)[0]
        if starts.size > 0 and ends.size > 0:
            max_zero_samples = int(np.max(ends - starts))
    max_zero_sec = max_zero_samples / float(sr) if sr > 0 else 0.0

    trimmed_text = (spoken_text or "").strip().rstrip("。！？!?")
    n_punct = len(_INTERNAL_PUNCT_RE.findall(trimmed_text))
    n_major_punct = len(re.findall(r"[。；！？：]", trimmed_text))
    max_gap = runs[0] if runs else 0.0
    second_gap = runs[1] if len(runs) > 1 else 0.0
    excess_gap = runs[n_punct] if len(runs) > n_punct else 0.0
    comma_slot_outlier = (
        n_major_punct == 0
        and n_punct >= 2
        and len(runs) > n_punct
        and max_gap >= 0.25
        and excess_gap >= 0.12
        and 0.0 < second_gap <= 0.16
        and max_gap >= 2.0 * second_gap
    )
    zero_gap_flagged = (
        (engine or "").strip().lower() == "indextts25"
        and exact_zero_gap_sec > 0
        and max_zero_sec >= exact_zero_gap_sec
    )
    flagged = (excess_gap >= excess_gap_sec) or (max_gap >= max_gap_sec) or comma_slot_outlier or zero_gap_flagged
    reason = ""
    if zero_gap_flagged:
        reason = f"exact_zero_gap={max_zero_sec:.2f}s>={exact_zero_gap_sec:.2f}s"
    elif excess_gap >= excess_gap_sec:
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
        "exact_zero_gap_sec": round(max_zero_sec, 3),
        "n_punct": n_punct,
        "runs_sec": runs[:8],
    }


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
    weak_drop_ratio: float = 20.0,
    weak_max_decay_ms: float = 80.0,
) -> dict[str, Any]:
    """Detect abrupt trailing waveform cutoffs where active speech drops sharply to silence.

    Returns ``flagged=True`` when:
    - High-energy speech (RMS >= ``hot_rms``) ends with less than ``min_tail_pad_ms`` of
      natural decay buffer and drops sharply to ``<= drop_rms`` within ~30ms;
    - High-energy speech (RMS >= ``max(hot_rms, 0.06)``) crashes to ``<= drop_rms`` within
      ~20ms with no decay (``tail_cliff``);
    - A weaker final syllable (RMS >= ``weak_rms``, e.g. ``tì`` at ~0.03) drops on the
      immediate next frame (``rms[last_active + 1]``) by ``>= weak_drop_ratio`` (20x) to
      ``<= weak_drop_rms`` with less than ``weak_max_decay_ms`` of trailing buffer
      (``weak_tail_cliff``), avoiding false positives on smooth multi-frame decays.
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
    end_rms = float(np.sqrt(np.mean(arr[-min(arr.size, 2 * hop) :] ** 2)))

    hot_idx = np.where(rms >= hot_rms)[0]
    active_idx = np.where(rms >= weak_rms)[0]

    last_hot = int(hot_idx[-1]) if hot_idx.size > 0 else -1
    last_hot_rms = float(rms[last_hot]) if last_hot >= 0 else 0.0
    hot_tail_pad_ms = max(0, n_fr - 1 - last_hot) * frame_ms if last_hot >= 0 else 0.0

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
            and active_min_next <= 0.014
            and float(rms[last_active + 2]) <= 0.001
            and active_tail_pad_ms <= weak_max_decay_ms
        ):
            # Tight 2-frame hard drop (catches line[19]: 0.043 -> 0.013 -> 0.0003)
            # without flagging smooth decays (e.g. a73b68b1: rms[+2] = 0.004 > 0.001).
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

    if last_hot >= 0 and hot_tail_pad_ms < min_tail_pad_ms and end_rms <= drop_rms:
        flagged = True
        reported_ratio = max(hot_drop_ratio, last_hot_rms / max(end_rms, 1e-6))
        reason = f"tail_cutoff(last_hot_rms={last_hot_rms:.3f},end_rms={end_rms:.4f},pad={hot_tail_pad_ms:.0f}ms)"
    elif last_hot >= 0 and drop_after_hot and last_hot_rms >= max(hot_rms, 0.06):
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


def audit_tts_audio(
    wav_or_pcm: Union[Path, str, PcmTuple],
    spoken_text: str,
    *,
    engine: str = "omnivoice",
    key: str = "",
    text: str = "",
    duration_sec: Optional[float] = None,
    cached: bool = False,
    wav_path: Optional[Union[Path, str]] = None,
    wav_name: str = "",
) -> dict[str, Any]:
    """Run combined RMS dead-air dropout, speaking-rate (CPS), and tail-cutoff audit on a TTS clip.

    Returns a structured item dict suitable for ``audio_audit.json["items"][]`` with
    ``flagged=True`` and an aggregated ``reason`` whenever any check fires.
    """
    from citeline.shared.audio_utils import strip_tts_inline_pronunciation

    spk_plain = strip_tts_inline_pronunciation(spoken_text or "")
    drop_info = detect_audio_dropout(wav_or_pcm, spk_plain, engine=engine)
    decoded = _decode_pcm_mono_float(wav_or_pcm)
    if decoded is None:
        tail_info: dict[str, Any] = {
            "ok": False,
            "flagged": False,
            "reason": "unreadable_audio",
            "tail_pad_ms": 0.0,
            "last_hot_rms": 0.0,
            "end_rms": 0.0,
        }
        eff_dur = max(0.05, float(duration_sec or 0.05))
    else:
        sr, arr = decoded
        tail_info = detect_tail_cutoff(arr, sr)
        raw_dur = (arr.size / float(sr)) if sr > 0 else 0.05
        eff_dur = max(0.05, float(duration_sec) if duration_sec is not None else raw_dur)

    cn_count = len(re.findall(r"[\u4e00-\u9fff0-9]", spk_plain))
    cps = cn_count / eff_dur
    rate_bad = cn_count >= 10 and (cps < 2.1 or cps > 8.5)

    reasons: list[str] = []
    if drop_info.get("flagged"):
        reasons.append(str(drop_info.get("reason") or "dropout"))
    if tail_info.get("flagged"):
        reasons.append(str(tail_info.get("reason") or "tail_cutoff"))
    if rate_bad:
        reasons.append(f"cps={cps:.2f}")

    return {
        "key": key,
        "text": (text or spk_plain)[:40],
        "cps": round(cps, 2),
        "dropout": drop_info,
        "tail_cutoff": tail_info,
        "flagged": bool(reasons),
        "reason": "; ".join(reasons),
        "cached": bool(cached),
        "wav_path": str(wav_path) if wav_path else "",
        "wav_name": wav_name,
    }


_CHINESE_DIGIT_MAP = ("零", "一", "二", "三", "四", "五", "六", "七", "八", "九")


def _int_to_zh_simple(n: int) -> str:
    """Convert non-negative integer into natural spoken Chinese for ASR audit comparison."""
    if n < 0:
        return "负" + _int_to_zh_simple(-n)
    if n < 10:
        return _CHINESE_DIGIT_MAP[n]
    if n < 20:
        return "十" if n == 10 else f"十{_CHINESE_DIGIT_MAP[n % 10]}"
    if n < 100:
        tens, rem = divmod(n, 10)
        return f"{_CHINESE_DIGIT_MAP[tens]}十" + ("" if rem == 0 else _CHINESE_DIGIT_MAP[rem])
    if n < 1000:
        hundreds, rem = divmod(n, 100)
        if rem == 0:
            return f"{_CHINESE_DIGIT_MAP[hundreds]}百"
        if rem < 10:
            return f"{_CHINESE_DIGIT_MAP[hundreds]}百零{_CHINESE_DIGIT_MAP[rem]}"
        return f"{_CHINESE_DIGIT_MAP[hundreds]}百{_int_to_zh_simple(rem)}"
    if n < 10000:
        thousands, rem = divmod(n, 1000)
        if rem == 0:
            return f"{_CHINESE_DIGIT_MAP[thousands]}千"
        if rem < 100:
            return f"{_CHINESE_DIGIT_MAP[thousands]}千零{_int_to_zh_simple(rem)}"
        return f"{_CHINESE_DIGIT_MAP[thousands]}千{_int_to_zh_simple(rem)}"
    if n < 100_000_000:
        wan, rem = divmod(n, 10000)
        if rem == 0:
            return f"{_int_to_zh_simple(wan)}万"
        if rem < 1000:
            return f"{_int_to_zh_simple(wan)}万零{_int_to_zh_simple(rem)}"
        return f"{_int_to_zh_simple(wan)}万{_int_to_zh_simple(rem)}"
    yi, rem = divmod(n, 100_000_000)
    if rem == 0:
        return f"{_int_to_zh_simple(yi)}亿"
    if rem < 10_000_000:
        return f"{_int_to_zh_simple(yi)}亿零{_int_to_zh_simple(rem)}"
    return f"{_int_to_zh_simple(yi)}亿{_int_to_zh_simple(rem)}"


def _normalize_all_numbers_for_audit(text: str) -> str:
    """Normalize Traditional->Simplified Chinese and all Arabic numbers/decimals/percents for audit."""
    src = (text or "").strip()
    if not src:
        return ""
    try:
        import zhconv  # type: ignore[import-not-found]

        src = zhconv.convert(src, "zh-cn")
    except Exception:
        pass

    from citeline.produce.scriptwriter import _normalize_spoken_text

    src = _normalize_spoken_text(src)

    def _repl_pct(m: re.Match[str]) -> str:
        raw_num = m.group(1)
        if "." in raw_num:
            ip, fp = raw_num.split(".", 1)
            fp_zh = "".join(_CHINESE_DIGIT_MAP[int(c)] for c in fp)
            return f"百分之{_int_to_zh_simple(int(ip))}点{fp_zh}"
        return f"百分之{_int_to_zh_simple(int(raw_num))}"

    def _repl_dec(m: re.Match[str]) -> str:
        ip, fp = m.group(1), m.group(2)
        fp_zh = "".join(_CHINESE_DIGIT_MAP[int(c)] for c in fp)
        return f"{_int_to_zh_simple(int(ip))}点{fp_zh}"

    def _repl_int(m: re.Match[str]) -> str:
        raw = m.group(0)
        if len(raw) == 4 and (raw.startswith("19") or raw.startswith("20")):
            return "".join(_CHINESE_DIGIT_MAP[int(c)] for c in raw)
        return _int_to_zh_simple(int(raw))

    src = re.sub(r"(\d+(?:\.\d+)?)%", _repl_pct, src)
    src = re.sub(r"(\d+)\.(\d+)", _repl_dec, src)
    src = re.sub(r"\d+", _repl_int, src)
    return src


_CHUNK_RE = re.compile(r"[\u4e00-\u9fff]+|[A-Za-z0-9]+")


def text_to_pinyin_tokens(text: str, *, normalize_numbers: bool = True) -> list[tuple[str, str]]:
    """Convert text into `(surface_token, toneless_pinyin)` tuples using word-level pypinyin context."""
    from pypinyin import Style, lazy_pinyin  # type: ignore[import-not-found]
    from citeline.shared.audio_utils import strip_tts_inline_pronunciation

    src = strip_tts_inline_pronunciation((text or "").strip())
    if normalize_numbers and src:
        src = _normalize_all_numbers_for_audit(src)
    tokens: list[tuple[str, str]] = []
    for chunk in _CHUNK_RE.findall(src):
        if "\u4e00" <= chunk[0] <= "\u9fff":
            py_list = lazy_pinyin(chunk, style=Style.NORMAL)
            if len(py_list) == len(chunk):
                for ch, py in zip(chunk, py_list):
                    tokens.append((ch, py.lower()))
            else:
                for ch in chunk:
                    py_one = lazy_pinyin(ch, style=Style.NORMAL)
                    tokens.append((ch, (py_one[0] if py_one else ch).lower()))
        else:
            low = chunk.lower()
            tokens.append((chunk, low))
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
    homophone_word_warnings: list[dict[str, str]] = []
    for tag, i1, i2, j1, j2 in sm.get_opcodes():
        if tag == "equal":
            # Detect multi-char homophone word replacements missed by toneless pinyin (e.g. 四时令 -> 四十令)
            run_e: list[str] = []
            run_a: list[str] = []
            run_py: list[str] = []
            for k in range(i2 - i1):
                ec, ep = exp_toks[i1 + k]
                ac, ap = asr_toks[j1 + k]
                is_cjk_diff = (
                    ec != ac
                    and len(ec) == 1
                    and len(ac) == 1
                    and "\u4e00" <= ec <= "\u9fff"
                    and "\u4e00" <= ac <= "\u9fff"
                )
                if is_cjk_diff:
                    run_e.append(ec)
                    run_a.append(ac)
                    run_py.append(ep)
                else:
                    if len(run_e) >= 2:
                        homophone_word_warnings.append(
                            {
                                "tag": "homophone_replace",
                                "expected_chars": "".join(run_e),
                                "expected_py": " ".join(run_py),
                                "asr_chars": "".join(run_a),
                                "asr_py": " ".join(run_py),
                            }
                        )
                    run_e, run_a, run_py = [], [], []
            if len(run_e) >= 2:
                homophone_word_warnings.append(
                    {
                        "tag": "homophone_replace",
                        "expected_chars": "".join(run_e),
                        "expected_py": " ".join(run_py),
                        "asr_chars": "".join(run_a),
                        "asr_py": " ".join(run_py),
                    }
                )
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
    if mismatches:
        level = "定向抽听提示"
        severity = "warning"
        flagged = True
        out_mismatches = mismatches
    elif homophone_word_warnings:
        # Pure homophone replacements (mismatch_ratio == 0) are downgraded to info so they
        # never drown out genuine syllable/character misreads, while staying traceable.
        level = "同音词复核提示"
        severity = "info"
        flagged = False
        out_mismatches = homophone_word_warnings
    else:
        level = "定向抽听提示"
        severity = "ok"
        flagged = False
        out_mismatches = []
    return {
        "level": level,
        "severity": severity,
        "flagged": flagged,
        "similarity": round(ratio, 4),
        "mismatch_ratio": round(1.0 - ratio, 4),
        "expected_pinyin": " ".join(exp_py),
        "asr_pinyin": " ".join(asr_py),
        "asr_text": asr_text,
        "mismatches": out_mismatches,
        "homophone_word_warnings": homophone_word_warnings,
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


def format_pinyin_mismatches(mismatches: list[dict[str, Any]], *, max_items: int = 4) -> str:
    """Render toneless-pinyin diff opcodes into a concise Chinese hint for review tables."""
    parts: list[str] = []
    for item in mismatches[:max_items]:
        tag = str(item.get("tag") or "")
        exp_c = str(item.get("expected_chars") or "")
        exp_p = str(item.get("expected_py") or "")
        asr_c = str(item.get("asr_chars") or "")
        asr_p = str(item.get("asr_py") or "")
        if tag == "delete":
            parts.append(f"疑似吞字「{exp_c}」({exp_p})")
        elif tag == "insert":
            parts.append(f"多读「{asr_c}」({asr_p})")
        else:
            parts.append(f"「{exp_c}」({exp_p})→「{asr_c}」({asr_p})")
    if not parts:
        return ""
    suffix = f" 等{len(mismatches)}处" if len(mismatches) > max_items else ""
    return "；".join(parts) + suffix


def _fmt_mm_ss(sec: float) -> str:
    s = max(0, int(round(float(sec))))
    return f"{s // 60:02d}:{s % 60:02d}"


def build_asr_hotword_context(max_chars: int = 240) -> str:
    """Build a compact domain hotword string from `config/tts_pronunciation.yaml`.

    Never passes expected sentence text (which would mask genuine misreads); supplies
    only recurring proper nouns / polyphone terms to improve Qwen3-ASR stability.
    """
    try:
        from citeline.shared.audio_utils import load_tts_watchwords

        words = [str(w).strip() for w in load_tts_watchwords() if str(w).strip()]
    except Exception:
        return ""
    picked: list[str] = []
    total = 0
    seen: set[str] = set()
    for w in words:
        if w in seen or len(w) < 2:
            continue
        add_len = len(w) + (1 if picked else 0)
        if total + add_len > max_chars:
            break
        seen.add(w)
        picked.append(w)
        total += add_len
    return "、".join(picked)


def _run_qwen3_asr_subprocess(
    utterances: list[dict[str, Any]],
    *,
    gpu_python: str,
    model_id: str = "Qwen/Qwen3-ASR-0.6B",
    context: Optional[str] = None,
) -> Optional[dict[str, str]]:
    """Batch-transcribe utterances in isolated CUDA Python via `qwen3_worker.py --mode asr`."""
    import json
    import subprocess
    import tempfile
    from citeline.audio.tts_backend import QWEN3_WORKER_SCRIPT

    if not Path(gpu_python).is_file() or not QWEN3_WORKER_SCRIPT.is_file():
        return None
    req_items = []
    for idx, utt in enumerate(utterances):
        raw_wav = utt.get("wav_path")
        if raw_wav and Path(str(raw_wav)).is_file():
            req_key = str(utt.get("key") or f"__idx_{idx}")
            req_items.append({"key": req_key, "wav_path": str(raw_wav)})
    if not req_items:
        return {}
    eff_context = build_asr_hotword_context() if context is None else str(context).strip()
    payload: dict[str, Any] = {"items": req_items}
    if eff_context:
        payload["context"] = eff_context
    with tempfile.TemporaryDirectory(prefix="citeline_qwen3_asr_") as tmp_dir:
        tmp_root = Path(tmp_dir)
        in_json = tmp_root / "in.json"
        out_json = tmp_root / "out.json"
        in_json.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        proc = subprocess.run(
            [gpu_python, str(QWEN3_WORKER_SCRIPT), "--mode", "asr", "--in-json", str(in_json), "--out-json", str(out_json), "--model", model_id],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
        if proc.returncode != 0 or not out_json.is_file():
            return None
        data = json.loads(out_json.read_text(encoding="utf-8"))
        return {str(r.get("key") or ""): str(r.get("text") or "") for r in (data.get("results") or [])}


def run_pinyin_asr_audit_for_utterances(
    utterances: list[dict[str, Any]],
    *,
    asr_auditor: Optional[Callable[[Path, str], dict[str, Any]]] = None,
    whisper_model: Any = None,
    model_size: str = "base",
    device: str = "auto",
    asr_engine: str = "auto",
    gpu_python: Optional[str] = None,
    review_reel_dir: Optional[Path] = None,
    audio_audit_items: Optional[list[dict[str, Any]]] = None,
    high_risk_items: Optional[list[dict[str, Any]]] = None,
    max_reel_sec: float = 60.0,
) -> dict[str, Any]:
    """Run toneless-pinyin ASR audit across utterances and return structured anomaly rows.

    In ``auto`` / ``qwen3`` mode, prefers isolated CUDA ``Qwen3-ASR-0.6B`` via
    ``CITELINE_GPU_PYTHON`` (single batched model load). Gracefully falls back to
    ``faster-whisper`` in ``auto`` mode when CUDA worker is unavailable.
    When ``review_reel_dir`` is provided, also builds ``pronunciation_review_reel.wav``
    + JSON index (filtering out pure homophones and skipping gracefully if empty).
    """
    import os
    from citeline.shared.review_reel import (
        build_review_reel_from_utterances,
        is_pure_homophone_asr,
    )

    if not utterances:
        return {
            "ok": True,
            "status": "empty",
            "asr_backend": "none",
            "audited_count": 0,
            "flagged_count": 0,
            "homophone_info_count": 0,
            "asr_anomalies": [],
            "homophone_info_items": [],
            "by_key": {},
        }

    eff_engine = (asr_engine or "auto").strip().lower()
    eff_gpu_py = gpu_python or os.getenv("CITELINE_GPU_PYTHON") or ""
    if not eff_gpu_py and not os.getenv("PYTEST_CURRENT_TEST"):
        from citeline.audio.tts_backend import DEFAULT_GPU_PYTHON

        if Path(DEFAULT_GPU_PYTHON).is_file():
            eff_gpu_py = DEFAULT_GPU_PYTHON
    qwen_transcripts: Optional[dict[str, str]] = None
    asr_backend = "custom" if asr_auditor is not None else "faster_whisper"

    if asr_auditor is None and whisper_model is None and eff_engine in ("auto", "qwen3"):
        if eff_gpu_py:
            try:
                qwen_transcripts = _run_qwen3_asr_subprocess(utterances, gpu_python=eff_gpu_py)
            except Exception:
                qwen_transcripts = None
            if qwen_transcripts is not None:
                asr_backend = "qwen3_asr"
            elif eff_engine == "qwen3":
                return {
                    "ok": False,
                    "status": "skipped:qwen3_asr_failed",
                    "asr_backend": "qwen3_asr",
                    "audited_count": 0,
                    "flagged_count": 0,
                    "asr_anomalies": [],
                    "by_key": {},
                }
        elif eff_engine == "qwen3":
            return {
                "ok": False,
                "status": "skipped:qwen3_gpu_python_missing",
                "asr_backend": "qwen3_asr",
                "audited_count": 0,
                "flagged_count": 0,
                "asr_anomalies": [],
                "by_key": {},
            }

    model = whisper_model
    if asr_auditor is None and qwen_transcripts is None and model is None:
        try:
            from faster_whisper import WhisperModel
        except ImportError:
            return {
                "ok": False,
                "status": "skipped:faster_whisper_not_installed",
                "asr_backend": "none",
                "audited_count": 0,
                "flagged_count": 0,
                "asr_anomalies": [],
                "by_key": {},
            }
        if device == "auto":
            for dev, ctype in (("cuda", "float16"), ("cpu", "int8")):
                try:
                    model = WhisperModel(model_size, device=dev, compute_type=ctype)
                    break
                except Exception:
                    continue
        else:
            ctype = "float16" if device == "cuda" else "int8"
            try:
                model = WhisperModel(model_size, device=device, compute_type=ctype)
            except Exception:
                model = None
        if model is None:
            return {
                "ok": False,
                "status": "skipped:model_init_failed",
                "asr_backend": "none",
                "audited_count": 0,
                "flagged_count": 0,
                "asr_anomalies": [],
                "by_key": {},
            }

    audited_count = 0
    asr_anomalies: list[dict[str, Any]] = []
    homophone_info_items: list[dict[str, Any]] = []
    by_key: dict[str, dict[str, Any]] = {}

    for utt_idx, utt in enumerate(utterances):
        raw_wav = utt.get("wav_path")
        if not raw_wav:
            continue
        wav_p = Path(str(raw_wav))
        if not wav_p.is_file():
            continue
        expected = str(utt.get("spoken_text") or utt.get("text") or "").strip()
        if not expected:
            continue
        try:
            if asr_auditor is not None:
                res = asr_auditor(wav_p, expected)
            elif qwen_transcripts is not None:
                lookup_key = str(utt.get("key") or f"__idx_{utt_idx}")
                if lookup_key not in qwen_transcripts:
                    continue
                res = diff_pinyin_sequences(expected, qwen_transcripts[lookup_key])
                res["ok"] = True
            else:
                res = audit_utterance_asr_pinyin(wav_p, expected, whisper_model=model)
        except Exception as exc:
            res = {"ok": False, "flagged": False, "reason": f"asr_error:{exc}", "mismatches": []}

        if not isinstance(res, dict) or not res.get("ok", True):
            continue
        audited_count += 1

        pure_homo = is_pure_homophone_asr(res)
        has_homo_warnings = bool(res.get("homophone_word_warnings"))
        if res.get("flagged") and not pure_homo:
            a_sec = float(utt.get("a") or 0.0)
            b_sec = float(utt.get("b") or a_sec)
            key = str(utt.get("key") or "")
            disp = str(utt.get("text") or expected)
            mismatches = list(res.get("mismatches") or [])
            detail = (
                str(res.get("reason") or "").strip()
                or str(res.get("diff") or "").strip()
                or format_pinyin_mismatches(mismatches)
                or "拼音差异"
            )
            row = {
                "i": int(utt.get("i") or 0),
                "key": key,
                "a": round(a_sec, 3),
                "b": round(b_sec, 3),
                "mm_ss": _fmt_mm_ss(a_sec),
                "text": disp[:60],
                "spoken_text": expected[:60],
                "wav_path": str(wav_p),
                "wav_name": wav_p.name,
                "level": str(res.get("level") or "定向抽听提示"),
                "severity": str(res.get("severity") or "warning"),
                "flagged": True,
                "reason": detail,
                "diff": detail,
                "similarity": res.get("similarity"),
                "mismatch_ratio": res.get("mismatch_ratio"),
                "asr_text": str(res.get("asr_text") or ""),
                "mismatches": mismatches,
            }
            asr_anomalies.append(row)
            if key and key not in by_key:
                by_key[key] = {
                    "flagged": True,
                    "severity": row["severity"],
                    "level": row["level"],
                    "reason": detail,
                    "diff": detail,
                    "similarity": row["similarity"],
                    "mismatch_ratio": row["mismatch_ratio"],
                    "asr_text": row["asr_text"],
                    "mismatches": mismatches,
                }
        elif pure_homo and (res.get("flagged") or has_homo_warnings):
            a_sec = float(utt.get("a") or 0.0)
            b_sec = float(utt.get("b") or a_sec)
            key = str(utt.get("key") or "")
            disp = str(utt.get("text") or expected)
            mismatches = list(res.get("mismatches") or res.get("homophone_word_warnings") or [])
            detail = (
                str(res.get("reason") or "").strip()
                or str(res.get("diff") or "").strip()
                or format_pinyin_mismatches(mismatches)
                or "同音词复核"
            )
            homophone_info_items.append(
                {
                    "i": int(utt.get("i") or 0),
                    "key": key,
                    "a": round(a_sec, 3),
                    "b": round(b_sec, 3),
                    "mm_ss": _fmt_mm_ss(a_sec),
                    "text": disp[:60],
                    "spoken_text": expected[:60],
                    "wav_path": str(wav_p),
                    "wav_name": wav_p.name,
                    "level": "同音词复核提示",
                    "severity": "info",
                    "flagged": False,
                    "reason": detail,
                    "diff": detail,
                    "similarity": res.get("similarity"),
                    "mismatch_ratio": res.get("mismatch_ratio", 0.0),
                    "asr_text": str(res.get("asr_text") or ""),
                    "mismatches": mismatches,
                    "homophone_word_warnings": list(res.get("homophone_word_warnings") or mismatches),
                }
            )

    out_payload: dict[str, Any] = {
        "ok": True,
        "status": "completed",
        "asr_backend": asr_backend,
        "audited_count": audited_count,
        "flagged_count": len(asr_anomalies),
        "homophone_info_count": len(homophone_info_items),
        "asr_anomalies": asr_anomalies,
        "homophone_info_items": homophone_info_items,
        "by_key": by_key,
    }
    if review_reel_dir is not None:
        try:
            reel_info = build_review_reel_from_utterances(
                Path(review_reel_dir),
                utterances,
                asr_anomalies=asr_anomalies,
                audio_audit_items=audio_audit_items,
                high_risk_items=high_risk_items,
                max_reel_sec=max_reel_sec,
            )
            out_payload["review_reel_wav"] = reel_info.get("reel_wav")
            out_payload["review_reel_json"] = reel_info.get("reel_json")
            out_payload["review_reel_duration_sec"] = reel_info.get("duration_sec", 0.0)
        except Exception:
            out_payload["review_reel_wav"] = None
            out_payload["review_reel_json"] = None
            out_payload["review_reel_duration_sec"] = 0.0
    return out_payload


from citeline.shared.review_reel import (  # noqa: E402, F401
    build_pronunciation_review_reel,
    build_review_reel_from_utterances,
)
