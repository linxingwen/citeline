"""Quantitative Visual Readability & Framing Gate (`visual_gate`) for Citeline commentary videos.

Audits every storyboard card (standard 1920x1080 or native Focus Mode 1560x796) for:
1. Exact resolution & zero aspect-ratio distortion
2. Zero edge-clipping (safe margins free of truncated text/foreground strokes)
3. Effective content occupancy ratio (dark_title >= 18%, editorial >= 68%, dense_chart >= 75%)
4. WCAG 2.1 text luminance contrast (>= 7.0:1 broadcast AAA gold standard)
5. Non-breaking advisory diagnostics: pixel-level ink density / whitespace sanity (Tufte Data-Ink)
   and top-right Bilibili watermark safe-zone clearance on 1920x1080 cards.
"""
from __future__ import annotations

import json
import math
import re
import subprocess
from pathlib import Path
from typing import Any

import numpy as np
from PIL import Image

STANDARD_SIZES = {(1920, 1080)}
FOCUS_CHART_SIZES = {(1560, 796), (1920, 1080)}


def rel_luminance(rgb: tuple[float, float, float]) -> float:
    vals = []
    for c in rgb:
        s = c / 255.0
        vals.append(s / 12.92 if s <= 0.03928 else ((s + 0.055) / 1.055) ** 2.4)
    return 0.2126 * vals[0] + 0.7152 * vals[1] + 0.0722 * vals[2]


def wcag_contrast(c1: tuple[float, float, float], c2: tuple[float, float, float]) -> float:
    l1, l2 = rel_luminance(c1), rel_luminance(c2)
    hi, lo = max(l1, l2), min(l1, l2)
    return (hi + 0.05) / (lo + 0.05)


def audit_card(path: Path, *, is_dense_chart: bool = False) -> dict[str, Any]:
    im = Image.open(path).convert("RGB")
    w, h = im.size
    arr = np.array(im, dtype=np.int16)

    bg_samples = np.array([arr[24, 24], arr[24, w - 24], arr[h - 24, 24], arr[h - 24, w - 24]])
    bg_rgb = np.median(bg_samples, axis=0)
    dist = np.abs(arr - bg_rgb).max(axis=2)

    body = dist[8 : h - 4, :]
    fg_mask = body > 22

    left_strip = int(fg_mask[:, :10].sum())
    right_strip = int(fg_mask[:, w - 10 :].sum())
    bottom_strip = int(fg_mask[-8:, :].sum())
    clipped = (left_strip > 10) or (right_strip > 10) or (bottom_strip > 10)

    ys, xs = np.where(fg_mask)
    if len(xs) > 0:
        occ_w = (xs.max() - xs.min() + 1) / w
        occ_h = (ys.max() - ys.min() + 1) / (h - 12)
        occ_area = float(occ_w * occ_h)
    else:
        occ_area = 0.0

    # Pixel-level foreground ink density & whitespace ratio (Tufte Data-Ink / clutter diagnostic)
    ink_density = float(fg_mask.mean()) if fg_mask.size > 0 else 0.0
    whitespace_ratio = 1.0 - ink_density

    # Top-right watermark safe-zone diagnostic (top 8% height x right 12% width on full 1920x1080 cards)
    tr_h = max(1, int(h * 0.08) - 8)
    tr_x = int(w * 0.88)
    tr_region = fg_mask[:tr_h, tr_x:]
    tr_ink_pct = float(tr_region.mean()) * 100.0 if tr_region.size > 0 else 0.0
    top_right_clear = tr_ink_pct < 2.0

    bg_lum = rel_luminance(tuple(float(v) for v in bg_rgb))
    is_dark_title = bg_lum < 0.15
    fg_pixels = arr[8 : h - 4, :][fg_mask]
    if len(fg_pixels) > 0:
        lums = 0.2126 * fg_pixels[:, 0] + 0.7152 * fg_pixels[:, 1] + 0.0722 * fg_pixels[:, 2]
        k = max(80, len(fg_pixels) // 50)
        idx = np.argsort(lums)[-k:] if is_dark_title else np.argsort(lums)[:k]
        ink_rgb = tuple(float(v) for v in np.median(fg_pixels[idx], axis=0))
        contrast = wcag_contrast(tuple(float(v) for v in bg_rgb), ink_rgb)
    else:
        contrast = 1.0

    contrast_grade = (
        "AAA" if contrast >= 7.0 else ("AA" if contrast >= 4.5 else ("AA_large" if contrast >= 3.0 else "fail"))
    )

    allowed_sizes = FOCUS_CHART_SIZES if is_dense_chart else STANDARD_SIZES
    min_occ = 0.75 if is_dense_chart else (0.18 if is_dark_title else 0.68)
    card_type = "dense_chart" if is_dense_chart else ("dark_title_card" if is_dark_title else "editorial_card")

    issues: list[str] = []
    if (w, h) not in allowed_sizes:
        issues.append(f"size={w}x{h} not in {sorted(allowed_sizes)}")
    if clipped:
        issues.append(f"edge_clip(L={left_strip},R={right_strip},B={bottom_strip})")
    if occ_area < min_occ:
        issues.append(f"low_fill={occ_area*100:.1f}% < {min_occ*100:.0f}%")
    if contrast < 7.0:
        issues.append(f"low_contrast={contrast:.1f}:1 < 7.0:1")

    # Non-breaking advisory warnings (never alter `passed` or loosen hard gates)
    warnings: list[str] = []
    if ink_density > 0.65:
        warnings.append(f"high_ink_density={ink_density*100:.1f}% (whitespace={whitespace_ratio*100:.1f}%)")
    if occ_area >= min_occ and ink_density < 0.01:
        warnings.append(f"sparse_ink={ink_density*100:.2f}% despite occupancy={occ_area*100:.1f}%")
    if (w, h) == (1920, 1080) and not top_right_clear:
        warnings.append(f"top_right_watermark_zone_ink={tr_ink_pct:.1f}%")

    return {
        "file": path.name,
        "size": f"{w}x{h}",
        "type": card_type,
        "occupancy_pct": round(occ_area * 100, 1),
        "ink_density_pct": round(ink_density * 100, 1),
        "whitespace_pct": round(whitespace_ratio * 100, 1),
        "contrast": round(contrast, 2),
        "contrast_grade": contrast_grade,
        "edge_clipped": bool(clipped),
        "top_right_clear": bool(top_right_clear),
        "passed": len(issues) == 0,
        "issues": issues,
        "warnings": warnings,
    }


def audit_storyboard_rhythm(
    storyboard_items: list[dict[str, Any]],
    *,
    max_single_hold_sec: float = 22.0,
    min_card_hold_sec: float = 4.5,
    opening_static_limit_sec: float = 30.0,
    static_hold_warn_sec: float = 45.0,
) -> dict[str, Any]:
    """Slideshow Risk Scoring & Rhythm Audit for commentary storyboards.

    Evaluates storyboard pacing & visual variety before rendering to prevent static
    PowerPoint-like outputs:
      1. Opening static freeze (> opening_static_limit_sec on first shot)
      2. Prolonged static holds (> static_hold_warn_sec, strictly excluding dynamic MP4/Remotion)
      3. Repetition / over-long static holds (> max_single_hold_sec)
      4. High-frequency flicker cuts (< min_card_hold_sec)
      5. Weak visual diversity (low ratio of charts/evidence vs pure text/title cards)
      6. Zero motion / static-only chart ratio & chapter visual stagnation
    Returns a 0..100 risk score (lower is better) plus actionable findings and
    explicit pacing/motion metrics (motion_ratio, avg_sec_per_card, 20-30s target).
    """
    if not storyboard_items:
        return {
            "slideshow_risk_score": 0,
            "risk_level": "low",
            "total_clips": 0,
            "unique_assets": 0,
            "motion_clips": 0,
            "motion_ratio": 0.0,
            "motion_duration_sec": 0.0,
            "motion_duration_ratio": 0.0,
            "total_duration_sec": 0.0,
            "avg_sec_per_card": 0.0,
            "cards_per_minute": 0.0,
            "target_sec_per_card_range": [20.0, 30.0],
            "pacing_in_target_range": False,
            "opening_shot_is_motion": False,
            "opening_shot_duration_sec": 0.0,
            "opening_static_warning": False,
            "static_holds_over_45s": [],
            "findings": [],
            "rhythm_warnings": [],
        }

    # Merge consecutive identical assets into visual runs
    runs: list[dict[str, Any]] = []
    for item in storyboard_items:
        motion_clip = str(item.get("motion_clip") or "").strip()
        raw_asset = str(item.get("asset_path") or item.get("asset") or item.get("card") or "").strip()
        asset = motion_clip or raw_asset
        a = float(item.get("a", item.get("start", 0.0)))
        b = float(item.get("b", item.get("end", a)))
        cid = item.get("chapter_id", 0)
        is_motion = (
            asset.lower().endswith(".mp4")
            or bool(motion_clip)
            or bool(item.get("motion"))
            or bool(item.get("motion_kind"))
            or bool(item.get("remotion_composition"))
        )
        if runs and runs[-1]["asset"] == asset and runs[-1]["chapter_id"] == cid:
            runs[-1]["b"] = max(runs[-1]["b"], b)
            runs[-1]["is_motion"] = bool(runs[-1]["is_motion"] or is_motion)
        else:
            runs.append({"asset": asset, "a": a, "b": b, "chapter_id": cid, "is_motion": is_motion})

    total_runs = len(runs)
    durations = [max(0.0, r["b"] - r["a"]) for r in runs]
    total_duration_sec = sum(durations)
    motion_duration_sec = sum(d for r, d in zip(runs, durations) if r["is_motion"])

    # Strictly distinguish static cards from dynamic MP4 / Remotion clips
    long_holds = [r for r, d in zip(runs, durations) if (not r["is_motion"]) and d > max_single_hold_sec]
    static_over_45s = [
        {
            "asset": Path(r["asset"]).name if r["asset"] else "",
            "a": round(r["a"], 2),
            "b": round(r["b"], 2),
            "duration_sec": round(d, 2),
            "chapter_id": r["chapter_id"],
        }
        for r, d in zip(runs, durations)
        if (not r["is_motion"]) and d > static_hold_warn_sec
    ]
    short_cuts = [r for r, d in zip(runs, durations) if 0.0 < d < min_card_hold_sec]

    first_run = runs[0]
    first_dur = durations[0]
    opening_static_warning = (not first_run["is_motion"]) and (first_dur > opening_static_limit_sec)

    chart_or_ev = 0
    title_or_text = 0
    motion_cnt = 0
    chapters_assets: dict[Any, set[str]] = {}
    for r in runs:
        name = Path(r["asset"]).name.lower() if r["asset"] else ""
        if r["is_motion"]:
            motion_cnt += 1
        if r["is_motion"] or any(k in name for k in ("chart", "vcard", "ev_", "evidence", "shot", "photo", "cutout", "diagram", "visual", "map_", "web_", "doc_", "info_", "ledger_", "flow_", "timeline_")):
            chart_or_ev += 1
        else:
            title_or_text += 1
        chapters_assets.setdefault(r["chapter_id"], set()).add(name)

    stagnant_chapters = [cid for cid, aset in chapters_assets.items() if len(aset) <= 1 and len(chapters_assets) > 1]

    score = 0
    findings: list[str] = []
    rhythm_warnings: list[str] = []

    if opening_static_warning:
        pts = 15
        score += pts
        first_name = Path(first_run["asset"]).name if first_run["asset"] else ""
        msg = (
            f"opening_static_over_30s: first shot '{first_name}' is static for "
            f"{first_dur:.1f}s > {opening_static_limit_sec:.0f}s (+{pts})"
        )
        findings.append(msg)
        rhythm_warnings.append(msg)

    if static_over_45s:
        pts = min(30, len(static_over_45s) * 15)
        score += pts
        max_st = max(x["duration_sec"] for x in static_over_45s)
        msg = (
            f"static_hold_over_45s: {len(static_over_45s)} static clip(s) exceed "
            f"{static_hold_warn_sec:.0f}s (max={max_st:.1f}s, +{pts})"
        )
        findings.append(msg)
        rhythm_warnings.append(msg)

    if long_holds:
        pts = min(25, len(long_holds) * 8)
        score += pts
        findings.append(f"overlong_holds: {len(long_holds)} clips exceed {max_single_hold_sec:.0f}s (+{pts})")

    short_ratio = len(short_cuts) / max(1, total_runs)
    if short_ratio > 0.25:
        pts = min(20, int(round(short_ratio * 35)))
        score += pts
        findings.append(f"short_flicker_cuts: {len(short_cuts)}/{total_runs} clips < {min_card_hold_sec:.1f}s (+{pts})")

    text_ratio = title_or_text / max(1, total_runs)
    if text_ratio > 0.65:
        pts = min(20, int(round((text_ratio - 0.50) * 50)))
        score += pts
        findings.append(f"text_card_overreliance: {text_ratio*100:.0f}% non-evidence/non-chart cards (+{pts})")

    unique_assets = len({Path(r["asset"]).name for r in runs if r["asset"]})
    if total_runs >= 4 and (unique_assets / total_runs) < 0.6:
        pts = 15
        score += pts
        findings.append(f"high_asset_repetition: {unique_assets} unique across {total_runs} runs (+{pts})")

    if stagnant_chapters:
        pts = min(15, len(stagnant_chapters) * 6)
        score += pts
        findings.append(f"stagnant_chapters: {len(stagnant_chapters)} chapter(s) hold only 1 visual (+{pts})")

    if chart_or_ev >= 3 and motion_cnt == 0:
        score += 5
        findings.append("static_only_charts: 0 motion cards detected (consider HyperFrames for key data charts, +5)")

    score = min(100, score)
    level = "high" if score >= 50 else ("medium" if score >= 25 else "low")
    motion_ratio = round(motion_cnt / max(1, total_runs), 3)
    motion_dur_ratio = round(motion_duration_sec / total_duration_sec, 3) if total_duration_sec > 0 else 0.0
    avg_sec_per_card = round(total_duration_sec / max(1, total_runs), 2)
    cards_per_minute = round(total_runs / (total_duration_sec / 60.0), 2) if total_duration_sec > 0 else 0.0
    return {
        "slideshow_risk_score": score,
        "risk_level": level,
        "total_clips": total_runs,
        "unique_assets": unique_assets,
        "motion_clips": motion_cnt,
        "motion_ratio": motion_ratio,
        "motion_duration_sec": round(motion_duration_sec, 2),
        "motion_duration_ratio": motion_dur_ratio,
        "total_duration_sec": round(total_duration_sec, 2),
        "avg_sec_per_card": avg_sec_per_card,
        "cards_per_minute": cards_per_minute,
        "target_sec_per_card_range": [20.0, 30.0],
        "pacing_in_target_range": bool(20.0 <= avg_sec_per_card <= 30.0),
        "opening_shot_is_motion": bool(first_run["is_motion"]),
        "opening_shot_duration_sec": round(first_dur, 2),
        "opening_static_warning": bool(opening_static_warning),
        "static_holds_over_45s": static_over_45s,
        "findings": findings,
        "rhythm_warnings": rhythm_warnings,
    }


def audit_rendered_video(video_path: Path) -> dict[str, Any]:
    """Post-render deterministic health check via ffprobe/ffmpeg (resolution, fps, audio, black frames)."""
    vp = Path(video_path)
    if not vp.is_file():
        return {"passed": False, "issues": [f"file_not_found: {vp}"]}

    issues: list[str] = []
    meta: dict[str, Any] = {"file": str(vp)}
    try:
        raw = subprocess.check_output(
            [
                "ffprobe",
                "-v",
                "error",
                "-show_entries",
                "stream=codec_type,width,height,r_frame_rate,codec_name:format=duration",
                "-of",
                "json",
                str(vp),
            ],
            stderr=subprocess.DEVNULL,
            text=True,
            timeout=20,
        )
        info = json.loads(raw)
        streams = info.get("streams") or []
        v_streams = [s for s in streams if s.get("codec_type") == "video"]
        a_streams = [s for s in streams if s.get("codec_type") == "audio"]
        dur = float((info.get("format") or {}).get("duration") or 0.0)
        meta["duration_sec"] = round(dur, 2)
        if not v_streams:
            issues.append("missing_video_stream")
        else:
            vs = v_streams[0]
            meta["width"] = int(vs.get("width") or 0)
            meta["height"] = int(vs.get("height") or 0)
            meta["video_codec"] = vs.get("codec_name")
            rfr = str(vs.get("r_frame_rate") or "").strip()
            if rfr:
                try:
                    if "/" in rfr:
                        num, den = rfr.split("/", 1)
                        if float(den) > 0:
                            meta["fps"] = round(float(num) / float(den), 2)
                    else:
                        meta["fps"] = round(float(rfr), 2)
                except ValueError:
                    pass
            if (meta["width"], meta["height"]) != (1920, 1080):
                issues.append(f"unexpected_resolution={meta['width']}x{meta['height']}")
        if not a_streams:
            issues.append("missing_audio_stream")
        if dur <= 0.5:
            issues.append(f"duration_too_short={dur:.2f}s")
    except Exception as exc:
        issues.append(f"ffprobe_failed: {exc}")

    # Lightweight audio silence check via volumedetect
    try:
        proc = subprocess.run(
            ["ffmpeg", "-hide_banner", "-i", str(vp), "-af", "volumedetect", "-f", "null", "-"],
            capture_output=True,
            text=True,
            timeout=45,
        )
        m_mean = re.search(r"mean_volume:\s*(-?\d+(?:\.\d+)?)\s*dB", proc.stderr or "")
        if m_mean:
            mean_db = float(m_mean.group(1))
            meta["mean_volume_db"] = mean_db
            if mean_db < -55.0:
                issues.append(f"near_silent_audio={mean_db:.1f}dB")
    except Exception:
        pass

    meta["passed"] = len(issues) == 0
    meta["issues"] = issues
    return meta


def _probe_video_meta(clip_path: Path) -> dict[str, Any]:
    """Return width, height, duration_sec for a video clip via ffprobe."""
    raw = subprocess.check_output(
        [
            "ffprobe",
            "-v",
            "error",
            "-show_entries",
            "stream=codec_type,width,height,r_frame_rate:format=duration",
            "-of",
            "json",
            str(clip_path),
        ],
        stderr=subprocess.DEVNULL,
        text=True,
        timeout=20,
    )
    info = json.loads(raw)
    v_streams = [s for s in (info.get("streams") or []) if s.get("codec_type") == "video"]
    dur = float((info.get("format") or {}).get("duration") or 0.0)
    w = int(v_streams[0].get("width") or 0) if v_streams else 0
    h = int(v_streams[0].get("height") or 0) if v_streams else 0
    return {"width": w, "height": h, "duration_sec": round(dur, 3), "has_video": bool(v_streams)}


def audit_storyboard_transitions(
    storyboard: dict[str, Any],
    episode_dir: Path,
    manifest: dict[str, Any] | None = None,
    *,
    cards_spec: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Pre-render deterministic audit for shot continuity, assets, and motion_clip framing/duration.

    Checks:
    1. Every shot has valid `from_s <= to_s` with zero gaps or overlaps.
    2. Referenced `asset` and `motion_clip` files exist on disk.
    3. Every `motion_clip` MP4 passes ffprobe, matches 1920x1080 on fullbleed stage,
       and warns if its duration is >1.5s shorter than the bound shot audio (EOF hold risk).
    4. Embeds `audit_storyboard_rhythm` score when manifest timing is available.
    """
    ep = Path(episode_dir)
    shots = list(storyboard.get("shots") or [])
    fails: list[str] = []
    warnings: list[str] = []
    clip_checks: list[dict[str, Any]] = []

    if not shots:
        fails.append("empty_shots")

    # Map tts_group S-number -> (start_sec, end_sec) if manifest provided
    group_bounds: dict[int, list[float]] = {}
    sentences = list((manifest or {}).get("sentences") or [])
    for s in sentences:
        m = re.match(r"S(\d+)", str(s.get("tts_group") or ""))
        if not m:
            continue
        sn = int(m.group(1))
        a = float(s.get("a", 0.0))
        b = float(s.get("b", a))
        if sn not in group_bounds:
            group_bounds[sn] = [a, b]
        else:
            group_bounds[sn][0] = min(group_bounds[sn][0], a)
            group_bounds[sn][1] = max(group_bounds[sn][1], b)

    sorted_shots = sorted(shots, key=lambda sh: (int(sh.get("from_s", 0)), int(sh.get("to_s", 0))))
    prev_to: int | None = None
    for idx, sh in enumerate(sorted_shots):
        fs = int(sh.get("from_s", 0))
        ts = int(sh.get("to_s", 0))
        if fs <= 0 or ts < fs:
            fails.append(f"shot[{idx}] invalid_range={fs}..{ts}")
        if prev_to is not None:
            if fs > prev_to + 1:
                fails.append(f"shot[{idx}] gap={prev_to}..{fs}")
            elif fs <= prev_to:
                fails.append(f"shot[{idx}] overlap={prev_to}..{fs}")
        prev_to = ts

        raw_asset = str(sh.get("asset") or "").strip()
        raw_clip = str(sh.get("motion_clip") or "").strip()
        if not raw_asset and not raw_clip:
            fails.append(f"shot[{idx}] ({fs}..{ts}) missing_both_asset_and_motion_clip")
        if raw_asset:
            ap = Path(raw_asset) if Path(raw_asset).is_absolute() else (ep / raw_asset)
            if not ap.is_file():
                fails.append(f"shot[{idx}] ({fs}..{ts}) missing_asset={raw_asset}")
        if raw_clip:
            cp = Path(raw_clip) if Path(raw_clip).is_absolute() else (ep / raw_clip)
            if not cp.is_file():
                fails.append(f"shot[{idx}] ({fs}..{ts}) missing_motion_clip={raw_clip}")
            else:
                stage_mode = str(sh.get("stage_mode") or "fullbleed").strip().lower()
                try:
                    cmeta = _probe_video_meta(cp)
                except Exception as exc:
                    fails.append(f"shot[{idx}] ({fs}..{ts}) ffprobe_failed={raw_clip} ({exc})")
                    continue
                if not cmeta["has_video"]:
                    fails.append(f"shot[{idx}] ({fs}..{ts}) motion_clip_no_video={raw_clip}")
                elif stage_mode == "fullbleed" and (cmeta["width"], cmeta["height"]) != (1920, 1080):
                    fails.append(
                        f"shot[{idx}] ({fs}..{ts}) fullbleed_bad_resolution={cmeta['width']}x{cmeta['height']} ({raw_clip})"
                    )
                shot_dur = None
                hold_sec = 0.0
                if group_bounds:
                    in_range = [group_bounds[k] for k in range(fs, ts + 1) if k in group_bounds]
                    if in_range:
                        sa = min(b[0] for b in in_range)
                        sb = max(b[1] for b in in_range)
                        shot_dur = round(max(0.0, sb - sa), 3)
                        hold_sec = round(max(0.0, shot_dur - cmeta["duration_sec"]), 3)
                        if hold_sec > 1.5:
                            warnings.append(
                                f"shot[{idx}] ({fs}..{ts}) motion_clip_short={raw_clip} "
                                f"(clip={cmeta['duration_sec']:.2f}s vs shot={shot_dur:.2f}s, will_hold={hold_sec:.2f}s)"
                            )
                        if cmeta["duration_sec"] > shot_dur + 2.0:
                            if shot_dur < cmeta["duration_sec"] * 0.55:
                                fails.append(
                                    f"shot[{idx}] ({fs}..{ts}) motion_clip_truncated={raw_clip} "
                                    f"(clip={cmeta['duration_sec']:.2f}s vs shot={shot_dur:.2f}s)"
                                )
                            else:
                                warnings.append(
                                    f"shot[{idx}] ({fs}..{ts}) motion_clip_truncated={raw_clip} "
                                    f"(clip={cmeta['duration_sec']:.2f}s vs shot={shot_dur:.2f}s)"
                                )
                clip_checks.append(
                    {
                        "shot": f"S{fs:03d}-S{ts:03d}",
                        "motion_clip": raw_clip,
                        "resolution": f"{cmeta['width']}x{cmeta['height']}",
                        "clip_duration_sec": cmeta["duration_sec"],
                        "shot_duration_sec": shot_dur,
                        "eof_hold_sec": hold_sec,
                    }
                )

        # Check co-host short-turn misbinding (heavy motion/focus card stuck on a <8s xiaoxia transition)
        if sentences and (raw_clip or bool(sh.get("focus", False))):
            bound_sents = [
                s for s in sentences
                if (m_s := re.match(r"S(\d+)", str(s.get("tts_group") or ""))) and fs <= int(m_s.group(1)) <= ts
            ]
            if bound_sents:
                spks = {str(s.get("speaker") or "").lower() for s in bound_sents}
                sdur = max(float(s.get("b", 0.0)) for s in bound_sents) - min(float(s.get("a", 0.0)) for s in bound_sents)
                if spks == {"xiaoxia"} and sdur < 8.0:
                    fails.append(
                        f"shot[{idx}] ({fs}..{ts}) cohost_short_turn_misbinding "
                        f"(dur={sdur:.2f}s on xiaoxia only)"
                    )

    rhythm_items: list[dict[str, Any]] = []
    if group_bounds:
        chapters_cfg = storyboard.get("chapters") or []
        turn_to_cid: dict[int, int] = {}
        for ch in chapters_cfg:
            for t_i in ch.get("turns") or []:
                turn_to_cid[int(t_i)] = int(ch["id"])
        group_cid: dict[int, int] = {}
        for s in sentences:
            m = re.match(r"S(\d+)", str(s.get("tts_group") or ""))
            if m:
                sn = int(m.group(1))
                if sn not in group_cid and "turn_idx" in s:
                    group_cid[sn] = turn_to_cid.get(int(s["turn_idx"]), 0)
        for idx, sh in enumerate(sorted_shots):
            fs, ts = int(sh.get("from_s", 0)), int(sh.get("to_s", 0))
            in_range = [group_bounds[k] for k in range(fs, ts + 1) if k in group_bounds]
            if not in_range:
                continue
            cid_val = sh.get("chapter_id")
            if cid_val is None:
                cid_val = next((group_cid[k] for k in range(fs, ts + 1) if k in group_cid), 0)
            rhythm_items.append(
                {
                    "asset": str(sh.get("asset") or ""),
                    "motion_clip": str(sh.get("motion_clip") or ""),
                    "motion_kind": str(sh.get("motion_kind") or ""),
                    "remotion_composition": str(sh.get("remotion_composition") or ""),
                    "a": min(b[0] for b in in_range),
                    "b": max(b[1] for b in in_range),
                    "chapter_id": cid_val,
                }
            )

    used_png_names = {
        Path(str(sh.get("asset") or "")).stem
        for sh in sorted_shots
        if sh.get("asset")
    }
    if manifest:
        fails.extend(check_visual_sync_spoilers(storyboard, manifest, cards_spec=cards_spec))
    fails.extend(check_dirty_evidence_titles(ep / "cards", used_stems=used_png_names))
    fails.extend(check_highlight_readability(ep / "cards", min_height_px=32, used_stems=used_png_names))
    if cards_spec is not None:
        fails.extend(check_webpage_evidence_hl_coverage(cards_spec, ep, storyboard=storyboard))

    rhythm_audit = audit_storyboard_rhythm(rhythm_items)
    for rw in rhythm_audit.get("rhythm_warnings") or []:
        warnings.append(rw)

    return {
        "passed": len(fails) == 0,
        "shot_count": len(sorted_shots),
        "fail_count": len(fails),
        "warning_count": len(warnings),
        "fails": fails,
        "warnings": warnings,
        "motion_clip_checks": clip_checks,
        "rhythm_audit": rhythm_audit,
    }


def run_visual_gate(
    cards_dir: Path | None = None,
    charts_dir: Path | None = None,
    report_path: Path | None = None,
    storyboard_items: list[dict[str, Any]] | None = None,
    *,
    storyboard: dict[str, Any] | None = None,
    episode_dir: Path | None = None,
    cards_spec: dict[str, Any] | None = None,
    vo_manifest: dict[str, Any] | None = None,
) -> dict[str, Any]:
    targets: list[tuple[Path, bool]] = []
    if storyboard is not None and episode_dir is not None:
        ep = Path(episode_dir)
        seen_paths: set[Path] = set()
        for sh in storyboard.get("shots") or []:
            raw_asset = str(sh.get("asset") or "").strip()
            if not raw_asset:
                continue
            ap = Path(raw_asset) if Path(raw_asset).is_absolute() else (ep / raw_asset)
            if ap.suffix.lower() == ".png" and ap.is_file() and ap.resolve() not in seen_paths:
                seen_paths.add(ap.resolve())
                is_dense = (ap.parent.name.lower() == "charts") or ap.name.startswith("chart")
                targets.append((ap, is_dense))
    else:
        if cards_dir and cards_dir.is_dir():
            for p in sorted(cards_dir.glob("*.png")):
                if not p.name.startswith("_"):
                    targets.append((p, False))
        if charts_dir and charts_dir.is_dir():
            for p in sorted(charts_dir.glob("*.png")):
                if not p.name.startswith("_"):
                    targets.append((p, True))

    results = [audit_card(p, is_dense_chart=is_dense) for p, is_dense in targets]
    fails = [r for r in results if not r["passed"]]
    warned = [r for r in results if r.get("warnings")]
    dense_rows = [r for r in results if r["type"] == "dense_chart"]

    gate_issues: list[str] = []
    eff_cards_dir = cards_dir or ((Path(episode_dir) / "cards") if episode_dir is not None else None)
    used_stems: set[str] | None = None
    if storyboard is not None:
        used_stems = {
            Path(str(sh.get("asset") or "")).stem
            for sh in storyboard.get("shots") or []
            if sh.get("asset")
        }
    if eff_cards_dir and eff_cards_dir.is_dir():
        gate_issues.extend(check_dirty_evidence_titles(eff_cards_dir, used_stems=used_stems))
        gate_issues.extend(check_highlight_readability(eff_cards_dir, min_height_px=32, used_stems=used_stems))
    if storyboard is not None and vo_manifest is not None:
        gate_issues.extend(check_visual_sync_spoilers(storyboard, vo_manifest, cards_spec=cards_spec))
    if cards_spec is not None:
        gate_issues.extend(check_template_repetition(cards_spec))
        if storyboard is not None and vo_manifest is not None:
            gate_issues.extend(check_entity_consistency(storyboard, cards_spec, vo_manifest))
        if episode_dir is not None:
            gate_issues.extend(check_webpage_evidence_hl_coverage(cards_spec, episode_dir, storyboard=storyboard))

    total_fail_count = len(fails) + len(gate_issues)
    report: dict[str, Any] = {
        "total_cards": len(results),
        "passed_count": len(results) - len(fails),
        "fail_count": total_fail_count,
        "card_fail_count": len(fails),
        "gate_issue_count": len(gate_issues),
        "gate_issues": gate_issues,
        "warning_count": len(warned),
        "scoped_to_storyboard": bool(storyboard is not None and episode_dir is not None),
        "avg_dense_chart_occupancy_pct": round(
            sum(r["occupancy_pct"] for r in dense_rows) / max(1, len(dense_rows)), 1
        ),
        "avg_ink_density_pct": round(
            sum(r["ink_density_pct"] for r in results) / max(1, len(results)), 1
        ),
        "avg_whitespace_pct": round(
            sum(r["whitespace_pct"] for r in results) / max(1, len(results)), 1
        ),
        "min_contrast": min((r["contrast"] for r in results), default=0.0),
        "fails": fails,
    }
    if storyboard_items is not None:
        report["rhythm_audit"] = audit_storyboard_rhythm(storyboard_items)
    if report_path:
        report_path.parent.mkdir(parents=True, exist_ok=True)
        report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    return report


_GEO_KEYWORDS: tuple[str, ...] = (
    "北京", "上海", "天津", "重庆", "广东", "广州", "深圳", "佛山", "浙江", "杭州",
    "江苏", "南京", "四川", "成都", "山东", "河南", "河北", "湖北", "武汉", "湖南",
    "长沙", "安徽", "福建", "厦门", "陕西", "西安", "辽宁", "吉林", "黑龙江", "哈尔滨",
    "云南", "贵州", "广西", "江西", "山西", "甘肃", "青海", "新疆", "西藏", "海南",
    "日本", "韩国", "美国", "德国", "英国", "法国",
)


def check_dirty_evidence_titles(
    cards_dir: Path,
    *,
    used_stems: set[str] | None = None,
) -> list[str]:
    """Fail if any evidence card `.hl.json` metadata holds an anti-bot or error page title."""
    from citeline.commentary.evidence import is_dirty_page_title

    issues: list[str] = []
    cd = Path(cards_dir)
    if not cd.is_dir():
        return issues
    for meta_p in sorted(cd.glob("*.hl.json")):
        stem = meta_p.name[: -len(".hl.json")]
        if used_stems is not None and stem not in used_stems:
            continue
        try:
            data = json.loads(meta_p.read_text(encoding="utf-8"))
        except Exception as exc:
            issues.append(f"dirty_hl_meta_unreadable={meta_p.name} ({exc})")
            continue
        title = str(data.get("title") or "")
        if is_dirty_page_title(title):
            issues.append(f"dirty_evidence_title={meta_p.name}: '{title}'")
    return issues


def check_highlight_readability(
    cards_dir: Path,
    *,
    min_height_px: int = 32,
    used_stems: set[str] | None = None,
) -> list[str]:
    """Fail if any evidence highlight rectangle is too small to read comfortably on mobile."""
    issues: list[str] = []
    cd = Path(cards_dir)
    if not cd.is_dir():
        return issues
    for meta_p in sorted(cd.glob("*.hl.json")):
        stem = meta_p.name[: -len(".hl.json")]
        if used_stems is not None and stem not in used_stems:
            continue
        try:
            data = json.loads(meta_p.read_text(encoding="utf-8"))
        except Exception:
            continue
        rects = data.get("rects") or []
        if not rects:
            continue
        min_h = min(int(r.get("h", 0)) for r in rects)
        if min_h < min_height_px:
            issues.append(f"highlight_text_too_small={meta_p.name}: min_h={min_h}px < {min_height_px}px")
    return issues


def check_webpage_evidence_hl_coverage(
    cards_spec: dict[str, Any],
    episode_dir: Path,
    *,
    storyboard: dict[str, Any] | None = None,
    min_schema_version: int = 2,
) -> list[str]:
    """Fail if any referenced `webpage_evidence` card lacks a current `.hl.json` sidecar."""
    ep = Path(episode_dir)
    used_assets: set[str] | None = None
    if storyboard is not None:
        used_assets = {
            str(sh.get("asset") or "").replace("\\", "/")
            for sh in storyboard.get("shots") or []
            if sh.get("asset")
        }
    issues: list[str] = []
    for entry in cards_spec.get("cards") or []:
        if not isinstance(entry, dict) or str(entry.get("type") or "").lower() != "webpage_evidence":
            continue
        rel = str(entry.get("out") or f"cards/{entry.get('id')}.png").replace("\\", "/")
        if used_assets is not None and rel not in used_assets:
            continue
        hl_p = (ep / rel).with_suffix(".hl.json")
        if not hl_p.is_file():
            issues.append(f"missing_hl_meta={rel} (stale legacy card)")
            continue
        try:
            meta = json.loads(hl_p.read_text(encoding="utf-8"))
        except Exception:
            issues.append(f"invalid_hl_meta={rel}")
            continue
        if int(meta.get("schema_version") or 1) < min_schema_version:
            issues.append(
                f"stale_hl_schema={rel} (v{meta.get('schema_version', 1)} < v{min_schema_version})"
            )
    return issues


def check_visual_sync_spoilers(
    storyboard: dict[str, Any],
    vo_manifest: dict[str, Any] | None,
    *,
    max_lead_sec: float = 1.5,
    cards_spec: dict[str, Any] | None = None,
) -> list[str]:
    """Fail if a dynamic highlight or motion_clip node/row triggers > max_lead_sec before its spoken keyword."""
    if not vo_manifest:
        return []
    from citeline.commentary.spec_builder import _shot_time_bounds, resolve_keyword_time_sec

    issues: list[str] = []
    for idx, sh in enumerate(storyboard.get("shots") or []):
        hl_sec = sh.get("highlight_start_sec")
        kw = sh.get("highlight_trigger")
        if hl_sec is not None and kw:
            fs, ts = int(sh.get("from_s", 0)), int(sh.get("to_s", 0))
            t_kw = resolve_keyword_time_sec(vo_manifest, fs, ts, str(kw))
            if t_kw is not None:
                lead = t_kw - float(hl_sec)
                if lead > max_lead_sec:
                    issues.append(
                        f"visual_spoiler_early=shot[{idx}]({fs}..{ts}) kw='{kw}' "
                        f"hl={float(hl_sec):.2f}s vs spoken={t_kw:.2f}s (lead={lead:.2f}s > {max_lead_sec:.1f}s)"
                    )

    if cards_spec is not None:
        clip_map: dict[str, dict[str, Any]] = {}
        for entry in cards_spec.get("cards") or []:
            if isinstance(entry, dict) and str(entry.get("type") or "").lower() == "motion_clip":
                src = str(entry.get("src") or entry.get("motion_clip") or f"motion/{entry.get('id')}.mp4").replace("\\", "/")
                clip_map[src] = entry
        for idx, sh in enumerate(storyboard.get("shots") or []):
            mc = str(sh.get("motion_clip") or "").replace("\\", "/")
            card = clip_map.get(mc)
            if not card:
                continue
            fs, ts = int(sh.get("from_s", 0)), int(sh.get("to_s", 0))
            bounds = _shot_time_bounds(vo_manifest, fs, ts)
            if bounds is None:
                continue
            shot_a = bounds[0]
            props = card.get("props") or {}
            fps = int(props.get("fps") or 30)
            for list_key in ("rows", "nodes", "boxes"):
                for item in props.get(list_key) or []:
                    if not isinstance(item, dict):
                        continue
                    ikw = item.get("trigger_keyword")
                    if not ikw:
                        continue
                    t_kw = resolve_keyword_time_sec(vo_manifest, fs, ts, str(ikw))
                    if t_kw is None:
                        continue
                    t_enter = shot_a + float(item.get("enterFrame", 0)) / max(1, fps)
                    lead = t_kw - t_enter
                    if lead > max_lead_sec:
                        issues.append(
                            f"motion_spoiler_early=shot[{idx}]({fs}..{ts}) {list_key} kw='{ikw}' "
                            f"enter={t_enter:.2f}s vs spoken={t_kw:.2f}s (lead={lead:.2f}s > {max_lead_sec:.1f}s)"
                        )
    return issues


def check_template_repetition(cards_spec: dict[str, Any], *, max_per_composition: int = 1) -> list[str]:
    """Fail if the same fixed Remotion composition skeleton is reused >= 2 times in one episode."""
    counts: dict[str, list[str]] = {}
    for entry in cards_spec.get("cards") or []:
        if not isinstance(entry, dict):
            continue
        comp = str(entry.get("remotion_composition") or "").strip()
        if not comp:
            continue
        counts.setdefault(comp, []).append(str(entry.get("id") or "?"))
    issues: list[str] = []
    for comp, ids in counts.items():
        if len(ids) > max_per_composition:
            issues.append(
                f"template_layout_repetition={comp} used {len(ids)} times ({ids}) > max {max_per_composition}"
            )
    return issues


def check_entity_consistency(
    storyboard: dict[str, Any],
    cards_spec: dict[str, Any],
    vo_manifest: dict[str, Any] | None,
) -> list[str]:
    """Warn/fail when a webpage evidence card cites a specific province/city absent from the spoken shot."""
    if not vo_manifest:
        return []
    card_by_out: dict[str, dict[str, Any]] = {}
    for c in cards_spec.get("cards") or []:
        if isinstance(c, dict) and str(c.get("type") or "").lower() == "webpage_evidence":
            out_rel = str(c.get("out") or f"cards/{c.get('id')}.png").replace("\\", "/")
            card_by_out[out_rel] = c

    sents = vo_manifest.get("sentences") or []
    issues: list[str] = []
    for idx, sh in enumerate(storyboard.get("shots") or []):
        asset_rel = str(sh.get("asset") or "").replace("\\", "/")
        card = card_by_out.get(asset_rel)
        if not card:
            continue
        meta_txt = f"{card.get('source_footer') or ''} {card.get('title_hint') or ''}"
        card_geos = {g for g in _GEO_KEYWORDS if g in meta_txt}
        if not card_geos:
            continue
        fs, ts = int(sh.get("from_s", 0)), int(sh.get("to_s", 0))
        spoken = " ".join(
            str(s.get("text") or "")
            for s in sents
            if (m := re.match(r"S(\d+)", str(s.get("tts_group") or ""))) and fs <= int(m.group(1)) <= ts
        )
        spoken_geos = {g for g in _GEO_KEYWORDS if g in spoken}
        if spoken_geos and card_geos.isdisjoint(spoken_geos):
            issues.append(
                f"source_geo_mismatch=shot[{idx}]({fs}..{ts}) asset={asset_rel} "
                f"card_geos={sorted(card_geos)} vs spoken_geos={sorted(spoken_geos)}"
            )
    return issues


def _cosine_similarity_dict(a: dict[str, Any], b: dict[str, Any]) -> float:
    """Compute cosine similarity between two numeric count dicts (0.0 if either is empty/zero)."""
    keys = set(a.keys()) | set(b.keys())
    if not keys:
        return 0.0
    dot = 0.0
    norm_a = 0.0
    norm_b = 0.0
    for k in keys:
        va = float(a.get(k) or 0.0)
        vb = float(b.get(k) or 0.0)
        dot += va * vb
        norm_a += va * va
        norm_b += vb * vb
    if norm_a <= 0.0 or norm_b <= 0.0:
        return 0.0
    return max(0.0, min(1.0, dot / (math.sqrt(norm_a) * math.sqrt(norm_b))))


def _jaccard_keys(a: dict[str, Any], b: dict[str, Any]) -> float:
    """Compute Jaccard similarity between the active (count > 0) key sets of two dicts."""
    ka = {str(k) for k, v in a.items() if float(v or 0) > 0}
    kb = {str(k) for k, v in b.items() if float(v or 0) > 0}
    union = ka | kb
    if not union:
        return 0.0
    return len(ka & kb) / len(union)


def audit_visual_variety(
    current_profile: dict[str, Any],
    recent_profiles: list[dict[str, Any]] | None = None,
    similarity_threshold: float = 0.75,
) -> dict[str, Any]:
    """Cross-episode visual variety & anti-template-fatigue gate.

    Parameters
    ----------
    current_profile:
        Dict matching the shared `visual_profile` contract:
        ``opening_style``, ``hero_motif``, ``remotion_mix``, ``card_type_mix``,
        ``custom_svg_count``, ``real_media_count``.
    recent_profiles:
        Optional list of recent episode `visual_profile` dicts ordered most-recent-first.
    similarity_threshold:
        Warn when weighted similarity against the previous episode strictly exceeds this value.

    Returns
    -------
    dict with ``passed`` (False only when ``no_custom_svg``), ``similarity_score``,
    ``similarity_pct``, ``opening_streak``, ``warnings``, ``blocking_issues``,
    ``colliding_items``, and ``comparison_summary``.
    """
    curr_opening = str(current_profile.get("opening_style") or "").strip().lower()
    curr_motif = str(current_profile.get("hero_motif") or "").strip()
    curr_remotion = dict(current_profile.get("remotion_mix") or {})
    curr_cards = dict(current_profile.get("card_type_mix") or {})
    curr_svg_count = int(current_profile.get("custom_svg_count") or 0)
    curr_real_media = int(current_profile.get("real_media_count") or 0)

    blocking_issues: list[str] = []
    warnings: list[str] = []
    colliding_items: list[str] = []

    if curr_svg_count == 0:
        blocking_issues.append(
            "no_custom_svg: 本期原创 html_svg 数量为 0，每期至少须保留 1-2 张专属自由信息图"
        )

    recents = list(recent_profiles or [])
    prev = recents[0] if recents else None

    opening_streak = 1 if curr_opening else 0
    if curr_opening:
        for rp in recents:
            rp_opening = str(rp.get("opening_style") or "").strip().lower()
            if rp_opening == curr_opening:
                opening_streak += 1
            else:
                break

    opening_match = False
    card_cosine = 0.0
    remotion_jaccard = 0.0
    similarity_score = 0.0

    if prev is not None:
        prev_opening = str(prev.get("opening_style") or "").strip().lower()
        prev_motif = str(prev.get("hero_motif") or "").strip()
        prev_remotion = dict(prev.get("remotion_mix") or {})
        prev_cards = dict(prev.get("card_type_mix") or {})

        opening_match = bool(curr_opening and prev_opening and curr_opening == prev_opening)
        card_cosine = _cosine_similarity_dict(curr_cards, prev_cards)
        remotion_jaccard = _jaccard_keys(curr_remotion, prev_remotion)
        similarity_score = round(
            0.35 * (1.0 if opening_match else 0.0)
            + 0.35 * card_cosine
            + 0.30 * remotion_jaccard,
            4,
        )

        if opening_match:
            colliding_items.append(f"opening_style={curr_opening}")
        if curr_motif and prev_motif and curr_motif.lower() == prev_motif.lower():
            colliding_items.append(f"hero_motif={curr_motif}")
        shared_remotion = sorted(
            {str(k) for k, v in curr_remotion.items() if float(v or 0) > 0}
            & {str(k) for k, v in prev_remotion.items() if float(v or 0) > 0}
        )
        if shared_remotion:
            colliding_items.append(f"remotion_mix={','.join(shared_remotion)}")
        shared_cards = sorted(
            {str(k) for k, v in curr_cards.items() if float(v or 0) > 0}
            & {str(k) for k, v in prev_cards.items() if float(v or 0) > 0}
        )
        if shared_cards and card_cosine > 0.6:
            colliding_items.append(f"card_type_mix(cos={card_cosine:.2f})={','.join(shared_cards)}")

        if similarity_score > similarity_threshold:
            detail = "；".join(colliding_items) if colliding_items else "整体配比接近"
            warnings.append(
                f"high_cross_episode_similarity: 相似度 {similarity_score * 100:.1f}% > "
                f"{similarity_threshold * 100:.0f}%（撞车项：{detail}）"
            )

    comparison_summary: dict[str, Any] = {
        "current": {
            "opening_style": str(current_profile.get("opening_style") or "").strip(),
            "hero_motif": curr_motif,
            "custom_svg_count": curr_svg_count,
            "real_media_count": curr_real_media,
            "remotion_mix": curr_remotion,
            "card_type_mix": curr_cards,
        },
        "previous": (
            {
                "opening_style": str(prev.get("opening_style") or "").strip(),
                "hero_motif": str(prev.get("hero_motif") or "").strip(),
                "custom_svg_count": int(prev.get("custom_svg_count") or 0),
                "real_media_count": int(prev.get("real_media_count") or 0),
                "remotion_mix": dict(prev.get("remotion_mix") or {}),
                "card_type_mix": dict(prev.get("card_type_mix") or {}),
            }
            if prev is not None
            else None
        ),
        "similarity_pct": round(similarity_score * 100.0, 1),
        "opening_streak": opening_streak,
        "colliding_items": colliding_items,
    }

    return {
        "passed": len(blocking_issues) == 0,
        "similarity_score": similarity_score,
        "similarity_pct": round(similarity_score * 100.0, 1),
        "similarity_threshold": similarity_threshold,
        "opening_streak": opening_streak,
        "opening_match": opening_match,
        "card_type_cosine": round(card_cosine, 4),
        "remotion_jaccard": round(remotion_jaccard, 4),
        "colliding_items": colliding_items,
        "warnings": warnings,
        "blocking_issues": blocking_issues,
        "comparison_summary": comparison_summary,
    }
