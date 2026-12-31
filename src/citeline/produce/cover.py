"""Modular dual-ratio (16:9 + 4:3) broadcast cover generator for 03_produce.

Implements the standardized 《引线简报》 visual shell:
- Deep midnight-purple outer canvas (#090616)
- Smooth hand-drawn violet marker-brush frame enclosing the episode background image
- Chamfered tilted top-left issue sticker breaking out of the frame (e.g. 引线简报第N期)
- Heavy weight-900 Noto Sans SC poster headlines (vertical gold-amber gradient + crisp white,
  with thick rounded black outline via SVG paint-order)
- Frame-breaking host sticker anchored at bottom-right with crisp white outline
"""

from __future__ import annotations

import base64
import html
from pathlib import Path
from typing import Literal, Optional

AspectRatio = Literal["16:9", "4:3"]

RATIO_DIMENSIONS: dict[str, tuple[int, int]] = {
    "16:9": (1920, 1080),
    "4:3": (1440, 1080),
}

# Overscan inset (%) on .bg-photo inside overflow-hidden .inner-stage to crop ~9.7% off all
# four edges, preventing source media corner watermarks from leaking onto episode covers.
COVER_BG_SAFE_INSET_PCT = 12

# Reserve bottom-right safe zone (width%, height%) for Bilibili duration badge (e.g. "07:05")
COVER_DURATION_SAFE_ZONE_PCT: tuple[float, float] = (0.15, 0.12)

# Host sticker bottom-right placement kept strictly clear of the 15%x12% duration badge zone
# (including the 4px white drop-shadow outline around the sticker).
COVER_STICKER_LAYOUT: dict[str, dict[str, int]] = {
    "16:9": {"right": 110, "bottom": 140, "height": 515},
    "4:3": {"right": 88, "bottom": 140, "height": 415},
}


def _encode_image_data_uri(path: Optional[Path]) -> str:
    if path is None or not path.is_file():
        return ""
    ext = path.suffix.lower()
    if ext in (".jpg", ".jpeg"):
        mime = "image/jpeg"
    elif ext == ".webp":
        mime = "image/webp"
    else:
        mime = "image/png"
    b64 = base64.b64encode(path.read_bytes()).decode("ascii")
    return f"data:{mime};base64,{b64}"


def _smooth_marker_frame_paths(x: float, y: float, w: float, h: float, r: float = 38.0) -> tuple[str, str, str]:
    """Build 3 smooth, organically bowed SVG paths simulating a sleek hand-drawn marker border."""
    x2, y2 = x + w, y + h
    mx, my = x + w * 0.5, y + h * 0.5
    # Primary bold marker stroke (subtle organic bow on each edge, zero noisy jaggedness)
    p1 = (
        f"M {x + r:.1f} {y + 2:.1f} "
        f"Q {mx:.1f} {y - 5:.1f} {x2 - r:.1f} {y + 1:.1f} "
        f"Q {x2 + 2:.1f} {y + 2:.1f} {x2 - 1:.1f} {y + r:.1f} "
        f"Q {x2 + 5:.1f} {my:.1f} {x2 - 2:.1f} {y2 - r:.1f} "
        f"Q {x2 - 2:.1f} {y2 + 3:.1f} {x2 - r:.1f} {y2 + 1:.1f} "
        f"Q {mx:.1f} {y2 + 6:.1f} {x + r:.1f} {y2 - 1:.1f} "
        f"Q {x - 2:.1f} {y2 - 1:.1f} {x + 1:.1f} {y2 - r:.1f} "
        f"Q {x - 5:.1f} {my:.1f} {x + 2:.1f} {y + r:.1f} "
        f"Q {x + 2:.1f} {y - 2:.1f} {x + r:.1f} {y + 2:.1f} Z"
    )
    # Secondary overlapping brush pass (slightly offset for natural thick-thin variation)
    p2 = (
        f"M {x + r + 10:.1f} {y - 2:.1f} "
        f"Q {mx + 40:.1f} {y + 3:.1f} {x2 - r - 6:.1f} {y - 2:.1f} "
        f"Q {x2 + 5:.1f} {y + 5:.1f} {x2 + 3:.1f} {y + r + 8:.1f} "
        f"Q {x2 - 2:.1f} {my + 30:.1f} {x2 + 2:.1f} {y2 - r - 8:.1f} "
        f"Q {x2 + 1:.1f} {y2 + 6:.1f} {x2 - r - 10:.1f} {y2 + 3:.1f} "
        f"Q {mx - 30:.1f} {y2 - 2:.1f} {x + r + 8:.1f} {y2 + 4:.1f} "
        f"Q {x - 5:.1f} {y2 + 2:.1f} {x - 3:.1f} {y2 - r - 10:.1f} "
        f"Q {x + 2:.1f} {my - 25:.1f} {x - 2:.1f} {y + r + 8:.1f} "
        f"Q {x - 1:.1f} {y - 4:.1f} {x + r + 10:.1f} {y - 2:.1f} Z"
    )
    # Crisp inner dry-brush highlight line
    ix, iy, iw, ih, ir = x + 9, y + 9, w - 18, h - 18, r - 6
    ix2, iy2 = ix + iw, iy + ih
    p3 = (
        f"M {ix + ir:.1f} {iy:.1f} "
        f"Q {mx:.1f} {iy - 2:.1f} {ix2 - ir:.1f} {iy:.1f} "
        f"Q {ix2:.1f} {iy:.1f} {ix2:.1f} {iy + ir:.1f} "
        f"Q {ix2 + 2:.1f} {my:.1f} {ix2:.1f} {iy2 - ir:.1f} "
        f"Q {ix2:.1f} {iy2:.1f} {ix2 - ir:.1f} {iy2:.1f} "
        f"Q {mx:.1f} {iy2 + 2:.1f} {ix + ir:.1f} {iy2:.1f} "
        f"Q {ix:.1f} {iy2:.1f} {ix:.1f} {iy2 - ir:.1f} "
        f"Q {ix - 2:.1f} {my:.1f} {ix:.1f} {iy + ir:.1f} "
        f"Q {ix:.1f} {iy:.1f} {ix + ir:.1f} {iy:.1f} Z"
    )
    return p1, p2, p3


def build_cover_html(
    primary_headline: str,
    secondary_headline: str = "",
    *,
    bg_image_path: Optional[Path] = None,
    host_sticker_path: Optional[Path] = None,
    badge_text: str = "引线简报",
    glow_rgb: str = "168, 85, 247",
    aspect_ratio: AspectRatio = "16:9",
) -> str:
    """Build deterministic HTML cover matching the 《引线简报》 purple-frame shell for 16:9 or 4:3."""
    if aspect_ratio not in RATIO_DIMENSIONS:
        raise ValueError(f"Unsupported aspect_ratio: {aspect_ratio!r} (expected '16:9' or '4:3')")

    width, height = RATIO_DIMENSIONS[aspect_ratio]
    bg_uri = _encode_image_data_uri(bg_image_path)
    sticker_uri = _encode_image_data_uri(host_sticker_path)
    bg_css = (
        f"background-image: url('{bg_uri}');"
        if bg_uri
        else "background: linear-gradient(180deg, #1b3158 0%, #243b61 44%, #3c4152 72%, #1d1a24 100%);"
    )
    sticker_tag = f'<img class="host-sticker" src="{sticker_uri}" />' if sticker_uri else ""
    hl1 = primary_headline.strip()
    hl2 = secondary_headline.strip()
    safe_badge = html.escape((badge_text or "引线简报").strip())

    n1 = len(hl1)
    n2 = len(hl2)

    if aspect_ratio == "16:9":
        fx, fy, fw, fh = 104, 102, 1712, 876
        hl1_size = 152 if n1 <= 7 else (138 if n1 == 8 else (124 if n1 <= 10 else 104))
        hl2_size = 140 if n2 <= 7 else (128 if n2 == 8 else (114 if n2 <= 10 else 96))
        tx = 205
        ty1 = 505 if hl2 else 575
        ty2 = 665
        pill_left, pill_top, pill_font = 48, 80, 56
        _stk = COVER_STICKER_LAYOUT["16:9"]
        sticker_right, sticker_bottom, sticker_h = _stk["right"], _stk["bottom"], _stk["height"]
        stroke1, stroke2 = 24, 22
        min_font = 68
        sticker_reserve = (sticker_right + int(sticker_h * 0.80) + 24) if sticker_uri else 160
    else:
        fx, fy, fw, fh = 84, 82, 1272, 916
        hl1_size = 122 if n1 <= 7 else (110 if n1 == 8 else (98 if n1 <= 10 else 84))
        hl2_size = 112 if n2 <= 7 else (100 if n2 == 8 else (88 if n2 <= 10 else 76))
        tx = 138
        ty1 = 472 if hl2 else 530
        ty2 = 602
        pill_left, pill_top, pill_font = 36, 68, 48
        _stk = COVER_STICKER_LAYOUT["4:3"]
        sticker_right, sticker_bottom, sticker_h = _stk["right"], _stk["bottom"], _stk["height"]
        stroke1, stroke2 = 20, 18
        min_font = 56
        sticker_reserve = (sticker_right + int(sticker_h * 0.78) + 20) if sticker_uri else 120

    # Cap headline font size & SVG textLength inside right safe zone so long titles never collide with host sticker
    max_text_w = max(320, width - tx - sticker_reserve)

    def _fit_headline_svg_attrs(txt: str, font_sz: int) -> tuple[int, str]:
        vis_chars = sum(1.0 if ord(ch) > 127 else 0.58 for ch in (txt or ""))
        if vis_chars <= 0:
            return font_sz, ""
        est_w = vis_chars * (font_sz + 2.0)
        if est_w > max_text_w:
            scaled = max(min_font, int(font_sz * (max_text_w / est_w)))
            if vis_chars * (scaled + 2.0) > max_text_w:
                return scaled, f' textLength="{max_text_w}" lengthAdjust="spacingAndGlyphs"'
            return scaled, ""
        return font_sz, ""

    hl1_size, hl1_fit_attr = _fit_headline_svg_attrs(hl1, hl1_size)
    hl2_size, hl2_fit_attr = _fit_headline_svg_attrs(hl2, hl2_size)

    p1, p2, p3 = _smooth_marker_frame_paths(fx, fy, fw, fh, r=36.0)

    # SVG poster typography gives true Weight-900 Noto Sans SC + vertical gold gradient + rounded black outline
    text2_svg = (
        f"""
    <text x="{tx}" y="{ty2}" font-size="{hl2_size}" font-weight="900" letter-spacing="2"
          font-family="'Noto Sans SC', 'Source Han Sans SC', 'Microsoft YaHei', sans-serif"
          fill="#ffffff" stroke="#07070c" stroke-width="{stroke2}"
          stroke-linejoin="round" stroke-linecap="round" paint-order="stroke fill"
          filter="url(#text-shadow)"{hl2_fit_attr}>{html.escape(hl2)}</text>"""
        if hl2
        else ""
    )

    overlay_svg = f"""
  <svg class="overlay-svg" viewBox="0 0 {width} {height}" width="{width}" height="{height}" xmlns="http://www.w3.org/2000/svg">
    <defs>
      <linearGradient id="purple-main" x1="0%" y1="0%" x2="100%" y2="100%">
        <stop offset="0%" stop-color="#a855f7"/>
        <stop offset="50%" stop-color="#8b5cf6"/>
        <stop offset="100%" stop-color="#7c3aed"/>
      </linearGradient>
      <linearGradient id="gold-grad" x1="0%" y1="0%" x2="0%" y2="100%">
        <stop offset="0%" stop-color="#fff066"/>
        <stop offset="52%" stop-color="#ffd018"/>
        <stop offset="100%" stop-color="#f59e0b"/>
      </linearGradient>
      <filter id="frame-glow" x="-6%" y="-6%" width="112%" height="112%">
        <feGaussianBlur stdDeviation="7" result="blur"/>
        <feMerge>
          <feMergeNode in="blur"/>
          <feMergeNode in="SourceGraphic"/>
        </feMerge>
      </filter>
      <filter id="text-shadow" x="-10%" y="-20%" width="120%" height="150%">
        <feDropShadow dx="0" dy="10" stdDeviation="10" flood-color="#000000" flood-opacity="0.72"/>
      </filter>
    </defs>

    <!-- Smooth hand-drawn marker purple frame (3 layered organic Bezier passes) -->
    <path d="{p1}" fill="none" stroke="rgba({glow_rgb}, 0.34)" stroke-width="24"
          stroke-linejoin="round" stroke-linecap="round" filter="url(#frame-glow)"/>
    <path d="{p1}" fill="none" stroke="url(#purple-main)" stroke-width="14"
          stroke-linejoin="round" stroke-linecap="round"/>
    <path d="{p2}" fill="none" stroke="#a855f7" stroke-width="6.5" stroke-opacity="0.85"
          stroke-linejoin="round" stroke-linecap="round"/>
    <path d="{p3}" fill="none" stroke="#c4b5fd" stroke-width="2.5" stroke-opacity="0.58"
          stroke-dasharray="320 28 190 22 460 24" stroke-linejoin="round" stroke-linecap="round"/>

    <!-- Heavy Weight-900 Poster Headlines -->
    <text x="{tx}" y="{ty1}" font-size="{hl1_size}" font-weight="900" letter-spacing="2"
          font-family="'Noto Sans SC', 'Source Han Sans SC', 'Microsoft YaHei', sans-serif"
          fill="url(#gold-grad)" stroke="#07070c" stroke-width="{stroke1}"
          stroke-linejoin="round" stroke-linecap="round" paint-order="stroke fill"
          filter="url(#text-shadow)"{hl1_fit_attr}>{html.escape(hl1)}</text>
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
    inset: -{COVER_BG_SAFE_INSET_PCT}%;
    {bg_css}
    background-size: cover;
    background-position: center;
    filter: brightness(0.88) contrast(1.06);
  }}
  .bg-vignette {{
    position: absolute;
    inset: 0;
    background:
      radial-gradient(ellipse at center, rgba(8,10,22,0.0) 56%, rgba(6,8,18,0.52) 100%),
      linear-gradient(90deg, rgba(8,10,22,0.48) 0%, rgba(8,10,22,0.22) 55%, rgba(8,10,22,0.12) 100%),
      linear-gradient(180deg, rgba(8,10,22,0.20) 0%, rgba(8,10,22,0.06) 46%, rgba(6,8,18,0.48) 100%);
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
    background: linear-gradient(135deg, #a855f7 0%, #7c3aed 100%);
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
  .host-sticker {{
    position: absolute;
    right: {sticker_right}px;
    bottom: {sticker_bottom}px;
    height: {sticker_h}px;
    max-width: 520px;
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
<body>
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
  {sticker_tag}
</body>
</html>"""


def generate_episode_cover(
    out_png: Path,
    primary_headline: str,
    secondary_headline: str = "",
    *,
    bg_image_path: Optional[Path] = None,
    host_sticker_path: Optional[Path] = None,
    badge_text: str = "引线简报",
    glow_rgb: str = "168, 85, 247",
    aspect_ratio: AspectRatio = "16:9",
    use_playwright: bool = True,
) -> Path:
    """Render a single 16:9 (1920x1080) or 4:3 (1440x1080) PNG episode cover."""
    out_png.parent.mkdir(parents=True, exist_ok=True)
    width, height = RATIO_DIMENSIONS[aspect_ratio]
    html_text = build_cover_html(
        primary_headline,
        secondary_headline,
        bg_image_path=bg_image_path,
        host_sticker_path=host_sticker_path,
        badge_text=badge_text,
        glow_rgb=glow_rgb,
        aspect_ratio=aspect_ratio,
    )
    if not use_playwright:
        out_png.write_bytes(b"\x89PNG\r\n\x1a\n" + f"{aspect_ratio}:{primary_headline}".encode("utf-8")[:24])
        return out_png

    from playwright.sync_api import sync_playwright

    with sync_playwright() as pw:
        browser = pw.chromium.launch(channel="msedge", headless=True)
        page = browser.new_page(viewport={"width": width, "height": height}, device_scale_factor=1)
        page.set_content(html_text, wait_until="load")
        page.wait_for_timeout(300)
        page.screenshot(path=str(out_png))
        browser.close()
    return out_png


def _prefer_clean_photo(path: Path) -> Path:
    """Return caption-free sibling `<stem>_clean.png` when available so cover titles never double-stack."""
    if path.name.startswith("photo_") and not path.stem.endswith("_clean"):
        cand = path.with_name(f"{path.stem}_clean.png")
        if cand.is_file() and cand.stat().st_size > 1024:
            return cand
    return path


def resolve_auto_cover_headlines(
    chapters: list[Any],
    sentences: list[dict[str, Any]],
    assets: dict[str, Any],
    evidence_dir: Path,
    *,
    fallback_hl1: str,
    fallback_hl2: str = "",
) -> tuple[str, str]:
    """Promote the first chapter with a valid news_photo to primary headline when chapter 1 lacks a photo."""
    from citeline.produce.renderer import inspect_news_photo_quality

    ch_ids: list[str] = []
    ch_labels: dict[str, str] = {}
    for ch in chapters or []:
        cid = str(getattr(ch, "chapter_id", None) or (ch.get("chapter_id") if isinstance(ch, dict) else "") or "")
        lbl = str(getattr(ch, "label", None) or (ch.get("label") if isinstance(ch, dict) else "") or "").strip()
        if cid:
            ch_ids.append(cid)
            ch_labels[cid] = lbl
    if not ch_ids:
        return fallback_hl1, fallback_hl2

    valid_photo_chapters: set[str] = set()
    for s in sentences or []:
        cid = str(s.get("chapter_id") or "")
        ak = str(s.get("asset_key") or "")
        if not cid or not ak.startswith("photo_"):
            continue
        asset = assets.get(ak) if assets else None
        p = Path(str(getattr(asset, "image_path", "") or "")) if asset is not None else (evidence_dir / f"{ak}.png")
        if p.is_file() and inspect_news_photo_quality(p) is None:
            valid_photo_chapters.add(cid)

    if ch_ids[0] in valid_photo_chapters or not valid_photo_chapters:
        return fallback_hl1, fallback_hl2

    for cid in ch_ids[1:]:
        if cid in valid_photo_chapters and ch_labels.get(cid):
            return ch_labels[cid], fallback_hl1
    return fallback_hl1, fallback_hl2


def select_cover_background(
    primary_headline: str,
    *,
    chapters: list[Any],
    sentences: list[dict[str, Any]],
    assets: dict[str, Any],
    evidence_dir: Path,
    explicit_bg: Optional[Path] = None,
) -> tuple[Optional[Path], Optional[str]]:
    """Select cover background prioritizing the chapter matching primary_headline (never silently borrowing cross-chapter photos)."""
    import re

    if explicit_bg and explicit_bg.is_file():
        return explicit_bg, None

    from citeline.produce.renderer import inspect_news_photo_quality

    # 1. Identify which chapter primary_headline belongs to
    hl_norm = re.sub(r"\s+", "", (primary_headline or "").strip())
    target_ch_id = ""
    target_ch_label = ""
    best_overlap = 0
    for idx, ch in enumerate(chapters or []):
        cid = str(getattr(ch, "chapter_id", None) or (ch.get("chapter_id") if isinstance(ch, dict) else "") or "")
        lbl = str(getattr(ch, "label", None) or (ch.get("label") if isinstance(ch, dict) else "") or "")
        ttl = str(getattr(ch, "title", None) or (ch.get("title") if isinstance(ch, dict) else "") or "")
        hay = re.sub(r"\s+", "", f"{lbl}{ttl}")
        if hl_norm and (hl_norm in hay or (lbl and lbl in hl_norm)):
            target_ch_id = cid
            target_ch_label = lbl or cid
            best_overlap = len(hl_norm)
            break
        if hl_norm and hay:
            ov = sum(1 for c in set(hl_norm) if c in hay)
            if ov > best_overlap:
                best_overlap = ov
                target_ch_id = cid
                target_ch_label = lbl or cid
        elif idx == 0 and not target_ch_id:
            target_ch_id = cid
            target_ch_label = lbl or cid

    # 2. Gather photo candidates by chapter
    ch_photos: dict[str, list[Path]] = {}
    for s in sentences or []:
        cid = str(s.get("chapter_id") or "")
        ak = str(s.get("asset_key") or "")
        if not ak.startswith("photo_"):
            continue
        asset = assets.get(ak) if assets else None
        p = Path(str(getattr(asset, "image_path", "") or "")) if asset is not None else (evidence_dir / f"{ak}.png")
        if p.is_file() and p not in ch_photos.setdefault(cid, []):
            ch_photos[cid].append(p)

    def _pick_best_valid(cands: list[Path]) -> Optional[Path]:
        valid = [p for p in cands if inspect_news_photo_quality(p) is None]
        pool = valid or cands
        return max(pool, key=lambda p: p.stat().st_size) if pool else None

    # 3. Prefer valid photo from the matching chapter
    if target_ch_id and ch_photos.get(target_ch_id):
        same_valid = [p for p in ch_photos[target_ch_id] if inspect_news_photo_quality(p) is None]
        if same_valid:
            return _prefer_clean_photo(max(same_valid, key=lambda p: p.stat().st_size)), None

    # 4. Cross-chapter fallback with explicit warning
    all_photos = sorted(
        [p for p in evidence_dir.glob("photo_*.png") if not p.stem.endswith("_clean")],
        key=lambda p: p.stat().st_size,
        reverse=True,
    ) if evidence_dir.is_dir() else []
    fallback = _pick_best_valid(all_photos)
    if fallback is not None:
        warn = (
            f"封面底图跨章借图告警：主标题「{primary_headline}」所属章节"
            f"（{target_ch_label or target_ch_id or '首章'}）无可用实景图，已跨章借用 {fallback.name}"
        )
        return _prefer_clean_photo(fallback), warn

    if assets:
        first_asset = next(iter(assets.values()))
        fp = Path(str(getattr(first_asset, "image_path", "") or ""))
        if fp.is_file():
            return fp, None
    return None, None


def generate_episode_covers(
    out_png_16x9: Path,
    primary_headline: str,
    secondary_headline: str = "",
    *,
    out_png_4x3: Optional[Path] = None,
    bg_image_path: Optional[Path] = None,
    host_sticker_path: Optional[Path] = None,
    badge_text: str = "引线简报",
    glow_rgb: str = "168, 85, 247",
    use_playwright: bool = True,
) -> tuple[Path, Path]:
    """Render both native 16:9 (1920x1080) and 4:3 (1440x1080) covers in one browser session."""
    out_png_16x9.parent.mkdir(parents=True, exist_ok=True)
    if out_png_4x3 is None:
        out_png_4x3 = out_png_16x9.with_name(f"{out_png_16x9.stem}_4x3{out_png_16x9.suffix}")
    out_png_4x3.parent.mkdir(parents=True, exist_ok=True)

    html_16x9 = build_cover_html(
        primary_headline,
        secondary_headline,
        bg_image_path=bg_image_path,
        host_sticker_path=host_sticker_path,
        badge_text=badge_text,
        glow_rgb=glow_rgb,
        aspect_ratio="16:9",
    )
    html_4x3 = build_cover_html(
        primary_headline,
        secondary_headline,
        bg_image_path=bg_image_path,
        host_sticker_path=host_sticker_path,
        badge_text=badge_text,
        glow_rgb=glow_rgb,
        aspect_ratio="4:3",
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
