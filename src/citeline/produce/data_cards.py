"""Stage C-2: Deterministic 1320x660 data chart & comparison table evidence cards for deep_dive/reference."""

from __future__ import annotations

import html
from pathlib import Path
from typing import Any, Optional

from PIL import Image, ImageDraw

from citeline.produce.profiles import DEEP_DIVE_PROFILE, ShowProfile
from citeline.schema.models import VisualDataCardSpec


def make_visual_card_asset_key(card_id: str) -> str:
    """Stable asset key for a rendered VisualDataCardSpec PNG."""
    return f"vcard_{card_id}"


def _theme_tokens(profile: Optional[ShowProfile]) -> dict[str, str]:
    is_night = (profile.visual_theme if profile else "deep_dive_night") == "deep_dive_night"
    accent = profile.palette.accent_color if profile else "#e68a3e"
    if is_night:
        return {
            "bg": "#0f172a",
            "panel": "#162238",
            "border": "#2b3e5d",
            "title": "#f8fafc",
            "sub": "#94a3b8",
            "text": "#e2e8f0",
            "grid": "rgba(148, 163, 184, 0.18)",
            "accent": accent,
            "accent2": "#38bdf8",
            "row_alt": "rgba(30, 41, 59, 0.72)",
            "hdr_bg": "#1e3a5f",
            "footer": "#94a3b8",
            "badge_bg": "rgba(230, 138, 62, 0.18)",
            "badge_fg": "#fbbf24",
        }
    return {
        "bg": "#f8f5ef",
        "panel": "#ffffff",
        "border": "#dcd1c1",
        "title": "#1f2937",
        "sub": "#6b7280",
        "text": "#1f2937",
        "grid": "rgba(107, 114, 128, 0.18)",
        "accent": "#b91c1c",
        "accent2": accent,
        "row_alt": "#f3efe8",
        "hdr_bg": "#efe8dc",
        "footer": "#6b7280",
        "badge_bg": "rgba(185, 28, 28, 0.10)",
        "badge_fg": "#b91c1c",
    }


def _render_bar_chart_svg(series: list[dict[str, Any]], tok: dict[str, str]) -> str:
    w, h = 1180, 410
    pad_l, pad_r, pad_t, pad_b = 80, 40, 40, 86
    plot_w = w - pad_l - pad_r
    plot_h = h - pad_t - pad_b

    vals = [float(pt.get("value", 0.0)) for pt in series]
    min_v = min(0.0, min(vals))
    max_v = max(vals)
    if max_v <= min_v:
        max_v = min_v + 1.0
    span = max_v - min_v

    def _y(v: float) -> float:
        return pad_t + plot_h * (1.0 - (v - min_v) / span)

    zero_y = _y(0.0)
    parts: list[str] = [f'<svg viewBox="0 0 {w} {h}" width="{w}" height="{h}" xmlns="http://www.w3.org/2000/svg">']
    # Horizontal gridlines (4 steps)
    for step in range(5):
        gv = min_v + span * (step / 4.0)
        gy = _y(gv)
        parts.append(f'<line x1="{pad_l}" y1="{gy:.1f}" x2="{w - pad_r}" y2="{gy:.1f}" stroke="{tok["grid"]}" stroke-width="1.5"/>')
        parts.append(
            f'<text x="{pad_l - 12}" y="{gy + 5:.1f}" text-anchor="end" fill="{tok["sub"]}" font-size="16">{gv:g}</text>'
        )

    n = max(1, len(series))
    slot = plot_w / n
    bar_w = min(96.0, slot * 0.56)
    for idx, pt in enumerate(series):
        v = float(pt.get("value", 0.0))
        unit = html.escape(str(pt.get("unit") or ""))
        lbl = html.escape(str(pt.get("label") or ""))
        cx = pad_l + slot * (idx + 0.5)
        bx = cx - bar_w / 2.0
        yv = _y(v)
        by = min(yv, zero_y)
        bh = max(4.0, abs(zero_y - yv))
        fill = "#f87171" if v < 0 else (tok["accent"] if idx == 0 else tok["accent2"])
        parts.append(f'<rect x="{bx:.1f}" y="{by:.1f}" width="{bar_w:.1f}" height="{bh:.1f}" rx="8" fill="{fill}"/>')
        val_y = by - 10 if v >= 0 else by + bh + 24
        parts.append(
            f'<text x="{cx:.1f}" y="{val_y:.1f}" text-anchor="middle" fill="{tok["title"]}" font-size="20" font-weight="700">{v:g}{unit}</text>'
        )
        parts.append(
            f'<text x="{cx:.1f}" y="{h - 14}" text-anchor="middle" fill="{tok["text"]}" font-size="18">{lbl}</text>'
        )

    parts.append("</svg>")
    return "\n".join(parts)


def _render_line_chart_svg(series: list[dict[str, Any]], tok: dict[str, str]) -> str:
    w, h = 1180, 410
    pad_l, pad_r, pad_t, pad_b = 80, 64, 48, 72
    inner_pad_x = 68
    plot_w = w - pad_l - pad_r - inner_pad_x * 2
    plot_h = h - pad_t - pad_b

    vals = [float(pt.get("value", 0.0)) for pt in series]
    min_v = min(vals)
    max_v = max(vals)
    if max_v <= min_v:
        max_v = min_v + 1.0
    margin = (max_v - min_v) * 0.18
    lo, hi = min_v - margin, max_v + margin
    span = max(1e-6, hi - lo)

    def _y(v: float) -> float:
        return pad_t + plot_h * (1.0 - (v - lo) / span)

    parts: list[str] = [f'<svg viewBox="0 0 {w} {h}" width="{w}" height="{h}" xmlns="http://www.w3.org/2000/svg">']
    for step in range(5):
        gv = lo + span * (step / 4.0)
        gy = _y(gv)
        parts.append(f'<line x1="{pad_l}" y1="{gy:.1f}" x2="{w - pad_r}" y2="{gy:.1f}" stroke="{tok["grid"]}" stroke-width="1.5"/>')
        parts.append(
            f'<text x="{pad_l - 12}" y="{gy + 5:.1f}" text-anchor="end" fill="{tok["sub"]}" font-size="16">{gv:.1f}</text>'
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

    poly_pts = " ".join(f"{x:.1f},{y:.1f}" for x, y, _ in coords)
    parts.append(
        f'<polyline fill="none" stroke="{tok["accent2"]}" stroke-width="5" stroke-linecap="round" stroke-linejoin="round" points="{poly_pts}"/>'
    )
    for cx, cy, pt in coords:
        v = float(pt.get("value", 0.0))
        unit = html.escape(str(pt.get("unit") or ""))
        lbl = html.escape(str(pt.get("label") or ""))
        parts.append(f'<circle cx="{cx:.1f}" cy="{cy:.1f}" r="8" fill="{tok["accent"]}" stroke="{tok["panel"]}" stroke-width="3"/>')
        parts.append(
            f'<text x="{cx:.1f}" y="{cy - 16:.1f}" text-anchor="middle" fill="{tok["title"]}" font-size="20" font-weight="700">{v:g}{unit}</text>'
        )
        parts.append(
            f'<text x="{cx:.1f}" y="{h - 24}" text-anchor="middle" fill="{tok["text"]}" font-size="18">{lbl}</text>'
        )
    parts.append("</svg>")
    return "\n".join(parts)


def _render_table_html(spec: VisualDataCardSpec, tok: dict[str, str]) -> str:
    th_cells = "".join(f"<th>{html.escape(col)}</th>" for col in spec.columns)
    row_blocks: list[str] = []
    for idx, row in enumerate(spec.rows):
        cls = ' class="alt"' if idx % 2 == 1 else ""
        tds = "".join(f"<td>{html.escape(cell)}</td>" for cell in row)
        row_blocks.append(f"<tr{cls}>{tds}</tr>")
    return f"""
    <table class="cmp-table">
      <thead><tr>{th_cells}</tr></thead>
      <tbody>{''.join(row_blocks)}</tbody>
    </table>
    """


def build_data_card_html(
    spec: VisualDataCardSpec,
    *,
    profile: Optional[ShowProfile] = None,
) -> str:
    """Build a crisp 1320x660 HTML+SVG visual data card styled by ShowProfile theme & palette."""
    tok = _theme_tokens(profile or DEEP_DIVE_PROFILE)
    type_badge = {
        "bar_chart": "数据对比",
        "line_chart": "趋势演化",
        "comparison_table": "结构对照表",
    }.get(spec.card_type, "数据核查")

    if spec.card_type == "bar_chart":
        body_inner = _render_bar_chart_svg(spec.series, tok)
    elif spec.card_type == "line_chart":
        body_inner = _render_line_chart_svg(spec.series, tok)
    else:
        body_inner = _render_table_html(spec, tok)

    sub_html = f'<div class="sub">{html.escape(spec.subtitle)}</div>' if spec.subtitle else ""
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
    padding: 28px 34px;
    display: flex;
    flex-direction: column;
  }}
  .card {{
    flex: 1;
    background: {tok["panel"]};
    border: 2px solid {tok["border"]};
    border-radius: 18px;
    padding: 28px 36px 20px 36px;
    display: flex;
    flex-direction: column;
    justify-content: space-between;
  }}
  .hdr {{
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 16px;
    margin-bottom: 12px;
  }}
  .title-wrap {{ flex: 1; }}
  .title {{
    font-size: 32px;
    font-weight: 800;
    color: {tok["title"]};
    letter-spacing: 0.5px;
    line-height: 1.25;
  }}
  .sub {{
    margin-top: 6px;
    font-size: 18px;
    color: {tok["sub"]};
  }}
  .badge {{
    padding: 8px 18px;
    border-radius: 999px;
    background: {tok["badge_bg"]};
    color: {tok["badge_fg"]};
    font-size: 18px;
    font-weight: 700;
    white-space: nowrap;
  }}
  .viz {{
    flex: 1;
    display: flex;
    align-items: center;
    justify-content: center;
    overflow: hidden;
  }}
  .cmp-table {{
    width: 100%;
    border-collapse: collapse;
    font-size: 22px;
  }}
  .cmp-table th {{
    background: {tok["hdr_bg"]};
    color: {tok["title"]};
    text-align: left;
    padding: 16px 20px;
    font-weight: 800;
    border-bottom: 2px solid {tok["border"]};
  }}
  .cmp-table td {{
    padding: 16px 20px;
    border-bottom: 1px solid {tok["grid"]};
    color: {tok["text"]};
    line-height: 1.4;
  }}
  .cmp-table tr.alt td {{
    background: {tok["row_alt"]};
  }}
  .footer {{
    margin-top: 10px;
    text-align: right;
    font-size: 17px;
    color: {tok["footer"]};
    letter-spacing: 0.3px;
  }}
</style>
</head>
<body>
  <div class="card">
    <div class="hdr">
      <div class="title-wrap">
        <div class="title">{html.escape(spec.title)}</div>
        {sub_html}
      </div>
      <div class="badge">{type_badge}</div>
    </div>
    <div class="viz">{body_inner}</div>
    <div class="footer">{html.escape(spec.source_attribution)}</div>
  </div>
</body>
</html>"""


def _render_pillow_fallback(spec: VisualDataCardSpec, png_path: Path, profile: Optional[ShowProfile]) -> Path:
    tok = _theme_tokens(profile or DEEP_DIVE_PROFILE)
    img = Image.new("RGB", (1320, 660), tok["bg"])
    draw = ImageDraw.Draw(img)
    draw.rounded_rectangle((28, 28, 1292, 632), radius=18, fill=tok["panel"], outline=tok["border"], width=2)
    draw.text((64, 56), spec.title[:36], fill=tok["title"])
    draw.text((64, 592), spec.source_attribution[:60], fill=tok["footer"])
    png_path.parent.mkdir(parents=True, exist_ok=True)
    img.save(png_path, format="PNG")
    return png_path


def render_data_card_png(
    spec: VisualDataCardSpec,
    png_path: Path,
    *,
    profile: Optional[ShowProfile] = None,
    card_page: Optional[Any] = None,
) -> Path:
    """Render a VisualDataCardSpec into a 1320x660 PNG using Playwright card_page (or Pillow fallback)."""
    png_path.parent.mkdir(parents=True, exist_ok=True)
    if card_page is not None:
        html_str = build_data_card_html(spec, profile=profile)
        card_page.set_content(html_str, wait_until="load")
        card_page.screenshot(path=str(png_path))
        return png_path
    return _render_pillow_fallback(spec, png_path, profile)
