"""Restrained Remotion motion-card bridge for production `visual_cards`.

Design principles:
- **Opt-in & restrained**: Disabled by default (`ShowProfile.enable_remotion_data_cards = False`).
  When enabled, promotes at most `max_remotion_cards_per_episode` (default 2) number-dense
  climax cards (`bar_chart` or explicitly tagged `SubtractiveBarChart` / `ProgressiveLedger`)
  to animated Remotion MP4 clips with dynamic JSON Props.
- **Zero breakage / seamless fallback**: Static offline PNG cards (`data_cards.py`) are always
  rendered first as the canonical asset. If Remotion / Node / `motion_studio` is unavailable,
  times out, exits non-zero, or the spec is unsuitable (e.g. negative values or non-numeric table),
  rendering automatically falls back to the static PNG without ever raising or blocking production.
"""

from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path
from typing import Any, Optional

from citeline.produce.data_cards import (
    _compute_nice_y_ticks,
    make_visual_card_asset_key,
    should_use_integer_ticks,
    validate_visual_card_spec,
)
from citeline.produce.profiles import ShowProfile
from citeline.schema.models import VisualDataCardSpec

REMOTION_CARD_RENDER_VERSION = 3

_LEDGER_COLORS: tuple[str, ...] = ("#6DA8D6", "#D9665E", "#52B79A", "#B08CFF")


def _parse_numeric_series(spec: VisualDataCardSpec) -> list[dict[str, Any]]:
    """Extract clean numeric points from `spec.series`."""
    points: list[dict[str, Any]] = []
    for raw in spec.series or []:
        if not isinstance(raw, dict):
            continue
        lbl = str(raw.get("label") or "").strip()
        val_raw = raw.get("value")
        if not lbl or isinstance(val_raw, bool) or val_raw is None:
            continue
        try:
            val = float(val_raw)
        except (TypeError, ValueError):
            continue
        points.append(
            {
                "label": lbl,
                "value": val,
                "unit": str(raw.get("unit") or "").strip(),
                "style": str(raw.get("style") or "").strip().lower(),
                "sub": str(raw.get("sub") or raw.get("note") or "").strip(),
            }
        )
    return points


def is_card_remotion_eligible(spec: VisualDataCardSpec) -> bool:
    """Return True iff `spec` can be faithfully rendered by a Remotion data scene."""
    if spec.motion_composition == "none":
        return False
    if validate_visual_card_spec(spec):
        return False
    explicit = spec.motion_composition in ("SubtractiveBarChart", "ProgressiveLedger")
    if not explicit and spec.card_type != "bar_chart":
        return False
    points = _parse_numeric_series(spec)
    max_pts = 4 if spec.motion_composition == "ProgressiveLedger" else 5
    if len(points) < 2 or len(points) > max_pts:
        return False
    vals = [p["value"] for p in points]
    # Horizontal bar / progressive ledger templates assume non-negative magnitudes.
    # Negative-value series stay on the Economist zero-baseline static PNG chart.
    if any(v < 0 for v in vals) or max(vals) <= 0:
        return False
    return True


def select_remotion_cards(
    specs: list[VisualDataCardSpec],
    *,
    max_cards: int = 2,
) -> list[VisualDataCardSpec]:
    """Deterministically select up to `max_cards` (1-2) climax data cards for Remotion."""
    cap = max(0, int(max_cards))
    if cap == 0 or not specs:
        return []

    eligible: list[tuple[int, int, int, VisualDataCardSpec]] = []
    seen_ids: set[str] = set()
    for idx, spec in enumerate(specs):
        if spec.card_id in seen_ids or not is_card_remotion_eligible(spec):
            continue
        seen_ids.add(spec.card_id)
        explicit_rank = 1 if spec.motion_composition in ("SubtractiveBarChart", "ProgressiveLedger") else 0
        density = len(_parse_numeric_series(spec))
        eligible.append((explicit_rank, density, -idx, spec))

    eligible.sort(key=lambda item: (item[0], item[1], item[2]), reverse=True)
    return [item[3] for item in eligible[:cap]]


def build_remotion_props_for_card(
    spec: VisualDataCardSpec,
    *,
    duration_sec: float = 6.0,
    fps: int = 30,
    profile: Optional[ShowProfile] = None,
) -> tuple[str, dict[str, Any]]:
    """Map a validated `VisualDataCardSpec` into `(composition_id, dynamic_props)`."""
    if not is_card_remotion_eligible(spec):
        raise ValueError(f"VisualDataCardSpec '{spec.card_id}' is not eligible for Remotion rendering")

    points = _parse_numeric_series(spec)
    eff_fps = max(1, int(fps))
    clamped_dur = max(3.0, min(20.0, float(duration_sec or 6.0)))
    duration_in_frames = max(eff_fps * 3, int(round(clamped_dur * eff_fps)))
    max_val = max(p["value"] for p in points)

    comp_id = (
        spec.motion_composition
        if spec.motion_composition in ("SubtractiveBarChart", "ProgressiveLedger")
        else "SubtractiveBarChart"
    )

    if comp_id == "ProgressiveLedger":
        is_night = (profile.visual_theme if profile else "reference_paper") == "deep_dive_night"
        theme_id = "editorial_slate" if is_night else "brand_purple"
        n_rows = min(4, len(points))
        usable = points[:n_rows]
        step = max(24, int((duration_in_frames - 64) / max(1, n_rows)))
        rows_ledger: list[dict[str, Any]] = []
        for i, pt in enumerate(usable):
            enter_f = 16 + i * step
            blur_f = (enter_f + step) if i < n_rows - 1 else None
            val_num: int | float = int(pt["value"]) if pt["value"].is_integer() else round(pt["value"], 2)
            rows_ledger.append(
                {
                    "idx": f"{i + 1:02d}",
                    "label": pt["label"],
                    "value": val_num,
                    "unit": pt["unit"],
                    "ratio": round(max(0.02, pt["value"] / max(1e-9, max_val)), 4),
                    "color": _LEDGER_COLORS[i % len(_LEDGER_COLORS)],
                    "enterFrame": enter_f,
                    "blurFrame": blur_f,
                }
            )
        return (
            "ProgressiveLedger",
            {
                "themeId": theme_id,
                "sourceNote": spec.source_attribution,
                "rows": rows_ledger,
                "durationInFrames": duration_in_frames,
                "fps": eff_fps,
            },
        )

    # Default: SubtractiveBarChart (high-contrast horizontal bar chart with live counters)
    bar_theme_id = (
        "reference_paper"
        if (profile is not None and getattr(profile, "visual_theme", "") == "reference_paper")
        else "commentary_dark"
    )
    unit_set = {str(p.get("unit") or "").strip() for p in points if str(p.get("unit") or "").strip()}
    common_unit = next(iter(unit_set)) if len(unit_set) == 1 else ""
    use_int_ticks = should_use_integer_ticks([float(p["value"]) for p in points], common_unit)
    _, hi_tick, ticks = _compute_nice_y_ticks(
        0.0,
        max_val,
        include_zero=True,
        target_intervals=4,
        integer_only=use_int_ticks,
    )
    has_explicit_focal = any(p["style"] in ("highlight", "lead") for p in points)
    max_idx = max(range(len(points)), key=lambda i: points[i]["value"])

    rows_bar: list[dict[str, Any]] = []
    for i, pt in enumerate(points[:5]):
        is_focal = (pt["style"] in ("highlight", "lead")) if has_explicit_focal else (i == max_idx)
        val_num = int(pt["value"]) if pt["value"].is_integer() else round(pt["value"], 2)
        rows_bar.append(
            {
                "label": pt["label"],
                "sub": pt["sub"],
                "value": val_num,
                "unit": pt["unit"],
                "focal": is_focal,
                "enterSec": round(0.08 + i * 0.24, 2),
            }
        )

    clean_ticks = [int(t) if float(t).is_integer() else round(float(t), 2) for t in ticks]
    max_axis_val: int | float = int(hi_tick) if float(hi_tick).is_integer() else round(float(hi_tick), 2)
    badge = (spec.subtitle or "").strip()
    if len(badge) > 22:
        badge = badge[:21] + "…"
    note_txt = (getattr(spec, "note", None) or "").strip()

    bar_props: dict[str, Any] = {
        "heading": spec.title,
        "badgeText": badge,
        "sourceLabel": spec.source_attribution,
        "noteText": note_txt,
        "themeId": bar_theme_id,
        "standaloneBg": True,
        "maxValue": max_axis_val,
        "ticks": clean_ticks,
        "rows": rows_bar,
        "durationInFrames": duration_in_frames,
        "fps": eff_fps,
    }
    if bar_theme_id == "reference_paper":
        bar_props["width"] = 1320
        bar_props["height"] = 660

    return ("SubtractiveBarChart", bar_props)


def compute_remotion_card_hash(
    composition_id: str,
    props: dict[str, Any],
) -> str:
    """Stable SHA-1 digest of Remotion composition + JSON props + render version."""
    payload = {
        "render_version": REMOTION_CARD_RENDER_VERSION,
        "composition_id": composition_id,
        "props": props,
    }
    raw = json.dumps(payload, ensure_ascii=False, sort_keys=True).encode("utf-8")
    return hashlib.sha1(raw).hexdigest()


def render_visual_card_motion_clip(
    spec: VisualDataCardSpec,
    out_mp4: Path,
    *,
    duration_sec: float = 6.0,
    fps: int = 30,
    profile: Optional[ShowProfile] = None,
    studio_dir: Optional[Path] = None,
    force: bool = False,
    crf: int = 19,
    timeout_sec: int = 180,
) -> tuple[Optional[Path], Optional[str]]:
    """Render one Remotion MP4 clip for `spec`; returns `(mp4_path, None)` or `(None, fallback_reason)`.

    Never raises: any environment gap, invalid spec, or render error gracefully yields `(None, reason)`
    so callers seamlessly keep the static PNG card.
    """
    try:
        comp_id, props = build_remotion_props_for_card(
            spec,
            duration_sec=duration_sec,
            fps=fps,
            profile=profile,
        )
    except Exception as exc:
        return None, f"spec_ineligible: {exc}"

    digest = compute_remotion_card_hash(comp_id, props)
    out_path = Path(out_mp4)
    sidecar = out_path.with_suffix(".mp4.sha1")
    if (
        not force
        and out_path.is_file()
        and out_path.stat().st_size > 1024
        and sidecar.is_file()
    ):
        try:
            if sidecar.read_text(encoding="utf-8").strip() == digest:
                return out_path, None
        except OSError:
            pass

    try:
        from citeline.commentary.spec_builder import render_remotion_clip

        rendered = render_remotion_clip(
            comp_id,
            out_path,
            props=props,
            studio_dir=studio_dir,
            crf=crf,
            timeout_sec=timeout_sec,
        )
        if not rendered.is_file() or rendered.stat().st_size <= 1024:
            return None, "remotion_empty_output"
        sidecar.write_text(digest, encoding="utf-8")
        return rendered, None
    except Exception as exc:  # noqa: BLE001
        return None, f"remotion_fallback_static_png: {type(exc).__name__}: {str(exc)[:180]}"


def _compute_asset_durations_from_manifest(manifest: dict[str, Any]) -> dict[str, float]:
    """Estimate spoken on-screen duration (seconds) for each `asset_key` in `manifest`."""
    durations: dict[str, float] = {}
    for s in manifest.get("sentences") or []:
        ak = str(s.get("asset_key") or "").strip()
        if not ak:
            continue
        span = max(0.0, float(s.get("b", 0.0)) - float(s.get("a", 0.0)))
        durations[ak] = durations.get(ak, 0.0) + span
    return durations


def render_remotion_cards_for_manifest(
    briefs: list[Any],
    manifest: dict[str, Any],
    assets: dict[str, Any],
    *,
    out_dir: Path,
    profile: Optional[ShowProfile] = None,
    fps: int = 30,
    force: bool = False,
    studio_dir: Optional[Path] = None,
    enabled_override: Optional[bool] = None,
    max_cards_override: Optional[int] = None,
) -> dict[str, Any]:
    """Optionally render 1-2 climax `visual_cards` via `motion_studio` and attach to `manifest`.

    When disabled (default) or when no cards match, leaves `manifest` unchanged and returns an
    audit summary. On any render error or missing Node/Remotion runtime, records the fallback
    reason and seamlessly keeps the static PNG card.
    """
    enabled = (
        bool(enabled_override)
        if enabled_override is not None
        else bool(getattr(profile, "enable_remotion_data_cards", False))
    )
    max_cards = (
        int(max_cards_override)
        if max_cards_override is not None
        else int(getattr(profile, "max_remotion_cards_per_episode", 2))
    )

    audit: dict[str, Any] = {
        "enabled": enabled,
        "max_cards": max_cards,
        "rendered": [],
        "fallback": [],
        "skipped": [],
    }
    if not enabled or max_cards <= 0:
        return audit

    all_specs: list[VisualDataCardSpec] = []
    for b in briefs or []:
        for vc in getattr(b, "visual_cards", None) or []:
            if isinstance(vc, VisualDataCardSpec):
                all_specs.append(vc)
    if not all_specs:
        return audit

    durations = _compute_asset_durations_from_manifest(manifest)
    used_specs = [
        vc
        for vc in all_specs
        if make_visual_card_asset_key(vc.card_id) in durations
        or make_visual_card_asset_key(vc.card_id) in assets
    ]
    selected = select_remotion_cards(used_specs, max_cards=max_cards)
    selected_ids = {vc.card_id for vc in selected}

    for vc in used_specs:
        if vc.card_id not in selected_ids:
            audit["skipped"].append(
                {
                    "card_id": vc.card_id,
                    "asset_key": make_visual_card_asset_key(vc.card_id),
                    "reason": "over_cap_or_ineligible",
                }
            )

    if not selected:
        return audit

    motion_clips: dict[str, str] = dict(manifest.get("motion_clips") or {})
    clip_dir = Path(out_dir)
    clip_dir.mkdir(parents=True, exist_ok=True)

    for vc in selected:
        akey = make_visual_card_asset_key(vc.card_id)
        dur = durations.get(akey, 6.0) or 6.0
        target_mp4 = clip_dir / f"{akey}_motion.mp4"
        mp4_path, err = render_visual_card_motion_clip(
            vc,
            target_mp4,
            duration_sec=dur,
            fps=fps,
            profile=profile,
            studio_dir=studio_dir,
            force=force,
        )
        if mp4_path is not None:
            motion_clips[akey] = str(mp4_path)
            if akey in assets:
                try:
                    assets[akey].motion_clip_path = str(mp4_path)
                except Exception:
                    pass
            audit["rendered"].append(
                {
                    "card_id": vc.card_id,
                    "asset_key": akey,
                    "mp4": str(mp4_path),
                    "duration_sec": round(dur, 2),
                }
            )
        else:
            print(
                f"[produce][INFO] Remotion 数据动效回退静态 PNG（{akey}）：{err}",
                file=sys.stderr,
                flush=True,
            )
            audit["fallback"].append(
                {
                    "card_id": vc.card_id,
                    "asset_key": akey,
                    "reason": err or "unknown_fallback",
                }
            )

    if motion_clips:
        manifest["motion_clips"] = motion_clips
    manifest["remotion_cards_audit"] = audit
    return audit
