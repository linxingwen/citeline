"""Optional Faster-Whisper word-level subtitle timestamp alignment for millisecond precision."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any, Optional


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
        cl_norm = _norm_chars(str(out[c_idx].get("text") or ""))
        if not cl_norm:
            boundaries.append(float(out[c_idx]["b"]))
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
            # Clamp strictly inside group bounds and keep monotonic
            t_boundary = max(boundaries[-1] + 0.15, min(group_end - 0.15, t_boundary))
            boundaries.append(t_boundary)
            cursor_char = matched_end_char + 1
        else:
            # Graceful fallback to original acoustic weight boundary
            orig_b = max(boundaries[-1] + 0.15, min(group_end - 0.15, float(out[c_idx]["b"])))
            boundaries.append(round(orig_b, 3))
            cursor_char = min(len(full_asr), cursor_char + len(cl_norm))

    boundaries.append(group_end)
    for idx in range(len(out)):
        out[idx]["a"] = round(boundaries[idx], 3)
        out[idx]["b"] = round(boundaries[idx + 1], 3)
    return out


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
    if not sentences or not Path(audio_path).is_file():
        return manifest, {"aligned": False, "reason": "no_sentences_or_audio"}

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
        g = s.get("tts_group", idx)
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
        "device": used_device,
        "model": model_size,
        "words_detected": len(all_words),
        "adjusted_groups": adjusted_groups,
        "lead_sec": lead_sec,
    }
