"""Subtitle timestamp alignment with Qwen3-ForcedAligner-0.6B (preferred) and Faster-Whisper fallback."""

from __future__ import annotations

import logging
import os
import re
import tempfile
import wave
from pathlib import Path
from typing import Any, Optional

DEFAULT_QWEN3_ALIGNER_MODEL = "Qwen/Qwen3-ForcedAligner-0.6B"
_DEFAULT_PRON_YAML = Path(__file__).resolve().parents[3] / "config" / "tts_pronunciation.yaml"
_JIEBA_READY = False
_JIEBA_EXTRA_ADDED: set[str] = set()


def _sanitize_aligned_words(
    words: list[tuple[str, float, float]],
    *,
    group_start: float,
    group_end: float,
    min_span_sec: float = 0.02,
) -> list[tuple[str, float, float]]:
    """Clean zero-duration `[t, t]` spans and enforce monotonic bounds inside `[group_start, group_end]`."""
    cleaned: list[tuple[str, float, float]] = []
    prev_end = group_start
    for txt, a, b in words:
        s = max(group_start, min(group_end, float(a)))
        e = max(group_start, min(group_end, float(b)))
        if s < prev_end:
            s = prev_end
        if e <= s:
            e = min(group_end, s + min_span_sec)
        cleaned.append((str(txt or ""), round(s, 4), round(e, 4)))
        prev_end = e
    return cleaned


def _norm_chars(text: str) -> str:
    return re.sub(r"[^\u4e00-\u9fffA-Za-z0-9]+", "", (text or "").lower())


def _align_group_clauses_from_words(
    clauses: list[dict[str, Any]],
    words: list[tuple[str, float, float]],
    group_start: float,
    group_end: float,
    *,
    lead_sec: float = 0.12,
) -> list[dict[str, Any]]:
    """Refine intra-group clause boundaries using word-level timestamps strictly inside [group_start, group_end].

    Applies a small broadcast subtitle lead (`lead_sec`, default 0.12s) so each new subtitle line
    appears right at the breath onset before the spoken syllable instead of lagging behind speech.
    """
    if len(clauses) <= 1 or not words:
        return clauses

    # Flatten transcribed words into character-level (char, start, end) timeline
    char_times: list[tuple[str, float, float]] = []
    for w_txt, w_a, w_b in words:
        norm = _norm_chars(w_txt)
        if not norm:
            continue
        span = max(0.01, w_b - w_a)
        step = span / len(norm)
        for idx, ch in enumerate(norm):
            char_times.append((ch, w_a + idx * step, w_a + (idx + 1) * step))

    if len(char_times) < 4:
        return clauses

    full_asr = "".join(c[0] for c in char_times)
    out = [dict(c) for c in clauses]
    cursor_char = 0
    boundaries: list[float] = [group_start]

    for c_idx in range(len(out) - 1):
        # Match against spoken_text (dual-track digits/units) while never modifying display text
        cl_norm = _norm_chars(str(out[c_idx].get("spoken_text") or out[c_idx].get("text") or ""))
        remaining_slots = len(out) - 1 - c_idx
        avail = max(0.01, group_end - boundaries[-1])
        step_floor = min(0.15, avail / (remaining_slots + 1.5))
        lo_b = boundaries[-1] + step_floor
        hi_b = max(lo_b, group_end - step_floor * remaining_slots)

        if not cl_norm:
            orig_b = max(lo_b, min(hi_b, float(out[c_idx]["b"])))
            boundaries.append(round(orig_b, 3))
            continue

        # Search for clause tail anchor in remaining ASR char stream
        tail = cl_norm[-min(6, len(cl_norm)) :]
        expected_pos = min(len(full_asr) - 1, cursor_char + len(cl_norm))
        win_lo = max(cursor_char + 1, expected_pos - 8)
        win_hi = min(len(full_asr), expected_pos + 10)
        window = full_asr[win_lo:win_hi]

        matched_end_char: Optional[int] = None
        for probe_len in (min(6, len(tail)), 4, 3, 2):
            if probe_len < 2:
                break
            sub = tail[-probe_len:]
            pos = window.find(sub)
            if pos != -1:
                matched_end_char = win_lo + pos + probe_len - 1
                break

        if matched_end_char is not None and 0 <= matched_end_char < len(char_times):
            prev_end = float(char_times[matched_end_char][2])
            if matched_end_char + 1 < len(char_times):
                next_start = float(char_times[matched_end_char + 1][1])
                # Place cut at breath midpoint or slightly ahead of next syllable onset
                raw_cut = min(next_start - lead_sec, 0.5 * (prev_end + next_start))
            else:
                raw_cut = prev_end - lead_sec * 0.5
            t_boundary = round(raw_cut, 3)
            # Clamp strictly inside group bounds with adaptive floor so ultra-short groups never invert (a > b)
            t_boundary = max(lo_b, min(hi_b, t_boundary))
            boundaries.append(round(t_boundary, 3))
            cursor_char = matched_end_char + 1
        else:
            # Graceful fallback to original acoustic weight boundary
            orig_b = max(lo_b, min(hi_b, float(out[c_idx]["b"])))
            boundaries.append(round(orig_b, 3))
            cursor_char = min(len(full_asr), cursor_char + len(cl_norm))

    boundaries.append(group_end)
    for idx in range(len(out)):
        out[idx]["a"] = round(boundaries[idx], 3)
        out[idx]["b"] = round(boundaries[idx + 1], 3)
    return out


def _is_readable_pcm_wav(audio_path: Path) -> bool:
    """Fast header check so stub/corrupt WAV files never trigger heavy torch/whisper imports."""
    try:
        with wave.open(str(audio_path), "rb") as wf:
            return wf.getnframes() > 0 and wf.getframerate() > 0
    except Exception:
        return False


def align_manifest_subtitles_with_whisper(
    manifest: dict[str, Any],
    audio_path: Path,
    *,
    model_size: str = "base",
    device: str = "auto",
    lead_sec: float = 0.12,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Use local Faster-Whisper word timestamps to refine sub-sentence subtitle timing inside each tts_group.

    Returns `(updated_manifest, stats)`. If `faster_whisper` is unavailable or fails, returns original manifest cleanly.
    """
    sentences: list[dict[str, Any]] = manifest.get("sentences") or []
    if not sentences or not Path(audio_path).is_file() or not _is_readable_pcm_wav(Path(audio_path)):
        return manifest, {"aligned": False, "reason": "no_sentences_or_audio"}

    os.environ.setdefault("KMP_DUPLICATE_LIB_OK", "TRUE")
    try:
        from faster_whisper import WhisperModel
    except ImportError:
        return manifest, {"aligned": False, "reason": "faster_whisper_not_installed"}

    model = None
    used_device = device
    if device == "auto":
        for dev, ctype in (("cuda", "float16"), ("cpu", "int8")):
            try:
                model = WhisperModel(model_size, device=dev, compute_type=ctype)
                used_device = dev
                break
            except Exception:
                continue
    else:
        ctype = "float16" if device == "cuda" else "int8"
        try:
            model = WhisperModel(model_size, device=device, compute_type=ctype)
        except Exception as exc:
            return manifest, {"aligned": False, "reason": f"model_load_failed: {exc}"}

    if model is None:
        return manifest, {"aligned": False, "reason": "model_init_failed"}

    try:
        import wave
        import numpy as np

        # Decode PCM WAV directly into 16kHz mono float32 numpy array (bypasses PyAV version quirks)
        with wave.open(str(audio_path), "rb") as wf:
            nch = wf.getnchannels()
            sw = wf.getsampwidth()
            sr = wf.getframerate()
            raw = wf.readframes(wf.getnframes())
        if sw == 2:
            arr = np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768.0
        else:
            arr = np.frombuffer(raw, dtype=np.int32).astype(np.float32) / 2147483648.0
        if nch > 1:
            arr = arr.reshape(-1, nch).mean(axis=1)
        if sr != 16000 and arr.size > 0:
            new_len = int(round(arr.size * 16000.0 / sr))
            arr = np.interp(
                np.linspace(0.0, arr.size - 1, new_len, dtype=np.float32),
                np.arange(arr.size, dtype=np.float32),
                arr,
            ).astype(np.float32)

        segments, _ = model.transcribe(
            arr,
            language="zh",
            word_timestamps=True,
            vad_filter=False,
        )
        all_words: list[tuple[str, float, float]] = []
        for seg in segments:
            for w in (seg.words or []):
                all_words.append((str(w.word or ""), float(w.start), float(w.end)))
    except Exception as exc:
        return manifest, {"aligned": False, "reason": f"transcribe_failed: {exc}"}

    if not all_words:
        return manifest, {"aligned": False, "reason": "empty_transcript"}

    # Group sentences by tts_group and align each multi-clause group independently
    grouped_indices: dict[Any, list[int]] = {}
    for idx, s in enumerate(sentences):
        g = (str(s.get("chapter_id") or ""), s.get("tts_group", idx))
        grouped_indices.setdefault(g, []).append(idx)

    updated = [dict(s) for s in sentences]
    adjusted_groups = 0
    for g_idxs in grouped_indices.values():
        if len(g_idxs) <= 1:
            continue
        g_start = float(updated[g_idxs[0]]["a"])
        g_end = float(updated[g_idxs[-1]]["b"])
        g_words = [(w, a, b) for (w, a, b) in all_words if b >= g_start - 0.15 and a <= g_end + 0.15]
        if not g_words:
            continue
        clauses = [updated[i] for i in g_idxs]
        aligned = _align_group_clauses_from_words(clauses, g_words, g_start, g_end, lead_sec=lead_sec)
        for i, new_c in zip(g_idxs, aligned):
            updated[i] = new_c
        adjusted_groups += 1

    # Also apply a subtle broadcast lead to group-start boundaries (except the very first sentence at 0.0s)
    # so new sentences appear slightly before the first spoken syllable during the inter-sentence pause.
    if lead_sec > 0.0 and len(updated) > 1:
        for idx in range(1, len(updated)):
            if updated[idx].get("tts_group") != updated[idx - 1].get("tts_group"):
                prev_b = float(updated[idx - 1]["b"])
                cur_a = float(updated[idx]["a"])
                gap = cur_a - prev_b
                if gap > 0.06:
                    shift = min(lead_sec, gap * 0.65)
                    updated[idx]["a"] = round(cur_a - shift, 3)

    new_manifest = dict(manifest)
    new_manifest["sentences"] = updated
    return new_manifest, {
        "aligned": True,
        "backend": "whisper",
        "device": used_device,
        "model": model_size,
        "words_detected": len(all_words),
        "adjusted_groups": adjusted_groups,
        "lead_sec": lead_sec,
    }


_PROSODY_PUNCT_RE = re.compile(r"[，。；：？！、（）()“”‘’《》【】「」『』—\-,.!?;:\s]")
_FUNCTION_BOUNDARY_CHARS = set("的了是在但而且却就也都还并被把对向给为着过呢吗吧和与或这那其于之以")
_PURE_CJK_WORD_RE = re.compile(r"^[\u4e00-\u9fff]{2,}$")


def _load_pron_dict_words(pron_yaml_path: Optional[Path] = None) -> list[str]:
    """Load multi-char pure-CJK terms from `config/tts_pronunciation.yaml` for custom jieba dict."""
    p = pron_yaml_path or _DEFAULT_PRON_YAML
    if not p.is_file():
        return []
    try:
        import yaml

        data = yaml.safe_load(p.read_text(encoding="utf-8")) or {}
    except Exception:
        return []
    words: list[str] = []
    repl = data.get("replacements") or {}
    if isinstance(repl, dict):
        for k in repl.keys():
            w = str(k).strip()
            if _PURE_CJK_WORD_RE.match(w):
                words.append(w)
    for item in data.get("watchwords") or []:
        w = str(item).strip()
        if _PURE_CJK_WORD_RE.match(w):
            words.append(w)
    return words


def _ensure_jieba_dict(
    extra_words: Optional[list[str]] = None,
    *,
    pron_yaml_path: Optional[Path] = None,
) -> Any:
    """Lazily initialize `jieba` with custom pronunciation-dict words; return module or None."""
    global _JIEBA_READY
    try:
        import jieba  # type: ignore[import-not-found]
    except ImportError:
        return None
    if not _JIEBA_READY:
        jieba.setLogLevel(logging.WARNING)
        for w in _load_pron_dict_words(pron_yaml_path):
            jieba.add_word(w, freq=10000)
            _JIEBA_EXTRA_ADDED.add(w)
        _JIEBA_READY = True
    if extra_words:
        for raw in extra_words:
            w = str(raw or "").strip()
            if _PURE_CJK_WORD_RE.match(w) and w not in _JIEBA_EXTRA_ADDED:
                jieba.add_word(w, freq=10000)
                _JIEBA_EXTRA_ADDED.add(w)
    return jieba


def detect_intraword_prosody_splits(
    full_text: str,
    aligned_words: list[tuple[str, float, float]],
    *,
    gap_threshold_sec: float = 0.14,
    high_gap_sec: float = 0.30,
    extra_words: Optional[list[str]] = None,
    pron_yaml_path: Optional[Path] = None,
) -> list[dict[str, Any]]:
    """Detect abnormal mid-word silences from Qwen3 character-level timestamps.

    When `jieba` is available (default dependency), tokenizes `full_text` with custom
    terms from `config/tts_pronunciation.yaml` loaded into the dictionary, and reports
    a split **only** when two strictly adjacent CJK characters (`p2 == p1 + 1`) fall
    inside the exact same multi-char `jieba` word span with `gap > gap_threshold_sec`.
    Falls back cleanly to the pure-stdlib no-punctuation heuristic if `jieba` is missing.
    """
    src = str(full_text or "")
    if not src or len(aligned_words) < 2:
        return []

    # Flatten aligned tokens into single characters with timestamps
    char_items: list[tuple[str, float, float]] = []
    for txt, a, b in aligned_words:
        norm = _norm_chars(txt)
        if not norm:
            continue
        span = max(0.01, float(b) - float(a))
        step = span / len(norm)
        for idx, ch in enumerate(norm):
            char_items.append((ch, float(a) + idx * step, float(a) + (idx + 1) * step))

    if len(char_items) < 2:
        return []

    # Map character timestamps sequentially back onto positions in `src`
    src_pos: list[int] = []
    cursor = 0
    for ch, _, _ in char_items:
        found = -1
        win_end = min(len(src), cursor + 8)
        for j in range(cursor, win_end):
            if src[j].lower() == ch:
                found = j
                break
        if found != -1:
            src_pos.append(found)
            cursor = found + 1
        else:
            src_pos.append(-1)

    jb = _ensure_jieba_dict(extra_words=extra_words, pron_yaml_path=pron_yaml_path)
    char_to_word: Optional[dict[int, tuple[int, int, str]]] = None
    if jb is not None:
        char_to_word = {}
        for word, w_start, w_end in jb.tokenize(src):
            if w_end - w_start >= 2 and _PURE_CJK_WORD_RE.match(word):
                span_info = (w_start, w_end, word)
                for pos in range(w_start, w_end):
                    char_to_word[pos] = span_info

    alerts: list[dict[str, Any]] = []
    for i in range(len(char_items) - 1):
        ch1, _, e1 = char_items[i]
        ch2, s2, _ = char_items[i + 1]
        gap = s2 - e1
        if gap <= gap_threshold_sec:
            continue
        if not ("\u4e00" <= ch1 <= "\u9fff" and "\u4e00" <= ch2 <= "\u9fff"):
            continue
        p1, p2 = src_pos[i], src_pos[i + 1]
        if p1 == -1 or p2 == -1 or p2 <= p1:
            continue
        if char_to_word is not None:
            if p2 != p1 + 1:
                continue
            w1 = char_to_word.get(p1)
            w2 = char_to_word.get(p2)
            if w1 is None or w1 != w2:
                continue
            word_hit = w1[2]
        else:
            between = src[p1 + 1 : p2]
            if _PROSODY_PUNCT_RE.search(between):
                continue
            if gap < high_gap_sec and (ch1 in _FUNCTION_BOUNDARY_CHARS or ch2 in _FUNCTION_BOUNDARY_CHARS):
                continue
            word_hit = ""
        left = "".join(c[0] for c in char_items[max(0, i - 2) : i + 1])
        right = "".join(c[0] for c in char_items[i + 1 : min(len(char_items), i + 4)])
        alerts.append(
            {
                "word": word_hit,
                "left": left,
                "right": right,
                "snippet": f"{left}|{right}",
                "gap_sec": round(gap, 3),
                "t": round(e1, 3),
            }
        )
    return alerts


def _slice_wav_segment(audio_path: Path, start_sec: float, end_sec: float, out_wav: Path) -> bool:
    """Slice `[start_sec, end_sec]` from a PCM WAV into `out_wav` without external audio decoders."""
    with wave.open(str(audio_path), "rb") as wf:
        sr = wf.getframerate()
        nch = wf.getnchannels()
        sw = wf.getsampwidth()
        nframes = wf.getnframes()
        f0 = max(0, min(nframes, int(round(start_sec * sr))))
        f1 = max(f0, min(nframes, int(round(end_sec * sr))))
        if f1 - f0 < int(sr * 0.05):
            return False
        wf.setpos(f0)
        raw = wf.readframes(f1 - f0)
    with wave.open(str(out_wav), "wb") as out_f:
        out_f.setnchannels(nch)
        out_f.setsampwidth(sw)
        out_f.setframerate(sr)
        out_f.writeframes(raw)
    return True


def _align_manifest_with_qwen3(
    manifest: dict[str, Any],
    audio_path: Path,
    *,
    model_id: str = DEFAULT_QWEN3_ALIGNER_MODEL,
    device: str = "auto",
    lead_sec: float = 0.12,
    aligner_model: Any = None,
    gpu_python: Optional[str] = None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Align multi-clause `tts_group` items directly against known text via Qwen3-ForcedAligner-0.6B.

    When `qwen_asr` is not installed in the current venv, falls back to batching alignment
    through the isolated CUDA Python (`CITELINE_GPU_PYTHON` -> `qwen3_worker.py --mode align`).
    """
    sentences: list[dict[str, Any]] = manifest.get("sentences") or []
    if not sentences or not Path(audio_path).is_file() or not _is_readable_pcm_wav(Path(audio_path)):
        return manifest, {"aligned": False, "backend": "qwen3", "reason": "no_sentences_or_audio"}

    from citeline.audio.qwen3_worker import resolve_local_hf_snapshot
    from citeline.audio.tts_backend import DEFAULT_GPU_PYTHON

    model = aligner_model
    used_device = device
    use_subprocess = False
    eff_gpu_py = gpu_python or os.getenv("CITELINE_GPU_PYTHON") or ""
    if not eff_gpu_py and not os.getenv("PYTEST_CURRENT_TEST") and Path(DEFAULT_GPU_PYTHON).is_file():
        eff_gpu_py = DEFAULT_GPU_PYTHON

    if model is None:
        os.environ.setdefault("KMP_DUPLICATE_LIB_OK", "TRUE")
        # Prefer isolated CUDA subprocess so main .venv never loads a 0.6B CPU FP32 model (~2.5-3.5 GB RAM)
        if device != "cpu" and eff_gpu_py and Path(eff_gpu_py).is_file():
            use_subprocess = True
        else:
            try:
                import torch  # type: ignore[import-not-found]
                from qwen_asr import Qwen3ForcedAligner  # type: ignore[import-not-found]

                use_cuda = (device == "cuda") or (device == "auto" and torch.cuda.is_available())
                used_device = "cuda" if use_cuda else "cpu"
                dtype = torch.bfloat16 if use_cuda else torch.float32
                dev_map = "cuda:0" if use_cuda else "cpu"
                resolved_model = resolve_local_hf_snapshot(model_id) or model_id
                try:
                    model = Qwen3ForcedAligner.from_pretrained(resolved_model, dtype=dtype, device_map=dev_map)
                except Exception as exc:
                    return manifest, {"aligned": False, "backend": "qwen3", "reason": f"model_load_failed: {exc}"}
            except ImportError:
                return manifest, {"aligned": False, "backend": "qwen3", "reason": "qwen_asr_not_installed"}

    grouped_indices: dict[Any, list[int]] = {}
    for idx, s in enumerate(sentences):
        g = (str(s.get("chapter_id") or ""), s.get("tts_group", idx))
        grouped_indices.setdefault(g, []).append(idx)

    updated = [dict(s) for s in sentences]
    adjusted_groups = 0
    total_tokens = 0
    prosody_splits: list[dict[str, Any]] = []

    with tempfile.TemporaryDirectory(prefix="citeline_qwen3_align_") as tmp_dir:
        tmp_root = Path(tmp_dir)
        prepared_groups: list[tuple[Any, list[int], float, float, Path, str]] = []
        for g_key, g_idxs in grouped_indices.items():
            if len(g_idxs) <= 1:
                continue
            g_start = float(updated[g_idxs[0]]["a"])
            g_end = float(updated[g_idxs[-1]]["b"])
            if g_end - g_start > 290.0:
                continue
            seg_wav = tmp_root / f"seg_{len(prepared_groups):04d}.wav"
            try:
                if not _slice_wav_segment(Path(audio_path), g_start, g_end, seg_wav):
                    continue
                full_text = str(
                    updated[g_idxs[0]].get("full_sentence")
                    or "".join(str(updated[i].get("spoken_text") or updated[i].get("text") or "") for i in g_idxs)
                )
                prepared_groups.append((g_key, g_idxs, g_start, g_end, seg_wav, full_text))
            except Exception:
                continue

        sub_results: dict[str, list[list[Any]]] = {}
        if use_subprocess and prepared_groups:
            import json
            import subprocess
            from citeline.audio.tts_backend import QWEN3_WORKER_SCRIPT

            in_json = tmp_root / "align_in.json"
            out_json = tmp_root / "align_out.json"
            in_payload = {
                "items": [
                    {"group_id": str(idx_p), "wav_path": str(seg_wav), "text": full_text}
                    for idx_p, (_, _, _, _, seg_wav, full_text) in enumerate(prepared_groups)
                ]
            }
            in_json.write_text(json.dumps(in_payload, ensure_ascii=False), encoding="utf-8")
            proc = subprocess.run(
                [eff_gpu_py, str(QWEN3_WORKER_SCRIPT), "--mode", "align", "--in-json", str(in_json), "--out-json", str(out_json), "--model", model_id],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
            )
            if proc.returncode != 0 or not out_json.is_file():
                return manifest, {"aligned": False, "backend": "qwen3", "reason": f"qwen3_worker_failed:{proc.returncode}"}
            sub_data = json.loads(out_json.read_text(encoding="utf-8"))
            used_device = str(sub_data.get("device") or "cuda")
            sub_results = dict(sub_data.get("groups") or {})

        for idx_p, (g_key, g_idxs, g_start, g_end, seg_wav, full_text) in enumerate(prepared_groups):
            try:
                if use_subprocess:
                    raw_rows = sub_results.get(str(idx_p)) or []
                    raw_words = [(str(r[0]), g_start + float(r[1]), g_start + float(r[2])) for r in raw_rows]
                else:
                    results = model.align(audio=str(seg_wav), text=full_text, language="Chinese")
                    raw_items = results[0] if results else []
                    raw_words = [
                        (
                            str(getattr(it, "text", "") or ""),
                            g_start + float(getattr(it, "start_time", 0.0)),
                            g_start + float(getattr(it, "end_time", 0.0)),
                        )
                        for it in raw_items
                    ]
                clean_words = _sanitize_aligned_words(raw_words, group_start=g_start, group_end=g_end)
                if not clean_words:
                    continue
                total_tokens += len(clean_words)
                gid_str = str(updated[g_idxs[0]].get("tts_group") or g_key)
                spk_str = str(updated[g_idxs[0]].get("speaker") or "")
                spk_cn = str(updated[g_idxs[0]].get("speaker_cn") or spk_str)
                for sp_alert in detect_intraword_prosody_splits(full_text, clean_words):
                    prosody_splits.append(
                        {
                            "tts_group": gid_str,
                            "speaker": spk_str,
                            "speaker_cn": spk_cn,
                            **sp_alert,
                        }
                    )
                clauses = [updated[i] for i in g_idxs]
                aligned = _align_group_clauses_from_words(clauses, clean_words, g_start, g_end, lead_sec=lead_sec)
                for i, new_c in zip(g_idxs, aligned):
                    updated[i] = new_c
                adjusted_groups += 1
            except Exception:
                continue

    if adjusted_groups == 0 and any(len(v) > 1 for v in grouped_indices.values()):
        return manifest, {"aligned": False, "backend": "qwen3", "reason": "no_groups_aligned"}

    if lead_sec > 0.0 and len(updated) > 1:
        for idx in range(1, len(updated)):
            if updated[idx].get("tts_group") != updated[idx - 1].get("tts_group"):
                prev_b = float(updated[idx - 1]["b"])
                cur_a = float(updated[idx]["a"])
                gap = cur_a - prev_b
                if gap > 0.06:
                    shift = min(lead_sec, gap * 0.65)
                    updated[idx]["a"] = round(cur_a - shift, 3)

    new_manifest = dict(manifest)
    new_manifest["sentences"] = updated
    return new_manifest, {
        "aligned": True,
        "backend": "qwen3",
        "device": used_device,
        "model": model_id,
        "words_detected": total_tokens,
        "adjusted_groups": adjusted_groups,
        "lead_sec": lead_sec,
        "prosody_splits": prosody_splits,
    }


def align_manifest_subtitles(
    manifest: dict[str, Any],
    audio_path: Path,
    *,
    backend: str = "auto",
    model_size: str = "base",
    qwen_model_id: str = DEFAULT_QWEN3_ALIGNER_MODEL,
    device: str = "auto",
    lead_sec: float = 0.12,
    qwen_aligner_model: Any = None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Unified subtitle alignment dispatcher (`qwen3` -> `whisper` -> acoustic weight fallback)."""
    choice = (backend or "auto").strip().lower()
    if choice == "qwen3":
        return _align_manifest_with_qwen3(
            manifest,
            audio_path,
            model_id=qwen_model_id,
            device=device,
            lead_sec=lead_sec,
            aligner_model=qwen_aligner_model,
        )
    if choice == "whisper":
        return align_manifest_subtitles_with_whisper(
            manifest,
            audio_path,
            model_size=model_size,
            device=device,
            lead_sec=lead_sec,
        )

    # Auto mode: prefer Qwen3-ForcedAligner if installed, else seamlessly fall back to Faster-Whisper
    q_manifest, q_stats = _align_manifest_with_qwen3(
        manifest,
        audio_path,
        model_id=qwen_model_id,
        device=device,
        lead_sec=lead_sec,
        aligner_model=qwen_aligner_model,
    )
    if q_stats.get("aligned"):
        return q_manifest, q_stats

    w_manifest, w_stats = align_manifest_subtitles_with_whisper(
        manifest,
        audio_path,
        model_size=model_size,
        device=device,
        lead_sec=lead_sec,
    )
    w_stats["fallback_from_qwen3"] = q_stats.get("reason", "")
    return w_manifest, w_stats
