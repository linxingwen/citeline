"""Standalone IndexTTS-2.5 batch synthesis CLI (executed inside indextts_env CUDA Python).

Accepts the same `display_text || spoken_text` text-file contract and produces a PCM_16 WAV
plus `timeline.json` matching `citeline.produce.tts_pipeline`.

V2.2 architecture:
- Disables internal `low_vram` 40-char punctuation chunking (safe on RTX 4060 8GB with
  `use_qwen_emo=False`, peak VRAM ~5.89 GB for 67-char sentences).
- Explicitly splits utterances upstream at sentence-ending punctuation (`。！？!?`) only,
  never mid-sentence on `、` or ordinary `，`, calling `tts.infer(..., interval_silence=0)`.
- Trims random leading/trailing silence via RMS VAD edges and aligns active RMS across
  sub-sentences within the same utterance to eliminate ±3.5 dB loudness drops.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import tempfile
from pathlib import Path
from typing import Any

_INLINE_PRON_RE = re.compile(r"<([^|>\n]+)\|[^>\n]+>")
_SENT_END_SPLIT_RE = re.compile(r"(?<=[。！？!?])(?![”’」』》）\)])|(?<=[。！？!?][”’」』》）\)])")


def _plain_char_len(text: str) -> int:
    """Measure spoken character length excluding inline `<字|PINYIN>` tags."""
    return len(_INLINE_PRON_RE.sub(r"\1", text or ""))


def _split_oversized_sentence(sent: str, max_chars: int) -> list[str]:
    """Fallback split only when a single complete sentence exceeds max_chars.

    Prefers `；` or `，` closest to the midpoint; avoids splitting on `、` unless unavoidable.
    """
    s = (sent or "").strip()
    total_plain_len = _plain_char_len(s)
    if not s or total_plain_len <= max_chars:
        return [s] if s else []
    target_mid = total_plain_len / 2.0
    best_idx = -1
    best_rank = (99, 1e9)
    plain_pos = 0
    i = 0
    while i < len(s):
        m = _INLINE_PRON_RE.match(s, i)
        if m:
            plain_pos += len(m.group(1))
            i = m.end()
            continue
        ch = s[i]
        plain_pos += 1
        if ch in "；;，," and 0 < plain_pos < total_plain_len - 2:
            prio = 0 if ch in "；;" else 1
            dist = abs(plain_pos - target_mid)
            if (prio, dist) < best_rank:
                best_rank = (prio, dist)
                best_idx = i + 1
        i += 1
    if best_idx <= 0:
        return [s]
    left = s[:best_idx].strip()
    right = s[best_idx:].strip()
    if not left or not right:
        return [s]
    return _split_oversized_sentence(left, max_chars) + _split_oversized_sentence(right, max_chars)


def split_indextts_sentences(text: str, max_chars: int = 75) -> list[str]:
    """Split utterance into IndexTTS-2.5 inference chunks at sentence-ending punctuation only.

    Never splits on Chinese enumeration commas (`、`) or ordinary commas (`，`) unless a single
    complete sentence exceeds ``max_chars`` (excluding `<字|PINYIN>` tags).
    """
    raw = (text or "").strip()
    if not raw:
        return []
    parts = [p.strip() for p in _SENT_END_SPLIT_RE.split(raw) if p and p.strip()]
    if not parts:
        parts = [raw]
    out: list[str] = []
    for p in parts:
        if _plain_char_len(p) <= max_chars:
            out.append(p)
        else:
            out.extend(_split_oversized_sentence(p, max_chars))
    return [x for x in out if x]


def trim_vad_edges(
    arr: Any,
    sr: int,
    *,
    rms_thresh: float = 0.008,
    lead_ms: int = 35,
    trail_ms: int = 45,
    fade_ms: int = 8,
) -> Any:
    """Trim random leading/trailing silence from IndexTTS-2.5 output and apply gentle edge fades."""
    import numpy as np

    sig = np.asarray(arr, dtype=np.float32).reshape(-1)
    if sig.size == 0 or sr <= 0:
        return sig
    hop = max(1, int(round(sr * 0.01)))
    n_fr = sig.size // hop
    if n_fr < 4:
        return sig
    frames = sig[: n_fr * hop].reshape(n_fr, hop)
    rms = np.sqrt(np.mean(frames ** 2, axis=1))
    active = np.where(rms > rms_thresh)[0]
    if active.size == 0:
        return sig
    start_sample = max(0, int(active[0]) * hop - int(round(sr * lead_ms / 1000.0)))
    end_sample = min(sig.size, int(active[-1] + 1) * hop + int(round(sr * trail_ms / 1000.0)))
    if end_sample <= start_sample:
        return sig
    out = sig[start_sample:end_sample].copy()
    fade_n = min(int(round(sr * fade_ms / 1000.0)), out.size // 4)
    if fade_n > 1:
        ramp = np.linspace(0.0, 1.0, fade_n, dtype=np.float32)
        out[:fade_n] *= ramp
        out[-fade_n:] *= ramp[::-1]
    return out


def align_subsentence_rms(
    segments: list[Any],
    *,
    max_gain_db: float = 4.0,
    peak_limit: float = 0.95,
    active_thresh: float = 0.01,
) -> list[Any]:
    """Match active speech RMS across sub-sentences of one utterance to avoid loudness jumps."""
    import numpy as np

    if len(segments) <= 1:
        return segments
    arrays = [np.asarray(seg, dtype=np.float32).reshape(-1) for seg in segments]
    rms_vals: list[float] = []
    for a in arrays:
        act = a[np.abs(a) > active_thresh]
        if act.size >= 16:
            rms_vals.append(float(np.sqrt(np.mean(act ** 2))))
    if len(rms_vals) <= 1:
        return arrays
    target_rms = float(np.median(rms_vals))
    if target_rms <= 1e-6:
        return arrays
    min_gain = 10.0 ** (-abs(max_gain_db) / 20.0)
    max_gain = 10.0 ** (abs(max_gain_db) / 20.0)
    out: list[Any] = []
    for a in arrays:
        act = a[np.abs(a) > active_thresh]
        if act.size < 16:
            out.append(a)
            continue
        cur_rms = float(np.sqrt(np.mean(act ** 2)))
        if cur_rms <= 1e-6:
            out.append(a)
            continue
        gain = max(min_gain, min(max_gain, target_rms / cur_rms))
        scaled = a * gain
        peak = float(np.max(np.abs(scaled))) if scaled.size else 0.0
        if peak > peak_limit and peak > 1e-6:
            scaled = scaled * (peak_limit / peak)
        out.append(scaled.astype(np.float32, copy=False))
    return out


def _parse_lines(text_file: Path) -> list[tuple[str, str]]:
    entries: list[tuple[str, str]] = []
    for raw in text_file.read_text(encoding="utf-8").splitlines():
        s = raw.strip()
        if not s or s.startswith("#"):
            continue
        if "||" in s:
            disp, spk = s.split("||", 1)
            entries.append((disp.strip(), spk.strip()))
        else:
            entries.append((s, s))
    return entries


def main() -> int:
    parser = argparse.ArgumentParser(description="IndexTTS-2.5 batch TTS CLI for Citeline")
    parser.add_argument("--text-file", required=True, type=Path)
    parser.add_argument("--voice", required=True, help="Reference speaker WAV path")
    parser.add_argument("--duration-factor", type=float, default=0.90)
    parser.add_argument("--pause-ms", type=int, default=250)
    parser.add_argument("--intra-pause-ms", type=int, default=120)
    parser.add_argument("--model-dir", default=r"D:\ai_models\cache\IndexTTS-2.5")
    parser.add_argument("--repo-dir", default=r"D:\ai_models\repos\index-tts")
    parser.add_argument("--cache-root", default=r"D:\ai_models\cache")
    parser.add_argument("--out", required=True, type=Path)
    parser.add_argument("--timeline", required=True, type=Path)
    args = parser.parse_args()

    cache_root = Path(args.cache_root)
    os.environ.setdefault("KMP_DUPLICATE_LIB_OK", "TRUE")
    os.environ["HF_HOME"] = str(cache_root / "hf")
    os.environ["MODELSCOPE_CACHE"] = str(cache_root / "ms")
    os.environ["HF_HUB_CACHE"] = str(cache_root / "hf" / "hub")

    if not args.voice or not Path(args.voice).is_file():
        print(f"[indextts_cli][ERROR] Reference WAV not found: {args.voice}", file=sys.stderr, flush=True)
        return 2

    repo_dir = str(args.repo_dir)
    if repo_dir not in sys.path:
        sys.path.insert(0, repo_dir)

    import numpy as np
    import soundfile as sf
    import torch
    import torchaudio

    def _sf_load(path, *a, **kw):
        data, sr = sf.read(str(path), dtype="float32", always_2d=True)
        return torch.from_numpy(data.T.copy()), sr

    torchaudio.load = _sf_load
    from indextts.infer_v2_5 import IndexTTS2

    # indextts/infer_v2_5.py overwrites HF_HUB_CACHE to './checkpoints/hf_cache' at import time;
    # immediately restore it so no './checkpoints/' folder ever pollutes the Citeline repo root.
    os.environ["HF_HUB_CACHE"] = str(cache_root / "hf" / "hub")

    entries = _parse_lines(args.text_file)
    if not entries:
        print("[indextts_cli][ERROR] Empty text file.", file=sys.stderr, flush=True)
        return 2

    model_dir = str(args.model_dir)
    cfg_path = str(Path(model_dir) / "config.yaml")
    tts = IndexTTS2(
        cfg_path=cfg_path,
        model_dir=model_dir,
        use_bf16=torch.cuda.is_available(),
        use_cuda_kernel=False,
        use_qwen_emo=False,
    )
    # Disable internal 40-char punctuation splitting; upstream splits cleanly by sentence end.
    tts.low_vram = False

    chunks: list[np.ndarray] = []
    sentences: list[dict] = []
    sr = 22050
    cursor_samples = 0
    intra_pause_ms = max(0, int(args.intra_pause_ms))

    with tempfile.TemporaryDirectory(prefix="citeline_indextts_") as tmp_dir:
        tmp_root = Path(tmp_dir)
        for idx, (disp, spk) in enumerate(entries):
            sub_texts = split_indextts_sentences(spk, max_chars=75) or [spk]
            sub_wavs: list[np.ndarray] = []
            for sub_idx, sub_spk in enumerate(sub_texts):
                seg_wav = tmp_root / f"seg_{idx:04d}_{sub_idx:02d}.wav"
                tts.infer(
                    spk_audio_prompt=str(args.voice),
                    text=sub_spk,
                    output_path=str(seg_wav),
                    lang="ZH",
                    duration_factor=float(args.duration_factor),
                    interval_silence=0,
                    verbose=False,
                )
                sub_arr, seg_sr = sf.read(str(seg_wav), dtype="float32")
                if sub_arr.ndim > 1:
                    sub_arr = sub_arr.mean(axis=-1)
                sr = int(seg_sr)
                sub_wavs.append(trim_vad_edges(sub_arr, sr))

            if len(sub_wavs) > 1:
                sub_wavs = align_subsentence_rms(sub_wavs)
                intra_n = int(round(sr * intra_pause_ms / 1000.0))
                joined: list[np.ndarray] = []
                for s_i, w in enumerate(sub_wavs):
                    joined.append(w)
                    if s_i + 1 < len(sub_wavs) and intra_n > 0:
                        joined.append(np.zeros(intra_n, dtype=np.float32))
                arr = np.concatenate(joined)
            else:
                arr = sub_wavs[0]

            a_sec = cursor_samples / sr
            b_sec = (cursor_samples + len(arr)) / sr
            sentences.append({"i": idx, "a": round(a_sec, 4), "b": round(b_sec, 4), "text": disp})
            chunks.append(arr)
            cursor_samples += len(arr)
            if idx + 1 < len(entries) and args.pause_ms > 0:
                pause_n = int(round(sr * args.pause_ms / 1000.0))
                chunks.append(np.zeros(pause_n, dtype=np.float32))
                cursor_samples += pause_n

    full = np.concatenate(chunks) if chunks else np.zeros(0, dtype=np.float32)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.timeline.parent.mkdir(parents=True, exist_ok=True)
    sf.write(str(args.out), full, sr, subtype="PCM_16")
    total_dur = round(cursor_samples / max(1, sr), 4)
    args.timeline.write_text(
        json.dumps({"duration": total_dur, "sentences": sentences}, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
