"""Standalone Qwen3-TTS-12Hz-1.7B-Base batch synthesis CLI.

Executed inside the isolated CUDA Python environment (``CITELINE_GPU_PYTHON``)
so Citeline's main ``.venv`` stays lightweight.

Features:
- 100% offline Apache-2.0 synthesis via local HF snapshot resolution.
- Optional speaker-embedding blending (e.g. W4: 70% Serena + 30% P1) preserving
  single-studio acoustics and fast batched inference.
- Relaxed natural breath/tail edge trimming (default ``-54 dB``, ``70ms`` lead,
  ``240ms`` tail, ``60ms`` cosine fade) to avoid clipped decay or abrupt jumps.
- Proportional ``max_new_tokens`` EOS guard to prevent open-ended generation hangs.
- Optional studio EQ + EBU R128 ``-16 LUFS`` loudness normalization via FFmpeg.
"""

from __future__ import annotations

import argparse
import dataclasses
import gc
import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any, Optional

_CONTENT_CHAR_RE = re.compile(r"[\u4e00-\u9fffA-Za-z0-9]")

DEFAULT_FEMALE_STUDIO_AF = (
    "highpass=f=80,"
    "equalizer=f=2500:t=q:w=1.2:g=1.5,"
    "deesser=i=0.25,"
    "acompressor=threshold=-20dB:ratio=2.2:attack=15:release=120,"
    "loudnorm=I=-16:TP=-1.5:LRA=6"
)


def parse_vo_lines(vo_lines_path: Path) -> list[tuple[str, str]]:
    """Parse ``display_text || spoken_text`` lines matching Citeline's TTS CLI contract."""
    entries: list[tuple[str, str]] = []
    for raw in vo_lines_path.read_text(encoding="utf-8").splitlines():
        s = raw.strip()
        if not s or s.startswith("#"):
            continue
        if "||" in s:
            disp, spk = s.split("||", 1)
            entries.append((disp.strip(), spk.strip()))
        else:
            entries.append((s, s))
    return entries


def compute_safe_batch_size(
    requested_batch_size: int,
    cap_tokens: int,
    *,
    vram_gib: float = 0.0,
) -> int:
    """Clamp batch size on <= 10 GiB GPUs to avoid silent Windows WDDM VRAM thrashing."""
    bs = max(1, int(requested_batch_size))
    if vram_gib <= 0.0 or vram_gib > 10.5:
        return bs
    if cap_tokens >= 420:
        return min(bs, 1)
    if cap_tokens >= 280:
        return min(bs, 2)
    return bs


def compute_max_new_tokens(text: str, *, min_tokens: int = 128, max_tokens: int = 512) -> int:
    """Compute a safe EOS cap proportional to spoken character count.

    At 12.5 Hz codec rate, natural Chinese speech (~4.5 chars/s) uses ~2.8 tokens/char;
    ``n_chars * 6 + 64`` gives >2x headroom while preventing runaway hangs on missed EOS.
    """
    n_chars = len(_CONTENT_CHAR_RE.findall(text or ""))
    return min(max_tokens, max(min_tokens, n_chars * 6 + 64))


def _get_detect_tail_cutoff():
    """Import ``detect_tail_cutoff`` from ``citeline.produce.audio_audit`` (SSOT)."""
    try:
        from citeline.produce.audio_audit import detect_tail_cutoff

        return detect_tail_cutoff
    except ImportError:
        src_root = str(Path(__file__).resolve().parents[2])
        if src_root not in sys.path:
            sys.path.insert(0, src_root)
        from citeline.produce.audio_audit import detect_tail_cutoff

        return detect_tail_cutoff


def assess_tail_health(
    wav: Any,
    sr: int,
    *,
    trim_thresh_db: float = -54.0,
) -> dict[str, Any]:
    """Evaluate raw TTS tail health across both the last 20ms boundary and cliff profiles.

    Unlike a naive last-20ms RMS check, this also catches abrupt mid-syllable EOS cliffs
    followed by ~40-50ms of exact zero silence (both hot >=0.05 and weak >=0.02 tails).
    """
    import numpy as np

    arr = np.asarray(wav, dtype=np.float32).squeeze()
    if arr.size == 0 or sr <= 0:
        return {
            "needs_retry": False,
            "is_hot_boundary": False,
            "is_cliff": False,
            "end_rms": 0.0,
            "drop_ratio": 0.0,
            "reason": "",
            "tail_info": {"ok": True, "flagged": False, "reason": "", "drop_ratio": 0.0, "end_rms": 0.0},
        }
    thresh = 10.0 ** (float(trim_thresh_db) / 20.0)
    end_win = min(arr.size, max(1, int(round(sr * 0.020))))
    end_rms = float(np.sqrt(np.mean(arr[-end_win:] ** 2))) if end_win > 0 else 0.0
    is_hot_boundary = end_rms > thresh

    # Normalize quiet raw Qwen3-TTS waveforms (~0.03 RMS) to post-loudnorm scale (~0.12 RMS)
    # before running detect_tail_cutoff so absolute RMS thresholds never miss raw cliffs.
    det_arr = arr
    hop = max(1, int(round(sr * 0.010)))
    n_fr = arr.size // hop
    if n_fr >= 3:
        frame_rms = np.sqrt(np.mean(arr[: n_fr * hop].reshape(n_fr, hop) ** 2, axis=1))
        active_frames = frame_rms[frame_rms > 0.005]
        if active_frames.size > 0:
            active_rms = float(np.percentile(active_frames, 75))
            if 0.0 < active_rms < 0.12:
                gain = min(6.0, 0.12 / active_rms)
                det_arr = np.clip(arr * gain, -1.0, 1.0)

    tail_info = _get_detect_tail_cutoff()(det_arr, sr)
    is_cliff = bool(tail_info.get("flagged"))
    needs_retry = bool(is_hot_boundary or is_cliff)
    reasons: list[str] = []
    if is_hot_boundary:
        reasons.append(f"hot_end_rms={end_rms:.4f}")
    if is_cliff and tail_info.get("reason"):
        reasons.append(str(tail_info["reason"]))
    return {
        "needs_retry": needs_retry,
        "is_hot_boundary": is_hot_boundary,
        "is_cliff": is_cliff,
        "end_rms": round(end_rms, 5),
        "drop_ratio": float(tail_info.get("drop_ratio") or 0.0),
        "reason": "; ".join(reasons),
        "tail_info": tail_info,
    }


def _tail_rank_key(health: dict[str, Any]) -> tuple[int, float, float]:
    """Rank tail candidates (lower is better): clean first, then lowest cliff ratio, then lowest end RMS."""
    return (
        1 if health.get("needs_retry") else 0,
        float(health.get("drop_ratio") or 0.0),
        float(health.get("end_rms") or 0.0),
    )


def finalize_post_af_tail(
    wav: Any,
    sr: int,
    *,
    is_hard_tail: bool = False,
    trim_thresh_db: float = -54.0,
    fade_ms: float = 12.0,
    hard_tail_extra_ms: float = 140.0,
) -> Any:
    """Apply final anti-click ramp and trailing zero buffer AFTER FFmpeg ``atempo``/EQ.

    Running zero-padding after ``atempo`` ensures time-stretching never eats the safety
    buffer or smears a hot/cliff tail back into the segment boundary.
    """
    import numpy as np

    arr = np.asarray(wav, dtype=np.float32).squeeze()
    if arr.size == 0 or sr <= 0:
        return arr
    out = arr.copy()
    thresh = 10.0 ** (float(trim_thresh_db) / 20.0)
    end_win = min(out.size, max(1, int(round(sr * 0.020))))
    end_rms = float(np.sqrt(np.mean(out[-end_win:] ** 2))) if end_win > 0 else 0.0
    need_guard = bool(is_hard_tail or (end_rms > thresh))
    if not need_guard:
        return out
    if end_rms > thresh:
        fade_n = min(int(round(sr * max(0.0, float(fade_ms)) / 1000.0)), out.size // 4)
        if fade_n > 1:
            t = np.linspace(0.0, 1.0, fade_n, dtype=np.float32)
            out[-fade_n:] *= (0.5 * (1.0 - np.cos(np.pi * t)))[::-1]
    extra_n = int(round(sr * max(0.0, float(hard_tail_extra_ms)) / 1000.0))
    if extra_n > 0:
        out = np.concatenate([out, np.zeros(extra_n, dtype=np.float32)])
    return out


def pad_before_studio_af(wav: Any, sr: int, *, pad_ms: float = 300.0) -> Any:
    """Append trailing zero silence BEFORE FFmpeg ``atempo``/EQ/loudnorm.

    WSOLA time-stretching (40–60ms window) and IIR filters drain into this guard
    cushion instead of consuming the speaker's final syllable or breath decay.
    """
    import numpy as np

    arr = np.asarray(wav, dtype=np.float32).squeeze()
    if arr.size == 0 or sr <= 0:
        return arr
    extra_n = int(round(sr * max(0.0, float(pad_ms)) / 1000.0))
    if extra_n <= 0:
        return arr
    return np.concatenate([arr, np.zeros(extra_n, dtype=np.float32)])


def trim_post_af_padding(
    wav: Any,
    sr: int,
    *,
    min_tail_silence_ms: float = 120.0,
    trim_thresh_db: float = -54.0,
    fade_ms: float = 8.0,
    frame_ms: float = 10.0,
) -> Any:
    """Trim excess post-AF silence while guaranteeing a clean trailing cushion.

    Preserves all speech frames above ``trim_thresh_db``, keeps at least
    ``min_tail_silence_ms`` (default ``120ms``) of natural decay/silence after the
    last active frame, and applies a short ``fade_ms`` anti-click ramp ONLY on the
    final silence edge so speech vowels are never attenuated.
    """
    import numpy as np

    arr = np.asarray(wav, dtype=np.float32).squeeze()
    if arr.size == 0 or sr <= 0:
        return arr
    hop = max(1, int(round(sr * frame_ms / 1000.0)))
    n_fr = arr.size // hop
    if n_fr < 2:
        return arr
    thresh = 10.0 ** (float(trim_thresh_db) / 20.0)
    rms = np.sqrt(np.mean(arr[: n_fr * hop].reshape(n_fr, hop) ** 2, axis=1))
    idx = np.where(rms > thresh)[0]
    if idx.size == 0:
        return arr
    speech_end = int(idx[-1] + 1) * hop
    pad_n = int(round(sr * max(0.0, float(min_tail_silence_ms)) / 1000.0))
    target_end = speech_end + pad_n
    if arr.size >= target_end:
        out = arr[:target_end].copy()
    else:
        out = np.concatenate([arr, np.zeros(target_end - arr.size, dtype=np.float32)])
    # Apply tiny anti-click ramp strictly at the trailing silence edge
    fade_n = min(int(round(sr * max(0.0, float(fade_ms)) / 1000.0)), max(0, pad_n), out.size // 4)
    if fade_n > 1:
        t = np.linspace(0.0, 1.0, fade_n, dtype=np.float32)
        out[-fade_n:] *= (0.5 * (1.0 - np.cos(np.pi * t)))[::-1]
    return out


def trim_natural_edges(
    wav: Any,
    sr: int,
    *,
    trim_thresh_db: float = -54.0,
    lead_pad_ms: float = 70.0,
    tail_pad_ms: float = 240.0,
    fade_ms: float = 60.0,
    frame_ms: float = 10.0,
    hard_tail_extra_ms: float = 140.0,
    append_hard_tail: bool = True,
) -> Any:
    """Trim outer dead air while preserving natural pre-speech breath and trailing decay.

    Uses a relaxed RMS threshold (default ``-54 dB``) and asymmetric padding
    (``70ms`` lead / ``240ms`` tail) with smooth ``60ms`` cosine edge fades ONLY when
    the trailing silence cushion is wide enough (``>= fade_ms + 20ms``). When trailing
    silence is shorter, clamps the fade strictly inside the quiet tail (``<= 12ms``) so
    the final vowel is never eaten. When ``append_hard_tail=True``, ensures at least
    ``120ms`` trailing silence (``140ms`` for hot/cliff tails).
    """
    import numpy as np

    arr = np.asarray(wav, dtype=np.float32).squeeze()
    if arr.size == 0:
        return arr
    hop = max(1, int(round(sr * frame_ms / 1000.0)))
    n_fr = arr.size // hop
    if n_fr < 3:
        return arr
    thresh = 10.0 ** (float(trim_thresh_db) / 20.0)
    rms = np.sqrt(np.mean(arr[: n_fr * hop].reshape(n_fr, hop) ** 2, axis=1))
    idx = np.where(rms > thresh)[0]
    if idx.size == 0:
        return arr
    lead_pad = int(round(sr * max(0.0, float(lead_pad_ms)) / 1000.0))
    tail_pad = int(round(sr * max(0.0, float(tail_pad_ms)) / 1000.0))
    start = max(0, int(idx[0]) * hop - lead_pad)
    end = min(arr.size, int(idx[-1] + 1) * hop + tail_pad)
    out = arr[start:end].copy()
    tail_health = assess_tail_health(out, sr, trim_thresh_db=trim_thresh_db)
    is_hot_boundary = bool(tail_health["is_hot_boundary"])
    is_cliff = bool(tail_health["is_cliff"])
    is_hot_tail = bool((is_hot_boundary or is_cliff) and hard_tail_extra_ms > 0.0)

    # Measure actual quiet cushion (< 0.005 RMS) at the tail of `out` so fade_ms never eats vowels
    out_n_fr = out.size // hop
    actual_tail_silence_ms = 0.0
    if out_n_fr >= 1:
        out_rms = np.sqrt(np.mean(out[: out_n_fr * hop].reshape(out_n_fr, hop) ** 2, axis=1))
        for val in out_rms[::-1]:
            if float(val) < 0.005:
                actual_tail_silence_ms += float(frame_ms)
            else:
                break

    lead_fade_n = min(int(round(sr * max(0.0, float(fade_ms)) / 1000.0)), out.size // 4)
    if lead_fade_n > 1:
        t = np.linspace(0.0, 1.0, lead_fade_n, dtype=np.float32)
        out[:lead_fade_n] *= 0.5 * (1.0 - np.cos(np.pi * t))

    if is_hot_tail:
        tail_fade_ms = 12.0
    elif actual_tail_silence_ms >= float(fade_ms) + 20.0:
        tail_fade_ms = float(fade_ms)
    else:
        tail_fade_ms = min(12.0, max(6.0, actual_tail_silence_ms))
    tail_fade_n = min(int(round(sr * max(0.0, tail_fade_ms) / 1000.0)), out.size // 4)
    if tail_fade_n > 1:
        t = np.linspace(0.0, 1.0, tail_fade_n, dtype=np.float32)
        out[-tail_fade_n:] *= (0.5 * (1.0 - np.cos(np.pi * t)))[::-1]

    # Append trailing zero buffer AFTER ramp so the seam stays strictly continuous at 0.
    # For a cliff tail whose raw recording already provided the requested tail_pad_ms of
    # silence, keep the requested length intact (do not inflate beyond tail_pad_ms).
    if is_hot_tail and append_hard_tail:
        if is_hot_boundary:
            extra_n = int(round(sr * float(hard_tail_extra_ms) / 1000.0))
        else:
            raw_avail_tail_samples = max(0, arr.size - int(idx[-1] + 1) * hop)
            if raw_avail_tail_samples < tail_pad:
                nz = np.nonzero(np.abs(out) > 1e-6)[0]
                cur_trail = (out.size - int(nz[-1]) - 1) if nz.size > 0 else out.size
                target_n = int(round(sr * float(hard_tail_extra_ms) / 1000.0))
                extra_n = max(0, target_n - cur_trail)
            else:
                extra_n = 0
        if extra_n > 0:
            out = np.concatenate([out, np.zeros(extra_n, dtype=np.float32)])
    elif append_hard_tail and actual_tail_silence_ms < 120.0:
        extra_n = int(round(sr * (120.0 - actual_tail_silence_ms) / 1000.0))
        if extra_n > 0:
            out = np.concatenate([out, np.zeros(extra_n, dtype=np.float32)])
    return out


def _configure_env(cache_root: str) -> None:
    os.environ.setdefault("KMP_DUPLICATE_LIB_OK", "TRUE")
    if cache_root:
        root = Path(cache_root)
        os.environ.setdefault("HF_HOME", str(root / "hf"))
        os.environ.setdefault("MODELSCOPE_CACHE", str(root / "ms"))
    os.environ.setdefault("HF_HUB_OFFLINE", "1")
    pkg_dir = (os.getenv("CITELINE_QWEN_TTS_PKG") or "").strip()
    if pkg_dir and os.path.isdir(pkg_dir) and pkg_dir not in sys.path:
        sys.path.insert(0, pkg_dir)


def _resolve_model_path(model_id: str) -> str:
    try:
        from citeline.audio.qwen3_worker import resolve_local_hf_snapshot

        snap = resolve_local_hf_snapshot(model_id)
        if snap:
            return snap
    except Exception:
        pass
    # Inline fallback when invoked directly as a standalone script outside package path
    slug = "models--" + model_id.replace("/", "--")
    roots = []
    hf_home = os.environ.get("HF_HOME")
    if hf_home:
        roots.append(Path(hf_home) / "hub")
    model_cache = (os.environ.get("CITELINE_MODEL_CACHE") or "").strip()
    if model_cache:
        roots.append(Path(model_cache) / "hf" / "hub")
    roots.append(Path.home() / ".cache" / "huggingface" / "hub")
    for root in roots:
        snaps_dir = root / slug / "snapshots"
        if not snaps_dir.is_dir():
            continue
        for snap in sorted(snaps_dir.iterdir(), reverse=True):
            if snap.is_dir() and any(snap.glob("*.safetensors")):
                return str(snap)
    return model_id


def build_effective_af(base_af: str, *, speed: float = 1.0, use_studio_eq: bool = True) -> str:
    """Combine optional studio EQ chain with pitch-preserving FFmpeg ``atempo`` speed adjustment."""
    eff_speed = max(0.5, min(2.0, float(speed)))
    parts: list[str] = []
    if abs(eff_speed - 1.0) > 0.01:
        parts.append(f"atempo={eff_speed:.3f}")
    if use_studio_eq and base_af:
        parts.append(base_af)
    return ",".join(parts)


def _apply_studio_af(wav_path: Path, af: str, sr: int = 24000) -> None:
    tmp = wav_path.with_suffix(".af_tmp.wav")
    r = subprocess.run(
        [
            "ffmpeg",
            "-y",
            "-hide_banner",
            "-loglevel",
            "error",
            "-i",
            str(wav_path),
            "-af",
            af,
            "-ar",
            str(sr),
            "-ac",
            "1",
            "-c:a",
            "pcm_s16le",
            str(tmp),
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=120,
    )
    if r.returncode != 0:
        tmp.unlink(missing_ok=True)
        raise RuntimeError(f"FFmpeg studio EQ failed: {r.stderr}")
    tmp.replace(wav_path)


def _blend_prompt_item(base_item: Any, blend_item: Any, blend_weight: float) -> Any:
    import torch
    import torch.nn.functional as F

    w = max(0.0, min(1.0, float(blend_weight)))
    if w <= 0.0:
        return base_item
    b_emb = base_item.ref_spk_embedding
    o_emb = blend_item.ref_spk_embedding
    b_norm = float(b_emb.detach().float().reshape(-1).norm().item())
    b_n = F.normalize(b_emb.detach().float().reshape(-1), dim=0)
    o_n = F.normalize(o_emb.detach().float().reshape(-1), dim=0)
    vec = F.normalize((1.0 - w) * b_n + w * o_n, dim=0) * b_norm
    emb = vec.reshape(b_emb.shape).to(dtype=b_emb.dtype, device=b_emb.device)
    return dataclasses.replace(base_item, ref_spk_embedding=emb)


def _ensure_ref_wav_tail_silence(
    ref_wav: Path,
    tmp_dir: Path,
    *,
    min_tail_ms: float = 250.0,
    max_ref_sec_for_pad: float = 6.5,
) -> Path:
    """Return a temp copy of ``ref_wav`` padded to at least ``min_tail_ms`` trailing silence.

    Qwen3-TTS ICL voice cloning learns boundary cadence from the reference clip; short
    reference tails (e.g. 30ms) increase abrupt EOS cuts. Never mutates the original file,
    and skips padding long references (``> max_ref_sec_for_pad``) so we never inflate them
    into the ~251-frame (~20.08s) ICL total-stream ceiling.
    """
    import numpy as np
    import soundfile as sf

    y, sr = sf.read(str(ref_wav), dtype="float32")
    if y.ndim > 1:
        y = y.mean(axis=1)
    if sr > 0 and (y.size / float(sr)) > float(max_ref_sec_for_pad):
        return ref_wav
    hop = max(1, int(round(sr * 0.010)))
    n_fr = y.size // hop
    tail_ms = 0.0
    if n_fr >= 1:
        rms = np.sqrt(np.mean(y[: n_fr * hop].reshape(n_fr, hop) ** 2, axis=1))
        for val in rms[::-1]:
            if float(val) < 0.002:
                tail_ms += 10.0
            else:
                break
    if tail_ms >= float(min_tail_ms):
        return ref_wav
    pad_n = int(round(sr * (float(min_tail_ms) - tail_ms) / 1000.0))
    if pad_n <= 0:
        return ref_wav
    dst = tmp_dir / f"{ref_wav.stem}_pad{int(round(min_tail_ms))}.wav"
    sf.write(str(dst), np.concatenate([y, np.zeros(pad_n, dtype=np.float32)]), sr, subtype="PCM_16")
    return dst


def _synth_utterances(
    args: argparse.Namespace,
    entries: list[tuple[str, str]],
) -> int:
    import numpy as np
    import soundfile as sf
    import torch
    from qwen_tts import Qwen3TTSModel

    if not entries:
        sr = 24000
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.timeline.parent.mkdir(parents=True, exist_ok=True)
        sf.write(str(args.out), np.zeros(int(sr * 0.1), dtype=np.float32), sr, subtype="PCM_16")
        args.timeline.write_text(json.dumps({"sentences": []}, ensure_ascii=False, indent=2), encoding="utf-8")
        return 0

    ref_wav = Path(args.voice)
    if not ref_wav.is_file():
        raise FileNotFoundError(f"Qwen3-TTS reference WAV not found: {ref_wav}")
    use_xvec = bool(getattr(args, "x_vector_only", False))
    if not use_xvec and not args.ref_text.strip():
        raise ValueError("Qwen3-TTS requires --ref-text matching the reference WAV transcript (unless --x-vector-only is set).")

    use_cuda = torch.cuda.is_available()
    dtype = torch.bfloat16 if use_cuda else torch.float32
    dev_map = "cuda:0" if use_cuda else "cpu"
    model_path = _resolve_model_path(args.model)

    if use_cuda:
        torch.cuda.empty_cache()
    model = Qwen3TTSModel.from_pretrained(
        model_path,
        device_map=dev_map,
        dtype=dtype,
        attn_implementation="sdpa" if use_cuda else "eager",
    )

    try:
        with tempfile.TemporaryDirectory(prefix="citeline_ref_pad_") as ref_tmp_dir:
            if use_xvec:
                base_prompt = model.create_voice_clone_prompt(
                    ref_audio=str(ref_wav),
                    ref_text=None,
                    x_vector_only_mode=True,
                )[0]
            else:
                eff_ref_wav = _ensure_ref_wav_tail_silence(ref_wav, Path(ref_tmp_dir), min_tail_ms=250.0)
                base_prompt = model.create_voice_clone_prompt(
                    ref_audio=str(eff_ref_wav),
                    ref_text=args.ref_text.strip(),
                    x_vector_only_mode=False,
                )[0]

            eff_prompt = base_prompt
            if args.blend_ref_wav and float(args.blend_weight) > 0.0:
                blend_wav = Path(args.blend_ref_wav)
                if not blend_wav.is_file():
                    raise FileNotFoundError(f"Qwen3-TTS blend reference WAV not found: {blend_wav}")
                if use_xvec:
                    blend_item = model.create_voice_clone_prompt(
                        ref_audio=str(blend_wav),
                        ref_text=None,
                        x_vector_only_mode=True,
                    )[0]
                else:
                    if not args.blend_ref_text.strip():
                        raise ValueError("Qwen3-TTS --blend-ref-wav requires --blend-ref-text.")
                    eff_blend_wav = _ensure_ref_wav_tail_silence(blend_wav, Path(ref_tmp_dir), min_tail_ms=250.0)
                    blend_item = model.create_voice_clone_prompt(
                        ref_audio=str(eff_blend_wav),
                        ref_text=args.blend_ref_text.strip(),
                        x_vector_only_mode=False,
                    )[0]
                eff_prompt = _blend_prompt_item(base_prompt, blend_item, float(args.blend_weight))
                del blend_item, base_prompt
                gc.collect()
                if use_cuda:
                    torch.cuda.empty_cache()

        vram_gib = 0.0
        if use_cuda:
            try:
                vram_gib = torch.cuda.get_device_properties(0).total_memory / (1024 ** 3)
            except Exception:
                vram_gib = 0.0

        sampling = {
            "non_streaming_mode": True,
            "temperature": float(args.temperature),
            "top_p": float(args.top_p),
            "repetition_penalty": float(args.repetition_penalty),
            "subtalker_dosample": True,
            "subtalker_temperature": float(args.subtalker_temperature),
            "subtalker_top_p": float(args.top_p),
        }

        texts = [spk for _, spk in entries]
        raw_wavs: list[Any] = []
        sr = 24000
        req_step = max(1, int(args.batch_size))

        pos = 0
        while pos < len(texts):
            peek_bt = texts[pos : pos + req_step]
            peek_cap = max(compute_max_new_tokens(t) for t in peek_bt)
            step = compute_safe_batch_size(req_step, peek_cap, vram_gib=vram_gib)
            bt = texts[pos : pos + step]
            cap_tokens = max(compute_max_new_tokens(t) for t in bt)
            print(
                f"[qwen3_tts_cli] chunk {pos + 1}-{pos + len(bt)}/{len(texts)} (bs={step}, cap={cap_tokens})",
                file=sys.stderr,
                flush=True,
            )
            torch.manual_seed(int(args.seed))
            if use_cuda:
                torch.cuda.manual_seed_all(int(args.seed))
            try:
                ws, sr = model.generate_voice_clone(
                    text=bt,
                    language=["Chinese"] * len(bt),
                    voice_clone_prompt=[eff_prompt] * len(bt),
                    max_new_tokens=cap_tokens,
                    **sampling,
                )
                raw_wavs.extend(ws)
            except Exception as exc:
                print(f"[qwen3_tts_cli] batch fallback ({exc}), running sequential", file=sys.stderr, flush=True)
                if use_cuda:
                    torch.cuda.empty_cache()
                for txt in bt:
                    torch.manual_seed(int(args.seed))
                    if use_cuda:
                        torch.cuda.manual_seed_all(int(args.seed))
                    w, sr = model.generate_voice_clone(
                        text=txt,
                        language="Chinese",
                        voice_clone_prompt=[eff_prompt],
                        max_new_tokens=compute_max_new_tokens(txt),
                        **sampling,
                    )
                    raw_wavs.append(w[0])
            if use_cuda:
                torch.cuda.empty_cache()
            pos += len(bt)

        # In-place tail-cutoff/cliff self-healing retry BEFORE trim/fade erases evidence of abrupt EOS
        raw_healths: list[dict[str, Any]] = []
        end_win = max(1, int(round(sr * 0.020)))
        for idx, (txt, rw) in enumerate(zip(texts, raw_wavs)):
            arr0 = np.asarray(rw, dtype=np.float32).squeeze()
            if arr0.size < end_win:
                raw_healths.append({"needs_retry": False, "end_rms": 0.0, "drop_ratio": 0.0, "reason": ""})
                continue
            best_w = rw
            best_health = assess_tail_health(arr0, sr, trim_thresh_db=float(args.trim_thresh_db))
            best_rank = _tail_rank_key(best_health)
            for retry_i in range(1, 5):
                if not best_health["needs_retry"]:
                    break
                retry_seed = int(args.seed) + retry_i * 1009 + idx
                if retry_i >= 2:
                    retry_sampling = {
                        **sampling,
                        "top_p": max(float(args.top_p), 0.98),
                        "subtalker_top_p": max(float(args.top_p), 0.98),
                        "temperature": min(0.90, max(float(args.temperature) + 0.08, 0.80)),
                        "subtalker_temperature": min(0.90, max(float(args.subtalker_temperature) + 0.08, 0.80)),
                    }
                else:
                    retry_sampling = {
                        **sampling,
                        "top_p": max(float(args.top_p), 0.95),
                        "subtalker_top_p": max(float(args.top_p), 0.95),
                    }
                print(
                    f"[qwen3_tts_cli] tail-cliff retry {retry_i}/4 idx={idx} "
                    f"reason=({best_health['reason']}) seed={retry_seed} top_p={retry_sampling['top_p']:.2f}",
                    file=sys.stderr,
                    flush=True,
                )
                torch.manual_seed(retry_seed)
                if use_cuda:
                    torch.cuda.manual_seed_all(retry_seed)
                try:
                    w_try, sr_try = model.generate_voice_clone(
                        text=txt,
                        language="Chinese",
                        voice_clone_prompt=[eff_prompt],
                        max_new_tokens=compute_max_new_tokens(txt),
                        **retry_sampling,
                    )
                    cand = np.asarray(w_try[0], dtype=np.float32).squeeze()
                    if cand.size >= end_win:
                        cand_health = assess_tail_health(cand, sr_try, trim_thresh_db=float(args.trim_thresh_db))
                        cand_rank = _tail_rank_key(cand_health)
                        if cand_rank < best_rank:
                            best_rank = cand_rank
                            best_health = cand_health
                            best_w = w_try[0]
                            sr = sr_try
                except Exception as exc:
                    print(f"[qwen3_tts_cli] tail-cliff retry error idx={idx}: {exc}", file=sys.stderr, flush=True)
                    break
            raw_wavs[idx] = best_w
            raw_healths.append(best_health)
    finally:
        del model
        gc.collect()
        if use_cuda:
            torch.cuda.empty_cache()

    parts: list[Any] = []
    sentences: list[dict[str, Any]] = []
    pause_sec = max(0.0, float(args.pause_ms) / 1000.0)
    pause_arr = np.zeros(int(round(sr * pause_sec)), dtype=np.float32) if pause_sec > 0 else None
    cursor = 0.0

    eff_af = build_effective_af(
        args.studio_af or DEFAULT_FEMALE_STUDIO_AF,
        speed=float(args.speed),
        use_studio_eq=bool(args.studio_eq),
    )

    with tempfile.TemporaryDirectory(prefix="citeline_qwen3_eq_") as tmp_dir:
        tmp_root = Path(tmp_dir)
        for idx, ((disp, spk), raw_w, raw_health) in enumerate(zip(entries, raw_wavs, raw_healths)):
            arr = trim_natural_edges(
                raw_w,
                sr,
                trim_thresh_db=float(args.trim_thresh_db),
                lead_pad_ms=float(args.lead_pad_ms),
                tail_pad_ms=float(args.tail_pad_ms),
                fade_ms=float(args.fade_ms),
                append_hard_tail=not bool(eff_af),
            )
            if eff_af and arr.size > 0:
                seg_wav = tmp_root / f"seg_{idx:04d}.wav"
                # Cushion 300ms zero silence BEFORE atempo/EQ/loudnorm so WSOLA never eats tail syllables
                padded_arr = pad_before_studio_af(arr, sr, pad_ms=300.0)
                sf.write(str(seg_wav), padded_arr, sr, subtype="PCM_16")
                _apply_studio_af(seg_wav, eff_af, sr=sr)
                arr, _ = sf.read(str(seg_wav), dtype="float32")
                if arr.ndim > 1:
                    arr = arr.mean(axis=1)
                arr = trim_post_af_padding(
                    arr,
                    sr,
                    min_tail_silence_ms=120.0,
                    trim_thresh_db=float(args.trim_thresh_db),
                )
                # Pad/guard AFTER FFmpeg atempo/EQ so atempo never eats the trailing safety buffer
                post_af_health = assess_tail_health(arr, sr, trim_thresh_db=float(args.trim_thresh_db))
                arr = finalize_post_af_tail(
                    arr,
                    sr,
                    is_hard_tail=bool(raw_health.get("needs_retry") or post_af_health.get("needs_retry")),
                    trim_thresh_db=float(args.trim_thresh_db),
                )
            dur = len(arr) / float(sr)
            sentences.append(
                {
                    "text": disp,
                    "spoken": spk,
                    "a": round(cursor, 3),
                    "b": round(cursor + dur, 3),
                    "raw_tail_health": {
                        "needs_retry": bool(raw_health.get("needs_retry")),
                        "drop_ratio": float(raw_health.get("drop_ratio") or 0.0),
                        "reason": str(raw_health.get("reason") or ""),
                    },
                }
            )
            parts.append(arr)
            cursor += dur
            if pause_arr is not None and idx + 1 < len(entries):
                parts.append(pause_arr)
                cursor += pause_sec

    merged = np.concatenate(parts) if parts else np.zeros(int(sr * 0.1), dtype=np.float32)
    peak = float(np.max(np.abs(merged))) if merged.size else 0.0
    if peak > 0.89:
        merged = merged * (0.89 / peak)

    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.timeline.parent.mkdir(parents=True, exist_ok=True)
    sf.write(str(args.out), merged, sr, subtype="PCM_16")
    args.timeline.write_text(
        json.dumps({"engine": "qwen3_tts", "model": args.model, "sample_rate": sr, "sentences": sentences}, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    return 0


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Citeline Qwen3-TTS-1.7B-Base batch synthesis CLI")
    parser.add_argument("--text-file", required=True, type=Path)
    parser.add_argument("--voice", required=True, help="Reference WAV path")
    parser.add_argument("--ref-text", default="", help="Exact transcript of reference WAV (required for ICL mode)")
    parser.add_argument(
        "--x-vector-only",
        action=argparse.BooleanOptionalAction,
        default=False,
        help="Use speaker embedding only (0 ref_code frames; avoids ICL 251-frame ceiling)",
    )
    parser.add_argument("--blend-ref-wav", default="", help="Optional secondary reference WAV for speaker embedding blend")
    parser.add_argument("--blend-ref-text", default="", help="Transcript for --blend-ref-wav")
    parser.add_argument("--blend-weight", type=float, default=0.0, help="Blend weight toward --blend-ref-wav (0..1)")
    parser.add_argument("--pause-ms", type=int, default=300)
    parser.add_argument("--speed", type=float, default=1.0, help="Pitch-preserving FFmpeg atempo speed multiplier (0.5..2.0)")
    parser.add_argument("--temperature", type=float, default=0.45)
    parser.add_argument("--subtalker-temperature", type=float, default=0.40)
    parser.add_argument("--top-p", type=float, default=0.85)
    parser.add_argument("--repetition-penalty", type=float, default=1.05)
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--batch-size", type=int, default=4)
    parser.add_argument("--trim-thresh-db", type=float, default=-54.0)
    parser.add_argument("--lead-pad-ms", type=float, default=70.0)
    parser.add_argument("--tail-pad-ms", type=float, default=240.0)
    parser.add_argument("--fade-ms", type=float, default=60.0)
    parser.add_argument("--studio-eq", action=argparse.BooleanOptionalAction, default=True)
    parser.add_argument("--studio-af", default=DEFAULT_FEMALE_STUDIO_AF)
    parser.add_argument("--model", default="Qwen/Qwen3-TTS-12Hz-1.7B-Base")
    parser.add_argument("--cache-root", default=os.getenv("CITELINE_MODEL_CACHE") or "")
    parser.add_argument("--out", required=True, type=Path)
    parser.add_argument("--timeline", required=True, type=Path)
    return parser


def main(argv: Optional[list[str]] = None) -> int:
    parser = build_arg_parser()
    args = parser.parse_args(argv)
    _configure_env(args.cache_root)
    entries = parse_vo_lines(args.text_file)
    return _synth_utterances(args, entries)


if __name__ == "__main__":
    raise SystemExit(main())
