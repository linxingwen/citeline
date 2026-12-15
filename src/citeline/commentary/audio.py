"""Dual-host broadcast audio synthesis, RMS loudness normalization, and Whisper alignment
for Citeline commentary (《引线观察》).

Zero case-specific hardcoding:
- Speaker voices, speeds, pauses, and loudness targets come from a YAML profile (default:
  profiles/yinxian_guancha.yaml).
- Episode-specific foreign/clinical/legal pronunciations can be supplied via --pron-dict JSON/YAML.
- OmniVoice executable paths are injected via CLI flags or environment variables
  (CITELINE_OMNIVOICE_PYTHON / CITELINE_OMNIVOICE_TTS).
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import wave
from pathlib import Path
from typing import Any

import numpy as np
import yaml

from .subtitles import rebuild_single_line_manifest, split_semantic_clauses

YEAR_DIGITS = str.maketrans("0123456789", "零一二三四五六七八九")

DEFAULT_PROFILE: dict[str, Any] = {
    "hosts": {
        "left": {
            "id": "xiaoxia",
            "name": "小夏",
            "voice": "female_news_low",
            "speed": 0.93,
            "pause_ms": 160,
            "target_rms_db": -18.8,
        },
        "right": {
            "id": "dawei",
            "name": "大维",
            "voice": "host_user_male",
            "speed": 1.00,
            "pause_ms": 160,
            "target_rms_db": -17.8,
        },
    },
    "audio": {
        "max_tts_chunk_len": 52,
        "intro_pad_sec": 0.30,
        "pause_speaker_switch_sec": 0.45,
        "pause_paragraph_sec": 0.34,
        "pause_sentence_sec": 0.22,
        "pause_intra_sentence_sec": 0.13,
        "whisper_model_size": "base",
        "whisper_onset_lead_sec": 0.12,
        "peak_ceiling_db": -1.0,
    },
    "subtitles": {
        "max_clause_len": 29,
    },
}


def load_commentary_profile(profile_path: Path | None = None) -> dict[str, Any]:
    """Load commentary profile YAML with safe fallback to built-in defaults."""
    merged = json.loads(json.dumps(DEFAULT_PROFILE))
    candidates = [profile_path] if profile_path is not None else [Path("profiles/yinxian_guancha.yaml")]
    for p in candidates:
        if p is not None and p.is_file():
            raw = yaml.safe_load(p.read_text(encoding="utf-8")) or {}
            for section in ("hosts", "audio", "subtitles", "cover", "palette"):
                if isinstance(raw.get(section), dict):
                    if section == "hosts":
                        for side in ("left", "right"):
                            if isinstance(raw["hosts"].get(side), dict):
                                merged["hosts"][side].update(raw["hosts"][side])
                    else:
                        merged.setdefault(section, {}).update(raw[section])
            break
    return merged


def load_pronunciation_dict(path: Path | None) -> dict[str, str]:
    """Load optional episode-specific pronunciation overrides from JSON or YAML."""
    if path is None or not path.is_file():
        return {}
    raw = path.read_text(encoding="utf-8")
    data = json.loads(raw) if path.suffix.lower() == ".json" else (yaml.safe_load(raw) or {})
    if not isinstance(data, dict):
        raise ValueError(f"Pronunciation dictionary must be a key-value mapping: {path}")
    return {str(k): str(v) for k, v in data.items()}


def to_pronunciation(text: str, extra_replacements: dict[str, str] | None = None) -> str:
    """Convert display sentence to smooth Chinese TTS pronunciation track (universal rules)."""
    s = text
    # Remove spaces between CJK characters and ASCII/digits first so downstream Chinese replacements leave no stray gaps
    s = re.sub(r"(?<=[\u4e00-\u9fff])\s+(?=[\dA-Za-z])", "", s)
    s = re.sub(r"(?<=[\dA-Za-z])\s+(?=[\u4e00-\u9fff])", "", s)
    # Percentage and per-mille -> spoken Chinese '百分之' / '千分之' so TTS never drops '%'
    s = re.sub(r"(\d+(?:\.\d+)?)\s*%", r"百分之\1", s)
    s = re.sub(r"(\d+(?:\.\d+)?)\s*‰", r"千分之\1", s)
    # Four-digit years -> Chinese digit reading (e.g. 2024 年 -> 二零二四年)
    s = re.sub(r"(?<!\d)(19\d{2}|20\d{2})\s*年", lambda m: m.group(1).translate(YEAR_DIGITS) + "年", s)
    # Spoken Mandarin quantifier rule: '2' + quantifier -> '两' (excludes 2月, 2.0, 10.2%)
    s = re.sub(r"(?<![\d\.])2\s*(岁|点|万|个|名|条|次|年|项|类|种|家|所|起|倍)", r"两\1", s)

    # Apply episode-specific pronunciation overrides if provided
    if extra_replacements:
        for old, new in extra_replacements.items():
            s = s.replace(old, new)

    # Universal punctuation & symbol normalization for natural TTS prosody
    s = s.replace("×", "和")
    s = s.replace("——", "，")
    s = s.replace("：", "，")
    # Insert light pause between quantifier + immediate date digit (e.g. 362只7日 -> 362只，7日)
    s = re.sub(r"([只名所例条元项])\s*(\d+日)", r"\1，\2", s)
    return s.strip()


def split_prosodic_chunks(paragraph: str, max_tts_len: int = 52) -> list[tuple[str, list[int]]]:
    """Split a paragraph into natural broadcast TTS chunks (strictly <= max_tts_len at punctuation
    boundaries) to prevent dropped syllables on overly long sentences.
    """
    raw_chunks = re.findall(r"[^。！？]+[。！？]+(?:[”’])?(?:\[\d+\])*", paragraph)
    if not raw_chunks:
        raw_chunks = [paragraph]
    out: list[tuple[str, list[int]]] = []
    for ch in raw_chunks:
        ch = ch.strip()
        if not ch:
            continue
        cites = [int(x) for x in re.findall(r"\[(\d+)\]", ch)]
        clean = re.sub(r"\[\d+\]", "", ch).replace("**", "").strip()
        if not clean:
            continue

        if len(clean) <= max_tts_len:
            sub_parts = [clean]
        else:
            major = [s.strip() for s in re.split(r"(?<=[；：])|——", clean) if s.strip()]
            sub_parts = []
            for mseg in major:
                if len(mseg) <= max_tts_len:
                    sub_parts.append(mseg)
                else:
                    commas = [c.strip() for c in re.split(r"(?<=，)", mseg) if c.strip()]
                    buf = ""
                    for c in commas:
                        if not buf:
                            buf = c
                        elif len(buf) + len(c) <= max_tts_len:
                            buf += c
                        else:
                            sub_parts.append(buf)
                            buf = c
                    if buf:
                        sub_parts.append(buf)

        merged_subs: list[str] = []
        for sp in sub_parts:
            if merged_subs and len(sp) <= 8:
                merged_subs[-1] += sp
            else:
                merged_subs.append(sp)

        for sp in merged_subs:
            if out and len(sp) <= 8:
                prev_txt, prev_cites = out[-1]
                out[-1] = (prev_txt + sp, sorted(set(prev_cites + cites)))
            else:
                out.append((sp, sorted(set(cites))))
    return out


def parse_dual_host_script(
    script_md: Path,
    *,
    left_name: str = "小夏",
    right_name: str = "大维",
    left_id: str = "xiaoxia",
    right_id: str = "dawei",
    max_tts_len: int = 52,
    extra_replacements: dict[str, str] | None = None,
) -> list[dict[str, Any]]:
    """Parse a Markdown dual-host script (`**大维**：...` / `**小夏**：...`) into TTS chunks."""
    raw = script_md.read_text(encoding="utf-8").split("## 参考文献")[0]
    pat = rf"\*\*({re.escape(right_name)}|{re.escape(left_name)})\*\*：(.*?)(?=\n\*\*(?:{re.escape(right_name)}|{re.escape(left_name)})\*\*：|\n---|\Z)"
    turns = re.findall(pat, raw, re.S)
    items: list[dict[str, Any]] = []
    sent_global_idx = 0
    for turn_idx, (spk_cn, content) in enumerate(turns, start=1):
        speaker = right_id if spk_cn == right_name else left_id
        paras = [p.strip() for p in content.strip().split("\n\n") if p.strip()]
        for p_idx, p in enumerate(paras):
            for disp, cites in split_prosodic_chunks(p, max_tts_len=max_tts_len):
                sent_global_idx += 1
                items.append(
                    {
                        "id": f"S{sent_global_idx:03d}",
                        "turn_idx": turn_idx,
                        "speaker": speaker,
                        "speaker_cn": spk_cn,
                        "para_idx": p_idx,
                        "display": disp,
                        "pron": to_pronunciation(disp, extra_replacements=extra_replacements),
                        "citations": cites,
                    }
                )
    return items


def normalize_speaker_wave(
    samples: np.ndarray,
    target_rms_db: float = -18.0,
    peak_ceiling_db: float = -1.0,
) -> np.ndarray:
    """Normalize active speech RMS to target_rms_db with gentle tanh soft-limiting."""
    active = samples[np.abs(samples) > 0.01]
    if len(active) == 0:
        return samples.astype(np.float32)
    cur_rms = float(np.sqrt(np.mean(active**2)) + 1e-9)
    target_rms = 10.0 ** (target_rms_db / 20.0)
    out = samples * (target_rms / cur_rms)
    ceiling = 10.0 ** (peak_ceiling_db / 20.0)
    over = np.abs(out) > ceiling
    if np.any(over):
        out = np.where(over, np.sign(out) * (ceiling * np.tanh(np.abs(out) / ceiling)), out)
    return out.astype(np.float32)


def read_wav_mono(path: Path) -> tuple[int, np.ndarray]:
    with wave.open(str(path), "rb") as wf:
        sr = wf.getframerate()
        nch = wf.getnchannels()
        sw = wf.getsampwidth()
        frames = wf.readframes(wf.getnframes())
    dtype = np.int16 if sw == 2 else np.int32
    arr = np.frombuffer(frames, dtype=dtype).astype(np.float32)
    if nch > 1:
        arr = arr.reshape(-1, nch).mean(axis=1)
    scale = 32768.0 if sw == 2 else 2147483648.0
    return sr, arr / scale


def write_wav_mono(path: Path, sr: int, samples: np.ndarray) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    clipped = np.clip(samples, -1.0, 1.0)
    pcm = (clipped * 32767.0).astype(np.int16)
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sr)
        wf.writeframes(pcm.tobytes())


def _resolve_omnivoice_paths(
    omnivoice_python: str | None,
    omnivoice_tts: str | None,
) -> tuple[str, str]:
    py = omnivoice_python or os.environ.get("CITELINE_OMNIVOICE_PYTHON", "")
    tts = omnivoice_tts or os.environ.get("CITELINE_OMNIVOICE_TTS", "")
    if not py or not tts:
        raise RuntimeError(
            "OmniVoice paths not configured. Pass --omnivoice-python and --omnivoice-tts, "
            "or set CITELINE_OMNIVOICE_PYTHON and CITELINE_OMNIVOICE_TTS in environment."
        )
    return py, tts


def _synth_speaker_batch(
    speaker: str,
    speaker_items: list[dict[str, Any]],
    *,
    host_cfg: dict[str, Any],
    audio_dir: Path,
    cache_dir: Path,
    omnivoice_python: str,
    omnivoice_tts: str,
    peak_ceiling_db: float = -1.0,
) -> dict[str, dict[str, Any]]:
    txt_path = audio_dir / f"batch_{speaker}.txt"
    wav_path = audio_dir / f"batch_{speaker}.wav"
    tl_path = audio_dir / f"batch_{speaker}_timeline.json"

    lines = [f"{it['display']} || {it['pron']}" for it in speaker_items]
    txt_path.write_text("\n".join(lines) + "\n", encoding="utf-8")

    cmd = [
        omnivoice_python,
        omnivoice_tts,
        "--text-file",
        str(txt_path),
        "--voice",
        str(host_cfg["voice"]),
        "--speed",
        str(host_cfg["speed"]),
        "--pause-ms",
        str(host_cfg["pause_ms"]),
        "--cache-dir",
        str(cache_dir),
        "--out",
        str(wav_path),
        "--timeline",
        str(tl_path),
    ]
    log_path = audio_dir / f"tts_{speaker}.log"
    with log_path.open("w", encoding="utf-8") as lf:
        proc = subprocess.run(cmd, stdout=lf, stderr=subprocess.STDOUT, check=False)
    if proc.returncode != 0:
        raise RuntimeError(f"OmniVoice failed for {speaker} (exit {proc.returncode}), see {log_path}")

    tl_raw = json.loads(tl_path.read_text(encoding="utf-8"))
    entries = (
        tl_raw
        if isinstance(tl_raw, list)
        else tl_raw.get("items") or tl_raw.get("lines") or tl_raw.get("sentences") or []
    )
    if len(entries) != len(speaker_items):
        raise RuntimeError(f"Timeline length mismatch for {speaker}: {len(entries)} vs {len(speaker_items)}")

    sr, full_wave = read_wav_mono(wav_path)
    full_wave = normalize_speaker_wave(
        full_wave,
        target_rms_db=float(host_cfg.get("target_rms_db", -18.0)),
        peak_ceiling_db=peak_ceiling_db,
    )
    out_map: dict[str, dict[str, Any]] = {}
    for it, ent in zip(speaker_items, entries):
        a = float(ent.get("start", ent.get("a", 0.0)))
        b = float(ent.get("end", ent.get("b", a)))
        i0 = max(0, int(round(a * sr)))
        i1 = min(len(full_wave), int(round(b * sr)))
        out_map[it["id"]] = {"sr": sr, "wave": full_wave[i0:i1], "dur": (i1 - i0) / sr}
    return out_map


def produce_commentary_audio(
    script_md: Path,
    out_dir: Path,
    *,
    profile_path: Path | None = None,
    pron_dict_path: Path | None = None,
    omnivoice_python: str | None = None,
    omnivoice_tts: str | None = None,
    topic: str = "",
    preview_sec: float = 60.0,
    run_whisper: bool = True,
) -> dict[str, Any]:
    """Run end-to-end dual-host commentary TTS, RMS normalization, stitching, Whisper alignment,
    and strict single-line subtitle manifest rebuild.
    """
    profile = load_commentary_profile(profile_path)
    left_cfg = profile["hosts"]["left"]
    right_cfg = profile["hosts"]["right"]
    aud_cfg = profile["audio"]
    sub_cfg = profile["subtitles"]

    extra_pron = load_pronunciation_dict(pron_dict_path)
    items = parse_dual_host_script(
        script_md,
        left_name=str(left_cfg["name"]),
        right_name=str(right_cfg["name"]),
        left_id=str(left_cfg["id"]),
        right_id=str(right_cfg["id"]),
        max_tts_len=int(aud_cfg["max_tts_chunk_len"]),
        extra_replacements=extra_pron,
    )
    if not items:
        raise ValueError(f"No dual-host turns found in {script_md}")

    py_exe, tts_script = _resolve_omnivoice_paths(omnivoice_python, omnivoice_tts)
    out_dir.mkdir(parents=True, exist_ok=True)
    cache_dir = out_dir / "tts_cache"
    cache_dir.mkdir(parents=True, exist_ok=True)

    host_cfgs = {str(left_cfg["id"]): left_cfg, str(right_cfg["id"]): right_cfg}
    by_spk: dict[str, list[dict[str, Any]]] = {str(left_cfg["id"]): [], str(right_cfg["id"]): []}
    for it in items:
        by_spk[it["speaker"]].append(it)

    wav_map: dict[str, dict[str, Any]] = {}
    for spk, spk_items in by_spk.items():
        if not spk_items:
            continue
        wav_map.update(
            _synth_speaker_batch(
                spk,
                spk_items,
                host_cfg=host_cfgs[spk],
                audio_dir=out_dir,
                cache_dir=cache_dir,
                omnivoice_python=py_exe,
                omnivoice_tts=tts_script,
                peak_ceiling_db=float(aud_cfg["peak_ceiling_db"]),
            )
        )

    sr = next(iter(wav_map.values()))["sr"]
    stitched: list[np.ndarray] = []
    manifest_sentences: list[dict[str, Any]] = []
    intro_pad = float(aud_cfg["intro_pad_sec"])
    cursor = 0.0
    if intro_pad > 0:
        stitched.append(np.zeros(int(sr * intro_pad), dtype=np.float32))
        cursor += intro_pad

    max_clause_len = int(sub_cfg["max_clause_len"])
    for idx, it in enumerate(items):
        seg = wav_map[it["id"]]["wave"]
        dur = len(seg) / sr
        a = round(cursor, 3)
        b = round(cursor + dur, 3)
        stitched.append(seg)
        cursor += dur

        pause = (
            float(aud_cfg["pause_sentence_sec"])
            if it["display"][-1] in "。！？”’"
            else float(aud_cfg["pause_intra_sentence_sec"])
        )
        if idx + 1 < len(items):
            nxt = items[idx + 1]
            if nxt["turn_idx"] != it["turn_idx"]:
                pause = float(aud_cfg["pause_speaker_switch_sec"])
            elif nxt["para_idx"] != it["para_idx"]:
                pause = float(aud_cfg["pause_paragraph_sec"])
        else:
            pause = 0.60
        stitched.append(np.zeros(int(sr * pause), dtype=np.float32))
        cursor += pause

        clauses = split_semantic_clauses(it["display"], max_len=max_clause_len)
        weights = [max(1.0, len(c) + 0.6 * c.count("，")) for c in clauses]
        w_sum = sum(weights)
        c_cur = a
        for c_idx, (cl_txt, w) in enumerate(zip(clauses, weights)):
            c_dur = dur * (w / w_sum)
            c_end = b if c_idx == len(clauses) - 1 else round(c_cur + c_dur, 3)
            manifest_sentences.append(
                {
                    "id": f"{it['id']}_{c_idx + 1}",
                    "tts_group": it["id"],
                    "turn_idx": it["turn_idx"],
                    "speaker": it["speaker"],
                    "speaker_cn": it["speaker_cn"],
                    "text": cl_txt,
                    "full_sentence": it["display"],
                    "citations": it["citations"],
                    "a": round(c_cur, 3),
                    "b": round(c_end, 3),
                }
            )
            c_cur = c_end

    full_audio = np.concatenate(stitched)
    vo_full_path = out_dir / "vo_full.wav"
    write_wav_mono(vo_full_path, sr, full_audio)

    preview_path = out_dir / f"preview_{int(preview_sec)}s.wav"
    if preview_sec > 0:
        write_wav_mono(preview_path, sr, full_audio[: int(sr * preview_sec)])

    manifest: dict[str, Any] = {
        "topic": topic or script_md.stem,
        "sample_rate": sr,
        "duration_sec": round(len(full_audio) / sr, 3),
        "sentences": manifest_sentences,
    }

    lead_sec = float(aud_cfg["whisper_onset_lead_sec"])
    if run_whisper:
        try:
            from citeline.produce.subtitle_align import align_manifest_subtitles_with_whisper

            manifest, align_stats = align_manifest_subtitles_with_whisper(
                manifest,
                vo_full_path,
                model_size=str(aud_cfg["whisper_model_size"]),
                device="auto",
                lead_sec=lead_sec,
            )
            manifest["whisper_align_stats"] = align_stats
        except Exception as exc:
            manifest["whisper_align_stats"] = {"aligned": False, "reason": str(exc)}

    # Global onset lead for sentence-start clauses so the first spoken word never beats the subtitle
    sents = manifest["sentences"]
    for idx, s in enumerate(sents):
        is_group_start = (idx == 0) or (sents[idx - 1]["tts_group"] != s["tts_group"])
        if is_group_start and lead_sec > 0:
            min_allowed = 0.0 if idx == 0 else sents[idx - 1]["b"] + 0.02
            s["a"] = round(max(min_allowed, s["a"] - lead_sec), 3)

    manifest_path = out_dir / "vo_manifest.json"
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")

    # Apply strict single-line broadcast subtitle polish immediately
    sub_stats = rebuild_single_line_manifest(manifest_path, manifest_path, max_len=max_clause_len)
    return {
        "ok": True,
        "vo_full": str(vo_full_path),
        "preview": str(preview_path) if preview_sec > 0 else None,
        "manifest": str(manifest_path),
        "duration_sec": manifest["duration_sec"],
        "tts_chunks": len(items),
        "subtitle_clauses": sub_stats["new_count"],
        "whisper_align_stats": manifest.get("whisper_align_stats"),
    }
