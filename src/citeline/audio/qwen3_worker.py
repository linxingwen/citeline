"""Batch CUDA worker for Qwen3-ASR-0.6B and Qwen3-ForcedAligner-0.6B.

Executed inside the isolated CUDA Python environment (CITELINE_GPU_PYTHON, e.g.
``D:\\ai_models\\citeline_gpu\\python.exe``) so Citeline's main ``.venv`` stays lightweight.
"""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
from typing import Optional, Sequence


def _configure_env(cache_root: str) -> None:
    os.environ.setdefault("KMP_DUPLICATE_LIB_OK", "TRUE")
    root = Path(cache_root)
    os.environ.setdefault("HF_HOME", str(root / "hf"))
    os.environ.setdefault("MODELSCOPE_CACHE", str(root / "ms"))


def resolve_local_hf_snapshot(
    repo_id: str,
    cache_roots: Optional[Sequence[Path]] = None,
) -> Optional[str]:
    """Locate a complete local HuggingFace snapshot containing ``*.safetensors`` weights.

    Prevents unnecessary network lookups or stalls when ``D:\\ai_models\\cache\\hf\\hub``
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
        roots.append(Path(r"D:\ai_models\cache\hf\hub"))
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


def _run_asr(in_json: Path, out_json: Path, model_id: str) -> int:
    import torch
    from qwen_asr import Qwen3ASRModel

    payload = json.loads(in_json.read_text(encoding="utf-8"))
    items = payload.get("items") or []
    use_cuda = torch.cuda.is_available()
    dtype = torch.bfloat16 if use_cuda else torch.float32
    dev_map = "cuda:0" if use_cuda else "cpu"
    resolved_model = resolve_local_hf_snapshot(model_id) or model_id
    model = Qwen3ASRModel.from_pretrained(resolved_model, dtype=dtype, device_map=dev_map)

    results: list[dict[str, str]] = []
    if items:
        wavs = [str(it["wav_path"]) for it in items]
        preds = model.transcribe(audio=wavs, language="Chinese")
        for it, pred in zip(items, preds):
            results.append({"key": str(it.get("key") or ""), "text": str(getattr(pred, "text", "") or "").strip()})

    out_json.parent.mkdir(parents=True, exist_ok=True)
    out_json.write_text(
        json.dumps({"device": "cuda" if use_cuda else "cpu", "model": model_id, "results": results}, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    return 0


def _run_align(in_json: Path, out_json: Path, model_id: str) -> int:
    import torch
    from qwen_asr import Qwen3ForcedAligner

    payload = json.loads(in_json.read_text(encoding="utf-8"))
    items = payload.get("items") or []
    use_cuda = torch.cuda.is_available()
    dtype = torch.bfloat16 if use_cuda else torch.float32
    dev_map = "cuda:0" if use_cuda else "cpu"
    resolved_model = resolve_local_hf_snapshot(model_id) or model_id
    model = Qwen3ForcedAligner.from_pretrained(resolved_model, dtype=dtype, device_map=dev_map)

    groups: dict[str, list[list]] = {}
    for it in items:
        g_id = str(it.get("group_id") or "")
        wav_path = str(it.get("wav_path") or "")
        full_text = str(it.get("text") or "")
        if not g_id or not wav_path or not full_text:
            continue
        raw = model.align(audio=wav_path, text=full_text, language="Chinese")
        words = raw[0] if raw else []
        groups[g_id] = [
            [str(getattr(w, "text", "") or ""), float(getattr(w, "start_time", 0.0)), float(getattr(w, "end_time", 0.0))]
            for w in words
        ]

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
    parser.add_argument("--cache-root", default=os.getenv("CITELINE_MODEL_CACHE") or r"D:\ai_models\cache")
    args = parser.parse_args()

    _configure_env(args.cache_root)
    if args.mode == "asr":
        model_id = args.model or "Qwen/Qwen3-ASR-0.6B"
        return _run_asr(args.in_json, args.out_json, model_id)
    model_id = args.model or "Qwen/Qwen3-ForcedAligner-0.6B"
    return _run_align(args.in_json, args.out_json, model_id)


if __name__ == "__main__":
    raise SystemExit(main())
