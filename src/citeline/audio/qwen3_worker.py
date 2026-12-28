"""Batch CUDA worker for Qwen3-ASR-0.6B and Qwen3-ForcedAligner-0.6B.

Executed inside the isolated CUDA Python environment (``CITELINE_GPU_PYTHON``)
so Citeline's main ``.venv`` stays lightweight.
"""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
from typing import Optional, Sequence


def _configure_env(cache_root: str) -> None:
    os.environ.setdefault("KMP_DUPLICATE_LIB_OK", "TRUE")
    if cache_root:
        root = Path(cache_root)
        os.environ.setdefault("HF_HOME", str(root / "hf"))
        os.environ.setdefault("MODELSCOPE_CACHE", str(root / "ms"))


def resolve_local_hf_snapshot(
    repo_id: str,
    cache_roots: Optional[Sequence[Path]] = None,
) -> Optional[str]:
    """Locate a complete local HuggingFace snapshot containing ``*.safetensors`` weights.

    Prevents unnecessary network lookups or stalls when ``CITELINE_MODEL_CACHE/hf/hub``
    contains an empty repo folder while complete weights live in ``~/.cache/huggingface/hub``.
    """
    if not repo_id or "/" not in repo_id:
        return None
    slug = "models--" + repo_id.replace("/", "--")
    roots: list[Path] = []
    if cache_roots is not None:
        roots.extend(Path(r) for r in cache_roots)
    else:
        hf_home = os.environ.get("HF_HOME")
        if hf_home:
            roots.append(Path(hf_home) / "hub")
        model_cache = (os.environ.get("CITELINE_MODEL_CACHE") or "").strip()
        if model_cache:
            roots.append(Path(model_cache) / "hf" / "hub")
        roots.append(Path.home() / ".cache" / "huggingface" / "hub")

    seen: set[str] = set()
    for root in roots:
        key = str(root)
        if key in seen:
            continue
        seen.add(key)
        snaps_dir = root / slug / "snapshots"
        if not snaps_dir.is_dir():
            continue
        for snap in sorted(snaps_dir.iterdir(), reverse=True):
            if snap.is_dir() and any(snap.glob("*.safetensors")):
                return str(snap)
    return None


def _run_asr(in_json: Path, out_json: Path, model_id: str, *, batch_size: int = 16) -> int:
    import torch
    from qwen_asr import Qwen3ASRModel

    payload = json.loads(in_json.read_text(encoding="utf-8"))
    items = payload.get("items") or []
    context = str(payload.get("context") or "").strip()
    use_cuda = torch.cuda.is_available()
    dtype = torch.bfloat16 if use_cuda else torch.float32
    dev_map = "cuda:0" if use_cuda else "cpu"
    resolved_model = resolve_local_hf_snapshot(model_id) or model_id
    model = Qwen3ASRModel.from_pretrained(resolved_model, dtype=dtype, device_map=dev_map)

    results: list[dict[str, str]] = []
    if items:
        step = max(1, int(batch_size))
        for start in range(0, len(items), step):
            chunk = items[start : start + step]
            wavs = [str(it["wav_path"]) for it in chunk]
            try:
                if context:
                    try:
                        preds = model.transcribe(audio=wavs, language="Chinese", context=context)
                    except TypeError:
                        preds = model.transcribe(audio=wavs, language="Chinese")
                else:
                    preds = model.transcribe(audio=wavs, language="Chinese")
                for it, pred in zip(chunk, preds):
                    results.append({"key": str(it.get("key") or ""), "text": str(getattr(pred, "text", "") or "").strip()})
            except Exception:
                for it in chunk:
                    try:
                        one = model.transcribe(audio=[str(it["wav_path"])], language="Chinese")
                        txt = str(getattr(one[0], "text", "") or "").strip() if one else ""
                    except Exception:
                        txt = ""
                    results.append({"key": str(it.get("key") or ""), "text": txt})

    out_json.parent.mkdir(parents=True, exist_ok=True)
    out_json.write_text(
        json.dumps({"device": "cuda" if use_cuda else "cpu", "model": model_id, "results": results}, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    return 0


def _run_align(in_json: Path, out_json: Path, model_id: str, *, batch_size: int = 16) -> int:
    import torch
    from qwen_asr import Qwen3ForcedAligner

    payload = json.loads(in_json.read_text(encoding="utf-8"))
    items = payload.get("items") or []
    use_cuda = torch.cuda.is_available()
    dtype = torch.bfloat16 if use_cuda else torch.float32
    dev_map = "cuda:0" if use_cuda else "cpu"
    resolved_model = resolve_local_hf_snapshot(model_id) or model_id
    model = Qwen3ForcedAligner.from_pretrained(resolved_model, dtype=dtype, device_map=dev_map)

    valid_items = [
        (str(it.get("group_id") or ""), str(it.get("wav_path") or ""), str(it.get("text") or ""))
        for it in items
        if str(it.get("group_id") or "") and str(it.get("wav_path") or "") and str(it.get("text") or "")
    ]

    groups: dict[str, list[list]] = {}
    step = max(1, int(batch_size))
    for start in range(0, len(valid_items), step):
        chunk = valid_items[start : start + step]
        c_wavs = [c[1] for c in chunk]
        c_texts = [c[2] for c in chunk]
        c_langs = ["Chinese"] * len(chunk)
        try:
            batch_out = model.align(audio=c_wavs, text=c_texts, language=c_langs)
            for (g_id, _, _), words in zip(chunk, batch_out):
                groups[g_id] = [
                    [str(getattr(w, "text", "") or ""), float(getattr(w, "start_time", 0.0)), float(getattr(w, "end_time", 0.0))]
                    for w in (words or [])
                ]
        except Exception:
            # Graceful per-item fallback if one utterance in the batch triggers an exception
            for g_id, wav_path, full_text in chunk:
                try:
                    raw = model.align(audio=wav_path, text=full_text, language="Chinese")
                    words = raw[0] if raw else []
                    groups[g_id] = [
                        [str(getattr(w, "text", "") or ""), float(getattr(w, "start_time", 0.0)), float(getattr(w, "end_time", 0.0))]
                        for w in words
                    ]
                except Exception:
                    groups[g_id] = []

    out_json.parent.mkdir(parents=True, exist_ok=True)
    out_json.write_text(
        json.dumps({"device": "cuda" if use_cuda else "cpu", "model": model_id, "groups": groups}, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="Citeline Qwen3 ASR/Aligner CUDA worker")
    parser.add_argument("--mode", required=True, choices=("asr", "align"))
    parser.add_argument("--in-json", required=True, type=Path)
    parser.add_argument("--out-json", required=True, type=Path)
    parser.add_argument("--model", default="")
    parser.add_argument("--cache-root", default=os.getenv("CITELINE_MODEL_CACHE") or "")
    args = parser.parse_args()

    _configure_env(args.cache_root)
    if args.mode == "asr":
        model_id = args.model or "Qwen/Qwen3-ASR-0.6B"
        return _run_asr(args.in_json, args.out_json, model_id)
    model_id = args.model or "Qwen/Qwen3-ForcedAligner-0.6B"
    return _run_align(args.in_json, args.out_json, model_id)


if __name__ == "__main__":
    raise SystemExit(main())
