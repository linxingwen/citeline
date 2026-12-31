"""Standalone OmniVoice TTS synthesis, per-utterance WAV caching, dropout retry, and ASR/WPM audit pipeline.

Extracted from ``citeline.produce.scriptwriter`` in Phase 3 to decouple narration/storyboard
authoring from audio synthesis and caching. All public & helper symbols are re-exported from
``citeline.produce.scriptwriter`` for 100% backward compatibility.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
import wave
from pathlib import Path
from typing import Any, Callable, Optional, Sequence

from citeline.audio.tts_backend import (
    build_tts_cli_command,
    make_tts_cache_key,
    resolve_tts_backend_config,
)
from citeline.produce.profiles import REFERENCE_PROFILE, ShowProfile
from citeline.shared.audio_utils import (
    compile_tts_spoken_text,
    load_tts_pronunciation_map,
    strip_tts_inline_pronunciation,
)


def _parse_vo_lines(vo_lines_path: Path) -> list[tuple[str, str]]:
    """Return [(display_text, spoken_text), ...] from a vo_lines.txt file."""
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


def _tts_utterance_key(voice_name: str, speed: float, spoken_text: str) -> str:
    payload = f"{voice_name}|{speed:.3f}|{spoken_text.strip()}".encode("utf-8")
    return hashlib.sha1(payload).hexdigest()[:16]


def _read_pcm_wav(path: Path) -> Optional[tuple[int, int, int, bytes]]:
    """Read a PCM WAV file -> (nchannels, sampwidth, framerate, raw_frames) or None if invalid."""
    try:
        with wave.open(str(path), "rb") as wf:
            return (wf.getnchannels(), wf.getsampwidth(), wf.getframerate(), wf.readframes(wf.getnframes()))
    except Exception:
        return None


def _write_pcm_wav(path: Path, nchannels: int, sampwidth: int, framerate: int, frames: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(nchannels)
        wf.setsampwidth(sampwidth)
        wf.setframerate(framerate)
        wf.writeframes(frames)


def build_vo_group_chapter_ids(script: Any) -> list[Optional[str]]:
    """Return one chapter_id per emitted vo_lines.txt entry, matching write_vo_lines grouping."""
    lines = list(getattr(script, "lines", None) or [])
    if not lines:
        return []
    has_explicit_groups = all(getattr(ln, "tts_group", None) is not None for ln in lines)
    if not has_explicit_groups:
        return [getattr(ln, "chapter_id", None) for ln in lines]
    group_chapters: list[Optional[str]] = []
    last_key: Optional[tuple[Optional[str], Any]] = None
    for ln in lines:
        key = (getattr(ln, "chapter_id", None), getattr(ln, "tts_group", None))
        if key != last_key:
            group_chapters.append(key[0])
            last_key = key
    return group_chapters


def synthesize_voiceover(
    vo_lines_path: Path,
    out_audio_path: Path,
    timeline_path: Path,
    *,
    tts_engine: Optional[str] = None,
    tts_python: Optional[str] = None,
    tts_script: Optional[str] = None,
    voice: Optional[str] = None,
    tts_ref_wav: Optional[str] = None,
    tts_ref_text: Optional[str] = None,
    tts_blend_ref_wav: Optional[str] = None,
    tts_blend_ref_text: Optional[str] = None,
    tts_blend_weight: float = 0.0,
    tts_temperature: float = 0.45,
    tts_subtalker_temperature: float = 0.40,
    tts_x_vector_only: bool = False,
    tts_top_p: Optional[float] = None,
    speed: float = 0.84,
    duration_factor: Optional[float] = None,
    pause_ms: int = 260,
    chapter_pause_ms: Optional[int] = None,
    chapter_ids: Optional[Sequence[Optional[str]]] = None,
    cache_dir: Optional[Path] = None,
    pronunciation_dict_path: Optional[str | Path] = None,
    enable_asr_audit: bool = False,
    asr_auditor: Optional[Callable[[Path, str], dict[str, Any]]] = None,
    asr_model_size: str = "base",
    asr_engine: str = "auto",
    gpu_python: Optional[str] = None,
) -> tuple[Path, Path]:
    """Run local TTS CLI (IndexTTS-2.5 or legacy OmniVoice) with per-utterance incremental WAV caching."""
    backend_cfg = resolve_tts_backend_config(
        engine=tts_engine,
        tts_python=tts_python,
        tts_script=tts_script,
        voice=voice,
        tts_ref_wav=tts_ref_wav,
        tts_ref_text=tts_ref_text,
        tts_blend_ref_wav=tts_blend_ref_wav,
        tts_blend_ref_text=tts_blend_ref_text,
        tts_blend_weight=tts_blend_weight,
        temperature=tts_temperature,
        subtalker_temperature=tts_subtalker_temperature,
        tts_x_vector_only=tts_x_vector_only,
        tts_top_p=tts_top_p,
        speed=speed,
        duration_factor=duration_factor,
        pause_ms=pause_ms,
    )
    py_exe = backend_cfg.python_exe
    script_file = backend_cfg.script_path
    voice_name = backend_cfg.voice_or_ref

    if not py_exe or not script_file:
        raise RuntimeError(
            "TTS engine not configured. Set CITELINE_INDEXTTS_PYTHON (or CITELINE_TTS_PYTHON + CITELINE_TTS_SCRIPT) "
            "or pass --tts-python and --tts-script."
        )
    if not Path(py_exe).exists():
        raise FileNotFoundError(f"TTS python executable not found: {py_exe}")
    if not Path(script_file).exists():
        raise FileNotFoundError(f"TTS script not found: {script_file}")

    out_audio_path.parent.mkdir(parents=True, exist_ok=True)
    timeline_path.parent.mkdir(parents=True, exist_ok=True)

    raw_entries = _parse_vo_lines(vo_lines_path)
    pron_map = (
        load_tts_pronunciation_map(pronunciation_dict_path)
        if backend_cfg.engine in ("omnivoice", "qwen3_tts")
        else None
    )
    entries = [
        (
            disp,
            compile_tts_spoken_text(
                spk,
                engine=backend_cfg.engine,
                pronunciation_dict_path=pronunciation_dict_path,
                pronunciation_map=pron_map,
            ),
        )
        for disp, spk in raw_entries
    ]
    effective_cache = cache_dir if cache_dir is not None else (out_audio_path.parent / "tts_cache")
    effective_cache.mkdir(parents=True, exist_ok=True)

    # Identify only uncached utterances so editing 1 line re-synthesizes only 1 line
    keys = [
        make_tts_cache_key(
            engine=backend_cfg.engine,
            voice_or_ref=voice_name,
            speed=speed,
            spoken_text=spk,
            duration_factor=backend_cfg.duration_factor,
            blend_ref_wav=backend_cfg.blend_ref_wav,
            blend_weight=backend_cfg.blend_weight,
            temperature=backend_cfg.temperature,
            subtalker_temperature=backend_cfg.subtalker_temperature,
            ref_text=backend_cfg.ref_text,
            blend_ref_text=backend_cfg.blend_ref_text,
            x_vector_only=backend_cfg.x_vector_only,
            top_p=backend_cfg.top_p,
        )
        for _, spk in entries
    ]
    missing_unique: list[tuple[str, str, str]] = []
    seen_missing: set[str] = set()
    for key, (disp, spk) in zip(keys, entries):
        wav_file = effective_cache / f"{key}.wav"
        if not wav_file.is_file() or _read_pcm_wav(wav_file) is None:
            if key not in seen_missing:
                seen_missing.add(key)
                missing_unique.append((key, disp, spk))

    def _run_tts_cli(text_file: Path, out_wav: Path, out_tl: Path, pause: int, *, seed: Optional[int] = None) -> None:
        cmd = build_tts_cli_command(
            backend_cfg,
            text_file=text_file,
            out_wav=out_wav,
            out_tl=out_tl,
            pause_ms=pause,
        )
        if seed is not None and backend_cfg.engine == "qwen3_tts":
            cmd.extend(["--seed", str(int(seed))])
        res = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")
        if res.returncode != 0:
            raise RuntimeError(f"TTS ({backend_cfg.engine}) failed (code={res.returncode}): {res.stderr or res.stdout}")
        if not out_wav.exists() or not out_tl.exists():
            raise RuntimeError("TTS exited 0 but output audio or timeline.json was not created.")

    ephemeral_pcm: dict[str, tuple[int, int, int, bytes]] = {}
    audit_warnings: list[dict[str, Any]] = []

    if missing_unique and entries:
        with tempfile.TemporaryDirectory(prefix="citeline_tts_delta_") as tmp_dir:
            tmp_root = Path(tmp_dir)
            delta_txt = tmp_root / "delta_vo.txt"
            delta_wav = tmp_root / "delta.wav"
            delta_tl = tmp_root / "delta_timeline.json"
            delta_txt.write_text(
                "\n".join(f"{disp} || {spk}" for _, disp, spk in missing_unique) + "\n",
                encoding="utf-8",
            )
            _run_tts_cli(delta_txt, delta_wav, delta_tl, pause=120)

            pcm = _read_pcm_wav(delta_wav)
            if pcm is None:
                # Graceful fallback for non-WAV mock TTS scripts in tests
                _run_tts_cli(vo_lines_path, out_audio_path, timeline_path, pause=pause_ms)
                return out_audio_path, timeline_path

            nch, sw, sr, raw_bytes = pcm
            frame_bytes = nch * sw
            total_samples = len(raw_bytes) // frame_bytes
            tl_data = json.loads(delta_tl.read_text(encoding="utf-8"))
            sents = tl_data.get("sentences") or []
            if len(sents) != len(missing_unique):
                _run_tts_cli(vo_lines_path, out_audio_path, timeline_path, pause=pause_ms)
                return out_audio_path, timeline_path

            from citeline.produce.audio_audit import audit_tts_audio

            for (key, disp_u, spk_u), sent in zip(missing_unique, sents):
                a_idx = max(0, int(round(float(sent["a"]) * sr)))
                b_idx = min(total_samples, int(round(float(sent["b"]) * sr)))
                if b_idx <= a_idx:
                    b_idx = min(total_samples, a_idx + max(1, int(0.05 * sr)))
                slice_bytes = raw_bytes[a_idx * frame_bytes : b_idx * frame_bytes]

                # Guard against anomalous TTS speaking rate, interior RMS dead-air dropout, or tail cutoff
                spk_plain = strip_tts_inline_pronunciation(spk_u)
                cn_count = len(re.findall(r"[\u4e00-\u9fff0-9]", spk_plain))
                dur_sec = max(0.05, (b_idx - a_idx) / max(1, sr))
                init_audit = audit_tts_audio(
                    (nch, sw, sr, slice_bytes),
                    spk_plain,
                    engine=backend_cfg.engine,
                    key=key,
                    text=disp_u,
                    duration_sec=dur_sec,
                )

                def _cand_rank(c_audit: dict[str, Any]) -> tuple[int, float, float]:
                    c_cps = float(c_audit.get("cps") or 0.0)
                    c_drop = c_audit.get("dropout") or {}
                    c_tail = c_audit.get("tail_cutoff") or {}
                    c_rate_ok = 0 if not (cn_count >= 10 and (c_cps < 2.1 or c_cps > 8.5)) else 1
                    c_drop_ok = 0 if not c_drop.get("flagged") else 1
                    c_tail_ok = 0 if not c_tail.get("flagged") else 1
                    return (
                        c_rate_ok + c_drop_ok + c_tail_ok,
                        float(c_drop.get("excess_dead_air_sec") or 0.0),
                        abs(c_cps - 4.6),
                    )

                best_bytes = slice_bytes
                best_audit = init_audit
                best_rank = _cand_rank(init_audit)

                if init_audit.get("flagged"):
                    for retry_i in range(2):
                        r_txt = tmp_root / f"retry_{key}_{retry_i}.txt"
                        r_wav = tmp_root / f"retry_{key}_{retry_i}.wav"
                        r_tl = tmp_root / f"retry_{key}_{retry_i}.json"
                        r_txt.write_text(f"{disp_u} || {spk_u}\n", encoding="utf-8")
                        retry_seed = (42 + (retry_i + 1) * 101) if backend_cfg.engine == "qwen3_tts" else None
                        try:
                            _run_tts_cli(r_txt, r_wav, r_tl, pause=80, seed=retry_seed)
                            rpcm = _read_pcm_wav(r_wav)
                            if rpcm is not None:
                                rnch, rsw, rsr, rbytes = rpcm
                                if (rnch, rsw, rsr) == (nch, sw, sr):
                                    # Trim retry audio by r_tl [a, b] instead of keeping leading/trailing silence
                                    try:
                                        r_tl_obj = json.loads(r_tl.read_text(encoding="utf-8"))
                                        r_sents = r_tl_obj.get("sentences") or []
                                        if r_sents:
                                            r_tot = len(rbytes) // frame_bytes
                                            ra = max(0, int(round(float(r_sents[0]["a"]) * rsr)))
                                            rb = min(r_tot, int(round(float(r_sents[0]["b"]) * rsr)))
                                            if rb > ra:
                                                rbytes = rbytes[ra * frame_bytes : rb * frame_bytes]
                                    except Exception:
                                        pass
                                    rdur = max(0.05, (len(rbytes) // frame_bytes) / max(1, sr))
                                    r_audit = audit_tts_audio(
                                        (rnch, rsw, rsr, rbytes),
                                        spk_plain,
                                        engine=backend_cfg.engine,
                                        key=key,
                                        text=disp_u,
                                        duration_sec=rdur,
                                    )
                                    rrank = _cand_rank(r_audit)
                                    if rrank < best_rank:
                                        best_rank = rrank
                                        best_bytes = rbytes
                                        best_audit = r_audit
                                    if rrank[0] == 0:
                                        break
                        except Exception:
                            break
                    slice_bytes = best_bytes

                best_cps = float(best_audit.get("cps") or 0.0)
                best_drop = best_audit.get("dropout") or {}
                best_tail = best_audit.get("tail_cutoff") or {}
                still_flagged = bool(best_audit.get("flagged"))
                if still_flagged:
                    flagged_dir = effective_cache / "_flagged"
                    flagged_wav = flagged_dir / f"{key}.wav"
                    if len(slice_bytes) > 0:
                        _write_pcm_wav(flagged_wav, nch, sw, sr, slice_bytes)
                    warn_item = {
                        **best_audit,
                        "cached": False,
                        "wav_path": str(flagged_wav) if flagged_wav.is_file() else "",
                        "wav_name": f"_flagged/{key}.wav" if flagged_wav.is_file() else "",
                    }
                    audit_warnings.append(warn_item)
                    print(
                        f"[produce][WARN] TTS 切片异常（已落盘 _flagged，未写入永久缓存）key={key} cps={best_cps:.2f} "
                        f"dropout={best_drop.get('reason') or 'none'} tail={best_tail.get('reason') or 'none'} text={disp_u[:28]}",
                        file=sys.stderr,
                        flush=True,
                    )
                if (not still_flagged) and len(slice_bytes) > 0:
                    _write_pcm_wav(effective_cache / f"{key}.wav", nch, sw, sr, slice_bytes)
                else:
                    ephemeral_pcm[key] = (nch, sw, sr, slice_bytes)

    # Stitch all cached utterances in exact order with intra-chapter pause_ms and inter-chapter chapter_pause_ms
    if entries:
        stitched_chunks: list[bytes] = []
        timeline_sents: list[dict[str, Any]] = []
        ref_fmt: Optional[tuple[int, int, int]] = None
        cursor_samples = 0
        effective_chapter_pause_ms = (
            max(0, int(chapter_pause_ms))
            if chapter_pause_ms is not None
            else max(0, int(REFERENCE_PROFILE.tts_chapter_pause_ms))
        )
        has_chapter_ids = chapter_ids is not None and len(chapter_ids) == len(entries)
        if chapter_ids is not None and len(chapter_ids) != len(entries):
            print(
                f"[produce][WARN] chapter_ids 长度({len(chapter_ids)}) 与 vo_lines 条目数({len(entries)}) 不一致，"
                "章间停顿已回退为句间停顿；请检查 script.lines 的 tts_group 映射。",
                file=sys.stderr,
                flush=True,
            )

        for idx, (key, (disp, _)) in enumerate(zip(keys, entries)):
            pcm = ephemeral_pcm.get(key) if key in ephemeral_pcm else _read_pcm_wav(effective_cache / f"{key}.wav")
            if pcm is None:
                _run_tts_cli(vo_lines_path, out_audio_path, timeline_path, pause=pause_ms)
                return out_audio_path, timeline_path
            nch, sw, sr, raw_bytes = pcm
            if ref_fmt is None:
                ref_fmt = (nch, sw, sr)
            frame_bytes = nch * sw
            n_samples = len(raw_bytes) // frame_bytes
            a_sec = cursor_samples / sr
            b_sec = (cursor_samples + n_samples) / sr
            timeline_sents.append({"i": idx, "a": round(a_sec, 4), "b": round(b_sec, 4), "text": disp})
            stitched_chunks.append(raw_bytes)
            cursor_samples += n_samples
            if idx < len(entries) - 1:
                cur_ch = chapter_ids[idx] if has_chapter_ids else None
                next_ch = chapter_ids[idx + 1] if has_chapter_ids else None
                is_chapter_switch = (
                    has_chapter_ids
                    and cur_ch is not None
                    and next_ch is not None
                    and str(cur_ch) != str(next_ch)
                )
                gap_ms = effective_chapter_pause_ms if is_chapter_switch else pause_ms
                if gap_ms > 0:
                    pause_samples = int(round(sr * gap_ms / 1000.0))
                    stitched_chunks.append(b"\x00" * (pause_samples * frame_bytes))
                    cursor_samples += pause_samples

        assert ref_fmt is not None
        nch, sw, sr = ref_fmt
        # Append gentle 0.85s trailing silence freeze buffer so the outro never ends abruptly
        outro_pad_samples = int(round(sr * 0.85))
        if outro_pad_samples > 0:
            stitched_chunks.append(b"\x00" * (outro_pad_samples * (nch * sw)))
            cursor_samples += outro_pad_samples
        _write_pcm_wav(out_audio_path, nch, sw, sr, b"".join(stitched_chunks))
        total_dur = round(cursor_samples / sr, 4)
        timeline_path.write_text(
            json.dumps({"duration": total_dur, "sentences": timeline_sents}, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )

        # Enrich dropout/rate/tail-cutoff audit items with stitched timestamps, also audit cache-hit utterances
        # so partial cache hits never wipe prior warnings from audio_audit.json.
        from citeline.produce.audio_audit import audit_tts_audio as _audit_tts_cached

        seen_warn_keys = {str(w.get("key") or "") for w in audit_warnings}
        for key, (disp_c, spk_c), sent_obj in zip(keys, entries, timeline_sents):
            if key in seen_warn_keys:
                continue
            cand_wav = effective_cache / f"{key}.wav"
            if not cand_wav.is_file():
                continue
            spk_plain_c = strip_tts_inline_pronunciation(spk_c)
            dur_c = max(0.05, float(sent_obj.get("b") or 0.0) - float(sent_obj.get("a") or 0.0))
            audit_c = _audit_tts_cached(
                cand_wav,
                spk_plain_c,
                engine=backend_cfg.engine,
                key=key,
                text=disp_c,
                duration_sec=dur_c,
                cached=True,
                wav_path=cand_wav,
                wav_name=cand_wav.name,
            )
            if audit_c.get("flagged"):
                seen_warn_keys.add(key)
                audit_warnings.append(audit_c)

        ts_by_key: dict[str, dict[str, Any]] = {}
        for key, sent_obj in zip(keys, timeline_sents):
            if key not in ts_by_key:
                ts_by_key[key] = sent_obj
        for warn_item in audit_warnings:
            w_key = str(warn_item.get("key") or "")
            sent_obj = ts_by_key.get(w_key)
            if sent_obj:
                a_s = float(sent_obj.get("a") or 0.0)
                b_s = float(sent_obj.get("b") or a_s)
                warn_item["a"] = round(a_s, 3)
                warn_item["b"] = round(b_s, 3)
                warn_item["mm_ss"] = f"{int(round(a_s)) // 60:02d}:{int(round(a_s)) % 60:02d}"
            if not warn_item.get("wav_path"):
                cand_flagged = effective_cache / "_flagged" / f"{w_key}.wav"
                cand_wav = effective_cache / f"{w_key}.wav"
                if w_key and cand_flagged.is_file():
                    warn_item["wav_path"] = str(cand_flagged)
                    warn_item["wav_name"] = f"_flagged/{w_key}.wav"
                elif w_key and cand_wav.is_file():
                    warn_item["wav_path"] = str(cand_wav)
                    warn_item["wav_name"] = cand_wav.name

        asr_status = "disabled"
        asr_backend = "none"
        asr_audited_count = 0
        asr_anomalies: list[dict[str, Any]] = []
        asr_by_key: dict[str, dict[str, Any]] = {}
        if enable_asr_audit or (asr_auditor is not None):
            from citeline.produce.audio_audit import run_pinyin_asr_audit_for_utterances

            with tempfile.TemporaryDirectory(prefix="citeline_asr_audit_") as asr_tmp:
                asr_tmp_root = Path(asr_tmp)
                utt_records: list[dict[str, Any]] = []
                for idx, (key, (disp, spk), sent_obj) in enumerate(zip(keys, entries, timeline_sents)):
                    wav_p = effective_cache / f"{key}.wav"
                    if not wav_p.is_file():
                        flagged_p = effective_cache / "_flagged" / f"{key}.wav"
                        if flagged_p.is_file():
                            wav_p = flagged_p
                        elif key in ephemeral_pcm:
                            e_nch, e_sw, e_sr, e_bytes = ephemeral_pcm[key]
                            wav_p = asr_tmp_root / f"{key}.wav"
                            _write_pcm_wav(wav_p, e_nch, e_sw, e_sr, e_bytes)
                    if wav_p.is_file():
                        utt_records.append(
                            {
                                "i": idx,
                                "key": key,
                                "text": disp,
                                "spoken_text": strip_tts_inline_pronunciation(spk),
                                "wav_path": wav_p,
                                "a": float(sent_obj.get("a") or 0.0),
                                "b": float(sent_obj.get("b") or 0.0),
                            }
                        )
                asr_res = run_pinyin_asr_audit_for_utterances(
                    utt_records,
                    asr_auditor=asr_auditor,
                    model_size=asr_model_size,
                    asr_engine=asr_engine,
                    gpu_python=gpu_python,
                )
                asr_status = str(asr_res.get("status") or "completed")
                asr_backend = str(asr_res.get("asr_backend") or "none")
                asr_audited_count = int(asr_res.get("audited_count") or 0)
                asr_anomalies = list(asr_res.get("asr_anomalies") or [])
                asr_by_key = dict(asr_res.get("by_key") or {})
                for row in asr_anomalies:
                    # Keep cache or _flagged wav path when present; avoid leaking deleted temp dir paths
                    r_key = str(row.get("key") or "")
                    cache_wav = effective_cache / f"{r_key}.wav"
                    flagged_wav = effective_cache / "_flagged" / f"{r_key}.wav"
                    if r_key and cache_wav.is_file():
                        row["wav_path"] = str(cache_wav)
                        row["wav_name"] = cache_wav.name
                    elif r_key and flagged_wav.is_file():
                        row["wav_path"] = str(flagged_wav)
                        row["wav_name"] = f"_flagged/{r_key}.wav"
                    elif r_key:
                        row["wav_name"] = f"{r_key}.wav"
                for warn_item in audit_warnings:
                    w_key = str(warn_item.get("key") or "")
                    if w_key in asr_by_key:
                        warn_item["asr"] = asr_by_key[w_key]

        audit_path = out_audio_path.parent / "audio_audit.json"
        if missing_unique or enable_asr_audit or (asr_auditor is not None) or not audit_path.is_file():
            try:
                existing_prosody: list[dict[str, Any]] = []
                if audit_path.is_file():
                    prev_obj = json.loads(audit_path.read_text(encoding="utf-8"))
                    if isinstance(prev_obj, dict) and isinstance(prev_obj.get("prosody_splits"), list):
                        existing_prosody = prev_obj["prosody_splits"]
                audit_payload: dict[str, Any] = {
                    "tts_engine": backend_cfg.engine,
                    "flagged_count": len(audit_warnings),
                    "items": audit_warnings,
                    "asr_status": asr_status,
                    "asr_backend": asr_backend,
                    "asr_audited_count": asr_audited_count,
                    "asr_flagged_count": len(asr_anomalies),
                    "asr_anomalies": asr_anomalies,
                }
                if existing_prosody:
                    audit_payload["prosody_splits"] = existing_prosody
                audit_path.write_text(
                    json.dumps(audit_payload, ensure_ascii=False, indent=2),
                    encoding="utf-8",
                )
            except Exception:
                pass
        return out_audio_path, timeline_path

    _run_tts_cli(vo_lines_path, out_audio_path, timeline_path, pause=pause_ms)
    return out_audio_path, timeline_path


def audit_audio_wpm(
    vo_lines_path: Path,
    timeline_path: Path,
    *,
    profile: Optional[ShowProfile] = None,
) -> dict[str, Any]:
    """Audit synthesized voiceover speaking rate (WPM) against ShowProfile targets."""
    prof = profile or REFERENCE_PROFILE
    lines = [
        ln.split("||", 1)[0].strip()
        for ln in vo_lines_path.read_text(encoding="utf-8").splitlines()
        if ln.strip() and not ln.strip().startswith("#")
    ]
    chars = sum(len(re.sub(r"[，。；！？、：“”‘’《》\s]", "", x)) for x in lines)
    tl = json.loads(timeline_path.read_text(encoding="utf-8"))
    dur = float(tl.get("duration") or 0.0)
    wpm = round((chars / dur) * 60.0, 1) if dur > 0 else 0.0
    within = prof.target_wpm_min <= wpm <= prof.target_wpm_max
    warning = None
    if dur > 0 and not within:
        warning = (
            f"实际语速 {wpm} 字/分钟超出 {prof.profile_id} 目标区间 "
            f"[{prof.target_wpm_min}, {prof.target_wpm_max}]，建议微调 tts_speed 或 tts_pause_ms。"
        )
    return {
        "chars": chars,
        "duration_sec": round(dur, 2),
        "wpm": wpm,
        "target_range": [prof.target_wpm_min, prof.target_wpm_max],
        "within_target": within,
        "warning": warning,
    }


