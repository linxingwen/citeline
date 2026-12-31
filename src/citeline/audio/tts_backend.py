"""Unified TTS backend resolution, CLI command compilation, and cache-key helpers."""

from __future__ import annotations

import hashlib
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

_REPO_ROOT = Path(__file__).resolve().parents[3]
QWEN3_TTS_CLI_SCRIPT = Path(__file__).resolve().parent / "qwen3_tts_cli.py"
QWEN3_WORKER_SCRIPT = Path(__file__).resolve().parent / "qwen3_worker.py"

DEFAULT_GPU_PYTHON = ""
DEFAULT_MODEL_CACHE = ""
RETIRED_TTS_ENGINES = frozenset({"indextts25", "omnivoice"})


def _raise_retired_engine_error(engine: str) -> None:
    raise ValueError(
        f"Legacy TTS engine {engine!r} has been retired in Citeline v2.4. "
        "Please migrate your profile or CITELINE_TTS_ENGINE to 'qwen3_tts' (Qwen3-TTS-1.7B-Base)."
    )


@dataclass(frozen=True)
class TTSBackendConfig:
    """Resolved execution contract for a single TTS synthesis invocation."""

    engine: str  # "qwen3_tts" | "custom_cli" (retired: "indextts25", "omnivoice")
    python_exe: str
    script_path: str
    voice_or_ref: str
    speed: float
    duration_factor: Optional[float] = None
    pause_ms: int = 250
    model_dir: Optional[str] = None
    repo_dir: Optional[str] = None
    cache_root: Optional[str] = None
    ref_text: Optional[str] = None
    blend_ref_wav: Optional[str] = None
    blend_ref_text: Optional[str] = None
    blend_weight: float = 0.0
    temperature: float = 0.45
    subtalker_temperature: float = 0.40
    x_vector_only: bool = False
    top_p: Optional[float] = None
    seed: Optional[int] = None


def _resolve_existing_path(raw: Optional[str]) -> Optional[str]:
    if not raw:
        return None
    p = Path(raw)
    if p.exists():
        return str(p)
    if not p.is_absolute():
        cand = _REPO_ROOT / p
        if cand.exists():
            return str(cand)
    return str(p)


def resolve_tts_backend_config(
    *,
    engine: Optional[str] = None,
    tts_python: Optional[str] = None,
    tts_script: Optional[str] = None,
    voice: Optional[str] = None,
    tts_ref_wav: Optional[str] = None,
    tts_ref_text: Optional[str] = None,
    tts_blend_ref_wav: Optional[str] = None,
    tts_blend_ref_text: Optional[str] = None,
    tts_blend_weight: float = 0.0,
    temperature: float = 0.45,
    subtalker_temperature: float = 0.40,
    tts_x_vector_only: bool = False,
    tts_top_p: Optional[float] = None,
    speed: float = 0.84,
    duration_factor: Optional[float] = None,
    pause_ms: int = 250,
    model_dir: Optional[str] = None,
    repo_dir: Optional[str] = None,
    seed: Optional[int] = None,
) -> TTSBackendConfig:
    """Resolve effective TTS backend config (defaults to ``qwen3_tts``; retires legacy engines)."""
    eff_engine = (engine or "").strip().lower()
    if not eff_engine:
        # Preserve generic mock/custom CLI injection for isolated unit tests
        if tts_python or tts_script:
            eff_engine = "custom_cli"
        else:
            eff_engine = (os.getenv("CITELINE_TTS_ENGINE") or "qwen3_tts").strip().lower()

    if eff_engine in RETIRED_TTS_ENGINES:
        _raise_retired_engine_error(eff_engine)

    cache_root = os.getenv("CITELINE_MODEL_CACHE") or DEFAULT_MODEL_CACHE

    if eff_engine == "qwen3_tts":
        py_exe = tts_python or os.getenv("CITELINE_GPU_PYTHON") or DEFAULT_GPU_PYTHON
        script_file = tts_script or str(QWEN3_TTS_CLI_SCRIPT)
        ref_wav = _resolve_existing_path(tts_ref_wav or voice or os.getenv("CITELINE_TTS_REF_WAV")) or ""
        blend_wav = _resolve_existing_path(tts_blend_ref_wav) if tts_blend_ref_wav else None
        return TTSBackendConfig(
            engine="qwen3_tts",
            python_exe=py_exe,
            script_path=script_file,
            voice_or_ref=ref_wav,
            speed=speed,
            duration_factor=duration_factor,
            pause_ms=pause_ms,
            cache_root=cache_root,
            ref_text=tts_ref_text or "",
            blend_ref_wav=blend_wav,
            blend_ref_text=tts_blend_ref_text or "",
            blend_weight=float(tts_blend_weight or 0.0),
            temperature=float(temperature),
            subtalker_temperature=float(subtalker_temperature),
            x_vector_only=bool(tts_x_vector_only),
            top_p=float(tts_top_p) if tts_top_p is not None else None,
            seed=int(seed) if seed is not None else None,
        )

    py_exe = tts_python or os.getenv("CITELINE_TTS_PYTHON") or ""
    script_file = tts_script or os.getenv("CITELINE_TTS_SCRIPT") or ""
    voice_name = voice or os.getenv("CITELINE_TTS_VOICE", "male_young_low")
    return TTSBackendConfig(
        engine=eff_engine or "custom_cli",
        python_exe=py_exe,
        script_path=script_file,
        voice_or_ref=voice_name,
        speed=speed,
        duration_factor=duration_factor,
        pause_ms=pause_ms,
        cache_root=cache_root,
        seed=int(seed) if seed is not None else None,
    )


def make_tts_cache_key(
    *,
    engine: str,
    voice_or_ref: str,
    speed: float,
    spoken_text: str,
    duration_factor: Optional[float] = None,
    blend_ref_wav: Optional[str] = None,
    blend_weight: float = 0.0,
    temperature: float = 0.45,
    subtalker_temperature: float = 0.40,
    ref_text: Optional[str] = None,
    blend_ref_text: Optional[str] = None,
    x_vector_only: bool = False,
    top_p: Optional[float] = None,
    seed: int = 42,
) -> str:
    """Compute per-utterance SHA-1 cache key.

    Preserves the exact legacy format for ``omnivoice`` so existing caches and unit tests
    remain 100% compatible, while namespacing modern engines to prevent cross-engine collisions.
    """
    eff_engine = (engine or "omnivoice").strip().lower()
    if eff_engine == "omnivoice":
        payload_bytes = f"{voice_or_ref}|{speed:.3f}|{spoken_text.strip()}".encode("utf-8")
    elif eff_engine == "qwen3_tts":
        voice_tag = Path(voice_or_ref).name if voice_or_ref else ""
        blend_tag = Path(blend_ref_wav).name if (blend_ref_wav and float(blend_weight) > 0.0) else ""
        ref_hash = hashlib.sha1((ref_text or "").strip().encode("utf-8")).hexdigest()[:8]
        blend_ref_hash = (
            hashlib.sha1((blend_ref_text or "").strip().encode("utf-8")).hexdigest()[:8]
            if blend_tag
            else ""
        )
        payload = (
            f"qwen3_tts_v2|{voice_tag}|{ref_hash}|{blend_tag}|{blend_ref_hash}|"
            f"{float(blend_weight):.3f}|{float(temperature):.2f}|{float(subtalker_temperature):.2f}|"
            f"{float(speed):.3f}|{int(seed)}|{spoken_text.strip()}"
        )
        if x_vector_only or top_p is not None:
            top_p_tag = "" if top_p is None else f"{float(top_p):.2f}"
            payload = f"{payload}|xvec={int(bool(x_vector_only))}|top_p={top_p_tag}"
        payload_bytes = payload.encode("utf-8")
    else:
        voice_tag = Path(voice_or_ref).name if voice_or_ref else ""
        df = 0.90 if duration_factor is None else float(duration_factor)
        engine_ns = "indextts25_v2" if eff_engine == "indextts25" else eff_engine
        payload_bytes = f"{engine_ns}|{voice_tag}|{df:.3f}|{speed:.3f}|{spoken_text.strip()}".encode("utf-8")
    return hashlib.sha1(payload_bytes).hexdigest()[:16]


def build_tts_cli_command(
    cfg: TTSBackendConfig,
    *,
    text_file: Path,
    out_wav: Path,
    out_tl: Path,
    pause_ms: Optional[int] = None,
    cache_dir: Optional[Path] = None,
) -> list[str]:
    """Build subprocess argv for Qwen3-TTS or a generic custom/mock CLI."""
    if cfg.engine in RETIRED_TTS_ENGINES:
        _raise_retired_engine_error(cfg.engine)
    eff_pause = cfg.pause_ms if pause_ms is None else pause_ms
    if cfg.engine == "qwen3_tts":
        cmd = [
            cfg.python_exe,
            cfg.script_path,
            "--text-file",
            str(text_file),
            "--voice",
            str(cfg.voice_or_ref),
            "--ref-text",
            str(cfg.ref_text or ""),
            "--pause-ms",
            str(eff_pause),
            "--temperature",
            f"{cfg.temperature:.2f}",
            "--subtalker-temperature",
            f"{cfg.subtalker_temperature:.2f}",
            "--out",
            str(out_wav),
            "--timeline",
            str(out_tl),
        ]
        if cfg.blend_ref_wav and float(cfg.blend_weight) > 0.0:
            cmd.extend(
                [
                    "--blend-ref-wav",
                    str(cfg.blend_ref_wav),
                    "--blend-ref-text",
                    str(cfg.blend_ref_text or ""),
                    "--blend-weight",
                    f"{float(cfg.blend_weight):.3f}",
                ]
            )
        if abs(float(cfg.speed) - 1.0) > 0.01:
            cmd.extend(["--speed", f"{float(cfg.speed):.3f}"])
        if cfg.x_vector_only:
            cmd.append("--x-vector-only")
        if cfg.top_p is not None:
            cmd.extend(["--top-p", f"{float(cfg.top_p):.2f}"])
        if cfg.seed is not None:
            cmd.extend(["--seed", str(int(cfg.seed))])
        if cfg.cache_root:
            cmd.extend(["--cache-root", str(cfg.cache_root)])
        return cmd

    cmd = [
        cfg.python_exe,
        cfg.script_path,
        "--text-file",
        str(text_file),
        "--voice",
        str(cfg.voice_or_ref),
        "--speed",
        str(cfg.speed),
        "--pause-ms",
        str(eff_pause),
        "--out",
        str(out_wav),
        "--timeline",
        str(out_tl),
    ]
    if cache_dir is not None:
        cmd.extend(["--cache-dir", str(cache_dir)])
    return cmd
