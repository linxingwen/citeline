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
) -> str:
    """Build deterministic 1920x1080 HTML cover matching the editorial broadcast template."""
    bg_uri = _encode_image_data_uri(bg_image_path)
    sticker_uri = _encode_image_data_uri(host_sticker_path)
    bg_css = f"background-image: url('{bg_uri}');" if bg_uri else "background: linear-gradient(135deg, #1e293b, #0f172a);"
    sticker_tag = f'<img class="host-sticker" src="{sticker_uri}" />' if sticker_uri else ""
    # Keep all critical elements inside Bilibili's 4:3 center safe zone (x=240..1680 on 1920px canvas)
    right_pad = "560px" if sticker_uri else "230px"
    sub_tag = f'<div class="hl-white">{html.escape(secondary_headline)}</div>' if secondary_headline.strip() else ""
    n1 = len(primary_headline.strip())
    hl1_size = 90 if n1 <= 9 else (82 if n1 == 10 else (75 if n1 == 11 else (70 if n1 == 12 else 62)))
    n2 = len(secondary_headline.strip())
    hl2_size = 76 if n2 <= 10 else (68 if n2 <= 12 else (60 if n2 <= 15 else 54))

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
    display: flex;
    align-items: center;
    justify-content: center;
    overflow: hidden;
    font-family: "Microsoft YaHei", "PingFang SC", "Noto Sans CJK SC", sans-serif;
    position: relative;
  }}
  .inner-frame {{
    width: 1810px;
    height: 970px;
    border-radius: 36px;
    position: relative;
    overflow: hidden;
    background: #1e2438;
    box-shadow: 0 24px 60px rgba(0,0,0,0.65);
  }}
  .bg-photo {{
    position: absolute;
    inset: -20px;
    {bg_css}
    background-size: cover;
    background-position: center;
    filter: blur(5px) brightness(0.42) saturate(0.85);
  }}
  .bg-vignette {{
    position: absolute;
    inset: 0;
    background: radial-gradient(circle at 42% 48%, rgba(20,23,43,0.30) 0%, rgba(15,18,34,0.82) 100%);
  }}
  .top-badge {{
    position: absolute;
    top: 38px;
    left: 215px;
    z-index: 10;
  }}
  .headlines {{
    position: absolute;
    left: 220px;
    right: {right_pad};
    top: 54%;
    transform: translateY(-48%);
    z-index: 8;
    display: flex;
    flex-direction: column;
    gap: 24px;
  }}
  .hl-yellow {{
    font-size: {hl1_size}px;
    font-weight: 900;
    line-height: 1.15;
    color: #ffd426;
    letter-spacing: 1px;
    -webkit-text-stroke: 12px #0b0d17;
    paint-order: stroke fill;
    filter: drop-shadow(0 10px 18px rgba(0,0,0,0.85));
  }}
  .hl-white {{
    font-size: {hl2_size}px;
    font-weight: 900;
    line-height: 1.18;
    color: #ffffff;
    letter-spacing: 1px;
    -webkit-text-stroke: 10px #0b0d17;
    paint-order: stroke fill;
    filter: drop-shadow(0 10px 18px rgba(0,0,0,0.85));
  }}
  .host-sticker {{
    position: absolute;
    right: 215px;
    bottom: 24px;
    height: 600px;
    z-index: 12;
    filter: drop-shadow(0 12px 24px rgba(0,0,0,0.6));
  }}
</style>
</head>
<body>
  <div class="inner-frame">
    <div class="bg-photo"></div>
    <div class="bg-vignette"></div>
    <div class="top-badge">
      <svg width="280" height="190" viewBox="0 0 280 190" fill="none" xmlns="http://www.w3.org/2000/svg">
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
    use_playwright: bool = True,
) -> Path:
    """Render a 1920x1080 PNG episode cover via Playwright msedge."""
    out_png.parent.mkdir(parents=True, exist_ok=True)
    html_text = build_cover_html(
        primary_headline,
        secondary_headline,
        bg_image_path=bg_image_path,
        host_sticker_path=host_sticker_path,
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
