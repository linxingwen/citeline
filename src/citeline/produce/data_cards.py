"""Stage C-2: Editorial print-grade 1320x660 data chart & Booktabs table cards (Economist/Caixin style)."""

from __future__ import annotations

import hashlib
import html
import json
import math
from pathlib import Path
from typing import Any, Optional

from PIL import Image, ImageDraw

from citeline.produce.profiles import DEEP_DIVE_PROFILE, ShowProfile
from citeline.schema.models import VisualDataCardSpec


_DISCRETE_COUNT_UNITS = frozenset(
    {"家", "人", "件", "起", "套", "辆", "款", "卷", "台", "个", "次", "名", "项", "座", "条", "所", "处", "名额", "例", "宗", "批"}
)


def should_use_integer_ticks(values: list[float], unit: str = "") -> bool:
    """Return True when Y/X-axis ticks should be restricted to integer steps (e.g. '家/人/件')."""
    if not values:
        return False
    if not all(abs(float(v) - round(float(v))) < 1e-6 for v in values):
        return False
    max_v = max(abs(float(v)) for v in values)
    clean_u = html.unescape(unit or "").strip()
    if clean_u in _DISCRETE_COUNT_UNITS:
        return True
    return 0.0 < max_v <= 20.0


def _compute_nice_y_ticks(
    min_v: float,
    max_v: float,
    *,
    include_zero: bool = True,
    target_intervals: int = 4,
    integer_only: bool = False,
) -> tuple[float, float, list[float]]:
    """Compute clean human-readable Y-axis ticks (e.g. 0, 3, 6, 9, 12 for max=11.5)."""
    lo = min(0.0, min_v) if include_zero else min_v
    hi = max(0.0, max_v) if include_zero else max_v
    if hi <= lo:
        hi = lo + 1.0
    raw_span = hi - lo
    raw_step = raw_span / max(2, target_intervals)
    mag = 10.0 ** math.floor(math.log10(raw_step))
    mults = (1.0, 1.5, 2.0, 2.5, 3.0, 4.0, 5.0, 6.0, 8.0, 10.0)

    best_tuple: Optional[tuple[float, float, list[float]]] = None
    best_rank = (999, 999.0)
    for exp_shift in (1.0, 10.0):
        base_mag = mag * exp_shift
        for m in mults:
            step = m * base_mag
            if step <= 0:
                continue
            if integer_only and (step < 1.0 or abs(step - round(step)) > 1e-6):
                continue
            t_lo = math.floor(lo / step + 1e-9) * step
            t_hi = math.ceil(hi / step - 1e-9) * step
            if include_zero and min_v >= 0:
                t_lo = 0.0
            n_steps = int(round((t_hi - t_lo) / step))
            if n_steps < 2 or n_steps > 7:
                continue
            ticks = [round(t_lo + i * step, 8) for i in range(n_steps + 1)]
            ticks = [0.0 if abs(x) < 1e-9 else x for x in ticks]
            in_band = 0 if (3 <= n_steps <= 6) else 1
            rank = (in_band * 10 + abs(n_steps - target_intervals), step)
            if rank < best_rank:
                best_rank = rank
                best_tuple = (t_lo, t_hi, ticks)

    if best_tuple is not None:
        return best_tuple
    if integer_only:
        step = max(1.0, float(math.ceil(raw_span / max(2, target_intervals))))
        t_lo = 0.0 if (include_zero and min_v >= 0) else float(math.floor(lo))
        n_steps = max(2, int(math.ceil((hi - t_lo) / step)))
        ticks = [t_lo + i * step for i in range(n_steps + 1)]
        return (t_lo, ticks[-1], ticks)
    ticks = [round(lo + raw_span * (i / 4.0), 8) for i in range(5)]
    return (lo, hi, ticks)


def _common_series_unit(series: list[dict[str, Any]]) -> str:
    units = {str(pt.get("unit") or "").strip() for pt in series if str(pt.get("unit") or "").strip()}
    return html.escape(next(iter(units))) if len(units) == 1 else ""


def _decimal_places_of(value: float) -> int:
    """Return significant fractional decimal places of a finite float (capped at 4)."""
    if not math.isfinite(value) or abs(value - round(value)) < 1e-9:
        return 0
    s = f"{round(value, 4):.4f}".rstrip("0").rstrip(".")
    if "." not in s:
        return 0
    return len(s.split(".", 1)[1])


def _series_unit_decimals(series: list[dict[str, Any]]) -> dict[str, int]:
    """Compute consistent decimal places per unit group across numeric series items."""
    by_unit: dict[str, int] = {}
    for pt in series:
        if not isinstance(pt, dict):
            continue
        raw_val = pt.get("value")
        if raw_val is None or isinstance(raw_val, bool):
            continue
        try:
            fv = float(raw_val)
        except (TypeError, ValueError):
            continue
        if not math.isfinite(fv):
            continue
        unit_key = str(pt.get("unit") or "").strip()
        dp = _decimal_places_of(fv)
        by_unit[unit_key] = max(by_unit.get(unit_key, 0), dp)
    return by_unit


def _format_series_value(value: float, decimals: int) -> str:
    """Format a series value with consistent decimal places (avoiding -0.0 or scientific notation)."""
    clean_v = 0.0 if abs(value) < 1e-12 else float(value)
    if decimals > 0:
        return f"{clean_v:.{decimals}f}"
    if abs(clean_v - round(clean_v)) < 1e-9:
        return str(int(round(clean_v)))
    return f"{clean_v:g}"


DATA_CARD_RENDER_VERSION = 6


def make_visual_card_asset_key(card_id: str) -> str:
    """Stable asset key for a rendered VisualDataCardSpec PNG."""
    return f"vcard_{card_id}"


def compute_visual_card_spec_hash(
    spec: VisualDataCardSpec,
    profile: Optional[ShowProfile] = None,
) -> str:
    """Compute a stable SHA-1 digest of a VisualDataCardSpec, visual theme, and render version."""
    payload = {
        "render_version": DATA_CARD_RENDER_VERSION,
        "spec": spec.model_dump(mode="json"),
        "visual_theme": profile.visual_theme if profile else "deep_dive_night",
    }
    raw = json.dumps(payload, ensure_ascii=False, sort_keys=True).encode("utf-8")
    return hashlib.sha1(raw).hexdigest()


def is_visual_card_cache_fresh(
    png_path: Path,
    spec: VisualDataCardSpec,
    profile: Optional[ShowProfile] = None,
) -> bool:
    """Return True iff png_path exists, is non-trivial, and matches the .png.sha1 sidecar."""
    if not png_path.is_file() or png_path.stat().st_size <= 1024:
        return False
    sidecar = png_path.with_suffix(".png.sha1")
    if not sidecar.is_file():
        return False
    try:
        recorded = sidecar.read_text(encoding="utf-8").strip()
    except OSError:
        return False
    return recorded == compute_visual_card_spec_hash(spec, profile=profile)


def _theme_tokens(profile: Optional[ShowProfile]) -> dict[str, str]:
    is_night = (profile.visual_theme if profile else "deep_dive_night") == "deep_dive_night"
    if is_night:
        # Charcoal editorial dark-print palette (zero neon SaaS glow)
        return {
            "bg": "#141619",
            "rule": "#2e333a",
            "rule_strong": "#d4d8df",
            "tag_red": "#d63638",
            "title": "#f2f4f7",
            "sub": "#9aa3af",
            "text": "#dce1e8",
            "grid": "rgba(212, 216, 223, 0.14)",
            "zero": "rgba(212, 216, 223, 0.55)",
            "series_primary": "#4f83a8",
            "series_lead": "#d63638",
            "series_neg": "#c96a2b",
            "series_muted": "#6b7280",
            "series_dashed_fill": "rgba(214, 54, 56, 0.16)",
            "area_fill": "rgba(79, 131, 168, 0.10)",
            "footer": "#8c95a3",
        }
    # Crisp print-paper palette (Economist / Caixin / FT)
    return {
        "bg": "#f7f4ee",
        "rule": "#d4cec2",
        "rule_strong": "#181a1d",
        "tag_red": "#c8102e",
        "title": "#121417",
        "sub": "#575e66",
        "text": "#1f2328",
        "grid": "rgba(24, 26, 29, 0.13)",
        "zero": "rgba(24, 26, 29, 0.65)",
        "series_primary": "#2c5d7c",
        "series_lead": "#c8102e",
        "series_neg": "#b4532a",
        "series_muted": "#9aa3af",
        "series_dashed_fill": "rgba(200, 16, 46, 0.10)",
        "area_fill": "rgba(44, 93, 124, 0.09)",
        "footer": "#5c646d",
    }


def _visual_text_units(text: str) -> float:
    """Estimate visual glyph width units (CJK/fullwidth=2.0, ASCII=1.0)."""
    return sum(2.0 if ord(ch) > 127 else 1.0 for ch in (text or ""))


def _wrap_x_label(label: str, max_units: float) -> list[str]:
    """Wrap a long X-axis label cleanly onto at most 2 lines without ugly mid-word splits."""
    lbl = (label or "").strip()
    if not lbl or _visual_text_units(lbl) <= max_units:
        return [lbl] if lbl else [""]
    # Prefer natural break characters near the middle
    break_cands: list[int] = []
    for i, ch in enumerate(lbl):
        if i == 0 or i >= len(lbl) - 1:
            continue
        if ch in ("(", "（", "/", "·", " ", "-"):
            break_cands.append(i if ch in ("(", "（") else i + 1)
    mid_units = _visual_text_units(lbl) / 2.0
    if break_cands:
        best_i = min(break_cands, key=lambda idx: abs(_visual_text_units(lbl[:idx]) - mid_units))
        l1, l2 = lbl[:best_i].strip(), lbl[best_i:].strip()
        if l1 and l2 and _visual_text_units(l1) <= max_units * 1.15 and _visual_text_units(l2) <= max_units * 1.15:
            return [l1, l2]
    # Fallback: split near visual midpoint (avoiding cutting inside ASCII word if possible)
    acc = 0.0
    split_idx = max(1, len(lbl) // 2)
    for i, ch in enumerate(lbl):
        acc += 2.0 if ord(ch) > 127 else 1.0
        if acc >= mid_units:
            split_idx = i + 1
            break
    # Keep ASCII run intact if slightly off midpoint
    orig_s = split_idx
    while split_idx < len(lbl) - 1 and lbl[split_idx].isascii() and lbl[split_idx].isalnum() and lbl[split_idx - 1].isascii() and lbl[split_idx - 1].isalnum():
        split_idx += 1
    if split_idx >= len(lbl) - 1:
        split_idx = orig_s
    return [lbl[:split_idx].strip(), lbl[split_idx:].strip()]


def _empty_chart_svg(tok: dict[str, str], w: int = 1196, h: int = 384) -> str:
    return (
        f'<svg viewBox="0 0 {w} {h}" width="{w}" height="{h}" xmlns="http://www.w3.org/2000/svg">'
        f'<text x="{w/2:.1f}" y="{h/2:.1f}" text-anchor="middle" fill="{tok["sub"]}" font-size="20">暂无结构化数据</text>'
        f"</svg>"
    )


def _resolve_bar_label_y(
    *,
    base_y: float,
    bar_edge_y: float,
    grid_ys: list[float],
    val_font: int,
    is_positive: bool,
    min_y: float,
    max_y: float,
) -> float:
    """Nudge a bar value label slightly away from any horizontal gridline slicing its glyph box."""
    top_off = val_font * 0.88 + 2.0
    bot_off = 4.0

    def _collides(y_pos: float) -> Optional[float]:
        for gy in grid_ys:
            if (y_pos - top_off) <= gy <= (y_pos + bot_off):
                return gy
        return None

    hit_gy = _collides(base_y)
    if hit_gy is None:
        return base_y

    if is_positive:
        # Prefer sitting cleanly above the colliding gridline without floating too far from bar top
        cand_above = hit_gy - bot_off - 2.0
        if cand_above >= min_y and (bar_edge_y - cand_above) <= 28.0 and _collides(cand_above) is None:
            return cand_above
        # Otherwise check if nudging slightly closer to the bar top clears the gridline
        cand_below = hit_gy + top_off + 1.0
        if cand_below <= bar_edge_y - 6.0 and _collides(cand_below) is None:
            return cand_below
    else:
        cand_below = hit_gy + top_off + 2.0
        if cand_below <= max_y and (cand_below - bar_edge_y) <= 34.0 and _collides(cand_below) is None:
            return cand_below
    return base_y


def _render_bar_chart_svg(series: list[dict[str, Any]], tok: dict[str, str]) -> str:
    w, h = 1196, 384
    if not series:
        return _empty_chart_svg(tok, w, h)
    vals = [float(pt.get("value", 0.0)) for pt in series]
    min_raw = min(0.0, min(vals))
    max_raw = max(vals)
    y_unit = _common_series_unit(series)
    lo, hi, ticks = _compute_nice_y_ticks(
        min_raw,
        max_raw,
        include_zero=True,
        target_intervals=4,
        integer_only=should_use_integer_ticks(vals, y_unit),
    )
    span = max(1e-6, hi - lo)
    max_lbl_units = max(_visual_text_units(f"{tv:g}{y_unit}") for tv in ticks)

    n = max(1, len(series))
    lbl_font = 15 if n >= 6 else (16 if n == 5 else 18)
    pad_l = max(84, int(30 + max_lbl_units * 8.6))
    pad_r, pad_t = 32, 42
    plot_w = w - pad_l - pad_r
    slot = plot_w / n
    max_lbl_chars_units = max(8.0, (slot * 0.90) / (lbl_font * 0.52))
    wrapped_labels = [_wrap_x_label(str(pt.get("label") or ""), max_lbl_chars_units) for pt in series]
    has_two_lines = any(len(wl) >= 2 for wl in wrapped_labels)
    pad_b = 92 if has_two_lines else 68
    plot_h = h - pad_t - pad_b

    def _y(v: float) -> float:
        return pad_t + plot_h * (1.0 - (v - lo) / span)

    zero_y = _y(0.0)
    parts: list[str] = [f'<svg viewBox="0 0 {w} {h}" width="{w}" height="{h}" xmlns="http://www.w3.org/2000/svg">']

    for gv in ticks:
        gy = _y(gv)
        lbl_str = f"{gv:g}{y_unit}"
        parts.append(
            f'<line x1="{pad_l}" y1="{gy:.1f}" x2="{w - pad_r}" y2="{gy:.1f}" stroke="{tok["grid"]}" stroke-width="1"/>'
        )
        parts.append(
            f'<text x="{pad_l - 14}" y="{gy + 5:.1f}" text-anchor="end" fill="{tok["sub"]}" '
            f'font-size="15" style="font-variant-numeric: tabular-nums;">{lbl_str}</text>'
        )

    # Crisp editorial zero baseline
    parts.append(
        f'<line x1="{pad_l}" y1="{zero_y:.1f}" x2="{w - pad_r}" y2="{zero_y:.1f}" stroke="{tok["zero"]}" stroke-width="1.5"/>'
    )

    grid_ys = [_y(gv) for gv in ticks]
    unit_decimals = _series_unit_decimals(series)
    has_explicit_style = any(str(pt.get("style") or "").strip().lower() in ("lead", "highlight", "primary", "muted", "dashed") for pt in series)
    bar_w = min(84.0, slot * (0.56 if n >= 6 else 0.48))
    val_font = 17 if n >= 7 else 19
    for idx, pt in enumerate(series):
        v = float(pt.get("value", 0.0))
        raw_unit = str(pt.get("unit") or "")
        unit = html.escape(raw_unit)
        val_str = _format_series_value(v, unit_decimals.get(raw_unit.strip(), 0))
        style_tag = str(pt.get("style") or "").strip().lower()
        cx = pad_l + slot * (idx + 0.5)
        bx = cx - bar_w / 2.0
        yv = _y(v)
        by = min(yv, zero_y)
        bh = max(3.0, abs(zero_y - yv))
        if has_explicit_style:
            if style_tag == "dashed":
                rect_attrs = (
                    f'fill="{tok["series_dashed_fill"]}" stroke="{tok["series_lead"]}" '
                    f'stroke-width="2.5" stroke-dasharray="8 5"'
                )
            elif style_tag in ("lead", "highlight"):
                rect_attrs = f'fill="{tok["series_lead"]}"'
            elif style_tag == "muted":
                rect_attrs = f'fill="{tok["series_muted"]}"'
            else:
                rect_attrs = f'fill="{tok["series_neg"] if v < 0 else tok["series_primary"]}"'
        else:
            fill = tok["series_neg"] if v < 0 else (tok["series_lead"] if idx == 0 else tok["series_primary"])
            rect_attrs = f'fill="{fill}"'
        # Sharp architectural corners (rx=0)
        parts.append(f'<rect x="{bx:.1f}" y="{by:.1f}" width="{bar_w:.1f}" height="{bh:.1f}" {rect_attrs}/>')
        val_y = _resolve_bar_label_y(
            base_y=(by - 10.0) if v >= 0 else (by + bh + 22.0),
            bar_edge_y=by if v >= 0 else (by + bh),
            grid_ys=grid_ys,
            val_font=val_font,
            is_positive=(v >= 0),
            min_y=float(val_font + 4),
            max_y=float(h - pad_b + 24),
        )
        raw_val_str = f"{val_str}{raw_unit}"
        val_units = _visual_text_units(raw_val_str)
        pill_w = max(28.0, val_units * val_font * 0.58 + 12.0)
        pill_h = float(val_font + 6)
        pill_x = cx - pill_w / 2.0
        pill_y = val_y - val_font * 0.86 - 2.0
        parts.append(
            f'<rect class="bar-val-bg" x="{pill_x:.1f}" y="{pill_y:.1f}" '
            f'width="{pill_w:.1f}" height="{pill_h:.1f}" rx="3" '
            f'fill="{tok["bg"]}" fill-opacity="0.94"/>'
        )
        val_fill = tok["sub"] if (has_explicit_style and style_tag == "muted") else tok["title"]
        parts.append(
            f'<text x="{cx:.1f}" y="{val_y:.1f}" text-anchor="middle" fill="{val_fill}" '
            f'font-size="{val_font}" font-weight="700" style="font-variant-numeric: tabular-nums;">{val_str}{unit}</text>'
        )
        lines = wrapped_labels[idx]
        base_lbl_y = (h - 36) if has_two_lines else (h - 18)
        if len(lines) == 1:
            parts.append(
                f'<text x="{cx:.1f}" y="{base_lbl_y}" text-anchor="middle" fill="{tok["text"]}" font-size="{lbl_font}">{html.escape(lines[0])}</text>'
            )
        else:
            parts.append(
                f'<text x="{cx:.1f}" y="{base_lbl_y}" text-anchor="middle" fill="{tok["text"]}" font-size="{lbl_font}">'
                f'<tspan x="{cx:.1f}" dy="0">{html.escape(lines[0])}</tspan>'
                f'<tspan x="{cx:.1f}" dy="{lbl_font + 5}">{html.escape(lines[1])}</tspan>'
                f"</text>"
            )

    parts.append("</svg>")
    return "\n".join(parts)


def _parse_reference_line(
    subtitle: str,
    y_unit: str,
    reference_line: Optional[Any] = None,
) -> tuple[Optional[tuple[float, str]], bool]:
    """Parse an optional horizontal reference line from explicit input or subtitle 荣枯线."""
    import re

    if reference_line is not None:
        if isinstance(reference_line, dict):
            raw_rv = reference_line.get("value")
            if raw_rv is not None and not isinstance(raw_rv, bool):
                try:
                    rv = float(raw_rv)
                    if math.isfinite(rv):
                        rl = str(reference_line.get("label") or f"{rv:g}{html.unescape(y_unit)} 参考线").strip()
                        return (rv, rl), True
                except (TypeError, ValueError):
                    pass
        elif not isinstance(reference_line, bool):
            try:
                rv = float(reference_line)
                if math.isfinite(rv):
                    return (rv, f"{rv:g}{html.unescape(y_unit)} 参考线"), True
            except (TypeError, ValueError):
                pass
        return None, False

    if subtitle and "荣枯线" in subtitle:
        m = re.search(r"(-?\d+(?:\.\d+)?)\s*(?:%|％)?\s*(?:为|是)?\s*荣枯线", subtitle)
        rv = float(m.group(1)) if m else 50.0
        unit_str = html.unescape(y_unit) if y_unit else "%"
        return (rv, f"{rv:g}{unit_str} 荣枯线"), False

    return None, False


def _is_ref_line_in_range(
    ref_val: float,
    min_v: float,
    max_v: float,
    *,
    explicit: bool = False,
) -> bool:
    """Return True if ref_val is reasonably close to the plotted series range."""
    if not math.isfinite(ref_val):
        return False
    span = max(max_v - min_v, 1e-6)
    margin = max(span * 4.0, 10.0) if explicit else max(span * 2.5, 3.0)
    return (min_v - margin) <= ref_val <= (max_v + margin)


def _render_line_chart_svg(
    series: list[dict[str, Any]],
    tok: dict[str, str],
    *,
    subtitle: str = "",
    reference_line: Optional[Any] = None,
) -> str:
    w, h = 1196, 384
    if not series:
        return _empty_chart_svg(tok, w, h)
    vals = [float(pt.get("value", 0.0)) for pt in series]
    min_v = min(vals)
    max_v = max(vals)
    y_unit = _common_series_unit(series)

    # Resolve optional horizontal reference line (explicit or subtitle 荣枯线)
    ref_spec, ref_explicit = _parse_reference_line(subtitle, y_unit, reference_line)
    if ref_spec is not None and not _is_ref_line_in_range(ref_spec[0], min_v, max_v, explicit=ref_explicit):
        ref_spec = None

    eff_min = min(min_v, ref_spec[0]) if ref_spec is not None else min_v
    eff_max = max(max_v, ref_spec[0]) if ref_spec is not None else max_v
    raw_span = max(eff_max - eff_min, 1e-6)
    include_zero = (eff_min >= 0 and eff_max > 0 and eff_min <= eff_max * 0.45) or (eff_min < 0 < eff_max)
    # Expand Y-axis headroom so data labels placed above peaks / below valleys never crowd borders or lines
    headroom = raw_span * 0.24
    padded_min = eff_min if (include_zero and eff_min >= 0) else (eff_min - headroom)
    padded_max = eff_max + headroom
    lo, hi, ticks = _compute_nice_y_ticks(padded_min, padded_max, include_zero=include_zero, target_intervals=4)
    span = max(1e-6, hi - lo)
    max_lbl_units = max(_visual_text_units(f"{tv:g}{y_unit}") for tv in ticks)

    pad_l = max(84, int(30 + max_lbl_units * 8.6))
    pad_r, pad_t, pad_b = 64, 52, 76
    inner_pad_x = 68
    plot_w = w - pad_l - pad_r - inner_pad_x * 2
    plot_h = h - pad_t - pad_b

    def _y(v: float) -> float:
        return pad_t + plot_h * (1.0 - (v - lo) / span)

    parts: list[str] = [f'<svg viewBox="0 0 {w} {h}" width="{w}" height="{h}" xmlns="http://www.w3.org/2000/svg">']
    has_zero_tick = any(abs(gv) < 1e-9 for gv in ticks)
    for gv in ticks:
        gy = _y(gv)
        lbl_str = f"{gv:g}{y_unit}"
        is_zero = abs(gv) < 1e-9
        stroke_c = tok["zero"] if is_zero else tok["grid"]
        sw = "1.5" if is_zero else "1"
        parts.append(
            f'<line x1="{pad_l}" y1="{gy:.1f}" x2="{w - pad_r}" y2="{gy:.1f}" stroke="{stroke_c}" stroke-width="{sw}"/>'
        )
        parts.append(
            f'<text x="{pad_l - 14}" y="{gy + 5:.1f}" text-anchor="end" fill="{tok["sub"]}" '
            f'font-size="15" style="font-variant-numeric: tabular-nums;">{lbl_str}</text>'
        )
    if not has_zero_tick and lo <= 0.0 <= hi:
        zy = _y(0.0)
        parts.append(
            f'<line x1="{pad_l}" y1="{zy:.1f}" x2="{w - pad_r}" y2="{zy:.1f}" stroke="{tok["zero"]}" stroke-width="1.5"/>'
        )

    n = len(series)
    coords: list[tuple[float, float, dict[str, Any]]] = []
    for idx, pt in enumerate(series):
        cx = (
            pad_l + inner_pad_x + (plot_w * idx / max(1, n - 1))
            if n > 1
            else (pad_l + inner_pad_x + plot_w / 2.0)
        )
        cy = _y(float(pt.get("value", 0.0)))
        coords.append((cx, cy, pt))

    base_y = pad_t + plot_h
    if len(coords) >= 2:
        area_pts = (
            f"{coords[0][0]:.1f},{base_y:.1f} "
            + " ".join(f"{x:.1f},{y:.1f}" for x, y, _ in coords)
            + f" {coords[-1][0]:.1f},{base_y:.1f}"
        )
        parts.append(f'<polygon points="{area_pts}" fill="{tok["area_fill"]}"/>')

    ref_y: Optional[float] = None
    if ref_spec is not None:
        ref_val, ref_label = ref_spec
        ref_y = _y(ref_val)
        parts.append(
            f'<line class="ref-line" x1="{pad_l}" y1="{ref_y:.1f}" x2="{w - pad_r}" y2="{ref_y:.1f}" '
            f'stroke="{tok["series_lead"]}" stroke-width="1.8" stroke-dasharray="7 5" stroke-opacity="0.85"/>'
        )
        # Place label cleanly on right if last point isn't right at ref_y; otherwise left
        right_close = bool(coords) and abs(coords[-1][1] - ref_y) < 22.0
        left_close = bool(coords) and abs(coords[0][1] - ref_y) < 22.0
        if right_close and not left_close:
            rl_x = pad_l + 8.0
            rl_anchor = "start"
        else:
            rl_x = w - pad_r - 6.0
            rl_anchor = "end"
        rl_y = ref_y - 8.0 if ref_y - 22.0 >= pad_t - 18.0 else ref_y + 18.0
        parts.append(
            f'<text class="ref-line-label" x="{rl_x:.1f}" y="{rl_y:.1f}" text-anchor="{rl_anchor}" '
            f'fill="{tok["series_lead"]}" font-size="14" font-weight="700">{html.escape(ref_label)}</text>'
        )

    poly_pts = " ".join(f"{x:.1f},{y:.1f}" for x, y, _ in coords)
    parts.append(
        f'<polyline fill="none" stroke="{tok["series_primary"]}" stroke-width="3.5" '
        f'stroke-linecap="square" stroke-linejoin="miter" points="{poly_pts}"/>'
    )
    val_font = 19
    above_off = 18.0
    below_off = 28.0
    min_lbl_y = 26.0
    max_lbl_y = float(h - 46)
    unit_decimals = _series_unit_decimals(series)

    def _pick_label_above(idx: int) -> bool:
        """Choose True (above dot) or False (below dot) from neighbor slopes to avoid line overlap."""
        cy = coords[idx][1]
        prev_y = coords[idx - 1][1] if idx > 0 else None
        next_y = coords[idx + 1][1] if idx + 1 < len(coords) else None
        if prev_y is not None and next_y is not None:
            # SVG Y grows downward: smaller Y means higher data value
            if cy <= prev_y and cy <= next_y:
                return True  # local peak -> above
            if cy >= prev_y and cy >= next_y:
                return False  # local valley -> below
            # Monotonic slope: prefer side with more room away from reference line or edge
            avg_neighbor_y = (prev_y + next_y) / 2.0
            above = cy <= avg_neighbor_y
        elif next_y is not None:
            above = cy <= next_y
        elif prev_y is not None:
            above = cy <= prev_y
        else:
            above = True

        # Respect plot vertical bounds
        if above and (cy - above_off) < min_lbl_y and (cy + below_off) <= max_lbl_y:
            return False
        if (not above) and (cy + below_off) > max_lbl_y and (cy - above_off) >= min_lbl_y:
            return True

        # Avoid crossing horizontal reference line if possible
        if ref_y is not None:
            cand_y = cy - above_off if above else cy + below_off
            if (cand_y - val_font * 0.85) <= ref_y <= (cand_y + 4.0):
                alt_y = cy + below_off if above else cy - above_off
                alt_ok = min_lbl_y <= alt_y <= max_lbl_y and not ((alt_y - val_font * 0.85) <= ref_y <= (alt_y + 4.0))
                if alt_ok:
                    return not above
        return above

    for idx, (cx, cy, pt) in enumerate(coords):
        v = float(pt.get("value", 0.0))
        raw_unit = str(pt.get("unit") or "")
        unit = html.escape(raw_unit)
        val_str = _format_series_value(v, unit_decimals.get(raw_unit.strip(), 0))
        lbl = html.escape(str(pt.get("label") or ""))
        dot_fill = tok["series_lead"] if idx == len(coords) - 1 else tok["series_primary"]
        above = _pick_label_above(idx)
        val_y = (cy - above_off) if above else (cy + below_off)
        placement = "above" if above else "below"
        raw_val_str = f"{val_str}{raw_unit}"
        pill_w = max(28.0, _visual_text_units(raw_val_str) * val_font * 0.58 + 10.0)
        pill_h = float(val_font + 5)
        pill_x = cx - pill_w / 2.0
        pill_y = val_y - val_font * 0.86 - 1.5
        parts.append(f'<circle cx="{cx:.1f}" cy="{cy:.1f}" r="5.5" fill="{dot_fill}" stroke="{tok["bg"]}" stroke-width="2"/>')
        parts.append(
            f'<rect class="line-val-bg" x="{pill_x:.1f}" y="{pill_y:.1f}" '
            f'width="{pill_w:.1f}" height="{pill_h:.1f}" rx="3" '
            f'fill="{tok["bg"]}" fill-opacity="0.90"/>'
        )
        parts.append(
            f'<text class="line-val-label" data-pos="{placement}" x="{cx:.1f}" y="{val_y:.1f}" text-anchor="middle" fill="{tok["title"]}" '
            f'font-size="{val_font}" font-weight="700" style="font-variant-numeric: tabular-nums;">{val_str}{unit}</text>'
        )
        parts.append(
            f'<text x="{cx:.1f}" y="{h - 18}" text-anchor="middle" fill="{tok["text"]}" font-size="18">{lbl}</text>'
        )
    parts.append("</svg>")
    return "\n".join(parts)


def _has_non_blank_rows(rows: list[list[str]]) -> bool:
    return any(
        isinstance(row, list) and any(str(cell or "").strip() for cell in row)
        for row in (rows or [])
    )


def _is_zero_or_blank_cell(cell: str) -> bool:
    """Return True if a table cell string is blank or represents a numeric zero."""
    s = (cell or "").strip()
    if not s:
        return True
    s_clean = s.rstrip("%％").replace(",", "").strip()
    if not s_clean:
        return False
    try:
        fv = float(s_clean)
        return math.isfinite(fv) and fv == 0.0
    except ValueError:
        return False


def _render_table_html(spec: VisualDataCardSpec) -> str:
    """Booktabs-style editorial three-line comparison table (no boxed header fills or zebra clutter)."""
    if _has_non_blank_rows(spec.rows):
        th_cells = "".join(f"<th>{html.escape(col)}</th>" for col in spec.columns)
        row_blocks: list[str] = []
        for row in spec.rows:
            tds = []
            for idx, cell in enumerate(row):
                cls = ' class="lead-col"' if idx == 0 else ""
                tds.append(f"<td{cls}>{html.escape(cell)}</td>")
            row_blocks.append(f"<tr>{''.join(tds)}</tr>")
        return f"""
    <table class="booktabs">
      <thead><tr>{th_cells}</tr></thead>
      <tbody>{''.join(row_blocks)}</tbody>
    </table>
    """

    # Fallback: structured comparison table synthesized from spec.series when rows are absent
    series_items = [pt for pt in (spec.series or []) if isinstance(pt, dict)]
    has_note = any(
        str(pt.get("note") or pt.get("detail") or pt.get("sub") or "").strip()
        for pt in series_items
    )
    cols = [str(c or "").strip() for c in (spec.columns or [])]
    col0 = cols[0] if len(cols) >= 1 and cols[0] else "对比项目"
    col1 = cols[1] if len(cols) >= 2 and cols[1] else "关键指标"
    th_parts = [
        f"<th>{html.escape(col0)}</th>",
        f'<th class="val-col">{html.escape(col1)}</th>',
    ]
    if has_note:
        col2 = cols[2] if len(cols) >= 3 and cols[2] else "说明"
        th_parts.append(f"<th>{html.escape(col2)}</th>")

    unit_decimals = _series_unit_decimals(series_items)
    row_blocks = []
    for pt in series_items:
        lbl = str(pt.get("label") or "").strip()
        raw_unit = str(pt.get("unit") or "").strip()
        raw_val = pt.get("value")
        val_display = ""
        if raw_val is not None and not isinstance(raw_val, bool):
            try:
                fv = float(raw_val)
                if math.isfinite(fv):
                    val_display = f"{_format_series_value(fv, unit_decimals.get(raw_unit, 0))}{raw_unit}"
                else:
                    val_display = f"{str(raw_val).strip()}{raw_unit}"
            except (TypeError, ValueError):
                val_display = f"{str(raw_val).strip()}{raw_unit}"
        style_tag = str(pt.get("style") or "").strip().lower()
        if style_tag in ("highlight", "lead"):
            tr_cls = ' class="row-highlight"'
        elif style_tag == "muted":
            tr_cls = ' class="row-muted"'
        else:
            tr_cls = ""
        tds = [
            f'<td class="lead-col">{html.escape(lbl)}</td>',
            f'<td class="val-col">{html.escape(val_display)}</td>',
        ]
        if has_note:
            note_txt = str(pt.get("note") or pt.get("detail") or pt.get("sub") or "").strip()
            tds.append(f"<td>{html.escape(note_txt)}</td>")
        row_blocks.append(f"<tr{tr_cls}>{''.join(tds)}</tr>")

    return f"""
    <table class="booktabs series-table">
      <thead><tr>{''.join(th_parts)}</tr></thead>
      <tbody>{''.join(row_blocks)}</tbody>
    </table>
    """


def validate_visual_card_spec(spec: VisualDataCardSpec) -> list[str]:
    """Validate VisualDataCardSpec chart and table data to hard-block empty, nested, or all-zero cards."""
    import math as _math

    errors: list[str] = []
    if spec.card_type == "comparison_table":
        has_rows = isinstance(spec.rows, list) and len(spec.rows) > 0
        has_series = isinstance(spec.series, list) and len(spec.series) > 0
        if not has_rows and not has_series:
            errors.append(f"[{spec.card_id}] comparison_table 的 rows 与 series 均为空，严禁渲染空白表格。")
            return errors

        if has_rows and _has_non_blank_rows(spec.rows):
            non_blank_cells = [
                str(c or "").strip()
                for row in spec.rows
                if isinstance(row, list)
                for c in row
                if str(c or "").strip()
            ]
            value_cells = [
                str(c or "").strip()
                for row in spec.rows
                if isinstance(row, list) and len(row) >= 2
                for c in row[1:]
            ]
            if value_cells and all(_is_zero_or_blank_cell(c) for c in value_cells):
                errors.append(f"[{spec.card_id}] comparison_table 的 rows 数值/对照列全为空白或 0，已拦截。")
            elif not value_cells and all(_is_zero_or_blank_cell(c) for c in non_blank_cells):
                errors.append(f"[{spec.card_id}] comparison_table 的 rows 全为空白或 0，已拦截。")
            return errors

        if has_rows and not has_series:
            errors.append(f"[{spec.card_id}] comparison_table 的 rows 全为空白内容，已拦截。")
            return errors

        # Validate comparison_table series fallback
        numeric_vals: list[float] = []
        text_vals: list[str] = []
        for idx, pt in enumerate(spec.series):
            if not isinstance(pt, dict):
                errors.append(f"[{spec.card_id}] series[{idx}] 不是对象 dict。")
                continue
            if ("labels" in pt or "values" in pt) and "value" not in pt:
                errors.append(
                    f"[{spec.card_id}] series[{idx}] 使用了非法嵌套格式（含 labels/values），"
                    '必须改用扁平点结构 {"label": "...", "value": 123.4, "unit": "..."}。'
                )
                continue
            lbl = str(pt.get("label") or "").strip()
            if not lbl:
                errors.append(f"[{spec.card_id}] series[{idx}] 缺少非空 label。")
            raw_val = pt.get("value")
            if raw_val is None or isinstance(raw_val, bool):
                errors.append(f"[{spec.card_id}] series[{idx}] 缺少数值或文本 value。")
                continue
            try:
                fv = float(raw_val)
                if not _math.isfinite(fv):
                    errors.append(f"[{spec.card_id}] series[{idx}].value={raw_val!r} 无法解析为有限数值。")
                else:
                    numeric_vals.append(fv)
            except (TypeError, ValueError):
                s_val = str(raw_val).strip()
                if not s_val:
                    errors.append(f"[{spec.card_id}] series[{idx}] 的 value 为空白。")
                else:
                    text_vals.append(s_val)

        if numeric_vals and not text_vals and all(v == 0.0 for v in numeric_vals):
            errors.append(f"[{spec.card_id}] comparison_table 的 series 所有数据点均为 0（全零空表），已拦截。")
        elif not numeric_vals and not text_vals and not errors:
            errors.append(f"[{spec.card_id}] comparison_table 的 series 无有效数据点，已拦截。")
        return errors

    if spec.card_type not in ("bar_chart", "line_chart"):
        return errors

    series = spec.series
    if not isinstance(series, list) or not series:
        errors.append(f"[{spec.card_id}] {spec.card_type} 的 series 为空，必须提供扁平数据点列表。")
        return errors
    if spec.card_type == "line_chart" and len(series) < 2:
        errors.append(f"[{spec.card_id}] line_chart 至少需要 2 个数据点（当前仅 {len(series)} 个）。")

    vals: list[float] = []
    for idx, pt in enumerate(series):
        if not isinstance(pt, dict):
            errors.append(f"[{spec.card_id}] series[{idx}] 不是对象 dict。")
            continue
        if ("labels" in pt or "values" in pt) and "value" not in pt:
            errors.append(
                f"[{spec.card_id}] series[{idx}] 使用了非法嵌套格式（含 labels/values），"
                '必须改用扁平点结构 {"label": "...", "value": 123.4, "unit": "..."}。'
            )
            continue
        lbl = str(pt.get("label") or "").strip()
        if not lbl:
            errors.append(f"[{spec.card_id}] series[{idx}] 缺少非空 label。")
        raw_val = pt.get("value")
        if raw_val is None or isinstance(raw_val, bool):
            errors.append(f"[{spec.card_id}] series[{idx}] 缺少数值 value（严禁静默回退为 0.0）。")
            continue
        try:
            fv = float(raw_val)
            if not _math.isfinite(fv):
                raise ValueError("non-finite")
            vals.append(fv)
        except (TypeError, ValueError):
            errors.append(f"[{spec.card_id}] series[{idx}].value={raw_val!r} 无法解析为有限数值。")

    if vals and all(v == 0.0 for v in vals):
        errors.append(f"[{spec.card_id}] 所有数据点均为 0（全零空图），已拦截。")
    elif spec.card_type == "line_chart" and len(vals) >= 2 and max(vals) == min(vals):
        errors.append(f"[{spec.card_id}] 折线图所有数据点完全相等（{vals[0]:g}），零跨度空轴已拦截。")

    return errors


def build_data_card_html(
    spec: VisualDataCardSpec,
    *,
    profile: Optional[ShowProfile] = None,
    strict: bool = True,
) -> str:
    """Build a crisp 1320x660 editorial print-style infographic card (Economist/Caixin aesthetic)."""
    if strict:
        errs = validate_visual_card_spec(spec)
        if errs:
            raise ValueError("VisualDataCardSpec 校验失败：" + "；".join(errs))
    tok = _theme_tokens(profile or DEEP_DIVE_PROFILE)
    kicker = {
        "bar_chart": "数据核查 · 指标对照",
        "line_chart": "数据核查 · 走势演化",
        "comparison_table": "结构对照 · 公开文本梳理",
    }.get(spec.card_type, "数据核查")

    if spec.card_type == "bar_chart":
        body_inner = _render_bar_chart_svg(spec.series, tok)
    elif spec.card_type == "line_chart":
        ref_line = getattr(spec, "reference_line", None)
        if ref_line is None and isinstance(getattr(spec, "model_extra", None), dict):
            ref_line = spec.model_extra.get("reference_line")
        body_inner = _render_line_chart_svg(
            spec.series,
            tok,
            subtitle=spec.subtitle or "",
            reference_line=ref_line,
        )
    else:
        body_inner = _render_table_html(spec)

    sub_html = f'<div class="sub">{html.escape(spec.subtitle)}</div>' if spec.subtitle else ""
    note_txt = (getattr(spec, "note", "") or "").strip()
    note_html = f'<div class="card-note">{html.escape(note_txt)}</div>' if note_txt else ""
    return f"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8" />
<style>
  * {{ box-sizing: border-box; margin: 0; padding: 0; }}
  body {{
    width: 1320px;
    height: 660px;
    background: {tok["bg"]};
    color: {tok["text"]};
    font-family: "Microsoft YaHei", "PingFang SC", "Noto Sans CJK SC", sans-serif;
    font-variant-numeric: tabular-nums;
    padding: 36px 62px 28px 62px;
    display: flex;
    flex-direction: column;
    justify-content: space-between;
  }}
  .top-rule {{
    position: relative;
    border-top: 1.5px solid {tok["rule"]};
    padding-top: 18px;
  }}
  .red-tag {{
    position: absolute;
    top: -1.5px;
    left: 0;
    width: 58px;
    height: 7px;
    background: {tok["tag_red"]};
  }}
  .hdr-row {{
    display: flex;
    align-items: baseline;
    justify-content: space-between;
    gap: 24px;
  }}
  .title {{
    font-size: 34px;
    font-weight: 800;
    color: {tok["title"]};
    letter-spacing: -0.02em;
    line-height: 1.2;
  }}
  .kicker {{
    font-size: 16px;
    font-weight: 600;
    color: {tok["tag_red"]};
    letter-spacing: 0.04em;
    white-space: nowrap;
  }}
  .sub {{
    margin-top: 8px;
    font-size: 18px;
    color: {tok["sub"]};
    line-height: 1.35;
  }}
  .viz {{
    flex: 1;
    display: flex;
    align-items: center;
    justify-content: center;
    padding: 8px 0;
  }}
  .booktabs {{
    width: 100%;
    border-collapse: collapse;
    font-size: 21px;
    border-top: 2.5px solid {tok["rule_strong"]};
    border-bottom: 2px solid {tok["rule_strong"]};
  }}
  .booktabs th {{
    text-align: left;
    padding: 15px 18px;
    font-size: 19px;
    font-weight: 800;
    color: {tok["title"]};
    border-bottom: 1.5px solid {tok["rule_strong"]};
  }}
  .booktabs td {{
    padding: 18px 18px;
    border-bottom: 1px solid {tok["grid"]};
    color: {tok["text"]};
    line-height: 1.45;
    vertical-align: top;
  }}
  .booktabs tbody tr:last-child td {{
    border-bottom: none;
  }}
  .booktabs td.lead-col {{
    font-weight: 700;
    color: {tok["title"]};
    width: 22%;
  }}
  .booktabs.series-table td.lead-col {{
    width: 56%;
  }}
  .booktabs th.val-col,
  .booktabs td.val-col {{
    text-align: right;
    font-variant-numeric: tabular-nums;
    white-space: nowrap;
  }}
  .booktabs td.val-col {{
    font-weight: 700;
    color: {tok["title"]};
  }}
  .booktabs tbody tr.row-highlight td {{
    background: {tok["series_dashed_fill"]};
  }}
  .booktabs tbody tr.row-highlight td.lead-col {{
    border-left: 4px solid {tok["series_lead"]};
    padding-left: 14px;
    color: {tok["series_lead"]};
  }}
  .booktabs tbody tr.row-highlight td.val-col {{
    color: {tok["series_lead"]};
    font-weight: 800;
  }}
  .booktabs tbody tr.row-muted td {{
    color: {tok["sub"]};
  }}
  .card-note {{
    font-size: 14px;
    color: {tok["sub"]};
    line-height: 1.35;
    padding: 4px 0 8px 0;
  }}
  .footer-bar {{
    border-top: 1px solid {tok["rule"]};
    padding-top: 12px;
    display: flex;
    align-items: center;
    justify-content: space-between;
    font-size: 16px;
    color: {tok["footer"]};
  }}
  .brand-mark {{
    font-weight: 700;
    letter-spacing: 0.08em;
    color: {tok["sub"]};
  }}
</style>
</head>
<body>
  <div class="top-rule">
    <div class="red-tag"></div>
    <div class="hdr-row">
      <div class="title">{html.escape(spec.title)}</div>
      <div class="kicker">{kicker}</div>
    </div>
    {sub_html}
  </div>
  <div class="viz">{body_inner}</div>
  {note_html}
  <div class="footer-bar">
    <span class="brand-mark">CITELINE DATA</span>
    <span>{html.escape(spec.source_attribution)}</span>
  </div>
</body>
</html>"""


def _render_pillow_fallback(spec: VisualDataCardSpec, png_path: Path, profile: Optional[ShowProfile]) -> Path:
    tok = _theme_tokens(profile or DEEP_DIVE_PROFILE)
    img = Image.new("RGB", (1320, 660), tok["bg"])
    draw = ImageDraw.Draw(img)
    draw.line((62, 36, 1258, 36), fill=tok["rule"], width=2)
    draw.rectangle((62, 36, 120, 43), fill=tok["tag_red"])
    draw.text((62, 58), spec.title[:36], fill=tok["title"])
    draw.line((62, 608, 1258, 608), fill=tok["rule"], width=1)
    draw.text((62, 620), spec.source_attribution[:60], fill=tok["footer"])
    png_path.parent.mkdir(parents=True, exist_ok=True)
    img.save(png_path, format="PNG")
    return png_path


def _target_png_size_for_theme(profile: Optional[ShowProfile]) -> tuple[int, int]:
    """Match the 1080p Canvas display slot so cards stay sharp without 2x base64 bloat."""
    is_night = (profile.visual_theme if profile else "deep_dive_night") == "deep_dive_night"
    return (1660, 830) if is_night else (1320, 660)


def render_data_card_png(
    spec: VisualDataCardSpec,
    png_path: Path,
    *,
    profile: Optional[ShowProfile] = None,
    card_page: Optional[Any] = None,
    strict: bool = True,
) -> Path:
    """Render a VisualDataCardSpec PNG using Playwright card_page (downsampled to theme display size) or Pillow fallback."""
    import io

    if strict:
        errs = validate_visual_card_spec(spec)
        if errs:
            raise ValueError("VisualDataCardSpec 校验失败：" + "；".join(errs))

    png_path.parent.mkdir(parents=True, exist_ok=True)
    if card_page is not None:
        html_str = build_data_card_html(spec, profile=profile)
        card_page.set_content(html_str, wait_until="load")
        raw = card_page.screenshot(type="png")
        tgt_size = _target_png_size_for_theme(profile)
        with Image.open(io.BytesIO(raw)) as im:
            im_rgb = im.convert("RGB")
            if im_rgb.size != tgt_size:
                im_rgb = im_rgb.resize(tgt_size, Image.Resampling.LANCZOS)
            im_rgb.save(png_path, format="PNG")
    else:
        _render_pillow_fallback(spec, png_path, profile)
    sidecar = png_path.with_suffix(".png.sha1")
    sidecar.write_text(compute_visual_card_spec_hash(spec, profile=profile), encoding="utf-8")
    return png_path
