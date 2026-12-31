"""Dual-ratio (16:9 + 4:3) broadcast cover generator for 《引线观察》.

Directly mirrors 《引线简报》's purple marker-brush shell (`citeline.produce.cover`):
- Deep midnight-purple outer canvas (#090616)
- Smooth hand-drawn purple marker-brush frame enclosing the episode's web Nano Banana
  thematic background illustration (`bg_image_path`)
- Tilted chamfered top-left issue sticker (e.g. `引线观察` or `引线观察第N期`)
- Heavy Weight-900 Noto Sans SC poster headlines (vertical gold-amber gradient + crisp white,
  with thick rounded black outline via SVG paint-order)
- Frame-breaking dual-host stickers (Dawei + optional Xiaoxia) anchored at bottom-right
  with crisp white sticker outline
"""
from __future__ import annotations

import html
import json
import logging
from pathlib import Path
from typing import Any, Literal, Optional

from citeline.produce.cover import (
    RATIO_DIMENSIONS,
    _encode_image_data_uri,
    _smooth_marker_frame_paths,
)

AspectRatio = Literal["16:9", "4:3"]
DEFAULT_MAX_HEADLINE_CHARS_PER_LINE = 10

logger = logging.getLogger(__name__)


def validate_commentary_cover_inputs(
    primary_headline: str,
    secondary_headline: str = "",
    *,
    bg_image_path: Optional[Path] = None,
    max_chars_per_line: int = DEFAULT_MAX_HEADLINE_CHARS_PER_LINE,
) -> dict[str, Any]:
    """Validate cover background image and per-line headline length, returning structured warnings."""
    hl1 = (primary_headline or "").strip()
    hl2 = (secondary_headline or "").strip()
    warnings: list[dict[str, Any]] = []

    bg_uri = ""
    if bg_image_path is None or not str(bg_image_path).strip():
        bg_status = "missing"
        warnings.append(
            {
                "code": "missing_bg_image",
                "severity": "warning",
                "field": "bg_image_path",
                "message": "未提供主题底图路径（bg_image_path 为空），禁止纯紫黑空框静默放行，请补充主题底图。",
            }
        )
    else:
        bg_p = Path(bg_image_path)
        if not bg_p.is_file():
            bg_status = "invalid"
            warnings.append(
                {
                    "code": "invalid_bg_image",
                    "severity": "warning",
                    "field": "bg_image_path",
                    "path": str(bg_p),
                    "message": f"主题底图路径无效或文件不存在：{bg_p}",
                }
            )
        else:
            bg_uri = _encode_image_data_uri(bg_p)
            if not bg_uri:
                bg_status = "invalid"
                warnings.append(
                    {
                        "code": "invalid_bg_image",
                        "severity": "warning",
                        "field": "bg_image_path",
                        "path": str(bg_p),
                        "message": f"主题底图无法读取或编码为 data URI：{bg_p}",
                    }
                )
            else:
                bg_status = "ok"

    for line_no, field, text in (
        (1, "primary_headline", hl1),
        (2, "secondary_headline", hl2),
    ):
        if text and len(text) > max_chars_per_line:
            warnings.append(
                {
                    "code": "headline_line_too_long",
                    "severity": "warning",
                    "field": field,
                    "line": line_no,
                    "chars": len(text),
                    "limit": max_chars_per_line,
                    "text": text,
                    "message": (
                        f"封面主字第 {line_no} 行超长（{len(text)} 字 > {max_chars_per_line} 字上限）："
                        f"「{text}」，请精简以保障 16:9/4:3 双安全区清晰可读、不复读标题。"
                    ),
                }
            )

    return {
        "bg_status": bg_status,
        "bg_uri": bg_uri,
        "headline_lengths": {"primary": len(hl1), "secondary": len(hl2)},
        "max_chars_per_line": max_chars_per_line,
        "warnings": warnings,
    }


def build_banana_bg_prompt(
    topic: str,
    visual_metaphor: str,
    *,
    mood: str = "cinematic editorial documentary, moody twilight slate-blue and subtle warm amber rim light",
) -> str:
    """Build a ready-to-paste web Nano Banana prompt for the cover's clean no-text background."""
    return (
        f"16:9 editorial documentary cover background illustration for a serious news commentary episode "
        f"about: {topic.strip()}. Visual scene: {visual_metaphor.strip()}. "
        f"Composition: keep the left 45% of the frame darker, cleaner, and uncluttered with negative space "
        f"for bold headline typography; place the main focal subject in the center-right third. "
        f"Style: {mood}, realistic editorial photography / high-craft matte illustration aesthetic, "
        f"sharp depth of field. STRICTLY NO text, NO Chinese characters, NO letters, NO numbers, "
        f"NO logos, NO watermarks, NO UI elements."
    )


def _compute_cover_text_layout(
    hl1: str,
    hl2: str,
    aspect_ratio: AspectRatio,
) -> dict[str, int]:
    """Compute headline font sizes & coordinates inside a strict safe box clear of the duo sticker."""
    width, height = RATIO_DIMENSIONS[aspect_ratio]
    n1 = len(hl1)
    n2 = len(hl2)
    letter_spacing = 2

    if aspect_ratio == "16:9":
        fx, fy, fw, fh = 104, 102, 1712, 876
        hl1_size = 152 if n1 <= 7 else (138 if n1 == 8 else (124 if n1 <= 10 else 104))
        hl2_size = 140 if n2 <= 7 else (128 if n2 == 8 else (114 if n2 <= 10 else 96))
        tx = 205
        duo_right, duo_bottom, duo_h, duo_max_w = 76, 132, 400, 600
        host_right, host_bottom, host_h = 84, 132, 430
        cohost_right, cohost_bottom, cohost_h = 340, 132, 360
        pill_left, pill_top, pill_font = 48, 80, 56
        stroke1, stroke2 = 24, 22
        # Hard vertical safe ceiling above the bottom-right duo avatar sticker (y >= 548),
        # while bottom=132 keeps the sticker strictly clear of Bilibili's ~12% duration badge.
        safe_bottom = height - duo_bottom - duo_h - 18  # 530 px
        ty1 = 395 if hl2 else 500
        ty2 = min(546, safe_bottom)
    else:
        fx, fy, fw, fh = 84, 82, 1272, 916
        hl1_size = 122 if n1 <= 7 else (110 if n1 == 8 else (98 if n1 <= 10 else 84))
        hl2_size = 112 if n2 <= 7 else (100 if n2 == 8 else (88 if n2 <= 10 else 76))
        tx = 138
        duo_right, duo_bottom, duo_h, duo_max_w = 56, 132, 335, 500
        host_right, host_bottom, host_h = 62, 132, 360
        cohost_right, cohost_bottom, cohost_h = 250, 132, 310
        pill_left, pill_top, pill_font = 36, 68, 48
        stroke1, stroke2 = 20, 18
        # Duo sticker occupies y >= 613 on 4:3; keep default ty2=602 safely above it
        safe_bottom = height - duo_bottom - duo_h - 11  # 602 px
        ty1 = 472 if hl2 else 530
        ty2 = min(602, safe_bottom)

    max_text_w = (fx + fw - 40) - tx

    def _fit_size(n: int, base_size: int, stroke: int) -> int:
        if n <= 0:
            return base_size
        est_w = n * base_size + max(0, n - 1) * letter_spacing + stroke
        if est_w <= max_text_w:
            return base_size
        avail = max(120, max_text_w - stroke - max(0, n - 1) * letter_spacing)
        return max(56, min(base_size, int(avail / n)))

    hl1_size = _fit_size(n1, hl1_size, stroke1)
    hl2_size = _fit_size(n2, hl2_size, stroke2)

    return {
        "fx": fx, "fy": fy, "fw": fw, "fh": fh,
        "hl1_size": hl1_size, "hl2_size": hl2_size,
        "tx": tx, "ty1": ty1, "ty2": ty2, "safe_bottom": safe_bottom,
        "pill_left": pill_left, "pill_top": pill_top, "pill_font": pill_font,
        "duo_right": duo_right, "duo_bottom": duo_bottom, "duo_h": duo_h, "duo_max_w": duo_max_w,
        "host_right": host_right, "host_bottom": host_bottom, "host_h": host_h,
        "cohost_right": cohost_right, "cohost_bottom": cohost_bottom, "cohost_h": cohost_h,
        "stroke1": stroke1, "stroke2": stroke2,
    }


def build_commentary_cover_html(
    primary_headline: str,
    secondary_headline: str = "",
    *,
    bg_image_path: Optional[Path] = None,
    duo_sticker_path: Optional[Path] = None,
    host_sticker_path: Optional[Path] = None,
    cohost_sticker_path: Optional[Path] = None,
    badge_text: str = "引线观察",
    glow_rgb: str = "139, 108, 184",
    aspect_ratio: AspectRatio = "16:9",
    max_chars_per_line: int = DEFAULT_MAX_HEADLINE_CHARS_PER_LINE,
    emit_warnings: bool = True,
    require_bg_image: bool = False,
) -> str:
    """Build deterministic HTML cover with a restrained matte editorial frame for 《引线观察》."""
    if aspect_ratio not in RATIO_DIMENSIONS:
        raise ValueError(f"Unsupported aspect_ratio: {aspect_ratio!r} (expected '16:9' or '4:3')")

    width, height = RATIO_DIMENSIONS[aspect_ratio]
    validation = validate_commentary_cover_inputs(
        primary_headline,
        secondary_headline,
        bg_image_path=bg_image_path,
        max_chars_per_line=max_chars_per_line,
    )
    if emit_warnings:
        for w in validation["warnings"]:
            logger.warning("[%s] %s", w["code"], w["message"])
    if require_bg_image and validation["bg_status"] != "ok":
        raise ValueError(
            f"封面生成已阻断（require_bg_image=True）：bg_status={validation['bg_status']}，"
            f"path={bg_image_path!r}"
        )

    bg_uri = validation["bg_uri"]
    bg_status = validation["bg_status"]
    warning_codes = ",".join(w["code"] for w in validation["warnings"])
    duo_uri = _encode_image_data_uri(duo_sticker_path)
    host_uri = "" if duo_uri else _encode_image_data_uri(host_sticker_path)
    cohost_uri = "" if duo_uri else _encode_image_data_uri(cohost_sticker_path)

    bg_css = (
        f"background-image: url('{bg_uri}');"
        if bg_uri
        else "background: linear-gradient(135deg, #161826 0%, #222338 52%, #2c2842 82%, #12131e 100%);"
    )
    hl1 = primary_headline.strip()
    hl2 = secondary_headline.strip()
    safe_badge = html.escape((badge_text or "引线观察").strip())

    lay = _compute_cover_text_layout(hl1, hl2, aspect_ratio)
    fx, fy, fw, fh = lay["fx"], lay["fy"], lay["fw"], lay["fh"]
    hl1_size, hl2_size = lay["hl1_size"], lay["hl2_size"]
    tx, ty1, ty2 = lay["tx"], lay["ty1"], lay["ty2"]
    pill_left, pill_top, pill_font = lay["pill_left"], lay["pill_top"], lay["pill_font"]
    duo_right, duo_bottom, duo_h, duo_max_w = lay["duo_right"], lay["duo_bottom"], lay["duo_h"], lay["duo_max_w"]
    host_right, host_bottom, host_h = lay["host_right"], lay["host_bottom"], lay["host_h"]
    cohost_right, cohost_bottom, cohost_h = lay["cohost_right"], lay["cohost_bottom"], lay["cohost_h"]
    stroke1, stroke2 = lay["stroke1"], lay["stroke2"]

    p1, p2, p3 = _smooth_marker_frame_paths(fx, fy, fw, fh, r=36.0)

    duo_tag = f'<img class="duo-sticker" src="{duo_uri}" />' if duo_uri else ""
    cohost_tag = f'<img class="cohost-sticker" src="{cohost_uri}" />' if cohost_uri else ""
    host_tag = f'<img class="host-sticker" src="{host_uri}" />' if host_uri else ""

    text2_svg = (
        f"""
    <text x="{tx}" y="{ty2}" font-size="{hl2_size}" font-weight="900" letter-spacing="2"
          font-family="'Noto Sans SC', 'Source Han Sans SC', 'Microsoft YaHei', sans-serif"
          fill="#ffffff" stroke="#07070c" stroke-width="{stroke2}"
          stroke-linejoin="round" stroke-linecap="round" paint-order="stroke fill"
          filter="url(#text-shadow)">{html.escape(hl2)}</text>"""
        if hl2
        else ""
    )

    overlay_svg = f"""
  <svg class="overlay-svg" viewBox="0 0 {width} {height}" width="{width}" height="{height}" xmlns="http://www.w3.org/2000/svg">
    <defs>
      <linearGradient id="purple-main" x1="0%" y1="0%" x2="100%" y2="100%">
        <stop offset="0%" stop-color="#8b72b5"/>
        <stop offset="50%" stop-color="#6d5494"/>
        <stop offset="100%" stop-color="#4e3b70"/>
      </linearGradient>
      <linearGradient id="gold-grad" x1="0%" y1="0%" x2="0%" y2="100%">
        <stop offset="0%" stop-color="#fff066"/>
        <stop offset="52%" stop-color="#ffd018"/>
        <stop offset="100%" stop-color="#f59e0b"/>
      </linearGradient>
      <filter id="text-shadow" x="-10%" y="-20%" width="120%" height="150%">
        <feDropShadow dx="0" dy="10" stdDeviation="10" flood-color="#000000" flood-opacity="0.72"/>
      </filter>
    </defs>

    <path d="{p1}" fill="none" stroke="rgba({glow_rgb}, 0.14)" stroke-width="15"
          stroke-linejoin="round" stroke-linecap="round"/>
    <path d="{p1}" fill="none" stroke="url(#purple-main)" stroke-width="10"
          stroke-linejoin="round" stroke-linecap="round"/>
    <path d="{p2}" fill="none" stroke="#6d5494" stroke-width="4" stroke-opacity="0.72"
          stroke-linejoin="round" stroke-linecap="round"/>
    <path d="{p3}" fill="none" stroke="#d4cbe6" stroke-width="1.5" stroke-opacity="0.34"
          stroke-dasharray="320 28 190 22 460 24" stroke-linejoin="round" stroke-linecap="round"/>

    <text x="{tx}" y="{ty1}" font-size="{hl1_size}" font-weight="900" letter-spacing="2"
          font-family="'Noto Sans SC', 'Source Han Sans SC', 'Microsoft YaHei', sans-serif"
          fill="url(#gold-grad)" stroke="#07070c" stroke-width="{stroke1}"
          stroke-linejoin="round" stroke-linecap="round" paint-order="stroke fill"
          filter="url(#text-shadow)">{html.escape(hl1)}</text>
    {text2_svg}
  </svg>"""

    return f"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8" />
<style>
  * {{ box-sizing: border-box; margin: 0; padding: 0; }}
  body {{
    width: {width}px;
    height: {height}px;
    background: #090616;
    overflow: hidden;
    font-family: "Noto Sans SC", "Source Han Sans SC", "Microsoft YaHei", sans-serif;
    position: relative;
  }}
  .inner-stage {{
    position: absolute;
    left: {fx + 4}px;
    top: {fy + 4}px;
    width: {fw - 8}px;
    height: {fh - 8}px;
    border-radius: 32px;
    overflow: hidden;
    z-index: 2;
    background: #101628;
  }}
  .bg-photo {{
    position: absolute;
    inset: -10px;
    {bg_css}
    background-size: cover;
    background-position: center;
    filter: brightness(0.86) contrast(1.06);
  }}
  .bg-vignette {{
    position: absolute;
    inset: 0;
    background:
      linear-gradient(90deg, rgba(8,10,22,0.52) 0%, rgba(8,10,22,0.24) 55%, rgba(8,10,22,0.12) 100%),
      linear-gradient(180deg, rgba(8,10,22,0.20) 0%, rgba(8,10,22,0.06) 46%, rgba(6,8,18,0.50) 100%);
  }}
  .overlay-svg {{
    position: absolute;
    inset: 0;
    z-index: 8;
    pointer-events: none;
  }}
  .issue-pill-wrap {{
    position: absolute;
    left: {pill_left}px;
    top: {pill_top}px;
    z-index: 12;
    transform: rotate(-6.5deg);
    transform-origin: left center;
    filter: drop-shadow(0 12px 24px rgba(0,0,0,0.72));
  }}
  .issue-pill-outer {{
    background: #ffffff;
    padding: 8px;
    border-radius: 22px;
    clip-path: polygon(0 0, 100% 0, 100% 72%, 94% 100%, 0 100%);
    display: inline-block;
  }}
  .issue-pill-accent {{
    background: linear-gradient(135deg, #785da6 0%, #57407f 100%);
    padding: 0 11px 12px 0;
    border-radius: 16px;
    clip-path: polygon(0 0, 100% 0, 100% 74%, 94.5% 100%, 0 100%);
    display: inline-block;
  }}
  .issue-pill-core {{
    background: #0d0821;
    color: #ffffff;
    font-size: {pill_font}px;
    font-weight: 900;
    letter-spacing: 3px;
    line-height: 1.08;
    padding: 20px 42px 22px 36px;
    border-radius: 14px;
    clip-path: polygon(0 0, 100% 0, 100% 76%, 95% 100%, 0 100%);
    white-space: nowrap;
  }}
  .duo-sticker {{
    position: absolute;
    right: {duo_right}px;
    bottom: {duo_bottom}px;
    height: {duo_h}px;
    max-width: {duo_max_w}px;
    object-fit: contain;
    z-index: 14;
    filter:
      drop-shadow(3px 0 0 #ffffff)
      drop-shadow(-3px 0 0 #ffffff)
      drop-shadow(0 3px 0 #ffffff)
      drop-shadow(0 -3px 0 #ffffff)
      drop-shadow(0 14px 28px rgba(0,0,0,0.72));
  }}
  .cohost-sticker {{
    position: absolute;
    right: {cohost_right}px;
    bottom: {cohost_bottom}px;
    height: {cohost_h}px;
    max-width: 420px;
    object-fit: contain;
    z-index: 13;
    filter:
      drop-shadow(4px 0 0 #ffffff)
      drop-shadow(-4px 0 0 #ffffff)
      drop-shadow(0 4px 0 #ffffff)
      drop-shadow(0 -4px 0 #ffffff)
      drop-shadow(0 12px 24px rgba(0,0,0,0.72));
  }}
  .host-sticker {{
    position: absolute;
    right: {host_right}px;
    bottom: {host_bottom}px;
    height: {host_h}px;
    max-width: 480px;
    object-fit: contain;
    z-index: 14;
    filter:
      drop-shadow(4px 0 0 #ffffff)
      drop-shadow(-4px 0 0 #ffffff)
      drop-shadow(0 4px 0 #ffffff)
      drop-shadow(0 -4px 0 #ffffff)
      drop-shadow(3px 3px 0 #ffffff)
      drop-shadow(-3px -3px 0 #ffffff)
      drop-shadow(0 14px 28px rgba(0,0,0,0.78));
  }}
</style>
</head>
<body data-bg-status="{html.escape(bg_status)}" data-warning-codes="{html.escape(warning_codes)}">
  <div class="inner-stage">
    <div class="bg-photo"></div>
    <div class="bg-vignette"></div>
  </div>
  {overlay_svg}
  <div class="issue-pill-wrap">
    <div class="issue-pill-outer">
      <div class="issue-pill-accent">
        <div class="issue-pill-core">{safe_badge}</div>
      </div>
    </div>
  </div>
  {duo_tag}
  {cohost_tag}
  {host_tag}
</body>
</html>"""


def generate_commentary_covers(
    out_png_16x9: Path,
    primary_headline: str,
    secondary_headline: str = "",
    *,
    out_png_4x3: Optional[Path] = None,
    bg_image_path: Optional[Path] = None,
    duo_sticker_path: Optional[Path] = None,
    host_sticker_path: Optional[Path] = None,
    cohost_sticker_path: Optional[Path] = None,
    badge_text: str = "引线观察",
    glow_rgb: str = "139, 108, 184",
    max_chars_per_line: int = DEFAULT_MAX_HEADLINE_CHARS_PER_LINE,
    use_playwright: bool = True,
    require_bg_image: bool = False,
) -> tuple[Path, Path]:
    """Render both native 16:9 (1920x1080) and 4:3 (1440x1080) 《引线观察》 covers and write metadata."""
    validation = validate_commentary_cover_inputs(
        primary_headline,
        secondary_headline,
        bg_image_path=bg_image_path,
        max_chars_per_line=max_chars_per_line,
    )
    for w in validation["warnings"]:
        logger.warning("[%s] %s", w["code"], w["message"])
    if require_bg_image and validation["bg_status"] != "ok":
        raise ValueError(
            f"封面生成已阻断（require_bg_image=True）：bg_status={validation['bg_status']}，"
            f"path={bg_image_path!r}"
        )

    out_png_16x9.parent.mkdir(parents=True, exist_ok=True)
    if out_png_4x3 is None:
        out_png_4x3 = out_png_16x9.with_name(f"{out_png_16x9.stem}_4x3{out_png_16x9.suffix}")
    out_png_4x3.parent.mkdir(parents=True, exist_ok=True)

    meta_path = out_png_16x9.with_name(f"{out_png_16x9.stem}_meta.json")
    meta_payload = {
        "ok": len(validation["warnings"]) == 0,
        "bg_status": validation["bg_status"],
        "bg_image_path": str(bg_image_path) if bg_image_path is not None else "",
        "headline_lengths": validation["headline_lengths"],
        "max_chars_per_line": max_chars_per_line,
        "warnings": validation["warnings"],
        "cover_16x9": str(out_png_16x9),
        "cover_4x3": str(out_png_4x3),
        "ratios": ["16:9", "4:3"],
    }
    meta_path.write_text(json.dumps(meta_payload, ensure_ascii=False, indent=2), encoding="utf-8")

    html_16x9 = build_commentary_cover_html(
        primary_headline,
        secondary_headline,
        bg_image_path=bg_image_path,
        duo_sticker_path=duo_sticker_path,
        host_sticker_path=host_sticker_path,
        cohost_sticker_path=cohost_sticker_path,
        badge_text=badge_text,
        glow_rgb=glow_rgb,
        aspect_ratio="16:9",
        max_chars_per_line=max_chars_per_line,
        emit_warnings=False,
    )
    html_4x3 = build_commentary_cover_html(
        primary_headline,
        secondary_headline,
        bg_image_path=bg_image_path,
        duo_sticker_path=duo_sticker_path,
        host_sticker_path=host_sticker_path,
        cohost_sticker_path=cohost_sticker_path,
        badge_text=badge_text,
        glow_rgb=glow_rgb,
        aspect_ratio="4:3",
        max_chars_per_line=max_chars_per_line,
        emit_warnings=False,
    )
    if not use_playwright:
        out_png_16x9.write_bytes(b"\x89PNG\r\n\x1a\n" + f"16:9:{primary_headline}".encode("utf-8")[:24])
        out_png_4x3.write_bytes(b"\x89PNG\r\n\x1a\n" + f"4:3:{primary_headline}".encode("utf-8")[:24])
        return out_png_16x9, out_png_4x3

    from playwright.sync_api import sync_playwright

    with sync_playwright() as pw:
        browser = pw.chromium.launch(channel="msedge", headless=True)
        for target_path, html_doc, (w, h) in (
            (out_png_16x9, html_16x9, RATIO_DIMENSIONS["16:9"]),
            (out_png_4x3, html_4x3, RATIO_DIMENSIONS["4:3"]),
        ):
            page = browser.new_page(viewport={"width": w, "height": h}, device_scale_factor=1)
            page.set_content(html_doc, wait_until="load")
            page.wait_for_timeout(300)
            page.screenshot(path=str(target_path))
            page.close()
        browser.close()
    return out_png_16x9, out_png_4x3
