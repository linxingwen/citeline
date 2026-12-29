"""Extensible editorial motion & highlight preset registry for Resolve FCPXML."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml

DEFAULT_PRESETS_PATH = Path("config") / "resolve_motion_presets.yaml"

_FALLBACK_REGISTRY: dict[str, Any] = {
    "schema_version": 1,
    "motion_presets": {
        "editorial_cut": {
            "opacity_in_sec": 0.0,
            "rise_y_pct": 0.0,
            "rise_dur_sec": 0.0,
            "scale_from": 1.0,
            "scale_to": 1.0,
            "scale_dur_sec": 0.0,
            "push_scale_end": 1.0,
        },
        "studio_rise_fade": {
            "opacity_in_sec": 0.23,
            "rise_y_pct": -1.48,
            "rise_dur_sec": 0.23,
            "scale_from": 1.0,
            "scale_to": 1.0,
            "scale_dur_sec": 0.0,
            "push_scale_end": 1.0,
        },
        "fullbleed_crossfade": {
            "opacity_in_sec": 0.23,
            "rise_y_pct": 0.0,
            "rise_dur_sec": 0.0,
            "scale_from": 1.0,
            "scale_to": 1.0,
            "scale_dur_sec": 0.0,
            "push_scale_end": 1.0,
        },
        "focus_zoom_in": {
            "opacity_in_sec": 0.23,
            "rise_y_pct": 0.0,
            "rise_dur_sec": 0.0,
            "scale_from": 0.94,
            "scale_to": 1.0,
            "scale_dur_sec": 0.33,
            "push_scale_end": 1.0,
        },
        "documentary_push_in": {
            "opacity_in_sec": 0.23,
            "rise_y_pct": 0.0,
            "rise_dur_sec": 0.0,
            "scale_from": 1.0,
            "scale_to": 1.0,
            "scale_dur_sec": 0.0,
            "push_scale_end": 1.035,
        },
    },
    "highlight_presets": {
        "highlighter_sweep_fast": {
            "style": "highlighter",
            "color_hex": "#F6E05E",
            "alpha": 0.38,
            "sweep_dur_sec": 0.48,
            "underline_height_px": 0,
        },
        "highlighter_sweep_measured": {
            "style": "highlighter",
            "color_hex": "#F6E05E",
            "alpha": 0.36,
            "sweep_dur_sec": 0.72,
            "underline_height_px": 0,
        },
        "underline_sweep": {
            "style": "underline",
            "color_hex": "#B6A0F0",
            "alpha": 0.92,
            "sweep_dur_sec": 0.48,
            "underline_height_px": 5,
        },
    },
    "avatar_presets": {
        "avatar_fade_soft": {
            "opacity_in_sec": 0.20,
        }
    },
    "selection_rules": {
        "avoid_consecutive_same_push": True,
        "long_hold_threshold_sec": 14.0,
    },
}


def _deep_merge_dict(base: dict[str, Any], extra: dict[str, Any]) -> dict[str, Any]:
    out = dict(base)
    for k, v in extra.items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _deep_merge_dict(out[k], v)
        else:
            out[k] = v
    return out


def load_motion_presets(
    presets_path: Path | str | None = None,
    *,
    custom_overlay_path: Path | str | None = None,
) -> dict[str, Any]:
    """Load the motion & highlight preset registry with optional custom YAML overlay."""
    candidates: list[Path] = []
    if presets_path is not None:
        candidates.append(Path(presets_path))
    else:
        candidates.append(DEFAULT_PRESETS_PATH)
        candidates.append(Path(__file__).resolve().parents[3] / "config" / "resolve_motion_presets.yaml")

    reg: dict[str, Any] = _deep_merge_dict({}, _FALLBACK_REGISTRY)
    for cand in candidates:
        if cand.is_file():
            raw = yaml.safe_load(cand.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                reg = _deep_merge_dict(reg, raw)
                break

    if custom_overlay_path is not None:
        ov_p = Path(custom_overlay_path)
        if ov_p.is_file():
            ov_raw = yaml.safe_load(ov_p.read_text(encoding="utf-8"))
            if isinstance(ov_raw, dict):
                reg = _deep_merge_dict(reg, ov_raw)

    return reg


def select_shot_motion_preset(
    shot: dict[str, Any],
    *,
    stage_mode: str,
    is_motion: bool,
    is_focus: bool,
    duration_sec: float,
    prev_preset_name: str | None = None,
    registry: dict[str, Any] | None = None,
) -> tuple[str, dict[str, Any]]:
    """Select an editorial motion preset for a shot, honoring explicit AI choices and anti-repetition."""
    reg = registry or load_motion_presets()
    motion_presets: dict[str, Any] = reg.get("motion_presets") or {}
    rules: dict[str, Any] = reg.get("selection_rules") or {}

    explicit = str(shot.get("motion_preset") or "").strip()
    if explicit and explicit in motion_presets:
        return explicit, dict(motion_presets[explicit])

    if is_focus and "focus_zoom_in" in motion_presets:
        chosen = "focus_zoom_in"
    elif is_motion and "fullbleed_crossfade" in motion_presets:
        chosen = "fullbleed_crossfade"
    elif stage_mode == "studio":
        chosen = "studio_rise_fade" if "studio_rise_fade" in motion_presets else "editorial_cut"
    else:
        long_thr = float(rules.get("long_hold_threshold_sec", 14.0))
        avoid_dup = bool(rules.get("avoid_consecutive_same_push", True))
        if (
            duration_sec >= long_thr
            and "documentary_push_in" in motion_presets
            and not (avoid_dup and prev_preset_name == "documentary_push_in")
        ):
            chosen = "documentary_push_in"
        elif "fullbleed_crossfade" in motion_presets:
            chosen = "fullbleed_crossfade"
        else:
            chosen = "editorial_cut"

    cfg = dict(motion_presets.get(chosen) or _FALLBACK_REGISTRY["motion_presets"]["editorial_cut"])
    return chosen, cfg


def select_highlight_preset(
    shot: dict[str, Any],
    *,
    rect_count: int = 1,
    registry: dict[str, Any] | None = None,
) -> tuple[str, dict[str, Any]]:
    """Select a highlight sweep preset for a shot, honoring explicit AI choices."""
    reg = registry or load_motion_presets()
    hl_presets: dict[str, Any] = reg.get("highlight_presets") or {}

    explicit = str(shot.get("highlight_preset") or "").strip()
    if explicit and explicit in hl_presets:
        return explicit, dict(hl_presets[explicit])

    if rect_count >= 3 and "highlighter_sweep_measured" in hl_presets:
        chosen = "highlighter_sweep_measured"
    elif "highlighter_sweep_fast" in hl_presets:
        chosen = "highlighter_sweep_fast"
    else:
        chosen = next(iter(hl_presets.keys()), "highlighter_sweep_fast")

    cfg = dict(hl_presets.get(chosen) or _FALLBACK_REGISTRY["highlight_presets"]["highlighter_sweep_fast"])
    return chosen, cfg


__all__ = [
    "DEFAULT_PRESETS_PATH",
    "load_motion_presets",
    "select_highlight_preset",
    "select_shot_motion_preset",
]
