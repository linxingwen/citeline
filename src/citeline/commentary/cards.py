"""Reusable broadcast-grade editorial card & native 1560x796 chart builders for Citeline commentary.

Zero case-specific hardcoding, zero top decorative bars, zero nested box clutter.
"""
from __future__ import annotations

import html
import io
import os
from pathlib import Path
from typing import Optional, Sequence

from PIL import Image, ImageDraw, ImageFont

DARK_BG = (26, 24, 42)
DARK_GRID = (36, 33, 57)
LIGHT_BG = (250, 248, 244)
INK = (26, 23, 38)
MUTED = (96, 90, 118)
INDIGO = (57, 60, 112)
NAVY = (28, 53, 94)
LAVENDER = (196, 181, 253)
CRIMSON = (185, 28, 28)
TEAL = (20, 128, 122)
AMBER = (217, 119, 6)
GREEN = (21, 128, 61)
GOLD = (254, 240, 138)
HAIRLINE = (224, 219, 232)

COLOR_MAP = {
    "indigo": INDIGO,
    "navy": NAVY,
    "crimson": CRIMSON,
    "teal": TEAL,
    "amber": AMBER,
    "green": GREEN,
    "slate": (92, 102, 122),
}


def load_cjk_font(size: int, bold: bool = True) -> ImageFont.FreeTypeFont:
    cands = (
        ["C:/Windows/Fonts/msyhbd.ttc", "C:/Windows/Fonts/simhei.ttf"]
        if bold
        else ["C:/Windows/Fonts/msyh.ttc", "C:/Windows/Fonts/simsun.ttc"]
    )
    for p in cands:
        if os.path.exists(p):
            return ImageFont.truetype(p, size)
    return ImageFont.load_default()


def _ease_out_cubic(t: float) -> float:
    t = max(0.0, min(1.0, t))
    return 1.0 - (1.0 - t) ** 3


def _tint_rect(im: Image.Image, box: tuple[int, int, int, int], rgb: tuple[int, int, int], alpha: int) -> Image.Image:
    x1, y1, x2, y2 = box
    layer = Image.new("RGBA", (x2 - x1, y2 - y1), (*rgb, alpha))
    rgba = im.convert("RGBA")
    rgba.alpha_composite(layer, (x1, y1))
    return rgba.convert("RGB")


def _light_canvas(w: int, h: int, kicker: str, source: str, brand: str = "引线观察 · CITELINE") -> tuple[Image.Image, ImageDraw.ImageDraw]:
    im = Image.new("RGB", (w, h), LIGHT_BG)
    d = ImageDraw.Draw(im)
    pad_x = 54 if w <= 1600 else 104
    d.text((pad_x, 34 if w <= 1600 else 54), kicker, font=load_cjk_font(24 if w <= 1600 else 28, True), fill=INDIGO)
    top_line_y = 78 if w <= 1600 else 104
    d.line([(pad_x, top_line_y), (w - pad_x, top_line_y)], fill=HAIRLINE, width=2)
    bot_line_y = h - (54 if w <= 1600 else 84)
    d.line([(pad_x, bot_line_y), (w - pad_x, bot_line_y)], fill=HAIRLINE, width=2)
    f_ft = load_cjk_font(19 if w <= 1600 else 23, False)
    f_br = load_cjk_font(19 if w <= 1600 else 23, True)
    d.text((pad_x, bot_line_y + (14 if w <= 1600 else 22)), f"信源：{source}", font=f_ft, fill=MUTED)
    bw = int(d.textlength(brand, font=f_br))
    d.text((w - pad_x - bw, bot_line_y + (14 if w <= 1600 else 22)), brand, font=f_br, fill=INDIGO)
    return im, d


def _should_use_playwright_card(use_playwright: Optional[bool]) -> bool:
    if use_playwright is not None:
        return bool(use_playwright)
    if os.getenv("PYTEST_CURRENT_TEST"):
        return False
    return os.getenv("CITELINE_CARDS_ENGINE", "html").strip().lower() != "pillow"


def _render_html_card_to_pil(html_text: str, w: int, h: int) -> Optional[Image.Image]:
    """Render deterministic 2x Retina HTML/CSS/SVG card via Playwright and downsample to (w, h)."""
    try:
        from playwright.sync_api import sync_playwright

        with sync_playwright() as pw:
            browser = pw.chromium.launch(channel="msedge", headless=True)
            page = browser.new_page(viewport={"width": w, "height": h}, device_scale_factor=2)
            page.set_content(html_text, wait_until="load")
            page.wait_for_timeout(120)
            png_bytes = page.screenshot(type="png")
            browser.close()
        im = Image.open(io.BytesIO(png_bytes)).convert("RGB")
        if im.size != (w, h):
            im = im.resize((w, h), Image.Resampling.LANCZOS)
        return im
    except Exception:
        return None


def _rgb_hex(rgb: tuple[int, int, int]) -> str:
    return f"#{rgb[0]:02x}{rgb[1]:02x}{rgb[2]:02x}"


def build_dark_chapter_card_html(
    *,
    num: str,
    kicker: str,
    headline: str,
    gold_lines: Sequence[str],
    sub_note: str = "",
    w: int = 1920,
    h: int = 1080,
) -> str:
    """Build deterministic 2x HTML/CSS dark chapter card."""
    lines_html = "".join(f'<div class="gold-line">{html.escape(ln)}</div>' for ln in gold_lines)
    num_html = f'<div class="bg-num">{html.escape(num)}</div>' if num else ""
    note_html = f'<div class="sub-note">{html.escape(sub_note)}</div>' if sub_note else ""
    return f"""<!DOCTYPE html><html lang="zh-CN"><head><meta charset="utf-8"><style>
*{{box-sizing:border-box;margin:0;padding:0}}
body{{width:{w}px;height:{h}px;background:#1a182a;color:#fff;position:relative;overflow:hidden;
font-family:"Noto Sans SC","Microsoft YaHei",sans-serif;
background-image:linear-gradient(to right,#242139 1px,transparent 1px),linear-gradient(to bottom,#242139 1px,transparent 1px);
background-size:64px 64px}}
.bg-num{{position:absolute;right:96px;top:40px;font-size:420px;font-weight:900;color:rgba(196,181,253,0.08);line-height:1}}
.wrap{{position:relative;z-index:2;padding:148px 128px 0}}
.kicker{{font-size:32px;font-weight:700;color:#c4b5fd;letter-spacing:2px;margin-bottom:32px}}
.headline{{font-size:82px;font-weight:900;line-height:1.18;max-width:1500px;margin-bottom:34px}}
.rule{{width:252px;height:6px;background:#c4b5fd;margin-bottom:58px;border-radius:3px}}
.gold-line{{font-size:54px;font-weight:800;color:#fef08a;line-height:1.45}}
.sub-note{{position:absolute;left:128px;bottom:140px;font-size:30px;color:#b9b4d4}}
</style></head><body>{num_html}<div class="wrap"><div class="kicker">{html.escape(kicker)}</div>
<div class="headline">{html.escape(headline)}</div><div class="rule"></div>{lines_html}</div>{note_html}</body></html>"""


def build_two_col_contrast_html(
    *,
    kicker: str,
    headline: str,
    left: tuple[str, str, Sequence[str], str],
    right: tuple[str, str, Sequence[str], str],
    source: str,
    brand: str = "引线观察 · CITELINE",
) -> str:
    """Build deterministic 2x HTML/CSS two-column contrast card (1920x1080)."""
    def _col(data: tuple[str, str, Sequence[str], str]) -> str:
        tag, title, bullets, col_key = data
        c = COLOR_MAP.get(col_key, INDIGO)
        hx = _rgb_hex(c)
        bg = f"rgba({c[0]},{c[1]},{c[2]},0.06)"
        b_html = "".join(
            f'<li><span class="dot" style="background:{hx}"></span><span>{html.escape(it).replace(chr(10), "<br/>")}</span></li>'
            for it in bullets
        )
        return (
            f'<div class="col" style="background:{bg};border-top:10px solid {hx}">'
            f'<div class="tag" style="color:{hx}">{html.escape(tag)}</div>'
            f'<div class="ctitle">{html.escape(title)}</div>'
            f'<ul>{b_html}</ul></div>'
        )

    return f"""<!DOCTYPE html><html lang="zh-CN"><head><meta charset="utf-8"><style>
*{{box-sizing:border-box;margin:0;padding:0}}
body{{width:1920px;height:1080px;background:#faf8f4;color:#1a1726;padding:54px 104px;
font-family:"Noto Sans SC","Microsoft YaHei",sans-serif;display:flex;flex-direction:column}}
.kicker{{font-size:28px;font-weight:700;color:#393c70;padding-bottom:18px;border-bottom:2px solid #e0dbe8}}
.headline{{font-size:54px;font-weight:900;margin:28px 0 36px}}
.grid{{display:flex;gap:82px;flex:1;position:relative;align-items:stretch;margin-bottom:32px}}
.col{{flex:1;border-radius:10px;padding:34px 38px}}
.tag{{font-size:28px;font-weight:800;margin-bottom:14px}}
.ctitle{{font-size:46px;font-weight:900;padding-bottom:22px;margin-bottom:24px;border-bottom:2px solid #e0dbe8}}
ul{{list-style:none;display:flex;flex-direction:column;gap:22px}}
li{{display:flex;gap:16px;font-size:31px;line-height:1.45;align-items:flex-start}}
.dot{{width:14px;height:14px;border-radius:50%;margin-top:15px;flex-shrink:0}}
.vs{{position:absolute;left:50%;top:50%;transform:translate(-50%,-50%);width:68px;height:68px;
border-radius:50%;background:#393c70;color:#fff;font-size:28px;font-weight:900;
display:flex;align-items:center;justify-content:center;box-shadow:0 6px 18px rgba(57,60,112,0.3)}}
.footer{{display:flex;justify-content:space-between;padding-top:18px;border-top:2px solid #e0dbe8;font-size:23px;color:#605a76}}
.brand{{color:#393c70;font-weight:800}}
</style></head><body><div class="kicker">{html.escape(kicker)}</div>
<div class="headline">{html.escape(headline)}</div>
<div class="grid">{_col(left)}<div class="vs">VS</div>{_col(right)}</div>
<div class="footer"><span>信源：{html.escape(source)}</span><span class="brand">{html.escape(brand)}</span></div></body></html>"""


def build_horizontal_bar_chart_html(
    *,
    kicker: str,
    title: str,
    items: Sequence[tuple[str, str, float, str]],
    max_val: float,
    unit: str = "%",
    source: str = "",
    brand: str = "引线观察 · 制图",
    anim_t: float = 1.0,
) -> str:
    """Build deterministic 2x HTML/SVG horizontal bar chart (1560x796)."""
    p = _ease_out_cubic(anim_t)
    rows_html = []
    for main_lbl, sub_lbl, val, col_key in items:
        hx = _rgb_hex(COLOR_MAP.get(col_key, INDIGO))
        pct = max(0.8, min(100.0, (val / max(1e-6, max_val)) * 100.0 * p))
        sub_div = f'<div class="sub">{html.escape(sub_lbl)}</div>' if sub_lbl else ""
        val_txt = f"{val:.1f}{html.escape(unit)}" if p > 0.2 else ""
        rows_html.append(
            f'<div class="row"><div class="lbls"><div class="main">{html.escape(main_lbl)}</div>{sub_div}</div>'
            f'<div class="track"><div class="bar" style="width:{pct:.2f}%;background:{hx}"></div>'
            f'<span class="val" style="color:{hx}">{val_txt}</span></div></div>'
        )
    ticks = "".join(f'<span>{int(max_val * f)}{html.escape(unit)}</span>' for f in (0.25, 0.5, 0.75, 1.0))
    return f"""<!DOCTYPE html><html lang="zh-CN"><head><meta charset="utf-8"><style>
*{{box-sizing:border-box;margin:0;padding:0}}
body{{width:1560px;height:796px;background:#faf8f4;color:#1a1726;padding:24px 54px;
font-family:"Noto Sans SC","Microsoft YaHei",sans-serif;display:flex;flex-direction:column}}
.kicker{{font-size:24px;font-weight:700;color:#393c70}}
.title{{font-size:42px;font-weight:900;margin:6px 0 16px;padding-bottom:14px;border-bottom:2px solid #e0dbe8}}
.chart{{flex:1;display:flex;flex-direction:column;justify-content:space-evenly;padding:8px 0}}
.row{{display:flex;align-items:center;gap:22px}}
.lbls{{width:330px;text-align:right;flex-shrink:0}}
.main{{font-size:30px;font-weight:800}}
.sub{{font-size:20px;color:#605a76;margin-top:2px}}
.track{{flex:1;display:flex;align-items:center;gap:16px;border-left:3px solid #1a1726;padding:6px 0 6px 0}}
.bar{{height:54px;border-radius:0 7px 7px 0;min-width:6px}}
.val{{font-size:34px;font-weight:900;white-space:nowrap}}
.ticks{{margin-left:352px;display:flex;justify-content:space-between;font-size:19px;color:#605a76;padding-bottom:12px}}
.footer{{display:flex;justify-content:space-between;padding-top:12px;border-top:2px solid #e0dbe8;font-size:19px;color:#605a76}}
.brand{{color:#393c70;font-weight:800}}
</style></head><body><div class="kicker">{html.escape(kicker)}</div><div class="title">{html.escape(title)}</div>
<div class="chart">{''.join(rows_html)}</div><div class="ticks">{ticks}</div>
<div class="footer"><span>数据来源：{html.escape(source)}</span><span class="brand">{html.escape(brand)}</span></div></body></html>"""


def render_dark_chapter_card(
    *,
    num: str,
    kicker: str,
    headline: str,
    gold_lines: Sequence[str],
    sub_note: str = "",
    w: int = 1920,
    h: int = 1080,
    use_playwright: Optional[bool] = None,
) -> Image.Image:
    if _should_use_playwright_card(use_playwright):
        rendered = _render_html_card_to_pil(
            build_dark_chapter_card_html(
                num=num, kicker=kicker, headline=headline, gold_lines=gold_lines, sub_note=sub_note, w=w, h=h
            ),
            w,
            h,
        )
        if rendered is not None:
            return rendered
    im = Image.new("RGB", (w, h), DARK_BG)
    d = ImageDraw.Draw(im)
    for x in range(0, w + 1, 64):
        d.line([(x, 0), (x, h)], fill=DARK_GRID, width=1)
    for y in range(0, h + 1, 64):
        d.line([(0, y), (w, y)], fill=DARK_GRID, width=1)
    if num:
        d.text((int(w * 0.70), 80), num, font=load_cjk_font(420, True), fill=(38, 35, 62))
    d.text((128, 150), kicker, font=load_cjk_font(32, True), fill=LAVENDER)
    d.text((128, 250), headline, font=load_cjk_font(82, True), fill=(255, 255, 255))
    d.rectangle([128, 378, 380, 384], fill=LAVENDER)
    cy = 445
    for ln in gold_lines:
        d.text((128, cy), ln, font=load_cjk_font(54, True), fill=GOLD)
        cy += 84
    if sub_note:
        d.text((128, h - 220), sub_note, font=load_cjk_font(30, False), fill=(185, 180, 212))
    return im


def render_two_col_contrast(
    *,
    kicker: str,
    headline: str,
    left: tuple[str, str, Sequence[str], str],
    right: tuple[str, str, Sequence[str], str],
    source: str,
    brand: str = "引线观察 · CITELINE",
    use_playwright: Optional[bool] = None,
) -> Image.Image:
    if _should_use_playwright_card(use_playwright):
        rendered = _render_html_card_to_pil(
            build_two_col_contrast_html(
                kicker=kicker, headline=headline, left=left, right=right, source=source, brand=brand
            ),
            1920,
            1080,
        )
        if rendered is not None:
            return rendered
    w, h = 1920, 1080
    im, d = _light_canvas(w, h, kicker, source, brand)
    d.text((104, 134), headline, font=load_cjk_font(54, True), fill=INK)

    col_w = 815
    top_y, bot_y = 248, 855
    for x, (tag, title, bullets, col_key) in [(104, left), (1001, right)]:
        col = COLOR_MAP.get(col_key, INDIGO)
        im = _tint_rect(im, (x, top_y, x + col_w, bot_y), col, 14)
        d = ImageDraw.Draw(im)
        d.rectangle([x, top_y, x + col_w, top_y + 10], fill=col)
        d.text((x + 36, top_y + 34), tag, font=load_cjk_font(28, True), fill=col)
        d.text((x + 36, top_y + 84), title, font=load_cjk_font(46, True), fill=INK)
        d.line([(x + 36, top_y + 158), (x + col_w - 36, top_y + 158)], fill=HAIRLINE, width=2)
        by = top_y + 188
        f_b = load_cjk_font(31, False)
        for item in bullets:
            d.ellipse([x + 38, by + 13, x + 52, by + 27], fill=col)
            for sub_i, sub_ln in enumerate(item.split("\n")):
                d.text((x + 70, by + sub_i * 44), sub_ln, font=f_b, fill=INK)
            by += 44 * len(item.split("\n")) + 24

    d.ellipse([w // 2 - 34, (top_y + bot_y) // 2 - 34, w // 2 + 34, (top_y + bot_y) // 2 + 34], fill=INDIGO)
    d.text((w // 2 - 21, (top_y + bot_y) // 2 - 19), "VS", font=load_cjk_font(28, True), fill=(255, 255, 255))
    return im


def render_horizontal_bar_chart(
    *,
    kicker: str,
    title: str,
    items: Sequence[tuple[str, str, float, str]],
    max_val: float,
    unit: str = "%",
    source: str = "",
    brand: str = "引线观察 · 制图",
    anim_t: float = 1.0,
    use_playwright: Optional[bool] = None,
) -> Image.Image:
    """Native 1560x796 horizontal bar chart (zero aspect distortion in Focus Mode) with smooth growth."""
    if _should_use_playwright_card(use_playwright):
        rendered = _render_html_card_to_pil(
            build_horizontal_bar_chart_html(
                kicker=kicker, title=title, items=items, max_val=max_val, unit=unit, source=source, brand=brand, anim_t=anim_t
            ),
            1560,
            796,
        )
        if rendered is not None:
            return rendered
    w, h = 1560, 796
    p = _ease_out_cubic(anim_t)
    im = Image.new("RGB", (w, h), LIGHT_BG)
    d = ImageDraw.Draw(im)

    d.text((54, 24), kicker, font=load_cjk_font(24, True), fill=INDIGO)
    d.text((54, 58), title, font=load_cjk_font(42, True), fill=INK)
    d.line([(54, 118), (w - 54, 118)], fill=HAIRLINE, width=2)
    d.line([(54, h - 54), (w - 54, h - 54)], fill=HAIRLINE, width=2)
    d.text((54, h - 40), f"数据来源：{source}", font=load_cjk_font(19, False), fill=MUTED)
    bw_brand = int(d.textlength(brand, font=load_cjk_font(19, True)))
    d.text((w - 54 - bw_brand, h - 40), brand, font=load_cjk_font(19, True), fill=INDIGO)

    axis_x = 400
    max_bar_w = 940
    n = max(1, len(items))
    avail_h = 540
    row_step = avail_h // n
    bar_h = min(76, max(44, int(row_step * 0.56)))
    y0 = 150

    d.line([(axis_x, 140), (axis_x, 704)], fill=INK, width=3)
    for frac in (0.25, 0.50, 0.75, 1.0):
        gx = axis_x + int(frac * max_bar_w)
        d.line([(gx, 140), (gx, 704)], fill=HAIRLINE, width=2)
        d.text((gx - 22, 710), f"{int(max_val * frac)}{unit}", font=load_cjk_font(20, False), fill=MUTED)

    for i, (main_lbl, sub_lbl, val, col_key) in enumerate(items):
        col = COLOR_MAP.get(col_key, INDIGO)
        cy = y0 + i * row_step
        f_m = load_cjk_font(32 if n <= 5 else 26, True)
        f_s = load_cjk_font(21 if n <= 5 else 18, False)
        w1 = int(d.textlength(main_lbl, font=f_m))
        d.text((axis_x - 22 - w1, cy + 6), main_lbl, font=f_m, fill=INK)
        if sub_lbl:
            w2 = int(d.textlength(sub_lbl, font=f_s))
            d.text((axis_x - 22 - w2, cy + 48), sub_lbl, font=f_s, fill=MUTED)
        bw = max(6, int((val / max(1e-6, max_val)) * max_bar_w * p))
        d.rounded_rectangle([axis_x, cy + 8, axis_x + bw, cy + 8 + bar_h], radius=7, fill=col)
        if p > 0.2:
            d.text((axis_x + bw + 18, cy + 16), f"{val:.1f}{unit}", font=load_cjk_font(36, True), fill=col)
    return im
