"""Reusable broadcast-grade editorial card & native 1560x796 chart builders for Citeline commentary.

Zero case-specific hardcoding, zero top decorative bars, zero nested box clutter.
"""
from __future__ import annotations

import os
from pathlib import Path
from typing import Sequence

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


def render_dark_chapter_card(
    *,
    num: str,
    kicker: str,
    headline: str,
    gold_lines: Sequence[str],
    sub_note: str = "",
    w: int = 1920,
    h: int = 1080,
) -> Image.Image:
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
) -> Image.Image:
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
) -> Image.Image:
    """Native 1560x796 horizontal bar chart (zero aspect distortion in Focus Mode) with smooth growth."""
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
