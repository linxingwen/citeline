"""Unified TTS backend resolution, CLI command compilation, and cache-key helpers."""

from __future__ import annotations

import hashlib
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

_REPO_ROOT = Path(__file__).resolve().parents[3]
INDEXTTS_CLI_SCRIPT = Path(__file__).resolve().parent / "indextts_cli.py"
QWEN3_TTS_CLI_SCRIPT = Path(__file__).resolve().parent / "qwen3_tts_cli.py"
QWEN3_WORKER_SCRIPT = Path(__file__).resolve().parent / "qwen3_worker.py"

DEFAULT_INDEXTTS_PYTHON = r"D:\ai_models\indextts_env\Scripts\python.exe"
DEFAULT_INDEXTTS_MODEL_DIR = r"D:\ai_models\cache\IndexTTS-2.5"
DEFAULT_INDEXTTS_REPO_DIR = r"D:\ai_models\repos\index-tts"
DEFAULT_GPU_PYTHON = r"D:\ai_models\citeline_gpu\python.exe"
DEFAULT_MODEL_CACHE = r"D:\ai_models\cache"


@dataclass(frozen=True)
class TTSBackendConfig:
    """Resolved execution contract for a single TTS synthesis invocation."""

    engine: str  # "indextts25" | "qwen3_tts" | "omnivoice"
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
    speed: float = 0.84,
    duration_factor: Optional[float] = None,
    pause_ms: int = 250,
    model_dir: Optional[str] = None,
    repo_dir: Optional[str] = None,
) -> TTSBackendConfig:
    """Resolve effective TTS backend config with full backward compatibility for mock OmniVoice CLIs."""
    eff_engine = (engine or "").strip().lower()
    if not eff_engine:
        # Preserve backward compatibility when callers explicitly inject legacy tts_python/tts_script
        if tts_python or tts_script:
            eff_engine = "omnivoice"
        else:
            eff_engine = (os.getenv("CITELINE_TTS_ENGINE") or "omnivoice").strip().lower()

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
        )

    if eff_engine == "indextts25":
        py_exe = tts_python or os.getenv("CITELINE_INDEXTTS_PYTHON") or DEFAULT_INDEXTTS_PYTHON
        script_file = tts_script or str(INDEXTTS_CLI_SCRIPT)
        ref_wav = _resolve_existing_path(tts_ref_wav or voice or os.getenv("CITELINE_TTS_REF_WAV")) or ""
        eff_dur = float(duration_factor) if duration_factor is not None else 0.90
        return TTSBackendConfig(
            engine="indextts25",
            python_exe=py_exe,
            script_path=script_file,
            voice_or_ref=ref_wav,
            speed=speed,
            duration_factor=eff_dur,
            pause_ms=pause_ms,
            model_dir=model_dir or os.getenv("CITELINE_INDEXTTS_MODEL_DIR") or DEFAULT_INDEXTTS_MODEL_DIR,
            repo_dir=repo_dir or os.getenv("CITELINE_INDEXTTS_REPO_DIR") or DEFAULT_INDEXTTS_REPO_DIR,
            cache_root=cache_root,
        )

    py_exe = tts_python or os.getenv("CITELINE_TTS_PYTHON") or ""
    script_file = tts_script or os.getenv("CITELINE_TTS_SCRIPT") or ""
    voice_name = voice or os.getenv("CITELINE_TTS_VOICE", "male_young_low")
    return TTSBackendConfig(
        engine=eff_engine or "omnivoice",
        python_exe=py_exe,
        script_path=script_file,
        voice_or_ref=voice_name,
        speed=speed,
        duration_factor=duration_factor,
        pause_ms=pause_ms,
        cache_root=cache_root,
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
) -> str:
    """Compute per-utterance SHA-1 cache key.

    Preserves the exact legacy format for ``omnivoice`` so existing caches and unit tests
    remain 100% compatible, while namespacing modern engines to prevent cross-engine collisions.
    """
    eff_engine = (engine or "omnivoice").strip().lower()
    if eff_engine == "omnivoice":
        payload = f"{voice_or_ref}|{speed:.3f}|{spoken_text.strip()}".encode("utf-8")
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
            f"qwen3_tts_v1|{voice_tag}|{ref_hash}|{blend_tag}|{blend_ref_hash}|"
            f"{float(blend_weight):.3f}|{float(temperature):.2f}|{float(subtalker_temperature):.2f}|"
            f"{spoken_text.strip()}"
        ).encode("utf-8")
    else:
        voice_tag = Path(voice_or_ref).name if voice_or_ref else ""
        df = 0.90 if duration_factor is None else float(duration_factor)
        engine_ns = "indextts25_v2" if eff_engine == "indextts25" else eff_engine
        payload = f"{engine_ns}|{voice_tag}|{df:.3f}|{speed:.3f}|{spoken_text.strip()}".encode("utf-8")
    return hashlib.sha1(payload).hexdigest()[:16]


def build_tts_cli_command(
    cfg: TTSBackendConfig,
    *,
    text_file: Path,
    out_wav: Path,
    out_tl: Path,
    pause_ms: Optional[int] = None,
    cache_dir: Optional[Path] = None,
) -> list[str]:
    """Build subprocess argv for either IndexTTS-2.5 or legacy OmniVoice CLI."""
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
        if cfg.cache_root:
            cmd.extend(["--cache-root", str(cfg.cache_root)])
        return cmd

    if cfg.engine == "indextts25":
        cmd = [
            cfg.python_exe,
            cfg.script_path,
            "--text-file",
            str(text_file),
            "--voice",
            str(cfg.voice_or_ref),
            "--duration-factor",
            f"{0.90 if cfg.duration_factor is None else cfg.duration_factor:.3f}",
            "--pause-ms",
            str(eff_pause),
            "--out",
            str(out_wav),
            "--timeline",
            str(out_tl),
        ]
        if cfg.model_dir:
            cmd.extend(["--model-dir", str(cfg.model_dir)])
        if cfg.repo_dir:
            cmd.extend(["--repo-dir", str(cfg.repo_dir)])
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
