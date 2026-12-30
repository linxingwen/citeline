"""FCPXML 1.9 exporter for 《引线简报》 (`produce`) targeting DaVinci Resolve 18.6.6.

Strictly follows `docs/resolve_collaboration_spec.md` Resolve 18.6.6 safety redlines:
- Sequence: 1920x1080, 30fps (`FFVideoFormat1080p30`), `1-1-1 (Rec. 709)`, `tcFormat="NDF"`.
- `A1_VO` (`lane="-1"`): smart-cached 48kHz Stereo PCM16 WAV.
- Every still image `<asset>` (`.png`/`.jpg`/`.jpeg`/`.webp`/`.bmp`/`.tif`/`.tiff`) declares
  `duration="0s"` and uses `<media-rep kind="original-media" src="file://localhost/..."/>`.
- ZERO `<adjust-transform>` or `<adjust-blend>` keyframes are ever emitted on still clips
  (avoids the Resolve 18.6.6 `682563307` / 0%-opacity bug).
- Track layout (full 1920x1080 transparent RGBA parity with `renderer.py`):
  - `V1_BG` (Spine)          : Clean theme grid background PNG (`otio_assets/bg_produce_grid.png`)
  - `V2_CARDS` (`lane=1`)    : Pre-positioned 1920x1080 RGBA evidence/data/photo cards in left slot & Remotion MP4 clips
  - `V3_SUBTITLES` (`lane=2`): Quote-safe, <=24-char split transparent RGBA broadcast subtitle PNGs
  - `V4_AVATAR` (`lane=3`)   : Host avatar + halo + show title (centered on `host_center`, mirrored right-side on body)
  - `V5_CHAPTER_BAR` (`lane=4`): Bottom 68px chapter navigation bar with active chapter highlight & top progress line
  - `A1_VO` (`lane=-1`)      : 48kHz Stereo PCM16 WAV voiceover
  - External `.srt`          : UTF-8 subtitles with `<0.18s` micro-gap anti-flicker bridge

Standalone CLI:
    python -m citeline.produce.fcpxml_bridge --episode-dir <dir> [--out-dir <dir>] [--fcpxml-name <name>]
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import json
import sys
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any
from urllib.parse import urlparse
from urllib.request import url2pathname

import numpy as np
from PIL import Image, ImageDraw, ImageFilter, ImageFont

from citeline.commentary.fcpxml_bridge import generate_broadcast_subtitle_png
from citeline.commentary.otio_bridge import (
    DEFAULT_FPS,
    DEFAULT_PALETTE,
    _hex_to_rgb,
    export_srt,
    generate_grid_bg_png,
    path_to_file_uri,
    prepare_resolve_stereo_wav,
)
from citeline.produce.renderer import (
    _avatar_circle_geometry,
    _card_slot_rect,
    _parse_rgb_triplet,
    _split_subtitle_text_safely,
)

_STILL_EXTENSIONS = frozenset({".png", ".jpg", ".jpeg", ".webp", ".bmp", ".tif", ".tiff"})
_DEFAULT_LIGHT_BG = (244, 241, 234)       # #F4F1EA warm editorial paper
_DEFAULT_LIGHT_GRID = (229, 223, 211)     # #E5DFD3 subtle grid
_DEFAULT_ACCENT_RGB = (230, 138, 62)      # #E68A3E reference amber
_DEFAULT_CH_ACTIVE_BG = (57, 60, 112)     # #393c70 reference chapter highlight
_CANVAS_W = 1920
_CANVAS_H = 1080
_CHAPTER_BAR_H = 68

_CJK_FONT_CANDIDATES = (
    "C:/Windows/Fonts/msyhbd.ttc",
    "C:/Windows/Fonts/msyh.ttc",
    "C:/Windows/Fonts/simhei.ttf",
    "/System/Library/Fonts/PingFang.ttc",
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc",
    "/usr/share/fonts/truetype/noto/NotoSansCJK-Bold.ttc",
)


def _load_cjk_bold_font(size: int) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    for cand in _CJK_FONT_CANDIDATES:
        p = Path(cand)
        if p.is_file():
            try:
                return ImageFont.truetype(str(p), size=size)
            except Exception:
                continue
    return ImageFont.load_default()


def _parse_rgba_color(raw: str, fallback: tuple[int, int, int, int]) -> tuple[int, int, int, int]:
    s = str(raw or "").strip()
    if s.startswith("rgba(") and s.endswith(")"):
        parts = [p.strip() for p in s[5:-1].split(",")]
        if len(parts) == 4:
            try:
                r = max(0, min(255, int(float(parts[0]))))
                g = max(0, min(255, int(float(parts[1]))))
                b = max(0, min(255, int(float(parts[2]))))
                a = max(0, min(255, int(round(float(parts[3]) * 255.0))))
                return (r, g, b, a)
            except ValueError:
                pass
    if s.startswith("#"):
        rgb = _hex_to_rgb(s, fallback[:3])
        return (rgb[0], rgb[1], rgb[2], fallback[3])
    return fallback


def _ft(frames: int, fps: int) -> str:
    """Format an integer frame count as an exact FCPXML rational time string."""
    f = int(frames)
    if f == 0:
        return "0s"
    return f"{f}/{int(fps)}s"


def _fcpxml_src_uri(path: Path | str) -> str:
    """Format a local Windows/POSIX path as a Resolve 18.6-compatible FCPXML 1.9 URI."""
    uri = path_to_file_uri(path)
    if uri.startswith("file:///"):
        return "file://localhost/" + uri[len("file:///"):]
    return uri


def _is_cached_fresh(out_path: Path, src_path: Path | None = None) -> bool:
    if not out_path.is_file() or out_path.stat().st_size == 0:
        return False
    if src_path is not None and src_path.is_file():
        return out_path.stat().st_mtime >= src_path.stat().st_mtime
    return True


def resolve_produce_video_dir(episode_dir: Path) -> Path:
    """Locate the `produce` video output directory containing `manifest.json`."""
    ep_dir = Path(episode_dir)
    if (ep_dir / "manifest.json").is_file():
        return ep_dir
    if (ep_dir / "video" / "manifest.json").is_file():
        return ep_dir / "video"
    raise FileNotFoundError(
        f"No manifest.json found in {ep_dir} or {ep_dir / 'video'}"
    )


def _resolve_produce_audio_path(video_dir: Path, explicit: Path | None = None) -> Path | None:
    if explicit is not None:
        cand = Path(explicit)
        if cand.is_file():
            return cand
        cand_rel = video_dir / cand
        if cand_rel.is_file():
            return cand_rel
        return None
    for name in ("vo_mixed.wav", "vo.wav"):
        cand = video_dir / name
        if cand.is_file():
            return cand
    return None


def _resolve_image_ref_to_file(
    asset_key: str,
    ref_val: str,
    *,
    video_dir: Path,
    assets_dir: Path,
) -> Path | None:
    """Resolve a manifest image reference (relative path, file URI, abs path, or data URI) to a local file."""
    raw = str(ref_val or "").strip()
    if not raw:
        return None
    if raw.startswith("data:image/"):
        try:
            header, b64_data = raw.split(",", 1)
            mime_part = header.split(";", 1)[0].split("/", 1)[1].lower()
            ext = ".jpg" if mime_part in ("jpeg", "jpg") else (".webp" if mime_part == "webp" else ".png")
            data = base64.b64decode(b64_data)
            digest = hashlib.sha1(data).hexdigest()[:10]
            safe_key = "".join(ch if (ch.isalnum() or ch in ("_", "-")) else "_" for ch in asset_key)[:48] or "card"
            out_p = assets_dir / "inline_cards" / f"{safe_key}_{digest}{ext}"
            if not _is_cached_fresh(out_p):
                out_p.parent.mkdir(parents=True, exist_ok=True)
                out_p.write_bytes(data)
            return out_p
        except Exception:
            return None
    if raw.startswith("file://"):
        parsed = urlparse(raw)
        raw_path = url2pathname(parsed.path)
        if parsed.netloc and parsed.netloc not in ("", "localhost"):
            raw_path = f"//{parsed.netloc}{raw_path}"
        p = Path(raw_path)
        return p if p.is_file() else None
    p = Path(raw)
    if p.is_absolute():
        return p if p.is_file() else None
    for base in (video_dir, video_dir / "evidence_cards", video_dir.parent):
        cand = base / p
        if cand.is_file():
            return cand
    return None


def _compute_snapped_card_spans(
    sentences: list[dict[str, Any]],
    total_frames: int,
    fps: int,
) -> list[dict[str, Any]]:
    """Collapse consecutive sentences sharing `(chapter_id, asset_key, shot_type)` into snapped frame spans."""
    if not sentences or total_frames <= 0:
        return []
    ordered = sorted(sentences, key=lambda s: float(s.get("a", 0.0)))
    raw_runs: list[dict[str, Any]] = []
    for sent in ordered:
        ch_id = str(sent.get("chapter_id") or "")
        ak = str(sent.get("asset_key") or "").strip()
        st = str(sent.get("shot_type") or "").strip()
        a_sec = max(0.0, float(sent.get("a", 0.0)))
        b_sec = max(a_sec, float(sent.get("b", a_sec)))
        if raw_runs and raw_runs[-1]["chapter_id"] == ch_id and raw_runs[-1]["asset_key"] == ak and raw_runs[-1]["shot_type"] == st:
            raw_runs[-1]["end_sec"] = max(raw_runs[-1]["end_sec"], b_sec)
        else:
            raw_runs.append(
                {
                    "chapter_id": ch_id,
                    "asset_key": ak,
                    "shot_type": st,
                    "start_sec": a_sec,
                    "end_sec": b_sec,
                }
            )

    spans: list[dict[str, Any]] = []
    for idx, run in enumerate(raw_runs):
        sf = max(0, min(total_frames - 1, int(round(run["start_sec"] * fps))))
        if idx + 1 < len(raw_runs):
            next_sf = max(sf + 1, min(total_frames, int(round(raw_runs[idx + 1]["start_sec"] * fps))))
            ef = min(next_sf, max(sf + 1, int(round(run["end_sec"] * fps))))
            if 0 < (next_sf - ef) <= int(round(0.18 * fps)):
                ef = next_sf
        else:
            ef = min(total_frames, max(sf + 1, int(round(run["end_sec"] * fps))))
            if 0 < (total_frames - ef) <= int(round(0.25 * fps)):
                ef = total_frames
        if spans and sf < spans[-1]["end_frame"]:
            sf = spans[-1]["end_frame"]
        if ef <= sf:
            continue
        spans.append(
            {
                "index": len(spans),
                "chapter_id": run["chapter_id"],
                "asset_key": run["asset_key"],
                "shot_type": run["shot_type"],
                "start_frame": sf,
                "end_frame": ef,
                "duration_frames": ef - sf,
            }
        )
    return spans


def _compute_snapped_mode_spans(
    sentences: list[dict[str, Any]],
    total_frames: int,
    fps: int,
    key_fn: Any,
) -> list[tuple[int, int, Any]]:
    """Collapse consecutive sentences sharing `key_fn(sent)` into contiguous frame spans covering [0, total_frames]."""
    if not sentences or total_frames <= 0:
        return []
    ordered = sorted(sentences, key=lambda s: float(s.get("a", 0.0)))
    runs: list[tuple[float, float, Any]] = []
    for sent in ordered:
        k = key_fn(sent)
        a_sec = max(0.0, float(sent.get("a", 0.0)))
        b_sec = max(a_sec, float(sent.get("b", a_sec)))
        if runs and runs[-1][2] == k:
            runs[-1] = (runs[-1][0], max(runs[-1][1], b_sec), k)
        else:
            runs.append((a_sec, b_sec, k))

    out: list[tuple[int, int, Any]] = []
    for idx, (a_sec, _b_sec, k) in enumerate(runs):
        sf = 0 if idx == 0 else max(0, min(total_frames - 1, int(round(a_sec * fps))))
        ef = total_frames if idx + 1 == len(runs) else max(sf + 1, min(total_frames, int(round(runs[idx + 1][0] * fps))))
        if out and sf < out[-1][1]:
            sf = out[-1][1]
        if ef <= sf:
            continue
        out.append((sf, ef, k))
    return out


def _compose_positioned_card_png(
    src_path: Path,
    out_path: Path,
    *,
    visual_theme: str,
    is_transparent: bool,
    width: int = _CANVAS_W,
    height: int = _CANVAS_H,
) -> Path:
    """Pre-composite a card image onto a 1920x1080 transparent RGBA PNG at `renderer.py`'s exact card slot."""
    out_path.parent.mkdir(parents=True, exist_ok=True)
    card_x, card_y, card_w, card_h = _card_slot_rect(visual_theme, width=width, height=height)
    night = visual_theme == "deep_dive_night"
    radius = 10 if night else 6
    pad = 4

    canvas = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    with Image.open(src_path) as raw_im:
        im = raw_im.convert("RGBA")
        iw, ih = im.size
        if iw <= 0 or ih <= 0:
            canvas.save(out_path, "PNG")
            return out_path
        inner_w = max(1, card_w - pad * 2)
        inner_h = max(1, card_h - pad * 2)
        scale = min(inner_w / float(iw), inner_h / float(ih))
        dw = max(1, int(round(iw * scale)))
        dh = max(1, int(round(ih * scale)))
        resized = im.resize((dw, dh), Image.Resampling.LANCZOS)
        dx = card_x + (card_w - dw) // 2
        dy = card_y + (card_h - dh) // 2

    if is_transparent:
        canvas.alpha_composite(resized, (dx, dy))
        canvas.save(out_path, "PNG")
        return out_path

    # Soft drop shadow + rounded white card backing matching `drawEvidenceCard`
    shadow_layer = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    s_draw = ImageDraw.Draw(shadow_layer)
    s_alpha = 115 if night else 38
    s_rgb = (0, 0, 0) if night else (35, 28, 20)
    s_draw.rounded_rectangle(
        (card_x, card_y + 8, card_x + card_w, card_y + card_h + 8),
        radius=radius,
        fill=(s_rgb[0], s_rgb[1], s_rgb[2], s_alpha),
    )
    shadow_layer = shadow_layer.filter(ImageFilter.GaussianBlur(radius=14 if night else 11))
    canvas = Image.alpha_composite(canvas, shadow_layer)

    mask = Image.new("L", (card_w, card_h), 0)
    ImageDraw.Draw(mask).rounded_rectangle((0, 0, card_w, card_h), radius=radius, fill=255)
    card_bg = Image.new("RGBA", (card_w, card_h), (255, 255, 255, 255))
    inner_dx = dx - card_x
    inner_dy = dy - card_y
    card_bg.alpha_composite(resized, (inner_dx, inner_dy))
    canvas.paste(card_bg, (card_x, card_y), mask)
    canvas.save(out_path, "PNG")
    return out_path


def _generate_avatar_overlay_png(
    out_path: Path,
    *,
    avatar_path: Path | None,
    visual_theme: str,
    show_name: str,
    glow_rgb: tuple[int, int, int],
    title_stroke_rgba: tuple[int, int, int, int],
    centered: bool,
    width: int = _CANVAS_W,
    height: int = _CANVAS_H,
) -> Path:
    """Render a 1920x1080 transparent RGBA host avatar overlay matching `drawRightPanel`."""
    out_path.parent.mkdir(parents=True, exist_ok=True)
    night = visual_theme == "deep_dive_night"
    cx, cy, r = _avatar_circle_geometry(visual_theme, centered=centered, width=width, height=height)
    glow_r = 340 if centered else (96 if night else 240)
    inner_glow_r = 60 if centered else (14 if night else 36)
    g_rgb = (56, 189, 248) if night else glow_rgb
    peak_a = 0.36 if night else 0.44
    mid_a = 0.12 if night else 0.16

    canvas = Image.new("RGBA", (width, height), (0, 0, 0, 0))

    # Radial glow halo
    x0 = max(0, cx - glow_r)
    x1 = min(width, cx + glow_r)
    y0 = max(0, cy - glow_r)
    y1 = min(height, cy + glow_r)
    if x1 > x0 and y1 > y0:
        yy, xx = np.ogrid[y0:y1, x0:x1]
        dist = np.sqrt((xx - cx).astype(np.float32) ** 2 + (yy - cy).astype(np.float32) ** 2)
        t = np.clip((dist - inner_glow_r) / max(1.0, float(glow_r - inner_glow_r)), 0.0, 1.0)
        alpha_f = np.where(
            t <= 0.58,
            peak_a + (mid_a - peak_a) * (t / 0.58),
            mid_a * (1.0 - (t - 0.58) / 0.42),
        )
        alpha_u8 = np.clip(alpha_f * 255.0, 0, 255).astype(np.uint8)
        patch = np.zeros((y1 - y0, x1 - x0, 4), dtype=np.uint8)
        patch[..., 0] = g_rgb[0]
        patch[..., 1] = g_rgb[1]
        patch[..., 2] = g_rgb[2]
        patch[..., 3] = alpha_u8
        canvas.alpha_composite(Image.fromarray(patch, "RGBA"), (x0, y0))

    # Crisp static ring border around avatar (matches the resting glow ring)
    ring_layer = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    r_draw = ImageDraw.Draw(ring_layer)
    r_draw.ellipse(
        (cx - r - 4, cy - r - 4, cx + r + 4, cy + r + 4),
        outline=(g_rgb[0], g_rgb[1], g_rgb[2], 195),
        width=4 if not centered else 5,
    )
    canvas = Image.alpha_composite(canvas, ring_layer)

    # Floating show title directly above circular avatar
    if centered or not night:
        label = (show_name or "引线简报").strip()
        font_sz = 38 if centered else 28
        stroke_w = 5 if centered else 4
        font = _load_cjk_bold_font(font_sz)
        t_layer = Image.new("RGBA", (width, height), (0, 0, 0, 0))
        t_draw = ImageDraw.Draw(t_layer)
        stroke_col = (15, 23, 42, 217) if night else title_stroke_rgba
        ty = cy - r - (52 if centered else 44)
        t_draw.text(
            (cx, ty),
            label,
            font=font,
            fill=(255, 253, 248, 255),
            anchor="mm",
            stroke_width=stroke_w,
            stroke_fill=stroke_col,
        )
        canvas = Image.alpha_composite(canvas, t_layer)

    # Circular white backing
    disc = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    d_draw = ImageDraw.Draw(disc)
    d_draw.ellipse((cx - r, cy - r, cx + r, cy + r), fill=(255, 250, 243, 255))
    canvas = Image.alpha_composite(canvas, disc)

    # Avatar artwork clipped to circle (mirrored horizontally on right slot to face news card)
    if avatar_path is not None and avatar_path.is_file():
        with Image.open(avatar_path) as av_raw:
            av = av_raw.convert("RGBA")
            if not centered:
                av = av.transpose(Image.Transpose.FLIP_LEFT_RIGHT)
            ir = max(4, r - 2)
            d = ir * 2
            aw_src, ah_src = av.size
            if ah_src > aw_src * 1.15:
                s = (d / float(aw_src)) * 0.88
                aw = max(1, int(round(aw_src * s)))
                ah = max(1, int(round(ah_src * s)))
                av_r = av.resize((aw, ah), Image.Resampling.LANCZOS)
                paste_x = cx - int(round(aw * 0.50))
                paste_y = cy - r + int(round(r * 0.14))
            else:
                s = max(d / float(aw_src), d / float(ah_src))
                aw = max(1, int(round(aw_src * s)))
                ah = max(1, int(round(ah_src * s)))
                av_r = av.resize((aw, ah), Image.Resampling.LANCZOS)
                paste_x = cx - aw // 2
                paste_y = cy - ah // 2

            holder = Image.new("RGBA", (width, height), (0, 0, 0, 0))
            holder.alpha_composite(av_r, (paste_x, paste_y))
            cmask = Image.new("L", (width, height), 0)
            ImageDraw.Draw(cmask).ellipse((cx - ir, cy - ir, cx + ir, cy + ir), fill=255)
            # Combine avatar alpha with circular mask
            h_arr = np.array(holder, dtype=np.uint8)
            m_arr = np.array(cmask, dtype=np.float32) / 255.0
            h_arr[..., 3] = np.clip(h_arr[..., 3].astype(np.float32) * m_arr, 0, 255).astype(np.uint8)
            canvas = Image.alpha_composite(canvas, Image.fromarray(h_arr, "RGBA"))
    else:
        lbl_font = _load_cjk_bold_font(20 if (night and not centered) else 34)
        fb = Image.new("RGBA", (width, height), (0, 0, 0, 0))
        ImageDraw.Draw(fb).text((cx, cy), (show_name or "简报")[:2], font=lbl_font, fill=(24, 26, 31, 255), anchor="mm")
        canvas = Image.alpha_composite(canvas, fb)

    canvas.save(out_path, "PNG")
    return out_path


def _get_chapter_spans(manifest: dict[str, Any], total_dur: float) -> list[dict[str, Any]]:
    """Mirror `getChapterSpans()` from `renderer.py` Canvas JS."""
    chapters = manifest.get("chapters") or []
    sentences = sorted(manifest.get("sentences") or [], key=lambda s: float(s.get("a", 0.0)))
    if not chapters:
        return []
    label_map = {str(c.get("chapter_id") or ""): str(c.get("label") or c.get("title") or "") for c in chapters}
    raw_bounds: dict[str, tuple[float, float]] = {}
    for s in sentences:
        cid = str(s.get("chapter_id") or "")
        if not cid:
            continue
        a = max(0.0, float(s.get("a", 0.0)))
        b = max(a, float(s.get("b", a)))
        if cid not in raw_bounds:
            raw_bounds[cid] = (a, b)
        else:
            raw_bounds[cid] = (min(raw_bounds[cid][0], a), max(raw_bounds[cid][1], b))

    spans: list[dict[str, Any]] = []
    for c in chapters:
        cid = str(c.get("chapter_id") or "")
        if cid in raw_bounds:
            st, en = raw_bounds[cid]
            spans.append({"chapter_id": cid, "label": label_map.get(cid, cid), "start": st, "end": en})
    if not spans:
        seg = total_dur / float(len(chapters))
        return [
            {
                "chapter_id": str(c.get("chapter_id") or ""),
                "label": str(c.get("label") or c.get("title") or ""),
                "start": i * seg,
                "end": (i + 1) * seg,
            }
            for i, c in enumerate(chapters)
        ]
    spans[0]["start"] = 0.0
    for i in range(len(spans) - 1):
        mid = spans[i + 1]["start"]
        spans[i]["end"] = mid
    spans[-1]["end"] = total_dur
    return spans


def _generate_chapter_bar_png(
    out_path: Path,
    *,
    chapter_spans: list[dict[str, Any]],
    total_dur: float,
    active_chapter_id: str | None,
    active_bg_rgb: tuple[int, int, int],
    accent_rgb: tuple[int, int, int],
    width: int = _CANVAS_W,
    height: int = _CANVAS_H,
) -> Path:
    """Render a 1920x1080 transparent RGBA PNG containing the bottom 68px chapter navigation bar."""
    out_path.parent.mkdir(parents=True, exist_ok=True)
    canvas = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    draw = ImageDraw.Draw(canvas)
    bar_y = height - _CHAPTER_BAR_H
    draw.rectangle((0, bar_y, width, height), fill=(20, 22, 26, 255))

    total = max(1.0, float(total_dur))
    n = len(chapter_spans)
    base_font_px = 16 if n >= 8 else (18 if n >= 7 else (21 if n >= 5 else 24))
    font_cache: dict[int, Any] = {}

    def _font(px: int) -> Any:
        if px not in font_cache:
            font_cache[px] = _load_cjk_bold_font(px)
        return font_cache[px]

    for i, ch in enumerate(chapter_spans):
        sx = (float(ch["start"]) / total) * width
        seg_w = ((float(ch["end"]) - float(ch["start"])) / total) * width
        ex = sx + seg_w
        is_act = active_chapter_id is not None and ch["chapter_id"] == active_chapter_id
        if is_act:
            draw.rectangle((sx, bar_y + 4, ex, height), fill=(active_bg_rgb[0], active_bg_rgb[1], active_bg_rgb[2], 255))
        if i > 0:
            dx = int(round(sx)) - 1
            draw.rectangle((dx, bar_y + 10, dx + 2, height - 10), fill=(43, 48, 58, 255))
        seg_px = min(base_font_px, 17) if seg_w < 180 else base_font_px
        col = (255, 255, 255, 255) if is_act else (163, 170, 181, 255)
        draw.text(
            (sx + seg_w / 2.0, bar_y + _CHAPTER_BAR_H / 2.0 + 2),
            str(ch.get("label") or ""),
            font=_font(seg_px),
            fill=col,
            anchor="mm",
        )

    # Top thin divider track + active chapter fill segment
    draw.rectangle((0, bar_y, width, bar_y + 4), fill=(43, 48, 58, 255))
    if active_chapter_id is not None:
        for ch in chapter_spans:
            if ch["chapter_id"] == active_chapter_id:
                ex = (float(ch["end"]) / total) * width
                draw.rectangle((0, bar_y, ex, bar_y + 4), fill=(accent_rgb[0], accent_rgb[1], accent_rgb[2], 255))
                break

    canvas.save(out_path, "PNG")
    return out_path


def _expand_subtitle_cues(sentences: list[dict[str, Any]], *, max_chars: int = 24) -> list[dict[str, Any]]:
    """Split long sentence cues into quote-safe, <=24-char mobile-friendly subtitle cues with proportional timing."""
    expanded: list[dict[str, Any]] = []
    for s in sorted(sentences, key=lambda x: float(x.get("a", 0.0))):
        raw_txt = str(s.get("text") or "").strip()
        if not raw_txt:
            continue
        a = float(s.get("a", 0.0))
        b = max(a, float(s.get("b", a)))
        parts = _split_subtitle_text_safely(raw_txt, max_plain_chars=max_chars)
        if not parts:
            parts = [raw_txt]
        if len(parts) == 1:
            expanded.append({"a": a, "b": b, "text": parts[0]})
            continue
        weights = [max(1, len(p)) for p in parts]
        total_w = float(sum(weights))
        dur = max(0.1, b - a)
        cur = a
        for i, (part, w) in enumerate(zip(parts, weights)):
            nxt = b if i == len(parts) - 1 else (cur + dur * (w / total_w))
            expanded.append({"a": cur, "b": nxt, "text": part})
            cur = nxt
    return expanded


def export_produce_fcpxml(
    *,
    episode_dir: Path,
    out_dir: Path | None = None,
    manifest_path: Path | None = None,
    audio_path: Path | None = None,
    fps: int | None = None,
    include_progress_bar: bool = True,
    include_broadcast_subtitles: bool = True,
    fcpxml_name: str | None = None,
    srt_name: str | None = None,
    reuse_cached_media: bool = True,
) -> dict[str, Any]:
    """Export a DaVinci Resolve 18.6.6-safe multi-track FCPXML 1.9 + UTF-8 `.srt` for a 《引线简报》 episode."""
    ep_dir = Path(episode_dir)
    if manifest_path is not None:
        m_path = Path(manifest_path)
        video_dir = m_path.parent
    else:
        video_dir = resolve_produce_video_dir(ep_dir)
        m_path = video_dir / "manifest.json"

    manifest = json.loads(m_path.read_text(encoding="utf-8"))
    sentences: list[dict[str, Any]] = [dict(s) for s in (manifest.get("sentences") or [])]
    full_duration = float(manifest.get("duration") or 0.0)
    if full_duration <= 0.0 and sentences:
        full_duration = max(float(s.get("b", 0.0)) for s in sentences)
    if full_duration <= 0.0:
        raise ValueError(f"Manifest has non-positive duration: {m_path}")

    eff_fps = int(fps or DEFAULT_FPS)
    if eff_fps <= 0:
        eff_fps = DEFAULT_FPS
    total_frames = max(1, int(round(full_duration * eff_fps)))

    target_dir = Path(out_dir) if out_dir is not None else (video_dir / "otio")
    assets_dir = target_dir / "otio_assets"
    assets_dir.mkdir(parents=True, exist_ok=True)

    visual_theme = str(manifest.get("visual_theme") or "reference_paper").strip()
    pal_dict = manifest.get("palette") or {}
    if visual_theme == "deep_dive_night":
        default_bg = DEFAULT_PALETTE["paper_bg"]
        default_grid = DEFAULT_PALETTE["paper_grid"]
    else:
        default_bg = _DEFAULT_LIGHT_BG
        default_grid = _DEFAULT_LIGHT_GRID
    paper_bg = _hex_to_rgb(str(pal_dict.get("paper_bg") or pal_dict.get("bg_color") or ""), default_bg)
    paper_grid = _hex_to_rgb(str(pal_dict.get("paper_grid") or ""), default_grid)
    accent_rgb = _hex_to_rgb(str(pal_dict.get("accent_color") or ""), _DEFAULT_ACCENT_RGB)
    glow_rgb = _parse_rgb_triplet(str(pal_dict.get("accent_glow_rgb") or ""), fallback=accent_rgb)
    ch_active_rgb = _hex_to_rgb(str(pal_dict.get("chapter_active_bg") or ""), _DEFAULT_CH_ACTIVE_BG)
    title_stroke_rgba = _parse_rgba_color(str(pal_dict.get("title_stroke_rgba") or ""), (104, 82, 156, 166))
    show_name = str(manifest.get("show_name") or manifest.get("badge_title") or "引线简报")
    transparent_cards = {str(k) for k in (manifest.get("transparent_cards") or [])}

    # FCPXML 1.9 root & resources
    fcpxml = ET.Element("fcpxml", {"version": "1.9"})
    resources = ET.SubElement(fcpxml, "resources")
    ET.SubElement(
        resources,
        "format",
        {
            "id": "r1",
            "name": f"FFVideoFormat1080p{eff_fps}",
            "frameDuration": f"1/{eff_fps}s",
            "width": str(_CANVAS_W),
            "height": str(_CANVAS_H),
            "colorSpace": "1-1-1 (Rec. 709)",
        },
    )

    asset_map: dict[str, str] = {}
    next_rid = 2

    def register_asset(
        path: Path,
        *,
        has_video: bool = True,
        has_audio: bool = False,
        duration_frames: int | None = None,
    ) -> str:
        nonlocal next_rid
        key = str(path.resolve()) if path.exists() else str(path)
        if key in asset_map:
            return asset_map[key]
        rid = f"r{next_rid}"
        next_rid += 1
        dur_f = int(duration_frames if duration_frames is not None else total_frames)
        is_still_asset = has_video and (not has_audio) and (path.suffix.lower() in _STILL_EXTENSIONS)
        attrs: dict[str, str] = {
            "id": rid,
            "name": path.name,
            "start": "0s",
            "duration": "0s" if is_still_asset else _ft(max(1, dur_f), eff_fps),
            "hasVideo": "1" if has_video else "0",
            "hasAudio": "1" if has_audio else "0",
        }
        if has_video:
            attrs["format"] = "r1"
        if has_audio:
            attrs["audioSources"] = "1"
            attrs["audioChannels"] = "2"
            attrs["audioRate"] = "48000"
        asset_el = ET.SubElement(resources, "asset", attrs)
        ET.SubElement(
            asset_el,
            "media-rep",
            {"kind": "original-media", "src": _fcpxml_src_uri(path)},
        )
        asset_map[key] = rid
        return rid

    ep_stem = video_dir.parent.name if video_dir.name == "video" and video_dir.parent.name else video_dir.name
    timeline_name = str(manifest.get("topic_id") or ep_stem)

    # V1_BG (Spine)
    bg_png = assets_dir / "bg_produce_grid.png"
    if not (reuse_cached_media and _is_cached_fresh(bg_png)):
        bg_png = generate_grid_bg_png(bg_png, paper_bg=paper_bg, paper_grid=paper_grid)
    bg_rid = register_asset(bg_png, has_video=True, duration_frames=total_frames)

    lib = ET.SubElement(fcpxml, "library")
    evt = ET.SubElement(lib, "event", {"name": ep_stem})
    proj = ET.SubElement(evt, "project", {"name": timeline_name})
    seq = ET.SubElement(
        proj,
        "sequence",
        {
            "format": "r1",
            "duration": _ft(total_frames, eff_fps),
            "tcStart": "0s",
            "tcFormat": "NDF",
            "audioLayout": "stereo",
            "audioRate": "48k",
        },
    )
    spine = ET.SubElement(seq, "spine")
    spine_clip = ET.SubElement(
        spine,
        "video",
        {
            "ref": bg_rid,
            "offset": "0s",
            "name": "bg_produce_grid",
            "start": "0s",
            "duration": _ft(total_frames, eff_fps),
        },
    )

    # V2_CARDS (lane="1"): pre-positioned 1920x1080 RGBA cards matching `renderer.py` left-70% slot
    images_map = manifest.get("images") or {}
    motion_clips_map = manifest.get("motion_clips") or {}
    pos_cards_dir = assets_dir / "positioned_cards"
    resolved_cards: dict[str, tuple[Path, bool]] = {}
    spans = _compute_snapped_card_spans(sentences, total_frames, eff_fps)
    card_clip_count = 0

    for sp in spans:
        if sp["shot_type"] == "host_center":
            continue
        ak = sp["asset_key"]
        if not ak:
            continue
        if ak not in resolved_cards:
            mc_raw = motion_clips_map.get(ak) if isinstance(motion_clips_map, dict) else None
            if mc_raw:
                mc_p = Path(str(mc_raw))
                if not mc_p.is_absolute():
                    mc_p = video_dir / mc_p
                if mc_p.is_file() and mc_p.stat().st_size > 0:
                    resolved_cards[ak] = (mc_p, True)
            if ak not in resolved_cards:
                img_ref = images_map.get(ak)
                img_p = _resolve_image_ref_to_file(
                    ak,
                    str(img_ref or ""),
                    video_dir=video_dir,
                    assets_dir=assets_dir,
                )
                if img_p is not None and img_p.is_file():
                    safe_key = "".join(ch if (ch.isalnum() or ch in ("_", "-")) else "_" for ch in ak)[:48] or "card"
                    h_tag = hashlib.sha1(f"{visual_theme}|{int(ak in transparent_cards)}|{img_p}".encode("utf-8")).hexdigest()[:8]
                    pos_p = pos_cards_dir / f"{safe_key}_{h_tag}.png"
                    if not (reuse_cached_media and _is_cached_fresh(pos_p, img_p)):
                        _compose_positioned_card_png(
                            img_p,
                            pos_p,
                            visual_theme=visual_theme,
                            is_transparent=(ak in transparent_cards),
                        )
                    resolved_cards[ak] = (pos_p, False)
        entry = resolved_cards.get(ak)
        if entry is None:
            continue
        media_p, is_motion = entry
        is_still = (not is_motion) and (media_p.suffix.lower() in _STILL_EXTENSIONS)
        c_rid = register_asset(
            media_p,
            has_video=True,
            duration_frames=total_frames if is_still else sp["duration_frames"],
        )
        tag = "video" if is_still else "asset-clip"
        ET.SubElement(
            spine_clip,
            tag,
            {
                "ref": c_rid,
                "lane": "1",
                "offset": _ft(sp["start_frame"], eff_fps),
                "name": f"card_{sp['index']:03d}_{ak[:32]}",
                "start": "0s",
                "duration": _ft(sp["duration_frames"], eff_fps),
            },
        )
        card_clip_count += 1

    # V4_AVATAR (lane="3"): centered on `host_center`, mirrored right-side on body
    avatar_src = _resolve_image_ref_to_file(
        "__host_avatar__",
        str(images_map.get("__host_avatar__") or ""),
        video_dir=video_dir,
        assets_dir=assets_dir,
    )
    av_center_png = assets_dir / "avatar_center.png"
    av_side_png = assets_dir / "avatar_side.png"
    if not (reuse_cached_media and _is_cached_fresh(av_center_png, avatar_src)):
        _generate_avatar_overlay_png(
            av_center_png,
            avatar_path=avatar_src,
            visual_theme=visual_theme,
            show_name=show_name,
            glow_rgb=glow_rgb,
            title_stroke_rgba=title_stroke_rgba,
            centered=True,
        )
    if not (reuse_cached_media and _is_cached_fresh(av_side_png, avatar_src)):
        _generate_avatar_overlay_png(
            av_side_png,
            avatar_path=avatar_src,
            visual_theme=visual_theme,
            show_name=show_name,
            glow_rgb=glow_rgb,
            title_stroke_rgba=title_stroke_rgba,
            centered=False,
        )
    av_center_rid = register_asset(av_center_png, has_video=True, duration_frames=total_frames)
    av_side_rid = register_asset(av_side_png, has_video=True, duration_frames=total_frames)
    avatar_spans = _compute_snapped_mode_spans(
        sentences,
        total_frames,
        eff_fps,
        lambda s: str(s.get("shot_type") or "") == "host_center",
    )
    avatar_clip_count = 0
    for idx_a, (sf, ef, is_centered) in enumerate(avatar_spans, start=1):
        ET.SubElement(
            spine_clip,
            "video",
            {
                "ref": av_center_rid if is_centered else av_side_rid,
                "lane": "3",
                "offset": _ft(sf, eff_fps),
                "name": f"avatar_{idx_a:02d}_{'center' if is_centered else 'side'}",
                "start": "0s",
                "duration": _ft(max(1, ef - sf), eff_fps),
            },
        )
        avatar_clip_count += 1

    # V5_CHAPTER_BAR (lane="4"): bottom 68px dark chapter nav bar with active highlight
    chapter_bar_clip_count = 0
    has_progress_bar = False
    if include_progress_bar and manifest.get("show_chapter_bar", True) and full_duration > 0.0:
        ch_dir = assets_dir / "chapter_bars"
        ch_spans = _get_chapter_spans(manifest, total_frames / float(eff_fps))
        bar_mode_spans = _compute_snapped_mode_spans(
            sentences,
            total_frames,
            eff_fps,
            lambda s: None if str(s.get("shot_type") or "") == "host_center" else (str(s.get("chapter_id") or "") or None),
        )
        bar_rid_cache: dict[str | None, str] = {}
        for idx_c, (sf, ef, act_ch) in enumerate(bar_mode_spans, start=1):
            if act_ch not in bar_rid_cache:
                fname = "bar_neutral.png" if act_ch is None else f"bar_{act_ch}.png"
                bar_png = ch_dir / fname
                if not (reuse_cached_media and _is_cached_fresh(bar_png)):
                    _generate_chapter_bar_png(
                        bar_png,
                        chapter_spans=ch_spans,
                        total_dur=total_frames / float(eff_fps),
                        active_chapter_id=act_ch,
                        active_bg_rgb=ch_active_rgb,
                        accent_rgb=accent_rgb,
                    )
                bar_rid_cache[act_ch] = register_asset(bar_png, has_video=True, duration_frames=total_frames)
            ET.SubElement(
                spine_clip,
                "video",
                {
                    "ref": bar_rid_cache[act_ch],
                    "lane": "4",
                    "offset": _ft(sf, eff_fps),
                    "name": f"chapter_bar_{idx_c:02d}_{act_ch or 'neutral'}",
                    "start": "0s",
                    "duration": _ft(max(1, ef - sf), eff_fps),
                },
            )
            chapter_bar_clip_count += 1
        has_progress_bar = chapter_bar_clip_count > 0

    # V3_SUBTITLES (lane="2"): quote-safe, <=24-char split transparent RGBA broadcast subtitle PNGs
    broadcast_sub_count = 0
    split_cues = _expand_subtitle_cues(sentences, max_chars=24)
    if include_broadcast_subtitles and split_cues:
        subs_dir = assets_dir / "subs"
        subs_dir.mkdir(parents=True, exist_ok=True)
        sub_font_cache: dict[int, Any] = {}
        sub_spans: list[tuple[int, int, str]] = []
        for cue in split_cues:
            sf = max(0, min(total_frames - 1, int(round(float(cue["a"]) * eff_fps))))
            ef = max(sf + 1, min(total_frames, int(round(float(cue["b"]) * eff_fps))))
            sub_spans.append((sf, ef, str(cue["text"])))

        gap_thr_f = int(round(0.18 * eff_fps))
        bridged: list[tuple[int, int, str]] = []
        for idx_s, (sf, ef, raw_txt) in enumerate(sub_spans):
            if bridged and sf < bridged[-1][1]:
                sf = bridged[-1][1]
            if sf >= ef:
                continue
            if idx_s + 1 < len(sub_spans):
                next_sf = sub_spans[idx_s + 1][0]
                if 0 < (next_sf - ef) <= gap_thr_f:
                    ef = next_sf
            bridged.append((sf, ef, raw_txt))

        for idx_b, (sf, ef, raw_txt) in enumerate(bridged, start=1):
            h_key = hashlib.sha1(raw_txt.encode("utf-8")).hexdigest()[:10]
            sub_png_p = subs_dir / f"sub_{idx_b:04d}_{h_key}.png"
            if reuse_cached_media and _is_cached_fresh(sub_png_p):
                sub_png: Path | None = sub_png_p
            else:
                sub_png = generate_broadcast_subtitle_png(raw_txt, sub_png_p, font_cache=sub_font_cache)
            if sub_png is None:
                continue
            s_rid = register_asset(sub_png, has_video=True, duration_frames=total_frames)
            ET.SubElement(
                spine_clip,
                "video",
                {
                    "ref": s_rid,
                    "lane": "2",
                    "offset": _ft(sf, eff_fps),
                    "name": f"sub_{idx_b:04d}",
                    "start": "0s",
                    "duration": _ft(max(1, ef - sf), eff_fps),
                },
            )
            broadcast_sub_count += 1

    # A1_VO (lane="-1"): smart-cached 48kHz Stereo PCM16 WAV
    a_src = _resolve_produce_audio_path(video_dir, audio_path)
    a_use = a_src
    if a_src is not None and a_src.is_file():
        st_out = assets_dir / f"{a_src.stem}_48k_stereo.wav"
        if reuse_cached_media and _is_cached_fresh(st_out, a_src):
            a_use = st_out
        else:
            a_use = prepare_resolve_stereo_wav(a_src, st_out, sample_rate=48000)
    has_audio = False
    if a_use is not None and a_use.is_file():
        a_rid = register_asset(a_use, has_video=False, has_audio=True, duration_frames=total_frames)
        ET.SubElement(
            spine_clip,
            "asset-clip",
            {
                "ref": a_rid,
                "lane": "-1",
                "offset": "0s",
                "name": a_use.stem,
                "start": "0s",
                "duration": _ft(total_frames, eff_fps),
                "audioRole": "dialogue",
            },
        )
        has_audio = True

    ET.indent(fcpxml, space="  ")
    xml_body = ET.tostring(fcpxml, encoding="unicode")
    full_xml = '<?xml version="1.0" encoding="UTF-8"?>\n<!DOCTYPE fcpxml>\n' + xml_body + "\n"

    fcpxml_path = target_dir / (fcpxml_name or f"{ep_stem}.fcpxml")
    srt_path = target_dir / (srt_name or f"{ep_stem}.srt")
    fcpxml_path.write_text(full_xml, encoding="utf-8")
    _, subtitle_count = export_srt(split_cues or sentences, srt_path)

    return {
        "ok": True,
        "pipeline": "produce",
        "fcpxml_path": str(fcpxml_path),
        "srt_path": str(srt_path),
        "fps": eff_fps,
        "total_frames": total_frames,
        "duration_sec": round(full_duration, 3),
        "card_clip_count": card_clip_count,
        "avatar_clip_count": avatar_clip_count,
        "chapter_bar_clip_count": chapter_bar_clip_count,
        "broadcast_sub_count": broadcast_sub_count,
        "has_progress_bar": has_progress_bar,
        "has_audio": has_audio,
        "subtitle_count": subtitle_count,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m citeline.produce.fcpxml_bridge",
        description="Export DaVinci Resolve 18.6.6-safe FCPXML 1.9 + UTF-8 SRT for a 《引线简报》 episode.",
    )
    parser.add_argument("--episode-dir", type=Path, required=True, help="Episode dir (or video/ dir containing manifest.json)")
    parser.add_argument("--out-dir", type=Path, default=None, help="Output directory (default: <video_dir>/otio)")
    parser.add_argument("--manifest", type=Path, default=None, help="Optional explicit manifest.json path")
    parser.add_argument("--audio", type=Path, default=None, help="Optional explicit audio WAV path")
    parser.add_argument("--fps", type=int, default=DEFAULT_FPS, help="Timeline FPS (default: 30)")
    parser.add_argument("--fcpxml-name", default=None, help="Optional output .fcpxml filename (e.g. yinxian10_v02.fcpxml)")
    parser.add_argument("--srt-name", default=None, help="Optional output .srt filename")
    parser.add_argument("--no-progress-bar", action="store_true", help="Skip rendering V5_CHAPTER_BAR PNGs")
    parser.add_argument("--no-broadcast-subtitles", action="store_true", help="Skip rendering V3_SUBTITLES RGBA PNGs")
    parser.add_argument("--no-cache", action="store_true", help="Force regenerate derived media assets")
    args = parser.parse_args(argv)

    result = export_produce_fcpxml(
        episode_dir=args.episode_dir,
        out_dir=args.out_dir,
        manifest_path=args.manifest,
        audio_path=args.audio,
        fps=args.fps,
        include_progress_bar=not args.no_progress_bar,
        include_broadcast_subtitles=not args.no_broadcast_subtitles,
        fcpxml_name=args.fcpxml_name,
        srt_name=args.srt_name,
        reuse_cached_media=not args.no_cache,
    )
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


__all__ = [
    "export_produce_fcpxml",
    "resolve_produce_video_dir",
]

if __name__ == "__main__":
    raise SystemExit(main())
