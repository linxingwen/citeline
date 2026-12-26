"""Standalone IndexTTS-2.5 batch synthesis CLI (executed inside indextts_env CUDA Python).

Accepts the same `display_text || spoken_text` text-file contract and produces a PCM_16 WAV
plus `timeline.json` matching `citeline.produce.tts_pipeline`.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
from pathlib import Path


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

    chunks: list[np.ndarray] = []
    sentences: list[dict] = []
    sr = 22050
    cursor_samples = 0

    with tempfile.TemporaryDirectory(prefix="citeline_indextts_") as tmp_dir:
        tmp_root = Path(tmp_dir)
        for idx, (disp, spk) in enumerate(entries):
            seg_wav = tmp_root / f"seg_{idx:04d}.wav"
            tts.infer(
                spk_audio_prompt=str(args.voice),
                text=spk,
                output_path=str(seg_wav),
                lang="ZH",
                duration_factor=float(args.duration_factor),
                verbose=False,
            )
            arr, seg_sr = sf.read(str(seg_wav), dtype="float32")
            if arr.ndim > 1:
                arr = arr.mean(axis=-1)
            sr = int(seg_sr)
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
