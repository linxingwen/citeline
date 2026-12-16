"""Local HyperFrames (Apache 2.0) HTML/CSS/SVG motion data cards with static PNG fallback.

Renders print-grade Economist/Caixin/Vox-style animated data cards (3-5s MP4 clips)
via `npx --yes hyperframes render` without introducing React or replacing Citeline's
Python + h264_nvenc primary renderer. Automatically falls back to static PNG via
`data_cards.render_visual_data_card` when Node/HyperFrames is unavailable or disabled.
"""
from __future__ import annotations

import hashlib
import html
import json
import shutil
import subprocess
from pathlib import Path
from typing import Any, Optional

from citeline.produce.data_cards import (
    _theme_tokens,
    make_visual_card_asset_key,
    render_data_card_png,
)
from citeline.produce.profiles import DEEP_DIVE_PROFILE, ShowProfile
from citeline.schema.models import VisualDataCardSpec


def build_motion_card_html(
    spec: VisualDataCardSpec,
    *,
    profile: Optional[ShowProfile] = None,
    width: int = 1560,
    height: int = 796,
    duration_sec: float = 3.5,
) -> str:
    """Build a self-contained deterministic HTML/CSS/SVG animated data card for HyperFrames."""
    tok = _theme_tokens(profile)
    title_esc = html.escape(spec.title or "数据对照")
    sub_esc = html.escape(spec.subtitle or "")
    src_esc = html.escape(spec.source_attribution or "公开统计数据")
    card_type = spec.card_type

    body_html = ""
    if card_type == "bar_chart" and spec.series:
        vals = [float(pt.get("value", 0.0)) for pt in spec.series]
        max_v = max(max(vals), 1e-6)
        rows_html: list[str] = []
        for idx, pt in enumerate(spec.series[:8]):
            lbl = html.escape(str(pt.get("label") or ""))
            v = float(pt.get("value", 0.0))
            unit = html.escape(str(pt.get("unit") or ""))
            pct = max(4.0, min(100.0, (abs(v) / max_v) * 100.0))
            fill = tok["series_neg"] if v < 0 else (tok["series_lead"] if idx == 0 else tok["series_primary"])
            delay = round(0.18 + idx * 0.14, 2)
            rows_html.append(
                f"""
                <div class="bar-row" style="animation-delay:{delay}s">
                  <div class="bar-label">{lbl}</div>
                  <div class="bar-track">
                    <div class="bar-fill" style="--target-w:{pct:.1f}%; background:{fill}; animation-delay:{delay}s"></div>
                  </div>
                  <div class="bar-val">{v:g}{unit}</div>
                </div>
                """
            )
        body_html = f'<div class="bar-list">{"".join(rows_html)}</div>'
    elif card_type == "comparison_table" and spec.columns and spec.rows:
        ths = "".join(f"<th>{html.escape(str(h))}</th>" for h in spec.columns)
        trs = []
        for r_idx, row in enumerate(spec.rows[:8]):
            tds = "".join(f"<td>{html.escape(str(c))}</td>" for c in row)
            trs.append(f'<tr style="animation-delay:{round(0.15 + r_idx * 0.12, 2)}s">{tds}</tr>')
        body_html = f'<table class="booktabs"><thead><tr>{ths}</tr></thead><tbody>{"".join(trs)}</tbody></table>'
    else:
        # Line chart / generic trend SVG with animated stroke-dashoffset reveal
        pts = spec.series[:12] if spec.series else [{"label": "基期", "value": 1.0}]
        vals = [float(p.get("value", 0.0)) for p in pts]
        lo, hi = min(vals), max(vals)
        if hi <= lo:
            hi = lo + 1.0
        svg_w, svg_h = width - 160, height - 300
        pad_x, pad_y = 64, 42
        coords: list[tuple[float, float, str, str]] = []
        n = max(1, len(pts))
        for i, p in enumerate(pts):
            x = pad_x + (svg_w - 2 * pad_x) * (i / max(1, n - 1))
            y = pad_y + (svg_h - 2 * pad_y) * (1.0 - (float(p.get("value", 0.0)) - lo) / (hi - lo))
            unit = html.escape(str(p.get("unit") or ""))
            coords.append((x, y, html.escape(str(p.get("label") or "")), f"{float(p.get('value', 0.0)):g}{unit}"))
        poly = " ".join(f"{x:.1f},{y:.1f}" for x, y, _, _ in coords)
        dots = "".join(
            f'<circle cx="{x:.1f}" cy="{y:.1f}" r="6" fill="{tok["series_lead"]}" class="pt" style="animation-delay:{round(0.35 + i * 0.12, 2)}s"/>'
            f'<text x="{x:.1f}" y="{y - 16:.1f}" text-anchor="middle" fill="{tok["title"]}" font-size="22" font-weight="700" class="pt" style="animation-delay:{round(0.35 + i * 0.12, 2)}s">{val_s}</text>'
            f'<text x="{x:.1f}" y="{svg_h - 6:.1f}" text-anchor="middle" fill="{tok["text"]}" font-size="20">{lbl_s}</text>'
            for i, (x, y, lbl_s, val_s) in enumerate(coords)
        )
        body_html = (
            f'<svg viewBox="0 0 {svg_w} {svg_h}" width="{svg_w}" height="{svg_h}" class="line-svg">'
            f'<line x1="{pad_x}" y1="{svg_h - pad_y}" x2="{svg_w - pad_x}" y2="{svg_h - pad_y}" stroke="{tok["zero"]}" stroke-width="2"/>'
            f'<polyline points="{poly}" fill="none" stroke="{tok["series_lead"]}" stroke-width="5" class="line-draw"/>'
            f"{dots}</svg>"
        )

    return f"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8" />
<title>{title_esc}</title>
<style>
  * {{ box-sizing: border-box; margin: 0; padding: 0; }}
  html, body {{
    width: {width}px; height: {height}px; overflow: hidden;
    background: {tok["bg"]}; color: {tok["text"]};
    font-family: "Microsoft YaHei", "PingFang SC", "Noto Sans CJK SC", sans-serif;
  }}
  .frame {{
    width: {width}px; height: {height}px; padding: 48px 64px 36px;
    display: flex; flex-direction: column; justify-content: space-between;
  }}
  .header {{ border-top: 4px solid {tok["tag_red"]}; padding-top: 18px; }}
  .title {{ font-size: 40px; font-weight: 800; color: {tok["title"]}; letter-spacing: 0.5px; }}
  .sub {{ font-size: 22px; color: {tok["sub"]}; margin-top: 8px; }}
  .stage {{ flex: 1; display: flex; align-items: center; justify-content: center; padding: 20px 0; }}
  .footer {{
    border-top: 1.5px solid {tok["rule"]}; padding-top: 14px;
    display: flex; justify-content: space-between; font-size: 20px; color: {tok["footer"]};
  }}
  .bar-list {{ width: 100%; display: flex; flex-direction: column; gap: 22px; }}
  .bar-row {{
    display: grid; grid-template-columns: 240px 1fr 160px; align-items: center; gap: 20px;
    opacity: 0; animation: fadeIn 0.45s cubic-bezier(0.22, 1, 0.36, 1) forwards;
  }}
  .bar-label {{ font-size: 25px; font-weight: 700; color: {tok["text"]}; text-align: right; }}
  .bar-track {{ height: 40px; background: {tok["grid"]}; position: relative; overflow: hidden; }}
  .bar-fill {{
    height: 100%; width: 0%;
    animation: growBar 0.85s cubic-bezier(0.22, 1, 0.36, 1) forwards;
  }}
  .bar-val {{ font-size: 26px; font-weight: 800; color: {tok["title"]}; font-variant-numeric: tabular-nums; }}
  .booktabs {{ width: 100%; border-collapse: collapse; font-size: 24px; }}
  .booktabs thead th {{
    text-align: left; padding: 14px 18px; border-top: 3px solid {tok["rule_strong"]};
    border-bottom: 2px solid {tok["rule_strong"]}; color: {tok["title"]}; font-weight: 800;
  }}
  .booktabs tbody tr {{
    border-bottom: 1px solid {tok["rule"]};
    opacity: 0; animation: fadeIn 0.4s ease-out forwards;
  }}
  .booktabs tbody td {{ padding: 16px 18px; font-variant-numeric: tabular-nums; }}
  .line-draw {{
    stroke-dasharray: 2600; stroke-dashoffset: 2600;
    animation: drawLine 1.4s cubic-bezier(0.22, 1, 0.36, 1) 0.15s forwards;
  }}
  .pt {{ opacity: 0; animation: fadeIn 0.35s ease-out forwards; }}
  @keyframes growBar {{ from {{ width: 0%; }} to {{ width: var(--target-w); }} }}
  @keyframes fadeIn {{ from {{ opacity: 0; transform: translateY(8px); }} to {{ opacity: 1; transform: translateY(0); }} }}
  @keyframes drawLine {{ to {{ stroke-dashoffset: 0; }} }}
</style>
</head>
<body>
  <div id="root" data-composition-id="citeline_card" data-duration="{duration_sec:.2f}" data-width="{width}" data-height="{height}" data-fps="30" class="frame">
    <div class="header">
      <div class="title">{title_esc}</div>
      {f'<div class="sub">{sub_esc}</div>' if sub_esc else ''}
    </div>
    <div class="stage">{body_html}</div>
    <div class="footer">
      <span>CITELINE · 报刊级实证数据卡</span>
      <span>信源：{src_esc}</span>
    </div>
  </div>
</body>
</html>
"""


def _motion_cache_key(
    spec: VisualDataCardSpec,
    *,
    theme: str,
    width: int,
    height: int,
    duration_sec: float,
) -> str:
    payload = {
        "spec": spec.model_dump(mode="json"),
        "theme": theme,
        "width": width,
        "height": height,
        "duration_sec": round(duration_sec, 2),
    }
    raw = json.dumps(payload, ensure_ascii=False, sort_keys=True).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()[:16]


def _render_html_motion_with_playwright(
    html_file: Path,
    mp4_path: Path,
    *,
    width: int = 1560,
    height: int = 796,
    duration_sec: float = 3.5,
    fps: int = 30,
) -> tuple[bool, str]:
    """Deterministic offline HTML/CSS/SVG motion renderer via Playwright Web Animations API + FFmpeg.

    Steps `document.getAnimations()` frame-by-frame so CSS/SVG transitions are 100% frame-accurate,
    offline, and immune to npm proxy issues.
    """
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        return False, "playwright_not_installed"

    total_frames = max(15, int(round(duration_sec * fps)))
    log_path = mp4_path.with_suffix(".ffmpeg.log")
    mp4_path.parent.mkdir(parents=True, exist_ok=True)
    url = html_file.resolve().as_uri()

    cmd = [
        "ffmpeg",
        "-y",
        "-hide_banner",
        "-f",
        "image2pipe",
        "-vcodec",
        "png",
        "-r",
        str(fps),
        "-i",
        "pipe:0",
        "-c:v",
        "libx264",
        "-preset",
        "veryfast",
        "-crf",
        "18",
        "-pix_fmt",
        "yuv420p",
        str(mp4_path),
    ]

    try:
        with sync_playwright() as p:
            browser = None
            for launch_kwargs in (
                {"headless": True, "channel": "msedge"},
                {"headless": True, "channel": "chrome"},
                {"headless": True},
            ):
                try:
                    browser = p.chromium.launch(**launch_kwargs)
                    break
                except Exception:
                    continue
            if browser is None:
                return False, "playwright_no_browser_channel"
            page = browser.new_page(viewport={"width": width, "height": height}, device_scale_factor=1)
            page.goto(url, wait_until="load")
            # Pause all CSS/SVG animations at t=0 so we control the exact clock
            page.evaluate(
                "() => { for (const a of document.getAnimations({subtree: true})) { a.pause(); a.currentTime = 0; } }"
            )
            with log_path.open("w", encoding="utf-8") as logf:
                proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=logf)
                assert proc.stdin is not None
                try:
                    for f_idx in range(total_frames):
                        t_ms = (f_idx / fps) * 1000.0
                        page.evaluate(
                            "(ms) => { for (const a of document.getAnimations({subtree: true})) { a.currentTime = ms; } }",
                            t_ms,
                        )
                        png_bytes = page.screenshot(type="png")
                        proc.stdin.write(png_bytes)
                finally:
                    proc.stdin.close()
                ret = proc.wait(timeout=60)
            browser.close()
        if ret == 0 and mp4_path.is_file() and mp4_path.stat().st_size > 2048:
            return True, ""
        return False, f"playwright_ffmpeg_exit_{ret}"
    except Exception as exc:
        return False, f"playwright_motion_error: {exc}"


def render_motion_data_card(
    spec: VisualDataCardSpec,
    out_dir: Path,
    *,
    profile: Optional[ShowProfile] = None,
    width: int = 1560,
    height: int = 796,
    duration_sec: float = 3.5,
    enable_motion: bool = True,
    timeout_sec: int = 90,
) -> dict[str, Any]:
    """Render an animated MP4 data card (HyperFrames CLI -> offline Playwright Web Animations -> static PNG)."""
    prof = profile or DEEP_DIVE_PROFILE
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    asset_key = make_visual_card_asset_key(spec.card_id)
    cache_id = _motion_cache_key(spec, theme=prof.visual_theme, width=width, height=height, duration_sec=duration_sec)
    mp4_path = out_dir / f"{asset_key}_{cache_id}.mp4"
    html_dir = out_dir / f"_hf_{asset_key}_{cache_id}"
    html_file = html_dir / "index.html"

    html_src = build_motion_card_html(spec, profile=prof, width=width, height=height, duration_sec=duration_sec)

    if enable_motion and mp4_path.is_file() and mp4_path.stat().st_size > 2048:
        return {
            "path": mp4_path,
            "is_motion": True,
            "engine": "cache",
            "cached": True,
            "html_path": html_file if html_file.is_file() else None,
            "fallback_reason": "",
        }

    fallback_reason = ""
    if enable_motion:
        html_dir.mkdir(parents=True, exist_ok=True)
        html_file.write_text(html_src, encoding="utf-8")

        # 1. Prefer pre-installed local `hyperframes` CLI if present on PATH (zero network latency)
        hf_exe = shutil.which("hyperframes") or shutil.which("hyperframes.cmd")
        if hf_exe is not None:
            try:
                proc = subprocess.run(
                    [hf_exe, "render", str(html_dir), "--output", str(mp4_path)],
                    capture_output=True,
                    text=True,
                    timeout=timeout_sec,
                )
                if proc.returncode == 0 and mp4_path.is_file() and mp4_path.stat().st_size > 2048:
                    return {
                        "path": mp4_path,
                        "is_motion": True,
                        "engine": "hyperframes",
                        "cached": False,
                        "html_path": html_file,
                        "fallback_reason": "",
                    }
                fallback_reason = f"hyperframes_exit_{proc.returncode}"
            except Exception as exc:
                fallback_reason = f"hyperframes_error: {exc}"

        # 2. Deterministic offline Playwright Web Animations API -> FFmpeg MP4 renderer
        ok_pw, pw_err = _render_html_motion_with_playwright(
            html_file,
            mp4_path,
            width=width,
            height=height,
            duration_sec=duration_sec,
        )
        if ok_pw:
            return {
                "path": mp4_path,
                "is_motion": True,
                "engine": "playwright_motion",
                "cached": False,
                "html_path": html_file,
                "fallback_reason": "",
            }
        fallback_reason = pw_err or fallback_reason or "motion_render_failed"
    else:
        fallback_reason = "motion_disabled"

    # 3. Graceful fallback to deterministic static PNG card
    png_path = out_dir / f"{asset_key}.png"
    render_data_card_png(spec, png_path, profile=prof)
    return {
        "path": png_path,
        "is_motion": False,
        "engine": "static_png",
        "cached": False,
        "html_path": html_file if html_file.is_file() else None,
        "fallback_reason": fallback_reason,
    }
