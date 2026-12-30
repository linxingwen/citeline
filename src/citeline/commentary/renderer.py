"""Generic 1080p30/1080p60 dual-host commentary renderer (《引线观察》) driven by storyboard JSON/YAML.

Features:
- Level-4 muted purple-gray 48px editorial grid (#7f7499 / #6d6287, overridable via config)
- Dual permanent big-head round avatars (left/right, height-aligned, active glow / dim listener, clean name pill)
- Focus Mode: dense charts (marked `focus: true` or filename starting with `chart`) glide smoothly
  to native 1560x796 (60.2% screen, 1.000x zero stretch) while avatars glide to compact lower corners
- Optional fullscreen external motion MP4 clip slot (`motion_clip` / `stage_mode: "fullbleed"`) for Remotion scenes
- Configurable `fps` (default 30 for preview/review, supports 60 for final master) with fps-scaled transitions
- Restrained broadcast motion: 0.33s Focus Mode glide, 0.23s slide-up fade, 0.20s speaker light transition
- Subtle Ken Burns (default on): fullbleed *static* cards slowly push in 1.000 -> 1.035 (smoothstep) AFTER the dynamic
  highlight is composited, so highlight boxes and body pixels stay locked; subtitles / chapter bar / studio avatars never scale
- 100% strict single-line broadcast subtitles + <0.18s micro-gap anti-flicker bridge
- h264_nvenc encoding (auto fallback libx264) with ffmpeg stderr redirected to log file
"""
from __future__ import annotations

from collections import OrderedDict
import json
import logging
import math
import re
import subprocess
import wave
from pathlib import Path
from typing import Any, Callable

import numpy as np
from PIL import Image, ImageDraw, ImageEnhance, ImageFilter, ImageFont

from .approval_gate import require_approval, resolve_episode_script_path
from .audio import load_commentary_profile
from .cards import load_cjk_font
from .subtitles import format_broadcast_subtitle

logger = logging.getLogger(__name__)

W, H, FPS = 1920, 1080, 30

# Restrained editorial push-in for fullbleed static cards (peak zoom reached at the end of each card run)
KEN_BURNS_MAX_ZOOM = 1.035

# Restrained broadcast audio-reactive avatar pulse constants (studio mode only)
AVATAR_PULSE_MAX_SCALE = 1.018
AVATAR_LISTENER_DIM = 0.72
AVATAR_PULSE_EMA_ALPHA = 0.28
AVATAR_PULSE_BUCKETS = 20

DEFAULT_PALETTE = {
    "paper_bg": (22, 24, 44),       # #16182C Midnight Indigo
    "paper_grid": (30, 33, 59),     # #1E213B subtle grid
    "accent_light": (182, 160, 240),# #B6A0F0 soft indigo progress line
    "chapter_bg": (15, 17, 33),     # #0F1121 deep indigo chapter bar
    "chapter_active": (34, 36, 68), # #222444 active chapter block
    "divider": (42, 45, 74),        # #2A2D4A clean hairline divider
}


# Bounded LRU caps to prevent unbounded RGBA RAM growth on long 1080p60 renders
_MAX_CARD_CACHE_ITEMS = 12
_MAX_FULLBLEED_STATIC_CACHE_ITEMS = 6


def _lru_get(cache: OrderedDict[Any, Any], key: Any) -> Any | None:
    if key not in cache:
        return None
    cache.move_to_end(key)
    return cache[key]


def _lru_put(cache: OrderedDict[Any, Any], key: Any, value: Any, max_size: int) -> Any:
    if key in cache:
        cache.move_to_end(key)
        cache[key] = value
        return value
    while len(cache) >= max(1, int(max_size)):
        cache.popitem(last=False)
    cache[key] = value
    return value


def _hex_to_rgb(hex_str: str, fallback: tuple[int, int, int]) -> tuple[int, int, int]:
    s = (hex_str or "").strip().lstrip("#")
    if len(s) == 6:
        try:
            return (int(s[0:2], 16), int(s[2:4], 16), int(s[4:6], 16))
        except ValueError:
            pass
    return fallback


def _ease_out(t: float) -> float:
    t = max(0.0, min(1.0, t))
    return 1.0 - (1.0 - t) ** 3


def _has_nvenc() -> bool:
    try:
        out = subprocess.check_output(
            ["ffmpeg", "-hide_banner", "-encoders"], stderr=subprocess.DEVNULL, text=True
        )
        return "h264_nvenc" in out
    except Exception:
        return False


def _make_radial_glow(radius: int, color_rgb: tuple[int, int, int], max_alpha: int) -> Image.Image:
    size = radius * 2
    glow = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    px = glow.load()
    cx = cy = radius
    r2 = float(radius * radius)
    for y in range(size):
        dy2 = (y - cy) ** 2
        for x in range(size):
            d2 = (x - cx) ** 2 + dy2
            if d2 < r2:
                t = 1.0 - (d2 / r2) ** 0.5
                px[x, y] = (*color_rgb, int(max_alpha * (t ** 1.85)))
    return glow


def _make_grid_bg(show_name: str, subtitle: str, episode_tag: str, pal: dict[str, tuple[int, int, int]]) -> Image.Image:
    img = Image.new("RGBA", (W, H), (*pal["paper_bg"], 255))
    draw = ImageDraw.Draw(img)
    for x in range(0, W + 1, 48):
        draw.line([(x, 0), (x, H)], fill=(*pal["paper_grid"], 255), width=1)
    for y in range(0, H + 1, 48):
        draw.line([(0, y), (W, y)], fill=(*pal["paper_grid"], 255), width=1)

    f_show = load_cjk_font(28, True)
    f_sub = load_cjk_font(19, False)
    x0, y0 = 52, 16
    for dx in (-2, 0, 2):
        for dy in (-2, 0, 2):
            if dx or dy:
                draw.text((x0 + dx, y0 + dy), show_name, font=f_show, fill=(*pal["chapter_active"], 190))
    draw.text((x0, y0), show_name, font=f_show, fill=(255, 253, 248, 255))
    sw = int(draw.textlength(show_name, font=f_show))
    # Keep top-right 100% clear for Bilibili's platform watermark; place episode_tag on top-left
    left_meta = f"{subtitle}  ｜  {episode_tag}" if episode_tag else subtitle
    draw.text((x0 + sw + 16, 23), left_meta, font=f_sub, fill=(235, 229, 248, 210))
    return img


def _extract_avatar_audio_envelope(
    wav_path: Path,
    *,
    fps: int,
    total_frames: int,
    start_sec: float = 0.0,
    ema_alpha: float = AVATAR_PULSE_EMA_ALPHA,
    noise_floor: float = 0.06,
) -> list[float]:
    """Extract a lightweight, EMA-smoothed normalized per-frame RMS envelope in ``[0.0, 1.0]``.

    Uses stdlib ``wave`` + ``numpy`` for speed and low memory overhead. Gracefully returns zeros if
    ``wav_path`` is missing, unreadable, or non-PCM (e.g. stubbed unit-test fixtures).
    """
    n_frames = max(0, int(total_frames))
    if n_frames == 0 or fps <= 0:
        return []
    zeros = [0.0] * n_frames
    try:
        p = Path(wav_path)
        if not p.is_file():
            return zeros
        with wave.open(str(p), "rb") as wf:
            n_ch = wf.getnchannels()
            sw = wf.getsampwidth()
            sr = wf.getframerate()
            total_samples = wf.getnframes()
            if n_ch <= 0 or sr <= 0 or total_samples <= 0 or sw not in (1, 2, 3, 4):
                return zeros
            start_sample = max(0, int(round(max(0.0, float(start_sec)) * sr)))
            if start_sample >= total_samples:
                return zeros
            wf.setpos(start_sample)
            needed_samples = min(
                total_samples - start_sample,
                int(math.ceil((n_frames / float(fps)) * sr)) + 1,
            )
            raw = wf.readframes(needed_samples)
    except Exception:
        return zeros

    if not raw:
        return zeros

    try:
        if sw == 1:
            pcm = (np.frombuffer(raw, dtype=np.uint8).astype(np.float32) - 128.0) / 128.0
        elif sw == 2:
            pcm = np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768.0
        elif sw == 3:
            b = np.frombuffer(raw, dtype=np.uint8)
            usable = (len(b) // 3) * 3
            if usable == 0:
                return zeros
            triplets = b[:usable].reshape(-1, 3).astype(np.int32)
            vals = triplets[:, 0] | (triplets[:, 1] << 8) | (triplets[:, 2] << 16)
            vals = np.where(vals >= 0x800000, vals - 0x1000000, vals)
            pcm = vals.astype(np.float32) / 8388608.0
        else:
            pcm = np.frombuffer(raw, dtype=np.int32).astype(np.float32) / 2147483648.0

        usable_len = (len(pcm) // n_ch) * n_ch
        if usable_len == 0:
            return zeros
        mono = pcm[:usable_len].reshape(-1, n_ch).mean(axis=1)
        if len(mono) == 0:
            return zeros

        rms = np.zeros(n_frames, dtype=np.float32)
        spk_per_frame = sr / float(fps)
        n_mono = len(mono)
        for i in range(n_frames):
            s0 = int(round(i * spk_per_frame))
            s1 = int(round((i + 1) * spk_per_frame))
            if s0 >= n_mono:
                break
            if s1 <= s0:
                s1 = min(n_mono, s0 + 1)
            seg = mono[s0:min(n_mono, s1)]
            if seg.size > 0:
                rms[i] = float(np.sqrt(np.mean(seg * seg)))

        active = rms[rms > 1e-6]
        if active.size == 0:
            return zeros
        ref = float(np.percentile(active, 95)) if active.size >= 8 else float(np.max(active))
        if ref <= 1e-6:
            return zeros

        norm = np.clip(rms / ref, 0.0, 1.0)
        if noise_floor > 0.0:
            norm = np.where(norm < float(noise_floor), 0.0, (norm - float(noise_floor)) / max(1e-6, 1.0 - float(noise_floor)))

        alpha = max(0.01, min(1.0, float(ema_alpha)))
        out: list[float] = []
        smooth = 0.0
        for v in norm.tolist():
            smooth = alpha * float(v) + (1.0 - alpha) * smooth
            out.append(max(0.0, min(1.0, smooth)))
        return out
    except Exception:
        return zeros


def _build_round_avatar_sprite(
    avatar_path: Path,
    *,
    r: int,
    name: str,
    active: bool,
    h_ratio: float,
    top_pad_ratio: float,
    pal: dict[str, tuple[int, int, int]],
    compact: bool = False,
    x_offset_ratio: float = 0.0,
    listener_dim: float | None = None,
    enable_pulse_ring: bool = False,
    pulse_level: float = 0.0,
    pulse_max_scale: float = AVATAR_PULSE_MAX_SCALE,
) -> tuple[Image.Image, int, int]:
    lvl = max(0.0, min(1.0, float(pulse_level))) if (active and enable_pulse_ring) else 0.0
    scale_eff = (1.0 + (float(pulse_max_scale) - 1.0) * lvl) if (active and enable_pulse_ring) else 1.0
    r_draw = max(1, int(round(r * scale_eff)))

    pad = int(r * 1.95) if active else (r + 30)
    sw = pad * 2
    sh = pad + r + (66 if compact else 84)
    cx = cy = pad
    sprite = Image.new("RGBA", (sw, sh), (0, 0, 0, 0))

    sh_layer = Image.new("RGBA", (sw, sh), (0, 0, 0, 0))
    ImageDraw.Draw(sh_layer).ellipse(
        [cx - r_draw, cy - r_draw + 5, cx + r_draw, cy + r_draw + 8],
        fill=(8, 10, 22, 112 if active else 78),
    )
    sprite.alpha_composite(sh_layer.filter(ImageFilter.GaussianBlur(10)))

    d = r * 2
    disc = Image.new("RGBA", (d, d), (244, 245, 250, 255) if active else (106, 104, 130, 255))
    im = Image.open(avatar_path).convert("RGBA")
    scale = (d * h_ratio) / im.height
    nw, nh = int(im.width * scale), int(im.height * scale)
    im_r = im.resize((nw, nh), Image.Resampling.LANCZOS)

    if active:
        rgb = ImageEnhance.Contrast(ImageEnhance.Brightness(im_r.convert("RGB")).enhance(1.04)).enhance(1.02)
    elif listener_dim is not None:
        # Subtle editorial depth-of-field dim for non-speaking host
        rgb = ImageEnhance.Brightness(ImageEnhance.Color(im_r.convert("RGB")).enhance(0.72)).enhance(float(listener_dim))
    else:
        rgb = ImageEnhance.Brightness(ImageEnhance.Color(im_r.convert("RGB")).enhance(0.45)).enhance(0.54)
    im_proc = rgb.convert("RGBA")
    alpha_ch = im_r.getchannel("A")
    im_proc.putalpha(alpha_ch)
    # Auto-center horizontally using upper-head alpha mass (top 55%) so asymmetric arms/props never push the face off-center
    head_band = alpha_ch.crop((0, 0, nw, max(1, int(nh * 0.55))))
    h_bbox = head_band.getbbox()
    head_cx = (h_bbox[0] + h_bbox[2]) // 2 if h_bbox else nw // 2
    paste_x = (d // 2) - head_cx + int(round(d * float(x_offset_ratio)))
    disc.alpha_composite(im_proc, (paste_x, int(d * top_pad_ratio)))

    # 4x supersampled antialiased circular mask eliminates stair-step jaggies
    ss = 4
    mask_hi = Image.new("L", (d * ss, d * ss), 0)
    ImageDraw.Draw(mask_hi).ellipse([0, 0, d * ss - 1, d * ss - 1], fill=255)
    mask = mask_hi.resize((d, d), Image.Resampling.LANCZOS)
    clipped = Image.new("RGBA", (d, d), (0, 0, 0, 0))
    clipped.paste(disc, (0, 0), mask)
    if r_draw != r:
        d_draw = r_draw * 2
        clipped = clipped.resize((d_draw, d_draw), Image.Resampling.BICUBIC)
    sprite.alpha_composite(clipped, (cx - r_draw, cy - r_draw))

    # 4x supersampled antialiased ring border (+ restrained audio-reactive ring & fine radial ticks when enabled)
    ring_pad = 24 if (active and enable_pulse_ring) else 12
    rd_box = (r_draw + ring_pad) * 2
    ring_hi = Image.new("RGBA", (rd_box * ss, rd_box * ss), (0, 0, 0, 0))
    rhd = ImageDraw.Draw(ring_hi)
    rc = (r_draw + ring_pad) * ss
    if active:
        if enable_pulse_ring:
            # Blend soft indigo with editorial cyan-blue for a calm broadcast accent (zero neon glow)
            indigo = pal["accent_light"]
            cyan = (120, 198, 224)
            mix_rgb = (
                int(round(indigo[0] * (1.0 - 0.35 * lvl) + cyan[0] * (0.35 * lvl))),
                int(round(indigo[1] * (1.0 - 0.35 * lvl) + cyan[1] * (0.35 * lvl))),
                int(round(indigo[2] * (1.0 - 0.35 * lvl) + cyan[2] * (0.35 * lvl))),
            )
            gold_rgb = (232, 196, 118)
            pulse_gap = (4.5 + 3.5 * lvl) * ss
            outer_r = int(round(r_draw * ss + pulse_gap))
            outer_alpha = int(round(65 + 145 * lvl))
            outer_w = max(2, int(round(((1.5 if compact else 2.0) + 0.6 * lvl) * ss)))
            rhd.ellipse(
                [rc - outer_r, rc - outer_r, rc + outer_r, rc + outer_r],
                outline=(*mix_rgb, outer_alpha),
                width=outer_w,
            )
            # Fine radial VU ticks (24 ticks around the outer dial)
            n_ticks = 24
            tick_in = r_draw * ss + (8.0 + 1.5 * lvl) * ss
            base_tick_len = (2.0 if compact else 3.0) * ss
            dyn_tick_len = (5.0 if compact else 7.5) * lvl * ss
            tick_w = max(1, int(round((1.0 if compact else 1.25) * ss)))
            tick_alpha_base = int(round(42 + 148 * lvl))
            for i_tick in range(n_ticks):
                ang = (2.0 * math.pi * i_tick) / n_ticks
                ca, sa = math.cos(ang), math.sin(ang)
                is_cardinal = (i_tick % 6 == 0)
                t_len = base_tick_len + dyn_tick_len * (1.18 if is_cardinal else (0.72 + 0.28 * abs(math.sin(ang * 3.0))))
                t_out = tick_in + t_len
                t_col = (*gold_rgb, min(225, tick_alpha_base + 24)) if (is_cardinal and lvl > 0.08) else (*mix_rgb, tick_alpha_base)
                rhd.line(
                    [(rc + tick_in * ca, rc + tick_in * sa), (rc + t_out * ca, rc + t_out * sa)],
                    fill=t_col,
                    width=tick_w,
                )
        else:
            outer_r = (r_draw + 3) * ss
            rhd.ellipse(
                [rc - outer_r, rc - outer_r, rc + outer_r, rc + outer_r],
                outline=(*pal["accent_light"], 215),
                width=max(2, int(round((1.5 if compact else 2.0) * ss))),
            )
        inner_r = (r_draw + 1) * ss
        rhd.ellipse(
            [rc - inner_r, rc - inner_r, rc + inner_r, rc + inner_r],
            outline=(238, 240, 248, 245),
            width=max(4, int(round((3.0 if compact else 3.5) * ss))),
        )
    else:
        in_r = (r_draw + 1) * ss
        ring_alpha = 135 if listener_dim is not None else 165
        rhd.ellipse(
            [rc - in_r, rc - in_r, rc + in_r, rc + in_r],
            outline=(118, 120, 158, ring_alpha),
            width=max(3, int(round((1.8 if compact else 2.2) * ss))),
        )
    ring_aa = ring_hi.resize((rd_box, rd_box), Image.Resampling.LANCZOS)
    sprite.alpha_composite(ring_aa, (cx - r_draw - ring_pad, cy - r_draw - ring_pad))

    draw = ImageDraw.Draw(sprite)
    font_name = load_cjk_font(18 if compact else 24, True)
    bbox = draw.textbbox((0, 0), name, font=font_name)
    tw, th = bbox[2] - bbox[0], bbox[3] - bbox[1]
    pill_w = max(84, tw + 34) if compact else max(116, tw + 52)
    pill_h = 30 if compact else 42
    px1, py1 = cx - pill_w // 2, cy + r + (10 if compact else 16)
    px2, py2 = px1 + pill_w, py1 + pill_h
    if active:
        pill_fill, pill_out, txt_fill, dot_fill = (*pal["chapter_active"], 240), (*pal["accent_light"], 235), (255, 255, 255, 255), (167, 243, 208, 255)
    else:
        pill_fill, pill_out, txt_fill, dot_fill = (42, 38, 56, 155), (160, 152, 185, 95), (205, 198, 220, 180), (140, 134, 160, 145)
    draw.rounded_rectangle([px1, py1, px2, py2], radius=pill_h // 2, fill=pill_fill, outline=pill_out, width=2 if active else 1)
    dot_y, dot_r = py1 + pill_h // 2, (4 if compact else 5)
    dx0 = px1 + (11 if compact else 16)
    draw.ellipse([dx0, dot_y - dot_r, dx0 + dot_r * 2, dot_y + dot_r], fill=dot_fill)
    tx = px1 + (24 if compact else 34) + (pill_w - (32 if compact else 46) - tw) // 2
    draw.text((tx, py1 + (pill_h - th) // 2 - 2), name, font=font_name, fill=txt_fill)
    return sprite, cx, cy


def _round_card_image(src_im: Image.Image, w: int, h: int, radius: int = 12) -> Image.Image:
    frame = src_im.convert("RGBA") if src_im.size == (w, h) else src_im.convert("RGBA").resize((w, h), Image.Resampling.LANCZOS)
    mask = Image.new("L", (w, h), 0)
    ImageDraw.Draw(mask).rounded_rectangle([0, 0, w - 1, h - 1], radius=radius, fill=255)
    rounded = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    rounded.paste(frame, (0, 0), mask)
    border = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    ImageDraw.Draw(border).rounded_rectangle([0, 0, w - 1, h - 1], radius=radius, outline=(255, 255, 255, 95), width=2)
    rounded.alpha_composite(border)
    return rounded


def _make_shadow(x: int, y: int, w: int, h: int, radius: int = 12) -> Image.Image:
    sh = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    ImageDraw.Draw(sh).rounded_rectangle([x - 2, y + 8, x + w + 2, y + h + 12], radius=radius, fill=(20, 14, 34, 105))
    return sh.filter(ImageFilter.GaussianBlur(16))


def _measure_tracked(draw: ImageDraw.ImageDraw, text: str, font: ImageFont.FreeTypeFont, tracking: float) -> float:
    return sum(draw.textlength(ch, font=font) for ch in text) + max(0, len(text) - 1) * tracking


def _draw_tracked(draw: ImageDraw.ImageDraw, x: float, y: float, text: str, font: ImageFont.FreeTypeFont, fill, tracking: float) -> None:
    cx = x
    for ch in text:
        draw.text((cx, y), ch, font=font, fill=fill)
        cx += draw.textlength(ch, font=font) + tracking


def _compute_chapter_slots(
    spans: list[dict[str, Any]],
    full_duration: float,
    *,
    bar_w: int = W,
    min_slot_w: int = 140,
) -> list[tuple[int, int]]:
    """Compute non-overlapping `[sx, ex]` pixel slots for the bottom chapter bar.

    Reserves at least `min(min_slot_w, bar_w // n_chapters)` per chapter so short
    outro chapters never collapse into unreadable clipped slivers.
    """
    n = len(spans)
    if n == 0:
        return []
    eff_min = min(min_slot_w, max(1, bar_w // n))
    durations = [max(0.0, float(sp["end"]) - float(sp["start"])) for sp in spans]
    tot_dur = sum(durations) or max(1e-6, float(full_duration))
    extra_pool = max(0, bar_w - eff_min * n)

    widths = [eff_min + int(round(extra_pool * (d / tot_dur))) for d in durations]
    diff = bar_w - sum(widths)
    if diff != 0:
        # Adjust the widest slot so total width matches bar_w exactly without going below eff_min
        idx = max(range(n), key=lambda k: widths[k])
        widths[idx] = max(eff_min, widths[idx] + diff)

    slots: list[tuple[int, int]] = []
    cur = 0
    for i, sw in enumerate(widths):
        ex = bar_w if i == n - 1 else min(bar_w, cur + sw)
        slots.append((cur, ex))
        cur = ex
    return slots


def _fit_chapter_label(
    draw: ImageDraw.ImageDraw,
    label: str,
    slot_w: int,
    font_cache: dict[int, ImageFont.FreeTypeFont],
    *,
    max_px: int = 21,
    min_px: int = 15,
    pad_x: int = 16,
) -> tuple[str, ImageFont.FreeTypeFont, float, float]:
    """Fit a chapter label inside `slot_w - pad_x` via adaptive font shrink + safe ellipsis."""
    avail_w = max(12, slot_w - pad_x)
    text = str(label or "").strip()

    def _measure(txt: str, px: int) -> tuple[ImageFont.FreeTypeFont, float, float]:
        if px not in font_cache:
            font_cache[px] = load_cjk_font(px, True)
        fnt = font_cache[px]
        bb = draw.textbbox((0, 0), txt, font=fnt)
        return fnt, float(bb[2] - bb[0]), float(bb[3] - bb[1])

    for px in range(max_px, min_px - 1, -1):
        fnt, tw, th = _measure(text, px)
        if tw <= avail_w:
            return text, fnt, tw, th

    # Still too wide at min_px: try stripping leading numbering like "06 "
    stripped = re.sub(r"^\d{1,2}\s+", "", text).strip()
    if stripped and stripped != text:
        fnt, tw, th = _measure(stripped, min_px)
        if tw <= avail_w:
            return stripped, fnt, tw, th
        text = stripped

    # Final fallback: truncate with ellipsis inside slot bounds
    fnt = font_cache.get(min_px) or load_cjk_font(min_px, True)
    font_cache[min_px] = fnt
    ell = "…"
    cut = text
    while len(cut) > 1:
        cand = cut + ell
        bb = draw.textbbox((0, 0), cand, font=fnt)
        if (bb[2] - bb[0]) <= avail_w:
            return cand, fnt, float(bb[2] - bb[0]), float(bb[3] - bb[1])
        cut = cut[:-1]
    bb = draw.textbbox((0, 0), ell, font=fnt)
    return ell, fnt, float(bb[2] - bb[0]), float(bb[3] - bb[1])


def _resolve_fps(fps: int | None, sb: dict[str, Any], prof: dict[str, Any]) -> int:
    """Resolve effective output FPS (explicit arg > storyboard > profile > default 30)."""
    raw = fps
    if raw is None:
        raw = sb.get("fps")
    if raw is None:
        render_cfg = prof.get("render")
        if isinstance(render_cfg, dict) and render_cfg.get("fps") is not None:
            raw = render_cfg.get("fps")
    if raw is None:
        raw = prof.get("fps")
    if raw is None:
        return FPS
    try:
        val = int(raw)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"Invalid fps value: {raw!r}") from exc
    if val <= 0:
        raise ValueError(f"fps must be a positive integer, got {val}")
    return val


class _MotionClipReader:
    """Streaming ffmpeg decoder for fullscreen external motion MP4 clips (O(1) RAM at 1080p60)."""

    def __init__(self, clip_path: Path, *, width: int = W, height: int = H, fps: int = FPS) -> None:
        self.clip_path = Path(clip_path)
        self.width = int(width)
        self.height = int(height)
        self.fps = int(fps)
        self._frame_bytes = self.width * self.height * 3
        self._proc: subprocess.Popen[bytes] | None = None
        self._last_frame: Image.Image | None = None
        self._eof = False
        self.eof_hold_frames = 0

    def _start(self) -> None:
        if self._proc is not None or self._eof:
            return
        cmd = [
            "ffmpeg",
            "-hide_banner",
            "-loglevel",
            "error",
            "-i",
            str(self.clip_path),
            "-vf",
            (
                f"fps={self.fps},"
                f"scale={self.width}:{self.height}:force_original_aspect_ratio=decrease,"
                f"pad={self.width}:{self.height}:(ow-iw)/2:(oh-ih)/2"
            ),
            "-f",
            "rawvideo",
            "-pix_fmt",
            "rgb24",
            "pipe:1",
        ]
        self._proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)

    def read_frame(self) -> Image.Image | None:
        if self._eof:
            if self._last_frame is not None:
                self.eof_hold_frames += 1
            return self._last_frame
        self._start()
        if self._proc is None or self._proc.stdout is None:
            self._eof = True
            if self._last_frame is not None:
                self.eof_hold_frames += 1
            return self._last_frame
        try:
            chunk = self._proc.stdout.read(self._frame_bytes)
        except Exception:
            chunk = b""
        if len(chunk) < self._frame_bytes:
            self._eof = True
            self.close()
            if self._last_frame is not None:
                self.eof_hold_frames += 1
            return self._last_frame
        self._last_frame = Image.frombytes("RGB", (self.width, self.height), chunk).convert("RGBA")
        return self._last_frame

    def close(self) -> None:
        proc = self._proc
        self._proc = None
        if proc is None:
            return
        try:
            if proc.stdout is not None:
                proc.stdout.close()
        except Exception:
            pass
        try:
            if proc.poll() is None:
                proc.terminate()
            proc.wait(timeout=5)
        except Exception:
            try:
                proc.kill()
            except Exception:
                pass


def _apply_dynamic_highlight_sweep(
    canvas_rgba: Image.Image,
    rects: list[dict[str, Any]],
    t_sec: float,
    start_sec: float,
    *,
    sweep_dur: float = 0.48,
    fill_rgba: tuple[int, int, int, int] = (244, 211, 94, 108),
    underline_rgba: tuple[int, int, int, int] = (200, 50, 43, 238),
    underline_h: int = 4,
) -> Image.Image:
    """Apply a word-synced left-to-right highlighter sweep across ``rects`` without baking spoilers into PNGs."""
    if not rects or t_sec < start_sec:
        return canvas_rgba
    raw_p = min(1.0, max(0.0, (t_sec - start_sec) / max(0.05, sweep_dur)))
    # Cubic ease-out for calm editorial marker feel
    prog = 1.0 - (1.0 - raw_p) ** 3

    widths = [max(1.0, float(r.get("w", 0.0))) for r in rects]
    total_w = sum(widths)
    if total_w <= 1.0:
        return canvas_rgba
    budget = total_w * prog

    overlay = Image.new("RGBA", canvas_rgba.size, (0, 0, 0, 0))
    dr = ImageDraw.Draw(overlay)
    drawn = 0.0
    for r, rw in zip(rects, widths):
        rem = budget - drawn
        if rem <= 0:
            break
        cur_w = min(rw, rem)
        x0 = int(round(float(r.get("x", 0)))) - 3
        y0 = int(round(float(r.get("y", 0)))) - 2
        x1 = int(round(float(r.get("x", 0)) + cur_w)) + 3
        y1 = int(round(float(r.get("y", 0)) + float(r.get("h", 0)))) + 2
        if x1 > x0 and y1 > y0:
            dr.rectangle([x0, y0, x1, y1], fill=fill_rgba)
            dr.rectangle([x0, y1 - underline_h, x1, y1], fill=underline_rgba)
        drawn += rw

    out = canvas_rgba.copy()
    out.alpha_composite(overlay)
    return out


def _smoothstep(p: float) -> float:
    p = max(0.0, min(1.0, float(p)))
    return p * p * (3.0 - 2.0 * p)


def _ken_burns_zoom(progress: float, max_zoom: float = KEN_BURNS_MAX_ZOOM) -> float:
    """Smoothstep zoom factor in ``[1.0, max_zoom]`` for a 0..1 shot progress."""
    return 1.0 + (float(max_zoom) - 1.0) * _smoothstep(progress)


def _apply_ken_burns_zoom(img: Image.Image, zoom: float) -> Image.Image:
    """Center-crop ``img`` by ``1/zoom`` and resample back to full size (sub-pixel smooth, size preserved).

    Must be called on the FINAL composited stage (card + dynamic highlight) so every overlaid pixel scales together.
    """
    if zoom <= 1.0 + 1e-6:
        return img
    w, h = img.size
    cw, ch = w / zoom, h / zoom
    x0, y0 = (w - cw) / 2.0, (h - ch) / 2.0
    return img.resize((w, h), Image.Resampling.BICUBIC, box=(x0, y0, x0 + cw, y0 + ch))


def render_commentary_episode(
    *,
    episode_dir: Path,
    storyboard_path: Path | None = None,
    manifest_path: Path | None = None,
    audio_path: Path | None = None,
    out_video: Path | None = None,
    profile_path: Path | None = None,
    overrides_path: Path | None = None,
    start_sec: float = 0.0,
    duration_sec: float | None = None,
    animated_builders: dict[str, Callable[[float], Image.Image]] | None = None,
    skip_approval_check: bool = False,
    allow_unapproved_preview: bool = False,
    fps: int | None = None,
    enable_subtle_ken_burns: bool = True,
    ken_burns_max_zoom: float = KEN_BURNS_MAX_ZOOM,
    enable_avatar_audio_pulse: bool = True,
) -> Path:
    """Render any commentary episode from declarative storyboard.json + vo_manifest + audio.

    ``enable_subtle_ken_burns`` (default True) adds a restrained 1.000 -> ``ken_burns_max_zoom`` smoothstep push-in to
    fullbleed static cards only (never studio avatars, motion MP4 clips, subtitles or the chapter/progress bar).
    ``enable_avatar_audio_pulse`` (default True) adds an audio-reactive breathing ring, fine radial ticks, subtle
    micro-scale (1.000 -> 1.018) and listener depth dimming (0.72) on studio-mode round avatars only.
    """
    if float(ken_burns_max_zoom) < 1.0:
        raise ValueError(f"ken_burns_max_zoom must be >= 1.0, got {ken_burns_max_zoom}")
    from .overrides import (
        apply_shot_overrides,
        has_active_overrides,
        load_overrides,
        resolve_highlight_override,
        resolve_sentence_snum,
    )

    if not skip_approval_check and resolve_episode_script_path(episode_dir) is not None:
        if duration_sec is not None and allow_unapproved_preview:
            logger.warning(
                "allow_unapproved_preview=True: 跳过切片预览渲染审批门禁 (%s, duration_sec=%s)",
                episode_dir,
                duration_sec,
            )
        else:
            require_approval(episode_dir, stage="script")
    prof = load_commentary_profile(profile_path)
    sb_path = storyboard_path or (episode_dir / "storyboard.json")
    sb = json.loads(sb_path.read_text(encoding="utf-8"))
    overrides = load_overrides(overrides_path)
    overrides_applied = has_active_overrides(overrides)
    fps_arg = fps
    if fps_arg is None and overrides_path is not None and Path(overrides_path).is_file():
        try:
            raw_ovr_obj = json.loads(Path(overrides_path).read_text(encoding="utf-8"))
            if isinstance(raw_ovr_obj, dict) and "fps" in raw_ovr_obj:
                fps_arg = int(overrides["fps"])
        except Exception:
            pass
    eff_fps = _resolve_fps(fps_arg, sb, prof)

    m_path = manifest_path or (episode_dir / sb.get("manifest", "audio/vo_manifest.json"))
    if not m_path.is_file():
        for alt in ("audio/vo_manifest_v3.json", "audio/vo_manifest.json"):
            cand = episode_dir / alt
            if cand.is_file():
                m_path = cand
                break
    manifest = json.loads(m_path.read_text(encoding="utf-8"))
    sentences: list[dict[str, Any]] = manifest["sentences"]
    full_duration = float(manifest["duration_sec"])

    a_path = audio_path or (episode_dir / sb.get("audio", "audio/vo_full.wav"))
    if not a_path.is_file():
        for alt in ("audio/vo_full.wav", "audio/vo_full_v2.wav"):
            cand = episode_dir / alt
            if cand.is_file():
                a_path = cand
                break
    target_out = out_video or (episode_dir / sb.get("output_video", "episode_1080p.mp4"))
    log_path = target_out.with_suffix(".ffmpeg.log")

    pal_cfg = {**(prof.get("palette") or {}), **(sb.get("palette") or {})}
    pal = {
        k: _hex_to_rgb(pal_cfg.get(k, ""), default_rgb)
        for k, default_rgb in DEFAULT_PALETTE.items()
    }

    # Resolve shot bindings (non-destructive overlay from overrides.json)
    shots = apply_shot_overrides(sb["shots"], overrides)
    extra_clips_v2: list[dict[str, Any]] = [
        c for c in (overrides.get("extra_clips") or []) if str(c.get("track", "V2")).upper() == "V2"
    ]

    # Precompute base sentence->shot mapping & base time bounds for timing overrides
    shot_base_bounds: dict[str, list[float]] = {}
    base_match_by_idx: list[dict[str, Any]] = []
    for s in sentences:
        snum = resolve_sentence_snum(s)
        matched = shots[0]
        for sh in shots:
            if int(sh["from_s"]) <= snum <= int(sh["to_s"]):
                matched = sh
                break
        base_match_by_idx.append(matched)
        sk = str(matched.get("_shot_key") or "")
        sa, sb_t = float(s["a"]), float(s["b"])
        if sk not in shot_base_bounds:
            shot_base_bounds[sk] = [sa, sb_t]
        else:
            shot_base_bounds[sk][0] = min(shot_base_bounds[sk][0], sa)
            shot_base_bounds[sk][1] = max(shot_base_bounds[sk][1], sb_t)

    timed_override_shots: list[tuple[float, float, int, dict[str, Any]]] = []
    for idx_ord, sh in enumerate(shots):
        has_time_ovr = any(k in sh for k in ("_ovr_start_sec", "_ovr_duration_sec", "_ovr_delta_start_sec"))
        if not has_time_ovr:
            continue
        sk = str(sh.get("_shot_key") or "")
        b_start, b_end = shot_base_bounds.get(sk, [0.0, 0.0])
        delta = float(sh.get("_ovr_delta_start_sec", 0.0))
        eff_start = float(sh["_ovr_start_sec"]) if "_ovr_start_sec" in sh else max(0.0, b_start + delta)
        if "_ovr_duration_sec" in sh:
            eff_end = eff_start + float(sh["_ovr_duration_sec"])
        else:
            eff_end = max(eff_start + 0.1, b_end + delta)
        sort_order = int(sh.get("_order", idx_ord))
        timed_override_shots.append((eff_start, eff_end, sort_order, sh))
    timed_override_shots.sort(key=lambda x: (x[2], x[0]))

    def _apply_shot_fields_to_sent(sent_obj: dict[str, Any], matched: dict[str, Any]) -> None:
        if not matched.get("_enabled", True):
            sent_obj["asset_path"] = ""
            sent_obj["motion_clip_path"] = ""
            sent_obj["is_fullbleed"] = False
            sent_obj["is_static_fullbleed"] = False
            sent_obj["stage_mode"] = "studio"
            sent_obj["focus_mode"] = False
            sent_obj["highlight_start_sec"] = None
            sent_obj["highlight_sweep_dur_sec"] = 0.48
            sent_obj["highlight_meta_path"] = ""
            sent_obj["overlay_subtitles"] = bool(matched.get("overlay_subtitles", True))
            sent_obj["overlay_chapters"] = bool(matched.get("overlay_chapters", True))
            return

        raw_asset = str(matched.get("asset") or "").strip()
        if raw_asset:
            asset_p = Path(raw_asset)
            if not asset_p.is_absolute():
                asset_p = episode_dir / asset_p
            sent_obj["asset_path"] = str(asset_p)
            default_focus = asset_p.name.startswith("chart")
        else:
            sent_obj["asset_path"] = ""
            default_focus = False

        raw_clip = str(matched.get("motion_clip") or "").strip()
        if raw_clip:
            clip_p = Path(raw_clip)
            if not clip_p.is_absolute():
                clip_p = episode_dir / clip_p
            clip_exists = clip_p.is_file()
            if not clip_exists and not sent_obj["asset_path"]:
                raise FileNotFoundError(f"motion_clip not found: {clip_p}")
            sent_obj["motion_clip_path"] = str(clip_p)
            sent_obj["is_fullbleed"] = clip_exists
        else:
            sent_obj["motion_clip_path"] = ""
            sent_obj["is_fullbleed"] = False

        sent_obj["stage_mode"] = str(
            matched.get("stage_mode") or ("fullbleed" if sent_obj["motion_clip_path"] else "studio")
        ).strip().lower()
        sent_obj["is_static_fullbleed"] = (
            (not sent_obj["is_fullbleed"]) and (sent_obj["stage_mode"] == "fullbleed") and bool(sent_obj["asset_path"])
        )
        base_hl_start = (
            float(matched["highlight_start_sec"])
            if matched.get("highlight_start_sec") is not None
            else None
        )
        eff_hl_start, eff_hl_sweep = resolve_highlight_override(
            overrides,
            shot_key=str(matched.get("_shot_key") or ""),
            card_id=str(matched.get("_card_id") or ""),
            base_start_sec=base_hl_start,
        )
        sent_obj["highlight_start_sec"] = eff_hl_start
        sent_obj["highlight_sweep_dur_sec"] = eff_hl_sweep
        raw_hl_meta = str(matched.get("highlight_meta") or "").strip()
        if raw_hl_meta:
            hm_p = Path(raw_hl_meta)
            sent_obj["highlight_meta_path"] = str(hm_p if hm_p.is_absolute() else (episode_dir / hm_p))
        elif sent_obj["asset_path"]:
            cand_hm = Path(sent_obj["asset_path"]).with_suffix(".hl.json")
            sent_obj["highlight_meta_path"] = str(cand_hm) if cand_hm.is_file() else ""
        else:
            sent_obj["highlight_meta_path"] = ""
        sent_obj["overlay_subtitles"] = bool(matched.get("overlay_subtitles", True))
        sent_obj["overlay_chapters"] = bool(matched.get("overlay_chapters", True))
        sent_obj["focus_mode"] = bool(matched.get("focus", default_focus))

    for s_idx, s in enumerate(sentences):
        matched = base_match_by_idx[s_idx]
        t_mid = 0.5 * (float(s["a"]) + float(s["b"]))
        if timed_override_shots:
            for eff_st, eff_en, _ord, osh in timed_override_shots:
                if eff_st <= t_mid < eff_en:
                    matched = osh
        _apply_shot_fields_to_sent(s, matched)

        # Overlay any V2 extra_clips (e.g. Resolve-inserted B-roll) matching sentence midpoint
        if extra_clips_v2:
            for ec in extra_clips_v2:
                ec_st = float(ec["start_sec"])
                ec_en = ec_st + float(ec["duration_sec"])
                if ec_st <= t_mid < ec_en:
                    ec_p = Path(ec["asset_path"])
                    if not ec_p.is_absolute():
                        ec_p = episode_dir / ec_p
                    if ec_p.suffix.lower() == ".mp4" and ec_p.is_file():
                        s["motion_clip_path"] = str(ec_p)
                        s["is_fullbleed"] = True
                        s["is_static_fullbleed"] = False
                    else:
                        s["asset_path"] = str(ec_p)
                        s["motion_clip_path"] = ""
                        s["is_fullbleed"] = False
                        s["stage_mode"] = str(ec.get("stage_mode") or "fullbleed").lower()
                        s["is_static_fullbleed"] = s["stage_mode"] == "fullbleed"
                    s["highlight_start_sec"] = None
                    break

    # Ken Burns runs: contiguous sentences sharing one fullbleed static asset form a single push-in run
    kb_runs: list[dict[str, Any]] = []
    kb_run_idx: list[int | None] = [None] * len(sentences)
    if enable_subtle_ken_burns:
        open_run: int | None = None
        for i_s, s_obj in enumerate(sentences):
            a_p = str(s_obj.get("asset_path") or "")
            if s_obj.get("is_static_fullbleed") and a_p and not a_p.lower().endswith(".mp4"):
                if open_run is not None and kb_runs[open_run]["asset"] == a_p:
                    kb_runs[open_run]["b"] = float(s_obj["b"])
                else:
                    kb_runs.append({"asset": a_p, "a": float(s_obj["a"]), "b": float(s_obj["b"]), "rendered": False})
                    open_run = len(kb_runs) - 1
                kb_run_idx[i_s] = open_run
            else:
                open_run = None

    # Chapter spans
    chapters_cfg = sb.get("chapters") or [{"id": 1, "label": "正文", "turns": [1]}]
    turn_to_cid: dict[int, int] = {}
    for ch in chapters_cfg:
        for t_i in ch.get("turns", []):
            turn_to_cid[int(t_i)] = int(ch["id"])

    bounds: dict[int, list[float]] = {}
    for s in sentences:
        cid = turn_to_cid.get(int(s["turn_idx"]), int(chapters_cfg[0]["id"]))
        s["chapter_id"] = cid
        if cid not in bounds:
            bounds[cid] = [float(s["a"]), float(s["b"])]
        else:
            bounds[cid][0] = min(bounds[cid][0], float(s["a"]))
            bounds[cid][1] = max(bounds[cid][1], float(s["b"]))

    spans: list[dict[str, Any]] = []
    cursor = 0.0
    for i, ch in enumerate(chapters_cfg):
        cid = int(ch["id"])
        st = 0.0 if i == 0 else cursor
        en = full_duration if i == len(chapters_cfg) - 1 else (bounds[cid][1] if cid in bounds else st + full_duration / len(chapters_cfg))
        if i < len(chapters_cfg) - 1:
            next_cid = int(chapters_cfg[i + 1]["id"])
            if next_cid in bounds:
                en = max(en, bounds[next_cid][0])
        en = min(full_duration, max(st + 1.0, en))
        spans.append({"cid": cid, "label": ch["label"], "start": st, "end": en})
        cursor = en

    # Hosts config (reads defaults from profiles/yinxian_guancha.yaml, overridden by storyboard.json)
    prof_hosts = prof.get("hosts") or {}
    p_left = prof_hosts.get("left") or {}
    p_right = prof_hosts.get("right") or {}
    hosts_cfg = sb.get("hosts") or {}
    left_cfg = {
        "id": p_left.get("id", "xiaoxia"),
        "name": p_left.get("name", "小夏"),
        "avatar": p_left.get("avatar_path", "profiles/host_avatar.png"),
        "h_ratio": float(p_left.get("h_ratio", 1.44)),
        "top_pad": float(p_left.get("top_pad", 0.04)),
        "x_offset_ratio": float(p_left.get("x_offset_ratio", 0.0)),
        **(hosts_cfg.get("left") or {}),
    }
    right_cfg = {
        "id": p_right.get("id", "shenqing"),
        "name": p_right.get("name", "沈清"),
        "avatar": p_right.get("avatar_path", "profiles/avatars/shenqing_v2.png"),
        "h_ratio": float(p_right.get("h_ratio", 1.46)),
        "top_pad": float(p_right.get("top_pad", 0.04)),
        "x_offset_ratio": float(p_right.get("x_offset_ratio", 0.0)),
        **(hosts_cfg.get("right") or {}),
    }

    def _resolve_avatar(p_str: str) -> Path:
        p = Path(p_str)
        if p.is_file():
            return p
        for base in (episode_dir, Path.cwd()):
            if (base / p).is_file():
                return base / p
        return p

    left_avatar = _resolve_avatar(left_cfg["avatar"])
    right_avatar = _resolve_avatar(right_cfg["avatar"])

    base_bg = _make_grid_bg(
        sb.get("show_name", "引线观察"),
        sb.get("header_subtitle", "CITELINE · 深度观察"),
        sb.get("episode_tag", ""),
        pal,
    )
    std_shadow = _make_shadow(330, 96, 1260, 708)
    foc_shadow = _make_shadow(180, 56, 1560, 796)

    def _build_base(active_spk: str, focus: bool, pulse_level: float = 0.0) -> Image.Image:
        b = base_bg.copy()
        b.alpha_composite(foc_shadow if focus else std_shadow)
        l_act = active_spk == left_cfg["id"]
        r_act = active_spk == right_cfg["id"]
        use_pulse = bool(enable_avatar_audio_pulse)
        l_dim = None if (l_act or not use_pulse) else AVATAR_LISTENER_DIM
        r_dim = None if (r_act or not use_pulse) else AVATAR_LISTENER_DIM
        if focus:
            lsp, lax, lay = _build_round_avatar_sprite(
                left_avatar, r=68 if l_act else 62, name=left_cfg["name"], active=l_act,
                h_ratio=left_cfg["h_ratio"], top_pad_ratio=left_cfg["top_pad"], pal=pal, compact=True,
                x_offset_ratio=left_cfg["x_offset_ratio"], listener_dim=l_dim,
                enable_pulse_ring=use_pulse and l_act, pulse_level=pulse_level,
            )
            rsp, rax, ray = _build_round_avatar_sprite(
                right_avatar, r=68 if r_act else 62, name=right_cfg["name"], active=r_act,
                h_ratio=right_cfg["h_ratio"], top_pad_ratio=right_cfg["top_pad"], pal=pal, compact=True,
                x_offset_ratio=right_cfg["x_offset_ratio"], listener_dim=r_dim,
                enable_pulse_ring=use_pulse and r_act, pulse_level=pulse_level,
            )
            b.alpha_composite(lsp, (90 - lax, 732 - lay))
            b.alpha_composite(rsp, (1830 - rax, 732 - ray))
        else:
            lsp, lax, lay = _build_round_avatar_sprite(
                left_avatar, r=114 if l_act else 108, name=left_cfg["name"], active=l_act,
                h_ratio=left_cfg["h_ratio"], top_pad_ratio=left_cfg["top_pad"], pal=pal, compact=False,
                x_offset_ratio=left_cfg["x_offset_ratio"], listener_dim=l_dim,
                enable_pulse_ring=use_pulse and l_act, pulse_level=pulse_level,
            )
            rsp, rax, ray = _build_round_avatar_sprite(
                right_avatar, r=114 if r_act else 108, name=right_cfg["name"], active=r_act,
                h_ratio=right_cfg["h_ratio"], top_pad_ratio=right_cfg["top_pad"], pal=pal, compact=False,
                x_offset_ratio=right_cfg["x_offset_ratio"], listener_dim=r_dim,
                enable_pulse_ring=use_pulse and r_act, pulse_level=pulse_level,
            )
            b.alpha_composite(lsp, (165 - lax, 450 - lay))
            b.alpha_composite(rsp, (1755 - rax, 450 - ray))
        return b

    host_bases = {
        (left_cfg["id"], False): _build_base(left_cfg["id"], False, 0.0),
        (right_cfg["id"], False): _build_base(right_cfg["id"], False, 0.0),
        (left_cfg["id"], True): _build_base(left_cfg["id"], True, 0.0),
        (right_cfg["id"], True): _build_base(right_cfg["id"], True, 0.0),
    }
    pulse_base_cache: dict[tuple[str, bool, int], Image.Image] = {
        (left_cfg["id"], False, 0): host_bases[(left_cfg["id"], False)],
        (right_cfg["id"], False, 0): host_bases[(right_cfg["id"], False)],
        (left_cfg["id"], True, 0): host_bases[(left_cfg["id"], True)],
        (right_cfg["id"], True, 0): host_bases[(right_cfg["id"], True)],
    }

    def _get_host_base(spk_id: str, focus: bool, pulse_bucket: int = 0) -> Image.Image:
        norm_spk = spk_id if spk_id in (left_cfg["id"], right_cfg["id"]) else right_cfg["id"]
        if not enable_avatar_audio_pulse:
            return host_bases[(norm_spk, focus)]
        bkt = max(0, min(AVATAR_PULSE_BUCKETS, int(pulse_bucket)))
        k = (norm_spk, focus, bkt)
        cached = pulse_base_cache.get(k)
        if cached is not None:
            return cached
        built = _build_base(norm_spk, focus, bkt / float(AVATAR_PULSE_BUCKETS))
        pulse_base_cache[k] = built
        return built

    card_cache: OrderedDict[tuple[str, bool], Image.Image] = OrderedDict()
    fullbleed_static_cache: OrderedDict[str, Image.Image] = OrderedDict()
    hl_rects_cache: dict[str, list[dict[str, Any]]] = {}
    sub_fonts: dict[int, ImageFont.FreeTypeFont] = {}
    chap_fonts: dict[int, ImageFont.FreeTypeFont] = {21: load_cjk_font(21, True)}
    chapter_slots = _compute_chapter_slots(spans, full_duration, bar_w=W, min_slot_w=140)

    def _get_fullbleed_static(path_str: str) -> Image.Image:
        cached = _lru_get(fullbleed_static_cache, path_str)
        if cached is not None:
            return cached
        im = Image.open(path_str).convert("RGB")
        if im.size != (W, H):
            im = im.resize((W, H), Image.Resampling.LANCZOS)
        return _lru_put(fullbleed_static_cache, path_str, im.convert("RGBA"), _MAX_FULLBLEED_STATIC_CACHE_ITEMS)

    hl_done_cache: dict[tuple[str, float, float], Image.Image] = {}

    def _get_hl_done_canvas(asset: str, rects: list[dict[str, Any]], hl_start_f: float, sweep_dur: float, t_now: float) -> Image.Image:
        """Fully-swept highlight composite is time-invariant: build once per (asset, start) instead of every frame."""
        k = (asset, round(hl_start_f, 4), round(sweep_dur, 4))
        if k not in hl_done_cache:
            if len(hl_done_cache) >= 4:
                hl_done_cache.clear()
            hl_done_cache[k] = _apply_dynamic_highlight_sweep(
                _get_fullbleed_static(asset), rects, t_now, hl_start_f, sweep_dur=sweep_dur
            )
        return hl_done_cache[k]

    def _kb_zoom_for(sidx: int, t_now: float) -> float:
        """Zoom for the static run covering sentence ``sidx`` (1.0 when Ken Burns is off / not a static run)."""
        ri = kb_run_idx[sidx]
        if ri is None:
            return 1.0
        run = kb_runs[ri]
        run["rendered"] = True
        span = max(1e-6, float(run["b"]) - float(run["a"]))
        return _ken_burns_zoom((t_now - float(run["a"])) / span, ken_burns_max_zoom)

    def _get_hl_rects(meta_path_str: str) -> list[dict[str, Any]]:
        if not meta_path_str:
            return []
        if meta_path_str not in hl_rects_cache:
            try:
                p = Path(meta_path_str)
                data = json.loads(p.read_text(encoding="utf-8")) if p.is_file() else {}
                hl_rects_cache[meta_path_str] = list(data.get("rects") or [])
            except Exception:
                hl_rects_cache[meta_path_str] = []
        return hl_rects_cache[meta_path_str]

    studio_clip_reader: _MotionClipReader | None = None
    studio_clip_key: tuple[str, bool] | None = None
    studio_clip_last_ae: int = -1
    studio_clip_last_card: Image.Image | None = None

    def _close_studio_clip_reader() -> None:
        nonlocal studio_clip_reader, studio_clip_key, studio_clip_last_ae, studio_clip_last_card
        if studio_clip_reader is not None:
            studio_clip_reader.close()
        studio_clip_reader = None
        studio_clip_key = None
        studio_clip_last_ae = -1
        studio_clip_last_card = None

    def _ensure_studio_clip_reader(path_str: str, focus: bool) -> _MotionClipReader:
        nonlocal studio_clip_reader, studio_clip_key, studio_clip_last_ae, studio_clip_last_card
        desired = (path_str, bool(focus))
        if studio_clip_reader is None or studio_clip_key != desired:
            _close_studio_clip_reader()
            w, h = (1560, 796) if focus else (1260, 708)
            studio_clip_reader = _MotionClipReader(Path(path_str), width=w, height=h, fps=eff_fps)
            studio_clip_key = desired
            studio_clip_last_ae = -1
            studio_clip_last_card = None
        return studio_clip_reader

    def _get_card(path_str: str, focus: bool, rel_frame: int = 0) -> Image.Image:
        nonlocal studio_clip_last_ae, studio_clip_last_card
        w, h = (1560, 796) if focus else (1260, 708)
        if path_str.lower().endswith(".mp4"):
            reader = _ensure_studio_clip_reader(path_str, focus)
            if studio_clip_last_card is None or rel_frame != studio_clip_last_ae:
                raw_im = reader.read_frame()
                if raw_im is not None:
                    studio_clip_last_card = _round_card_image(raw_im, w, h)
                    studio_clip_last_ae = rel_frame
            if studio_clip_last_card is not None:
                return studio_clip_last_card
            return Image.new("RGBA", (w, h), (0, 0, 0, 0))
        k = (path_str, focus)
        cached = _lru_get(card_cache, k)
        if cached is not None:
            return cached
        rounded = _round_card_image(Image.open(path_str).convert("RGB"), w, h)
        return _lru_put(card_cache, k, rounded, _MAX_CARD_CACHE_ITEMS)

    sub_layer_cache: dict[str, Image.Image] = {}

    def _draw_sub(canvas: Image.Image, raw_text: str) -> None:
        text = format_broadcast_subtitle(raw_text)
        if not text:
            return
        cached = sub_layer_cache.get(text)
        if cached is not None:
            canvas.alpha_composite(cached)
            return
        tracking = 1.4
        max_w = W - 150
        tmp = ImageDraw.Draw(canvas)
        px = 44
        if px not in sub_fonts:
            sub_fonts[px] = load_cjk_font(px, True)
        lw = _measure_tracked(tmp, text, sub_fonts[px], tracking)
        while lw > max_w and px > 30:
            px -= 2
            if px not in sub_fonts:
                sub_fonts[px] = load_cjk_font(px, True)
            lw = _measure_tracked(tmp, text, sub_fonts[px], tracking)
        fnt = sub_fonts[px]
        bb = tmp.textbbox((0, 0), text, font=fnt)
        lh = bb[3] - bb[1]
        tx, ty = (W - lw) / 2.0, 924 - lh / 2.0
        sh_l = Image.new("RGBA", (W, H), (0, 0, 0, 0))
        _draw_tracked(ImageDraw.Draw(sh_l), tx, ty + 3, text, fnt, (15, 12, 24, 195), tracking)
        layer = sh_l.filter(ImageFilter.GaussianBlur(4))
        dr = ImageDraw.Draw(layer)
        for dx in range(-3, 4):
            for dy in range(-3, 4):
                if dx * dx + dy * dy <= 9:
                    _draw_tracked(dr, tx + dx, ty + dy, text, fnt, (28, 25, 36, 245), tracking)
        _draw_tracked(dr, tx, ty, text, fnt, (255, 255, 255, 255), tracking)
        if len(sub_layer_cache) >= 48:
            sub_layer_cache.clear()
        sub_layer_cache[text] = layer
        canvas.alpha_composite(layer)

    def _draw_chapters(canvas: Image.Image, active_cid: int, t_val: float) -> None:
        dr = ImageDraw.Draw(canvas)
        bar_y, bar_h = 1012, 68
        dr.rectangle([0, bar_y, W, H], fill=(*pal["chapter_bg"], 255))
        for i, sp in enumerate(spans):
            sx, ex = chapter_slots[i]
            slot_w = max(1, ex - sx)
            is_act = sp["cid"] == active_cid
            if is_act:
                dr.rectangle([sx, bar_y + 4, ex, H], fill=(*pal["chapter_active"], 255))
            if i > 0:
                dr.rectangle([sx - 1, bar_y + 10, sx + 1, H - 10], fill=(*pal["divider"], 255))
            fit_lbl, f_lbl, tw, th = _fit_chapter_label(dr, sp["label"], slot_w, chap_fonts)
            raw_tx = sx + (slot_w - tw) / 2.0
            tx = max(sx + 6.0, min(ex - 6.0 - tw, raw_tx)) if tw + 12.0 <= slot_w else sx + 4.0
            dr.text(
                (tx, bar_y + (bar_h - th) // 2 - 2),
                fit_lbl,
                font=f_lbl,
                fill=(255, 255, 255, 255) if is_act else (163, 170, 181, 255),
            )
        dr.rectangle([0, bar_y, W, bar_y + 4], fill=(*pal["divider"], 255))
        dr.rectangle([0, bar_y, int(min(1.0, max(0.0, t_val / max(1.0, full_duration))) * W), bar_y + 4], fill=(*pal["accent_light"], 255))

    # Fallback EBU R128 loudnorm if external/legacy audio deviates >1 LU from -16.0 LUFS
    eff_audio_path = a_path
    tmp_norm_audio: Path | None = None
    try:
        from citeline.produce.audio_sfx import measure_ebur128_loudness, normalize_wav_loudness

        pre_loud = measure_ebur128_loudness(a_path, target_lufs=-16.0)
        if pre_loud is not None and not pre_loud.get("within_1lu", True):
            cand_norm = target_out.with_suffix(".norm_tmp.wav")
            res_norm = normalize_wav_loudness(
                a_path,
                cand_norm,
                target_lufs=-16.0,
                true_peak=-1.5,
                lra=7.0,
            )
            if res_norm.is_file() and res_norm != a_path:
                eff_audio_path = res_norm
                tmp_norm_audio = res_norm
    except Exception:
        eff_audio_path = a_path
        tmp_norm_audio = None

    start_sec = max(0.0, float(start_sec))
    end_sec = (
        min(full_duration, start_sec + max(0.1, float(duration_sec)))
        if duration_sec is not None
        else full_duration
    )
    clip_dur = max(0.5, end_sec - start_sec)
    start_f = int(round(start_sec * eff_fps))
    total_frames = int(round(clip_dur * eff_fps))
    avatar_env = (
        _extract_avatar_audio_envelope(
            eff_audio_path,
            fps=eff_fps,
            total_frames=total_frames,
            start_sec=start_sec,
        )
        if enable_avatar_audio_pulse
        else []
    )
    studio_pulse_frames = 0
    fps_scale = eff_fps / float(FPS)
    focus_frames = max(1, int(round(10 * fps_scale)))
    card_frames = max(1, int(round(7 * fps_scale)))
    spk_frames = max(1, int(round(6 * fps_scale)))
    grow_frames = max(1, int(round(21 * fps_scale)))
    encoder = "h264_nvenc" if _has_nvenc() else "libx264"

    cmd = [
        "ffmpeg", "-y", "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{W}x{H}", "-r", str(eff_fps),
        "-i", "pipe:0", "-ss", f"{start_sec:.3f}", "-t", f"{clip_dur:.3f}", "-i", str(eff_audio_path),
        "-c:v", encoder,
    ]
    cmd += (["-preset", "p4", "-cq", "21", "-pix_fmt", "yuv420p"] if encoder == "h264_nvenc" else ["-preset", "veryfast", "-crf", "21", "-pix_fmt", "yuv420p"])
    cmd += ["-c:a", "aac", "-b:a", "192k", "-shortest", str(target_out)]

    sent_idx = 0
    n_sent = len(sentences)
    while sent_idx + 1 < n_sent and start_sec >= float(sentences[sent_idx]["b"]):
        sent_idx += 1

    last_asset = sentences[sent_idx]["asset_path"]
    last_spk = sentences[sent_idx]["speaker"]
    last_focus = sentences[sent_idx]["focus_mode"]
    last_stage_fullbleed = bool(sentences[sent_idx].get("is_fullbleed") or sentences[sent_idx].get("is_static_fullbleed"))
    prev_asset: str | None = None
    prev_focus, prev_spk = last_focus, last_spk
    asset_change_f = spk_change_f = stage_change_f = -999
    prev_stage_bg: Image.Image | None = None
    builders = animated_builders or {}
    transition_ledger: list[dict[str, Any]] = []
    motion_clip_eof_holds: list[dict[str, Any]] = []
    dynamic_highlights_applied: list[dict[str, Any]] = []
    hl_seen_keys: set[str] = set()

    def _record_eof_hold(reader: _MotionClipReader | None, clip_p: str | None) -> None:
        if reader is not None and clip_p and reader.eof_hold_frames > 0:
            motion_clip_eof_holds.append(
                {
                    "clip": str(Path(clip_p).name),
                    "path": clip_p,
                    "eof_hold_frames": reader.eof_hold_frames,
                    "eof_hold_sec": round(reader.eof_hold_frames / float(eff_fps), 3),
                }
            )

    last_key: tuple[Any, ...] | None = None
    last_bytes = b""
    last_clean_stage: Image.Image | None = None
    active_clip_path: str | None = None
    active_clip_reader: _MotionClipReader | None = None

    with log_path.open("w", encoding="utf-8") as logf:
        proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=logf)
        assert proc.stdin is not None
        try:
            for rel_f in range(total_frames):
                f_idx = start_f + rel_f
                t = f_idx / eff_fps
                while sent_idx + 1 < n_sent and t >= float(sentences[sent_idx]["b"]):
                    sent_idx += 1
                cur = sentences[sent_idx]
                next_a = float(sentences[sent_idx + 1]["a"]) if sent_idx + 1 < n_sent else 999999.0
                bridge_b = next_a if (next_a - float(cur["b"])) < 0.18 else float(cur["b"])
                sub_text = cur["text"] if (float(cur["a"]) <= t < bridge_b) else ""
                cid = cur["chapter_id"]
                cur_asset, cur_spk, cur_focus = cur["asset_path"], cur["speaker"], cur["focus_mode"]
                cur_clip = cur.get("motion_clip_path") or ""
                cur_is_fullbleed = bool(cur.get("is_fullbleed"))
                cur_is_static_fb = bool(cur.get("is_static_fullbleed"))
                cur_any_fb = cur_is_fullbleed or cur_is_static_fb

                # Track stage transitions (studio <-> fullbleed) for smooth crossfade & clean reset
                if cur_any_fb != last_stage_fullbleed:
                    prev_stage_bg = last_clean_stage.copy() if last_clean_stage is not None else None
                    stage_change_f = f_idx
                    kind = "studio_to_fullbleed" if cur_any_fb else "fullbleed_to_studio"
                    from_name = (
                        Path(active_clip_path).name
                        if (last_stage_fullbleed and active_clip_path)
                        else (Path(last_asset).name if last_asset else "")
                    )
                    to_name = (
                        Path(cur_clip).name
                        if cur_is_fullbleed
                        else (Path(cur_asset).name if cur_asset else "")
                    )
                    transition_ledger.append(
                        {
                            "t": round(t, 3),
                            "frame": f_idx,
                            "kind": kind,
                            "from_asset": from_name,
                            "to_asset": to_name,
                            "from_focus": bool(last_focus),
                            "to_focus": bool(cur_focus),
                            "from_stage": "fullbleed" if last_stage_fullbleed else "studio",
                            "to_stage": "fullbleed" if cur_any_fb else "studio",
                        }
                    )
                    if not cur_any_fb:
                        # Reset card transition state when returning from fullbleed so stale card never flashes
                        prev_asset = None
                        last_asset = cur_asset
                        last_focus = cur_focus
                        prev_focus = cur_focus
                        asset_change_f = -999
                    last_stage_fullbleed = cur_any_fb

                se_stage = f_idx - stage_change_f
                in_stage_fade = (prev_stage_bg is not None) and (0 <= se_stage < card_frames)

                # Fullscreen static editorial evidence / html_svg (zero avatar nesting + optional dynamic highlight sweep)
                if cur_is_static_fb:
                    _close_studio_clip_reader()
                    if active_clip_reader is not None:
                        _record_eof_hold(active_clip_reader, active_clip_path)
                        active_clip_reader.close()
                        active_clip_reader = None
                        active_clip_path = None
                    if cur_asset != last_asset:
                        prev_stage_bg = last_clean_stage.copy() if last_clean_stage is not None else None
                        stage_change_f = f_idx
                        se_stage = 0
                        in_stage_fade = prev_stage_bg is not None
                        last_asset = cur_asset
                    hl_start = cur.get("highlight_start_sec")
                    hl_sweep_dur = float(cur.get("highlight_sweep_dur_sec", 0.48))
                    hl_rects = _get_hl_rects(cur.get("highlight_meta_path", "")) if hl_start is not None else []
                    in_hl_sweep = bool(hl_rects) and (hl_start is not None) and (float(hl_start) <= t <= float(hl_start) + hl_sweep_dur + 0.07)
                    hl_done = bool(hl_rects) and (hl_start is not None) and (t > float(hl_start) + hl_sweep_dur + 0.07)
                    if hl_rects and hl_start is not None and t >= float(hl_start):
                        hl_key = f"{cur_asset}@{hl_start}"
                        if hl_key not in hl_seen_keys:
                            hl_seen_keys.add(hl_key)
                            dynamic_highlights_applied.append(
                                {"asset": Path(cur_asset).name, "highlight_start_sec": round(float(hl_start), 3), "rects": len(hl_rects)}
                            )
                    if not in_stage_fade and not in_hl_sweep:
                        kb_on = kb_run_idx[sent_idx] is not None
                        # Ken Burns changes pixels every frame, so only the static (no-zoom) path may reuse cached bytes
                        key = ("static_fb", cur_asset, hl_done, sub_text, cid, rel_f if kb_on else int(t * 2.0))
                        if key == last_key:
                            proc.stdin.write(last_bytes)
                            continue
                        stage_canvas = _get_fullbleed_static(cur_asset)
                        if hl_done and hl_start is not None:
                            stage_canvas = _get_hl_done_canvas(cur_asset, hl_rects, float(hl_start), hl_sweep_dur, t)
                        # Ken Burns strictly AFTER highlight compositing: highlight boxes + body text scale as one image
                        stage_canvas = _apply_ken_burns_zoom(stage_canvas, _kb_zoom_for(sent_idx, t))
                        last_clean_stage = stage_canvas
                        canvas = stage_canvas.copy()
                        if cur.get("overlay_subtitles", True):
                            _draw_sub(canvas, sub_text)
                        if cur.get("overlay_chapters", True):
                            _draw_chapters(canvas, cid, t)
                        last_bytes = canvas.convert("RGB").tobytes()
                        last_key = key
                        proc.stdin.write(last_bytes)
                        continue
                    last_key = None
                    last_spk = cur_spk
                    prev_spk = cur_spk
                    stage_canvas = _get_fullbleed_static(cur_asset)
                    if hl_rects and hl_start is not None and t >= float(hl_start):
                        stage_canvas = _apply_dynamic_highlight_sweep(stage_canvas, hl_rects, t, float(hl_start), sweep_dur=hl_sweep_dur)
                    # Ken Burns after highlight sweep, before crossfade blend (outgoing bg is already a zoomed frame)
                    stage_canvas = _apply_ken_burns_zoom(stage_canvas, _kb_zoom_for(sent_idx, t))
                    if in_stage_fade and prev_stage_bg is not None:
                        tp_s = _ease_out((se_stage + 1) / card_frames)
                        stage_canvas = Image.blend(prev_stage_bg, stage_canvas, tp_s)
                    last_clean_stage = stage_canvas
                    canvas = stage_canvas.copy()
                    if cur.get("overlay_subtitles", True):
                        _draw_sub(canvas, sub_text)
                    if cur.get("overlay_chapters", True):
                        _draw_chapters(canvas, cid, t)
                    last_bytes = canvas.convert("RGB").tobytes()
                    proc.stdin.write(last_bytes)
                    continue

                # Fullscreen external motion MP4 clip slot (fullbleed Remotion scene)
                if cur_is_fullbleed:
                    _close_studio_clip_reader()
                    if cur_clip != active_clip_path:
                        if active_clip_reader is not None:
                            _record_eof_hold(active_clip_reader, active_clip_path)
                            active_clip_reader.close()
                        active_clip_reader = _MotionClipReader(Path(cur_clip), width=W, height=H, fps=eff_fps)
                        active_clip_path = cur_clip
                    assert active_clip_reader is not None
                    clip_frame = active_clip_reader.read_frame()
                    if clip_frame is not None:
                        last_key = None
                        last_spk = cur_spk
                        prev_spk = cur_spk
                        stage_canvas = clip_frame.copy()
                        if in_stage_fade and prev_stage_bg is not None:
                            tp_s = _ease_out((se_stage + 1) / card_frames)
                            stage_canvas = Image.blend(prev_stage_bg, stage_canvas, tp_s)
                        last_clean_stage = stage_canvas
                        canvas = stage_canvas.copy()
                        if cur.get("overlay_subtitles", True):
                            _draw_sub(canvas, sub_text)
                        if cur.get("overlay_chapters", True):
                            _draw_chapters(canvas, cid, t)
                        last_bytes = canvas.convert("RGB").tobytes()
                        proc.stdin.write(last_bytes)
                        continue
                elif active_clip_reader is not None:
                    _record_eof_hold(active_clip_reader, active_clip_path)
                    active_clip_reader.close()
                    active_clip_reader = None
                    active_clip_path = None

                if cur_asset != last_asset:
                    kind = (
                        "focus_enter"
                        if (not last_focus and cur_focus)
                        else ("focus_exit" if (last_focus and not cur_focus) else "studio_card_cut")
                    )
                    transition_ledger.append(
                        {
                            "t": round(t, 3),
                            "frame": f_idx,
                            "kind": kind,
                            "from_asset": Path(last_asset).name if last_asset else "",
                            "to_asset": Path(cur_asset).name if cur_asset else "",
                            "from_focus": bool(last_focus),
                            "to_focus": bool(cur_focus),
                            "from_stage": "studio",
                            "to_stage": "studio",
                        }
                    )
                    prev_asset, prev_focus, asset_change_f = last_asset, last_focus, f_idx
                    last_asset, last_focus = cur_asset, cur_focus
                if cur_spk != last_spk:
                    prev_spk, spk_change_f, last_spk = last_spk, f_idx, cur_spk

                ae, se = f_idx - asset_change_f, f_idx - spk_change_f
                in_focus = (prev_focus != cur_focus) and (0 <= ae < focus_frames)
                in_card = (prev_asset is not None) and bool(prev_asset) and (0 <= ae < card_frames)
                in_spk = (prev_spk != cur_spk) and (0 <= se < spk_frames)
                aname = Path(cur_asset).name
                in_grow = (aname in builders) and (0 <= ae < grow_frames)
                is_motion_mp4 = cur_asset.lower().endswith(".mp4")
                if is_motion_mp4:
                    st_reader = _ensure_studio_clip_reader(cur_asset, cur_focus)
                    in_motion = (ae >= 0) and (not st_reader._eof)
                else:
                    _close_studio_clip_reader()
                    in_motion = False

                pulse_level = avatar_env[rel_f] if (enable_avatar_audio_pulse and rel_f < len(avatar_env)) else 0.0
                pulse_bucket = int(round(pulse_level * AVATAR_PULSE_BUCKETS)) if enable_avatar_audio_pulse else 0
                if enable_avatar_audio_pulse:
                    studio_pulse_frames += 1

                if not (in_focus or in_card or in_spk or in_grow or in_motion or in_stage_fade):
                    key = (cur_spk, cur_focus, cur_asset, sub_text, cid, int(t * 2.0), pulse_bucket)
                    if key == last_key:
                        proc.stdin.write(last_bytes)
                        continue
                    stage_canvas = _get_host_base(cur_spk, cur_focus, pulse_bucket).copy()
                    cx, cy = (180, 56) if cur_focus else (330, 96)
                    if cur_asset:
                        stage_canvas.alpha_composite(_get_card(cur_asset, cur_focus, rel_frame=ae), (cx, cy))
                    last_clean_stage = stage_canvas
                    canvas = stage_canvas.copy()
                    _draw_sub(canvas, sub_text)
                    _draw_chapters(canvas, cid, t)
                    last_bytes = canvas.convert("RGB").tobytes()
                    last_key = key
                    proc.stdin.write(last_bytes)
                    continue

                last_key = None
                # Unified base blend handles simultaneous in_focus + in_spk without snapping
                start_spk = prev_spk if in_spk else cur_spk
                start_focus = prev_focus if in_focus else cur_focus
                if in_focus and in_spk:
                    alpha_b = _ease_out(min((ae + 1) / focus_frames, (se + 1) / spk_frames))
                    stage_canvas = Image.blend(
                        _get_host_base(start_spk, start_focus, 0),
                        _get_host_base(cur_spk, cur_focus, pulse_bucket),
                        alpha_b,
                    )
                elif in_focus:
                    stage_canvas = Image.blend(
                        _get_host_base(cur_spk, prev_focus, pulse_bucket),
                        _get_host_base(cur_spk, cur_focus, pulse_bucket),
                        _ease_out((ae + 1) / focus_frames),
                    )
                elif in_spk:
                    stage_canvas = Image.blend(
                        _get_host_base(prev_spk, cur_focus, 0),
                        _get_host_base(cur_spk, cur_focus, pulse_bucket),
                        _ease_out((se + 1) / spk_frames),
                    )
                else:
                    stage_canvas = _get_host_base(cur_spk, cur_focus, pulse_bucket).copy()

                cx, cy = (180, 56) if cur_focus else (330, 96)
                cw, ch = (1560, 796) if cur_focus else (1260, 708)
                prev_cx, prev_cy = (180, 56) if prev_focus else (330, 96)
                if cur_asset:
                    card_im = _round_card_image(builders[aname]((ae + 1) / grow_frames), cw, ch) if in_grow else _get_card(cur_asset, cur_focus, rel_frame=ae)
                    if in_card and prev_asset:
                        tp = _ease_out((ae + 1) / card_frames)
                        if prev_focus == cur_focus:
                            stage_canvas.alpha_composite(_get_card(prev_asset, prev_focus), (cx, cy))
                        else:
                            # Crossfade outgoing card at its previous slot so Focus transitions never flash an empty shadow
                            old_im = _get_card(prev_asset, prev_focus)
                            r_o, g_o, b_o, a_o = old_im.split()
                            inv_tp = max(0.0, 1.0 - tp)
                            old_fade = Image.merge("RGBA", (r_o, g_o, b_o, a_o.point(lambda v: int(v * inv_tp))))
                            stage_canvas.alpha_composite(old_fade, (prev_cx, prev_cy))
                        dy = int((1.0 - tp) * 16)
                        if tp < 0.99:
                            r_c, g_c, b_c, a_c = card_im.split()
                            card_im = Image.merge("RGBA", (r_c, g_c, b_c, a_c.point(lambda v: int(v * tp))))
                        stage_canvas.alpha_composite(card_im, (cx, cy + dy))
                    else:
                        stage_canvas.alpha_composite(card_im, (cx, cy))

                if in_stage_fade and prev_stage_bg is not None:
                    tp_s = _ease_out((se_stage + 1) / card_frames)
                    stage_canvas = Image.blend(prev_stage_bg, stage_canvas, tp_s)

                last_clean_stage = stage_canvas
                canvas = stage_canvas.copy()
                _draw_sub(canvas, sub_text)
                _draw_chapters(canvas, cid, t)
                last_bytes = canvas.convert("RGB").tobytes()
                proc.stdin.write(last_bytes)
        finally:
            _close_studio_clip_reader()
            if active_clip_reader is not None:
                _record_eof_hold(active_clip_reader, active_clip_path)
                active_clip_reader.close()
            proc.stdin.close()
        ret = proc.wait()
    if tmp_norm_audio is not None:
        tmp_norm_audio.unlink(missing_ok=True)

    if ret != 0:
        raise RuntimeError(f"FFmpeg render failed (exit {ret}), see {log_path}")
    try:
        from citeline.produce.audio_sfx import measure_ebur128_loudness

        loud = measure_ebur128_loudness(target_out)
        vid_health = None
        trans_audit = None
        if target_out.is_file():
            from citeline.commentary.visual_gate import audit_rendered_video, audit_storyboard_transitions

            vid_health = audit_rendered_video(target_out)
            spec_obj = None
            spec_yaml = Path(episode_dir) / "cards_spec.yaml"
            if spec_yaml.is_file():
                try:
                    import yaml
                    spec_obj = yaml.safe_load(spec_yaml.read_text(encoding="utf-8"))
                except Exception:
                    spec_obj = None
            trans_audit = audit_storyboard_transitions(sb, episode_dir, manifest=manifest, cards_spec=spec_obj)
        audit_p = target_out.parent / "render_audit.json"
        audit_p.write_text(
            json.dumps(
                {
                    "video": str(target_out),
                    "fps": eff_fps,
                    "overrides_applied": overrides_applied,
                    "partial_render": (
                        {"start_sec": round(start_sec, 3), "duration_sec": round(clip_dur, 3)}
                        if duration_sec is not None or start_sec > 0.0
                        else None
                    ),
                    "loudness_audit": loud,
                    "video_health": vid_health,
                    "transition_audit": trans_audit,
                    "rhythm_audit": trans_audit.get("rhythm_audit") if isinstance(trans_audit, dict) else None,
                    "transition_ledger": transition_ledger,
                    "motion_clip_eof_holds": motion_clip_eof_holds,
                    "dynamic_highlights_applied": dynamic_highlights_applied,
                    "subtle_ken_burns_enabled": bool(enable_subtle_ken_burns),
                    "avatar_audio_pulse_enabled": bool(enable_avatar_audio_pulse),
                    "studio_pulse_frames": int(studio_pulse_frames),
                    "ken_burns_clip_count": sum(1 for r_kb in kb_runs if r_kb["rendered"]),
                    "ken_burns_max_zoom": float(ken_burns_max_zoom) if enable_subtle_ken_burns else None,
                    "ken_burns_clips": [
                        {"asset": Path(r_kb["asset"]).name, "start_sec": round(r_kb["a"], 3), "end_sec": round(r_kb["b"], 3)}
                        for r_kb in kb_runs
                        if r_kb["rendered"]
                    ],
                },
                ensure_ascii=False,
                indent=2,
            ),
            encoding="utf-8",
        )
    except Exception:
        pass
    return target_out
