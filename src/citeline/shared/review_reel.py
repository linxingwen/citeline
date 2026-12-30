"""Shared pronunciation review reel builder and ASR anomaly normalizer.

Used by both 《引线简报》 (`produce/`) and 《引线观察》 (`commentary/`).
"""

from __future__ import annotations

import json
import wave
from pathlib import Path
from typing import Any

import numpy as np

from citeline.shared.handoff_utils import format_mm_ss


def extract_asr_info(row: dict[str, Any] | None) -> dict[str, Any]:
    """Normalize flat (`produce`) and nested (`commentary`) ASR anomaly payloads."""
    if not isinstance(row, dict):
        return {}
    nested = row.get("asr")
    if isinstance(nested, dict):
        return nested
    return row


def is_pure_homophone_asr(asr_or_row: dict[str, Any] | None) -> bool:
    """Return True when an ASR entry represents an info-only pure homophone warning.

    Pure homophones have ``severity="info"`` or ``mismatch_ratio == 0.0`` without any
    non-homophone edit opcodes (``delete`` / ``insert`` / ``replace``).
    """
    info = extract_asr_info(asr_or_row)
    if not info:
        return False
    if str(info.get("severity") or "").strip().lower() == "info":
        return True
    ratio = info.get("mismatch_ratio")
    if ratio is not None:
        try:
            if float(ratio) == 0.0:
                mismatches = info.get("mismatches")
                if isinstance(mismatches, list) and any(
                    isinstance(m, dict) and str(m.get("tag") or "") not in ("", "homophone_replace")
                    for m in mismatches
                ):
                    return False
                return True
        except (TypeError, ValueError):
            pass
    return False


def _write_wav_mono(path: Path, sr: int, samples: np.ndarray) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    clipped = np.clip(samples, -1.0, 1.0)
    pcm = (clipped * 32767.0).astype(np.int16)
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sr)
        wf.writeframes(pcm.tobytes())


def _read_wav_mono(path: Path) -> tuple[int, np.ndarray] | None:
    try:
        with wave.open(str(path), "rb") as wf:
            nch = wf.getnchannels()
            sw = wf.getsampwidth()
            sr = wf.getframerate()
            raw = wf.readframes(wf.getnframes())
        if not raw or sr <= 0 or nch <= 0:
            return None
        if sw == 2:
            arr = np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768.0
        elif sw == 4:
            arr = np.frombuffer(raw, dtype=np.int32).astype(np.float32) / 2147483648.0
        elif sw == 1:
            arr = (np.frombuffer(raw, dtype=np.uint8).astype(np.float32) - 128.0) / 128.0
        else:
            return None
        if nch > 1:
            arr = arr[: (arr.size // nch) * nch].reshape(-1, nch).mean(axis=1)
        return sr, arr
    except Exception:
        return None


def _resample_linear(arr: np.ndarray, src_sr: int, dst_sr: int) -> np.ndarray:
    if src_sr == dst_sr or arr.size == 0:
        return arr.astype(np.float32, copy=False)
    new_len = max(1, int(round(arr.size * float(dst_sr) / float(src_sr))))
    return np.interp(
        np.linspace(0.0, arr.size - 1, new_len, dtype=np.float32),
        np.arange(arr.size, dtype=np.float32),
        arr,
    ).astype(np.float32)


def _extract_wave(entry: dict[str, Any], target_sr: int) -> tuple[int, np.ndarray] | None:
    raw_wave = entry.get("wave")
    if raw_wave is not None:
        arr = np.asarray(raw_wave, dtype=np.float32)
        src_sr = int(entry.get("sr") or target_sr)
        if src_sr != target_sr and target_sr > 0:
            arr = _resample_linear(arr, src_sr, target_sr)
            return target_sr, arr
        return src_sr, arr
    raw_path = entry.get("wav_path")
    if raw_path:
        wav_p = Path(str(raw_path))
        if wav_p.is_file():
            loaded = _read_wav_mono(wav_p)
            if loaded is not None:
                src_sr, arr = loaded
                if target_sr > 0 and src_sr != target_sr:
                    arr = _resample_linear(arr, src_sr, target_sr)
                    return target_sr, arr
                return src_sr, arr
    return None


def build_pronunciation_review_reel(
    out_dir: Path,
    items: list[dict[str, Any]],
    wav_map: dict[str, dict[str, Any]],
    sr: int,
    *,
    high_risk_items: list[dict[str, Any]] | None = None,
    asr_anomalies: list[dict[str, Any]] | None = None,
    audio_audit_items: list[dict[str, Any]] | None = None,
    item_bounds: dict[str, tuple[float, float]] | None = None,
    max_reel_sec: float = 75.0,
    gap_sec: float = 0.45,
    write_empty_index: bool = True,
) -> dict[str, Any]:
    """Concatenate unique risky/flagged utterance WAVs into one short review reel for rapid ear QA.

    Priority:
    1. Real ASR mismatches (non-homophone, highest ``mismatch_ratio`` first)
    2. RMS / dropout / CPS anomalies
    3. High-risk polyphone / foreign terms

    Pure homophone entries (``mismatch_ratio == 0`` or ``severity == "info"``) are
    automatically excluded so they never crowd out real misreads.
    """
    out_dir = Path(out_dir)
    bounds = item_bounds or {}
    item_by_id = {str(it.get("id") or it.get("key") or ""): it for it in items}

    ordered_keys: list[str] = []
    reasons_by_key: dict[str, list[str]] = {}
    terms_by_key: dict[str, list[str]] = {}

    def _add(k: str, reason: str, terms: list[str] | None = None) -> None:
        if not k or k not in wav_map:
            return
        if k not in reasons_by_key:
            ordered_keys.append(k)
            reasons_by_key[k] = []
            terms_by_key[k] = []
        if reason not in reasons_by_key[k]:
            reasons_by_key[k].append(reason)
        for t in terms or []:
            if t and t not in terms_by_key[k]:
                terms_by_key[k].append(t)

    real_asr: list[dict[str, Any]] = []
    for row in asr_anomalies or []:
        if not isinstance(row, dict):
            continue
        if is_pure_homophone_asr(row):
            continue
        real_asr.append(row)

    def _asr_sort_key(r: dict[str, Any]) -> float:
        info = extract_asr_info(r)
        ratio = info.get("mismatch_ratio")
        try:
            return float(ratio) if ratio is not None else 0.0
        except (TypeError, ValueError):
            return 0.0

    real_asr.sort(key=_asr_sort_key, reverse=True)
    for row in real_asr:
        _add(str(row.get("key") or ""), "asr_anomaly")
    for row in audio_audit_items or []:
        if isinstance(row, dict):
            _add(str(row.get("key") or ""), "rms_or_cps_anomaly")
    for row in high_risk_items or []:
        if isinstance(row, dict):
            _add(str(row.get("key") or ""), "high_risk_term", list(row.get("matched_terms") or []))

    reel_waves: list[np.ndarray] = []
    entries: list[dict[str, Any]] = []
    eff_sr = int(sr) if sr and sr > 0 else 24000
    gap_wave = np.zeros(int(round(eff_sr * gap_sec)), dtype=np.float32)
    cur_t = 0.0

    for k in ordered_keys:
        extracted = _extract_wave(wav_map[k], eff_sr)
        if extracted is None:
            continue
        _, seg = extracted
        if seg.size == 0:
            continue
        seg_dur = len(seg) / float(eff_sr)
        if entries and (cur_t + seg_dur) > max_reel_sec:
            break
        if reel_waves:
            reel_waves.append(gap_wave)
            cur_t += gap_sec
        reel_a = round(cur_t, 3)
        reel_b = round(cur_t + seg_dur, 3)
        reel_waves.append(seg)
        cur_t += seg_dur
        it = item_by_id.get(k, {})
        ep_a, ep_b = bounds.get(k, (it.get("a"), it.get("b")))
        entries.append(
            {
                "chunk_id": k,
                "speaker_cn": str(it.get("speaker_cn") or ""),
                "reel_a": reel_a,
                "reel_b": reel_b,
                "ep_a": ep_a,
                "ep_b": ep_b,
                "reasons": reasons_by_key[k],
                "matched_terms": terms_by_key[k],
                "text": str(it.get("display") or it.get("text") or ""),
            }
        )

    reel_wav = out_dir / "pronunciation_review_reel.wav"
    reel_json = out_dir / "pronunciation_review_reel.json"

    if reel_waves:
        out_dir.mkdir(parents=True, exist_ok=True)
        _write_wav_mono(reel_wav, eff_sr, np.concatenate(reel_waves))
        duration_sec = round(cur_t, 3)
        payload = {
            "reel_wav": str(reel_wav),
            "duration_sec": duration_sec,
            "selected_count": len(entries),
            "total_candidates": len(ordered_keys),
            "entries": entries,
        }
        reel_json.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        return {**payload, "reel_json": str(reel_json)}

    payload = {
        "reel_wav": None,
        "duration_sec": 0.0,
        "selected_count": 0,
        "total_candidates": len(ordered_keys),
        "entries": [],
    }
    if write_empty_index:
        out_dir.mkdir(parents=True, exist_ok=True)
        reel_json.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        return {**payload, "reel_json": str(reel_json)}
    return {**payload, "reel_json": None}


def build_review_reel_from_utterances(
    out_dir: Path,
    utterances: list[dict[str, Any]],
    *,
    asr_anomalies: list[dict[str, Any]] | None = None,
    audio_audit_items: list[dict[str, Any]] | None = None,
    high_risk_items: list[dict[str, Any]] | None = None,
    max_reel_sec: float = 60.0,
    gap_sec: float = 0.45,
) -> dict[str, Any]:
    """Build a 30–60s review reel directly from utterance dicts with ``wav_path``.

    Gracefully skips writing WAV/JSON when there are no actionable anomalies.
    """
    wav_map: dict[str, dict[str, Any]] = {}
    bounds: dict[str, tuple[float, float]] = {}
    detected_sr = 24000
    sr_set = False
    for utt in utterances:
        if not isinstance(utt, dict):
            continue
        k = str(utt.get("key") or utt.get("id") or "")
        raw_wav = utt.get("wav_path")
        if not k or not raw_wav:
            continue
        wav_p = Path(str(raw_wav))
        if not wav_p.is_file():
            continue
        wav_map[k] = {"wav_path": str(wav_p)}
        if not sr_set:
            try:
                with wave.open(str(wav_p), "rb") as wf:
                    if wf.getframerate() > 0:
                        detected_sr = wf.getframerate()
                        sr_set = True
            except Exception:
                pass
        a_val = utt.get("a")
        b_val = utt.get("b")
        if isinstance(a_val, (int, float)):
            bounds[k] = (float(a_val), float(b_val) if isinstance(b_val, (int, float)) else float(a_val))

    return build_pronunciation_review_reel(
        out_dir,
        utterances,
        wav_map,
        detected_sr,
        high_risk_items=high_risk_items,
        asr_anomalies=asr_anomalies,
        audio_audit_items=audio_audit_items,
        item_bounds=bounds,
        max_reel_sec=max_reel_sec,
        gap_sec=gap_sec,
        write_empty_index=False,
    )


def load_review_reel_index(search_dirs: list[Path]) -> dict[str, Any] | None:
    """Locate and load ``pronunciation_review_reel.json`` from candidate directories."""
    for d in search_dirs:
        if not d:
            continue
        cand = Path(d) / "pronunciation_review_reel.json"
        if cand.is_file():
            try:
                data = json.loads(cand.read_text(encoding="utf-8"))
                if isinstance(data, dict) and data.get("reel_wav") and (data.get("entries") or []):
                    return {**data, "_json_path": str(cand)}
            except Exception:
                continue
    return None


def format_review_reel_markdown(
    reel_info: dict[str, Any] | None,
    *,
    max_entries: int = 20,
) -> str:
    """Render a compact Markdown index section for mounting the review reel in ``02_video_review.md`` B-column."""
    if not isinstance(reel_info, dict):
        return ""
    reel_wav = str(reel_info.get("reel_wav") or "").strip()
    entries = list(reel_info.get("entries") or [])
    if not reel_wav or not entries:
        return ""
    dur = float(reel_info.get("duration_sec") or 0.0)
    sel = int(reel_info.get("selected_count") or len(entries))
    tot = int(reel_info.get("total_candidates") or sel)
    reason_labels = {
        "asr_anomaly": "ASR 错读",
        "rms_or_cps_anomaly": "断拍/语速",
        "high_risk_term": "高危词",
    }
    lines = [
        f"\n### 高危抽听音频条（Review Reel）",
        f"- **文件**：`{reel_wav}`（时长 `{dur:.1f}s`，已选 `{sel}/{tot}` 条，已自动过滤纯同音词）",
        "| 音频条秒点 | 正片秒点 | 片段 | 原因 | 文本摘要 |",
        "| --- | --- | --- | --- | --- |",
    ]
    for e in entries[:max_entries]:
        if not isinstance(e, dict):
            continue
        ra = float(e.get("reel_a") or 0.0)
        rb = float(e.get("reel_b") or ra)
        ep_a = e.get("ep_a")
        ep_ts = format_mm_ss(float(ep_a)) if isinstance(ep_a, (int, float)) else "--:--"
        cid = str(e.get("chunk_id") or "-")
        raw_reasons = e.get("reasons") or []
        r_str = " / ".join(reason_labels.get(str(r), str(r)) for r in raw_reasons) or "-"
        txt = str(e.get("text") or "").replace("|", "\\|").replace("\n", " ")[:36]
        lines.append(f"| `{format_mm_ss(ra)}–{format_mm_ss(rb)}` | `{ep_ts}` | `{cid}` | {r_str} | {txt} |")
    if len(entries) > max_entries:
        lines.append(f"| … | … | … | … | 另有 {len(entries) - max_entries} 条，详见 `pronunciation_review_reel.json` |")
    return "\n".join(lines) + "\n"
