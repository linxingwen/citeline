"""Modular 16:9 broadcast cover generator for 03_produce."""

from __future__ import annotations

import base64
import html
from pathlib import Path
from typing import Optional


def _encode_image_data_uri(path: Optional[Path]) -> str:
    if path is None or not path.is_file():
        return ""
    mime = "image/jpeg" if path.suffix.lower() in (".jpg", ".jpeg") else "image/png"
    b64 = base64.b64encode(path.read_bytes()).decode("ascii")
    return f"data:{mime};base64,{b64}"


def build_cover_html(
    primary_headline: str,
    secondary_headline: str = "",
    *,
    bg_image_path: Optional[Path] = None,
    host_sticker_path: Optional[Path] = None,
    badge_text: str = "NEWS",
    glow_rgb: str = "174, 150, 228",
) -> str:
    """Build deterministic 1920x1080 HTML cover matching Bilibili 4:3 + 16:9 dual safe zones."""
    bg_uri = _encode_image_data_uri(bg_image_path)
    sticker_uri = _encode_image_data_uri(host_sticker_path)
    bg_css = (
        f"background-image: url('{bg_uri}');"
        if bg_uri
        else "background: linear-gradient(135deg, #252742, #14172b);"
    )
    sticker_tag = f'<img class="host-sticker" src="{sticker_uri}" />' if sticker_uri else ""
    # Keep all critical elements inside Bilibili's 4:3 center safe zone (x=240..1680 on 1920px canvas)
    right_pad = "510px" if sticker_uri else "260px"
    sub_tag = f'<div class="hl-white">{html.escape(secondary_headline)}</div>' if secondary_headline.strip() else ""
    n1 = len(primary_headline.strip())
    hl1_size = 128 if n1 <= 7 else (112 if n1 == 8 else (98 if n1 <= 10 else 84))
    n2 = len(secondary_headline.strip())
    hl2_size = 116 if n2 <= 7 else (104 if n2 == 8 else (90 if n2 <= 10 else 76))

    return f"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8" />
<style>
  * {{ box-sizing: border-box; margin: 0; padding: 0; }}
  body {{
    width: 1920px;
    height: 1080px;
    background: #14172b;
    overflow: hidden;
    font-family: "Microsoft YaHei", "PingFang SC", "Noto Sans CJK SC", sans-serif;
    position: relative;
  }}
  .bg-photo {{
    position: absolute;
    inset: 0;
    {bg_css}
    background-size: cover;
    background-position: center 35%;
    transform: scale(1.18);
    transform-origin: 45% 30%;
    filter: blur(1.5px) brightness(0.68) contrast(1.06) saturate(0.95);
  }}
  .bg-vignette {{
    position: absolute;
    inset: 0;
    background:
      linear-gradient(180deg, rgba(14,16,30,0.38) 0%, rgba(14,16,30,0.18) 45%, rgba(10,12,24,0.68) 100%),
      radial-gradient(circle at 46% 52%, rgba(16,18,34,0.10) 0%, rgba(10,12,24,0.62) 100%);
  }}
  .top-badge {{
    position: absolute;
    top: 42px;
    left: 268px;
    z-index: 10;
    filter: drop-shadow(0 8px 18px rgba(0,0,0,0.45));
  }}
  .headlines {{
    position: absolute;
    left: 265px;
    right: {right_pad};
    top: 56%;
    transform: translateY(-48%);
    z-index: 8;
    display: flex;
    flex-direction: column;
    gap: 26px;
  }}
  .hl-yellow {{
    font-size: {hl1_size}px;
    font-weight: 900;
    line-height: 1.12;
    color: #ffd426;
    letter-spacing: 2px;
    -webkit-text-stroke: 18px #090b14;
    paint-order: stroke fill;
    filter: drop-shadow(0 12px 22px rgba(0,0,0,0.88));
  }}
  .hl-white {{
    font-size: {hl2_size}px;
    font-weight: 900;
    line-height: 1.15;
    color: #ffffff;
    letter-spacing: 2px;
    -webkit-text-stroke: 16px #090b14;
    paint-order: stroke fill;
    filter: drop-shadow(0 12px 22px rgba(0,0,0,0.88));
  }}
  .host-sticker {{
    position: absolute;
    right: 245px;
    bottom: 18px;
    height: 600px;
    z-index: 12;
    filter:
      drop-shadow(0 0 26px rgba({glow_rgb}, 0.48))
      drop-shadow(0 14px 26px rgba(0,0,0,0.72));
  }}
</style>
</head>
<body>
  <div class="bg-photo"></div>
  <div class="bg-vignette"></div>
  <div class="top-badge">
    <svg width="260" height="176" viewBox="0 0 280 190" fill="none" xmlns="http://www.w3.org/2000/svg">
      <rect x="44" y="16" width="186" height="132" rx="10" fill="#f8fafc" stroke="#1e293b" stroke-width="5"/>
      <rect x="58" y="30" width="90" height="28" rx="4" fill="#e2e8f0"/>
      <text x="66" y="51" font-family="Arial Black, sans-serif" font-size="22" font-weight="900" fill="#0f172a">{html.escape(badge_text[:6])}</text>
      <rect x="58" y="68" width="76" height="58" rx="4" fill="#60a5fa"/>
      <rect x="146" y="68" width="68" height="8" rx="3" fill="#94a3b8"/>
      <rect x="146" y="84" width="68" height="8" rx="3" fill="#94a3b8"/>
      <rect x="146" y="100" width="54" height="8" rx="3" fill="#94a3b8"/>
      <rect x="146" y="116" width="60" height="8" rx="3" fill="#94a3b8"/>
      <circle cx="222" cy="48" r="36" fill="#f1f5f9" stroke="#1e293b" stroke-width="5"/>
      <circle cx="222" cy="48" r="22" fill="#451a03"/>
      <path d="M16 140 L36 42 L48 45 L28 143 Z" fill="#2563eb" stroke="#0f172a" stroke-width="4"/>
    </svg>
  </div>
  <div class="headlines">
    <div class="hl-yellow">{html.escape(primary_headline)}</div>
    {sub_tag}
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
    glow_rgb: str = "174, 150, 228",
    use_playwright: bool = True,
) -> Path:
    """Render a 1920x1080 PNG episode cover via Playwright msedge."""
    out_png.parent.mkdir(parents=True, exist_ok=True)
    html_text = build_cover_html(
        primary_headline,
        secondary_headline,
        bg_image_path=bg_image_path,
        host_sticker_path=host_sticker_path,
        glow_rgb=glow_rgb,
    )
    if not use_playwright:
        out_png.write_bytes(b"\x89PNG\r\n\x1a\n" + primary_headline.encode("utf-8")[:16])
        return out_png

    from playwright.sync_api import sync_playwright

    with sync_playwright() as pw:
        browser = pw.chromium.launch(channel="msedge", headless=True)
        page = browser.new_page(viewport={"width": 1920, "height": 1080}, device_scale_factor=1)
        page.set_content(html_text, wait_until="load")
        page.wait_for_timeout(300)
        page.screenshot(path=str(out_png))
        browser.close()
    return out_png
