"""Native animated FCPXML 1.9 exporter for DaVinci Resolve 18.6.

Restores editorial animations natively inside DaVinci Resolve:
- Crossfades, studio card 16px rise-in, Focus zoom-in, and restrained Ken Burns
  push-in via FCPXML `<adjust-transform>` and `<adjust-blend>` keyframes driven
  by the extensible `config/resolve_motion_presets.yaml` registry.
- Sequential multi-line highlighter sweeps (and indigo underline sweeps) via
  lightweight ~15-frame transparent `qtrle` RGBA `.mov` micro-clips followed by
  static RGBA hold PNGs on `lane="2"`.
- Smooth 30fps `progress_bar_smooth.mov` on `lane="5"` (smart-cached).
- Broadcast 48kHz Stereo PCM16 WAV on `lane="-1"` (smart-cached).
"""

from __future__ import annotations

import json
import shutil
import subprocess
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any
from urllib.parse import quote

from PIL import Image, ImageDraw, ImageFilter

from citeline.commentary.otio_bridge import (
    DEFAULT_FPS,
    DEFAULT_PALETTE,
    _build_full_palette,
    _compute_chapter_spans,
    _hex_to_rgb,
    _load_commentary_profile,
    _resolve_audio_path,
    _resolve_episode_path,
    _resolve_manifest_path,
    compute_snapped_shot_spans,
    export_srt,
    generate_avatars_overlay_png,
    generate_chrome_overlay_png,
    generate_grid_bg_png,
    generate_highlight_overlay_png,
    generate_progress_bar_mov,
    generate_studio_framed_card_png,
    path_to_file_uri,
    prepare_resolve_stereo_wav,
)
from citeline.commentary.resolve_presets import (
    load_motion_presets,
    select_highlight_preset,
    select_shot_motion_preset,
)

_STILL_EXTENSIONS = frozenset({".png", ".jpg", ".jpeg", ".webp", ".bmp"})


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


def _add_keyframe_param(
    parent: ET.Element,
    name: str,
    keyframes: list[tuple[int, str]],
    fps: int,
) -> None:
    """Attach an FCPXML `<param name=...><keyframeAnimation>...</keyframeAnimation></param>`."""
    if not keyframes:
        return
    param = ET.SubElement(parent, "param", {"name": name})
    kf_anim = ET.SubElement(param, "keyframeAnimation")
    for frame_val, val_str in keyframes:
        ET.SubElement(
            kf_anim,
            "keyframe",
            {"time": _ft(frame_val, fps), "value": val_str},
        )


def _apply_motion_preset_xml(
    clip_el: ET.Element,
    preset_cfg: dict[str, Any],
    dur_frames: int,
    fps: int,
    *,
    is_still: bool = True,
) -> bool:
    """Attach `<adjust-transform>` and `<adjust-blend>` keyframes for a motion preset.

    Returns ``True`` if any keyframe effect was actually emitted, or ``False`` if skipped
    (e.g. still PNGs under Resolve 18.6.6).
    """
    opacity_in_sec = float(preset_cfg.get("opacity_in_sec") or 0.0)
    rise_y_pct = float(preset_cfg.get("rise_y_pct") or 0.0)
    rise_dur_sec = float(preset_cfg.get("rise_dur_sec") or 0.0)
    scale_from = float(preset_cfg.get("scale_from") or 1.0)
    scale_to = float(preset_cfg.get("scale_to") or 1.0)
    scale_dur_sec = float(preset_cfg.get("scale_dur_sec") or 0.0)
    push_scale_end = float(preset_cfg.get("push_scale_end") or 1.0)

    # On Resolve 18.6.6, <asset duration="0s"> still PNGs treat keyframe time="0s"
    # as an uninitialized frame index (682563307) and stick <adjust-blend> at 0%.
    if is_still:
        return False

    pos_kfs: list[tuple[int, str]] = []
    if abs(rise_y_pct) > 1e-4 and rise_dur_sec > 0.0:
        rf = max(1, min(dur_frames - 1, int(round(rise_dur_sec * fps)))) if dur_frames > 1 else 1
        pos_kfs = [(0, f"0 {rise_y_pct:.3f}"), (rf, "0 0")]

    scale_kfs: list[tuple[int, str]] = []
    if abs(scale_from - scale_to) > 1e-4 and scale_dur_sec > 0.0:
        sf = max(1, min(dur_frames - 1, int(round(scale_dur_sec * fps)))) if dur_frames > 1 else 1
        scale_kfs.append((0, f"{scale_from:.4f} {scale_from:.4f}"))
        scale_kfs.append((sf, f"{scale_to:.4f} {scale_to:.4f}"))
        if abs(push_scale_end - scale_to) > 1e-4 and dur_frames > sf + 1:
            scale_kfs.append((dur_frames, f"{push_scale_end:.4f} {push_scale_end:.4f}"))
    elif abs(push_scale_end - 1.0) > 1e-4 and dur_frames > 1:
        scale_kfs = [(0, "1 1"), (dur_frames, f"{push_scale_end:.4f} {push_scale_end:.4f}")]

    applied = False
    if pos_kfs or scale_kfs:
        adj_t = ET.SubElement(clip_el, "adjust-transform")
        _add_keyframe_param(adj_t, "position", pos_kfs, fps)
        _add_keyframe_param(adj_t, "scale", scale_kfs, fps)
        applied = True

    if opacity_in_sec > 0.0 and dur_frames > 1:
        of = max(1, min(dur_frames - 1, int(round(opacity_in_sec * fps))))
        adj_b = ET.SubElement(clip_el, "adjust-blend", {"amount": "1"})
        _add_keyframe_param(adj_b, "amount", [(0, "0"), (of, "1")], fps)
        applied = True
    return applied


def _compute_rect_progress_segments(
    rect_count: int,
    raw_timestamps: Any,
    fallback_dur_sec: float,
) -> tuple[list[tuple[float, float]] | None, float]:
    """Parse optional word/rect timestamps into normalized ``[(seg_a, seg_b), ...]`` in ``[0, 1]``.

    Returns ``(None, fallback_dur_sec)`` when timestamps are absent or unusable, so callers
    fall back cleanly to the original equal-split sweep timing.
    """
    if rect_count <= 0 or not isinstance(raw_timestamps, (list, tuple)) or not raw_timestamps:
        return None, fallback_dur_sec

    pairs: list[tuple[float, float]] = []
    if all(isinstance(item, dict) for item in raw_timestamps) and len(raw_timestamps) == rect_count:
        for item in raw_timestamps:
            st = item.get("start", item.get("a"))
            en = item.get("end", item.get("b"))
            if st is None or en is None:
                return None, fallback_dur_sec
            try:
                t0 = float(st)
                t1 = float(en)
            except (TypeError, ValueError):
                return None, fallback_dur_sec
            if t1 <= t0:
                t1 = t0 + 0.05
            pairs.append((t0, t1))
    elif all(isinstance(item, (int, float)) for item in raw_timestamps):
        nums = [float(x) for x in raw_timestamps]
        if len(nums) == rect_count + 1:
            for i in range(rect_count):
                t0 = nums[i]
                t1 = max(t0 + 0.05, nums[i + 1])
                pairs.append((t0, t1))
        elif len(nums) == rect_count:
            if rect_count == 1:
                pairs.append((nums[0], nums[0] + max(0.05, fallback_dur_sec)))
            else:
                diffs = [nums[i + 1] - nums[i] for i in range(rect_count - 1) if nums[i + 1] > nums[i]]
                last_step = (sum(diffs) / len(diffs)) if diffs else 0.2
                for i in range(rect_count):
                    t0 = nums[i]
                    t1 = nums[i + 1] if i + 1 < rect_count else (t0 + max(0.05, last_step))
                    if t1 <= t0:
                        t1 = t0 + 0.05
                    pairs.append((t0, t1))
        else:
            return None, fallback_dur_sec
    else:
        return None, fallback_dur_sec

    min_t = min(p[0] for p in pairs)
    max_t = max(p[1] for p in pairs)
    span = max(0.05, max_t - min_t)
    norm = [
        (max(0.0, min(1.0, (t0 - min_t) / span)), max(0.0, min(1.0, (t1 - min_t) / span)))
        for t0, t1 in pairs
    ]
    return norm, span


def generate_highlight_sweep_mov(
    hl_meta_path: Path,
    out_path: Path,
    *,
    sweep_dur_sec: float | None = None,
    fps: int = DEFAULT_FPS,
    preset_cfg: dict[str, Any] | None = None,
    word_timestamps: list[Any] | None = None,
    width: int = 1920,
    height: int = 1080,
) -> tuple[Path | None, int]:
    """Generate a lightweight transparent `qtrle` RGBA `.mov` containing ONLY the sweep animation frames.

    Returns ``(mov_path, frame_count)``.
    """
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg or not hl_meta_path.is_file():
        return None, 0

    try:
        meta = json.loads(hl_meta_path.read_text(encoding="utf-8"))
        rects = [
            r
            for r in (meta.get("rects") or [])
            if isinstance(r, dict) and float(r.get("w", 0)) > 0 and float(r.get("h", 0)) > 0
        ]
    except Exception:
        return None, 0
    if not rects:
        return None, 0

    cfg = preset_cfg or {}
    style = str(cfg.get("style") or "highlighter").strip().lower()
    color_rgb = _hex_to_rgb(str(cfg.get("color_hex") or "#F6E05E"), (246, 224, 94))
    alpha_f = float(cfg.get("alpha", 0.38 if style == "highlighter" else 0.92))
    alpha_u8 = max(1, min(255, int(round(alpha_f * 255))))
    default_dur = float(cfg.get("sweep_dur_sec", 0.48))
    raw_ts = (
        word_timestamps
        if word_timestamps is not None
        else (meta.get("rect_timestamps") or meta.get("word_timestamps"))
    )
    custom_segments, ts_span_sec = _compute_rect_progress_segments(len(rects), raw_ts, default_dur)
    if sweep_dur_sec is not None:
        eff_dur = float(sweep_dur_sec)
    elif custom_segments is not None:
        eff_dur = ts_span_sec
    else:
        eff_dur = default_dur
    n_frames = max(2, int(round(eff_dur * fps)))
    underline_h = max(2, int(cfg.get("underline_height_px") or 5))

    out_path.parent.mkdir(parents=True, exist_ok=True)
    cmd = [
        ffmpeg,
        "-y",
        "-hide_banner",
        "-loglevel",
        "error",
        "-f",
        "rawvideo",
        "-pix_fmt",
        "rgba",
        "-s",
        f"{width}x{height}",
        "-r",
        str(int(fps)),
        "-i",
        "-",
        "-c:v",
        "qtrle",
        "-pix_fmt",
        "argb",
        "-r",
        str(int(fps)),
        str(out_path),
    ]

    # Pre-scale rects if stage_size differs from width/height
    stage_sz = meta.get("stage_size")
    sx = sy = 1.0
    if isinstance(stage_sz, list) and len(stage_sz) == 2 and float(stage_sz[0]) > 0 and float(stage_sz[1]) > 0:
        sx = width / float(stage_sz[0])
        sy = height / float(stage_sz[1])

    proc = subprocess.Popen(
        cmd,
        stdin=subprocess.PIPE,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        assert proc.stdin is not None
        r_count = len(rects)
        for fi in range(n_frames):
            t_lin = (fi + 1) / float(n_frames)
            # Use linear normalized timeline when driven by word-level timestamps; ease-out otherwise
            global_p = t_lin if custom_segments is not None else (1.0 - (1.0 - t_lin) ** 2)
            frame = Image.new("RGBA", (width, height), (0, 0, 0, 0))
            dr = ImageDraw.Draw(frame)
            for idx, rect in enumerate(rects):
                if custom_segments is not None:
                    seg_a, seg_b = custom_segments[idx]
                else:
                    seg_a = idx / float(r_count)
                    seg_b = (idx + 1) / float(r_count)
                local_p = min(1.0, max(0.0, (global_p - seg_a) / max(1e-6, seg_b - seg_a)))
                if local_p <= 0.0:
                    continue
                x = float(rect["x"]) * sx
                y = float(rect["y"]) * sy
                w = float(rect["w"]) * sx * local_p
                h = float(rect["h"]) * sy
                if style == "underline":
                    y0 = y + h - underline_h
                    dr.rectangle([x, y0, x + w, y + h], fill=(*color_rgb, alpha_u8))
                else:
                    dr.rectangle([x, y, x + w, y + h], fill=(*color_rgb, alpha_u8))
            proc.stdin.write(frame.tobytes())
        proc.stdin.close()
        rc = proc.wait(timeout=60)
        if rc != 0 or not out_path.is_file() or out_path.stat().st_size == 0:
            return None, 0
        return out_path, n_frames
    except Exception:
        try:
            proc.kill()
        except OSError:
            pass
        return None, 0


def _generate_highlight_hold_png(
    hl_meta_path: Path,
    out_path: Path,
    *,
    preset_cfg: dict[str, Any] | None = None,
    width: int = 1920,
    height: int = 1080,
) -> Path | None:
    """Render final settled highlight RGBA PNG matching `preset_cfg` (highlighter or underline)."""
    cfg = preset_cfg or {}
    style = str(cfg.get("style") or "highlighter").strip().lower()
    if style != "underline":
        return generate_highlight_overlay_png(hl_meta_path, out_path)
    try:
        meta = json.loads(hl_meta_path.read_text(encoding="utf-8"))
        rects = [
            r
            for r in (meta.get("rects") or [])
            if isinstance(r, dict) and float(r.get("w", 0)) > 0 and float(r.get("h", 0)) > 0
        ]
    except Exception:
        return None
    if not rects:
        return None
    color_rgb = _hex_to_rgb(str(cfg.get("color_hex") or "#B6A0F0"), (182, 160, 240))
    alpha_u8 = max(1, min(255, int(round(float(cfg.get("alpha", 0.92)) * 255))))
    underline_h = max(2, int(cfg.get("underline_height_px") or 5))
    stage_sz = meta.get("stage_size")
    sx = sy = 1.0
    if isinstance(stage_sz, list) and len(stage_sz) == 2 and float(stage_sz[0]) > 0 and float(stage_sz[1]) > 0:
        sx = width / float(stage_sz[0])
        sy = height / float(stage_sz[1])
    out_path.parent.mkdir(parents=True, exist_ok=True)
    frame = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    dr = ImageDraw.Draw(frame)
    for rect in rects:
        x = float(rect["x"]) * sx
        y = float(rect["y"]) * sy
        w = float(rect["w"]) * sx
        h = float(rect["h"]) * sy
        dr.rectangle([x, y + h - underline_h, x + w, y + h], fill=(*color_rgb, alpha_u8))
    frame.save(out_path, format="PNG")
    return out_path


def generate_broadcast_subtitle_png(
    raw_text: str,
    out_path: Path,
    *,
    width: int = 1920,
    height: int = 1080,
    font_cache: dict[int, Any] | None = None,
) -> Path | None:
    """Render one broadcast subtitle PNG pixel-identical to `renderer.py::_draw_sub`."""
    from citeline.commentary.cards import load_cjk_font
    from citeline.commentary.renderer import _draw_tracked, _measure_tracked
    from citeline.commentary.subtitles import format_broadcast_subtitle

    text = format_broadcast_subtitle(raw_text)
    if not text:
        return None
    cache = font_cache if font_cache is not None else {}
    tracking = 1.4
    max_w = width - 150
    base_canvas = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    tmp = ImageDraw.Draw(base_canvas)
    px = 44
    if px not in cache:
        cache[px] = load_cjk_font(px, True)
    lw = _measure_tracked(tmp, text, cache[px], tracking)
    while lw > max_w and px > 30:
        px -= 2
        if px not in cache:
            cache[px] = load_cjk_font(px, True)
        lw = _measure_tracked(tmp, text, cache[px], tracking)
    fnt = cache[px]
    bb = tmp.textbbox((0, 0), text, font=fnt)
    lh = bb[3] - bb[1]
    tx, ty = (width - lw) / 2.0, 924 - lh / 2.0

    sh_l = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    _draw_tracked(ImageDraw.Draw(sh_l), tx, ty + 3, text, fnt, (15, 12, 24, 195), tracking)
    layer = sh_l.filter(ImageFilter.GaussianBlur(4))
    dr = ImageDraw.Draw(layer)
    for dx in range(-3, 4):
        for dy in range(-3, 4):
            if dx * dx + dy * dy <= 9:
                _draw_tracked(dr, tx + dx, ty + dy, text, fnt, (28, 25, 36, 245), tracking)
    _draw_tracked(dr, tx, ty, text, fnt, (255, 255, 255, 255), tracking)

    out_path.parent.mkdir(parents=True, exist_ok=True)
    layer.save(out_path, format="PNG")
    return out_path


def _is_cached_fresh(out_path: Path, src_path: Path | None = None) -> bool:
    if not out_path.is_file() or out_path.stat().st_size == 0:
        return False
    if src_path is not None and src_path.is_file():
        return out_path.stat().st_mtime >= src_path.stat().st_mtime
    return True


def _resolve_micro_sfx_path(
    episode_dir: Path,
    sb: dict[str, Any],
    micro_sfx_path: Path | None = None,
) -> Path | None:
    if micro_sfx_path is not None:
        cand = Path(micro_sfx_path)
        return cand if cand.is_file() else None
    raw_sfx = str(sb.get("micro_sfx") or "").strip()
    if raw_sfx:
        cand = _resolve_episode_path(raw_sfx, episode_dir)
        if cand.is_file():
            return cand
    for rel in ("audio/micro_sfx.wav", "micro_sfx.wav"):
        cand = episode_dir / rel
        if cand.is_file():
            return cand
    return None


def export_commentary_fcpxml(
    *,
    episode_dir: Path,
    out_dir: Path | None = None,
    storyboard_path: Path | None = None,
    manifest_path: Path | None = None,
    audio_path: Path | None = None,
    micro_sfx_path: Path | None = None,
    highlight_word_timestamps: dict[str, list[Any]] | None = None,
    fps: int | None = None,
    presets_path: Path | str | None = None,
    custom_presets_path: Path | str | None = None,
    profile_path: Path | str | None = None,
    overrides_path: Path | str | None = None,
    include_stage_layers: bool = True,
    include_progress_bar: bool = True,
    include_broadcast_subtitles: bool = True,
    fcpxml_name: str | None = None,
    srt_name: str | None = None,
    reuse_cached_media: bool = True,
) -> dict[str, Any]:
    """Export an animated multi-track FCPXML 1.9 timeline + UTF-8 `.srt` for DaVinci Resolve 18.6."""
    from citeline.commentary.overrides import (
        apply_sentence_overrides,
        find_shot_override,
        load_overrides,
        resolve_highlight_override,
    )

    ep_dir = Path(episode_dir)
    sb_p = storyboard_path or (ep_dir / "storyboard.json")
    sb = json.loads(sb_p.read_text(encoding="utf-8"))

    m_p = _resolve_manifest_path(ep_dir, sb, manifest_path)
    manifest = json.loads(m_p.read_text(encoding="utf-8"))
    raw_sentences: list[dict[str, Any]] = [dict(s) for s in (manifest.get("sentences") or [])]

    ov_p = Path(overrides_path) if overrides_path is not None else (ep_dir / "overrides.json")
    overrides = load_overrides(ov_p) if ov_p.is_file() else {"sentences": {}, "shots": {}, "highlights": {}, "extra_clips": []}
    sentences: list[dict[str, Any]] = apply_sentence_overrides(raw_sentences, overrides)
    full_duration = float(manifest.get("duration_sec") or 0.0)
    if full_duration <= 0.0 and sentences:
        full_duration = max(float(s.get("b", 0.0)) for s in sentences)

    eff_fps = int(fps or sb.get("fps") or DEFAULT_FPS)
    if eff_fps <= 0:
        eff_fps = DEFAULT_FPS

    target_dir = Path(out_dir) if out_dir is not None else (ep_dir / "otio")
    assets_dir = target_dir / "otio_assets"
    assets_dir.mkdir(parents=True, exist_ok=True)

    registry = load_motion_presets(presets_path, custom_overlay_path=custom_presets_path)
    prof = _load_commentary_profile(profile_path)
    full_pal = _build_full_palette(sb, prof)
    paper_bg = _hex_to_rgb(str((sb.get("palette") or {}).get("paper_bg") or ""), DEFAULT_PALETTE["paper_bg"])
    paper_grid = _hex_to_rgb(str((sb.get("palette") or {}).get("paper_grid") or ""), DEFAULT_PALETTE["paper_grid"])

    shots: list[dict[str, Any]] = list(sb.get("shots") or [])
    spans, total_frames = compute_snapped_shot_spans(shots, sentences, full_duration, eff_fps)

    # FCPXML document skeleton
    fcpxml = ET.Element("fcpxml", {"version": "1.9"})
    resources = ET.SubElement(fcpxml, "resources")
    ET.SubElement(
        resources,
        "format",
        {
            "id": "r1",
            "name": f"FFVideoFormat1080p{eff_fps}",
            "frameDuration": f"1/{eff_fps}s",
            "width": "1920",
            "height": "1080",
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
        # Still images MUST declare duration="0s" in FCPXML 1.9 for DaVinci Resolve 18.6.6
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

    # V1_BG spine asset
    bg_png = generate_grid_bg_png(assets_dir / "bg_midnight_indigo.png", paper_bg=paper_bg, paper_grid=paper_grid)
    bg_rid = register_asset(bg_png, has_video=True, duration_frames=total_frames)

    lib = ET.SubElement(fcpxml, "library")
    evt = ET.SubElement(lib, "event", {"name": ep_dir.name})
    timeline_name = str(sb.get("episode_tag") or ep_dir.name)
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
            "name": "bg_midnight_indigo",
            "start": "0s",
            "duration": _ft(total_frames, eff_fps),
        },
    )

    # V2_SHOTS (lane=1) + V3_HIGHLIGHTS (lane=2)
    shot_presets_used: list[dict[str, Any]] = []
    shot_presets_skipped_still: list[dict[str, Any]] = []
    highlight_sweep_count = 0
    prev_preset: str | None = None

    for sp in spans:
        sh = dict(sp["shot"])
        shot_id = sp["shot_id"]
        card_id = sp["card_id"]
        clip_name = sp["clip_name"]
        _, ov_sh = find_shot_override(overrides, sh, sp["index"] + 1)
        ov_sh = ov_sh or {}
        if ov_sh.get("enabled") is False:
            continue

        start_f = sp["start_frame"]
        end_f = sp["end_frame"]
        dur_f = sp["duration_frames"]
        if ov_sh.get("start_sec") is not None:
            start_f = max(0, min(total_frames - 1, int(round(float(ov_sh["start_sec"]) * eff_fps))))
        if ov_sh.get("delta_start_sec") is not None:
            start_f = max(0, min(total_frames - 1, start_f + int(round(float(ov_sh["delta_start_sec"]) * eff_fps))))
        if ov_sh.get("duration_sec") is not None:
            dur_f = max(1, int(round(float(ov_sh["duration_sec"]) * eff_fps)))
            end_f = min(total_frames, start_f + dur_f)
        elif ov_sh.get("start_sec") is not None or ov_sh.get("delta_start_sec") is not None:
            end_f = min(total_frames, max(start_f + 1, start_f + dur_f))
        dur_f = max(1, end_f - start_f)

        raw_motion = str(ov_sh.get("motion_clip") or sh.get("motion_clip") or "").strip()
        raw_asset = str(ov_sh.get("asset_path") or sh.get("asset") or "").strip()
        if ov_sh.get("motion_preset"):
            sh["motion_preset"] = ov_sh["motion_preset"]
        if ov_sh.get("highlight_preset"):
            sh["highlight_preset"] = ov_sh["highlight_preset"]
        is_motion = False
        media_path: Path | None = None
        if raw_motion:
            cand = _resolve_episode_path(raw_motion, ep_dir)
            if cand.is_file() or not raw_asset:
                media_path = cand
                is_motion = True
        if media_path is None and raw_asset:
            media_path = _resolve_episode_path(raw_asset, ep_dir)
        if media_path is None:
            media_path = bg_png

        is_still = (not is_motion) and (media_path.suffix.lower() in _STILL_EXTENSIONS)
        stage_mode = str(ov_sh.get("stage_mode") or sh.get("stage_mode") or ("fullbleed" if is_motion else "studio")).strip().lower()
        is_focus = bool(ov_sh.get("focus", sh.get("focus", False)))

        v2_media = media_path
        if include_stage_layers and is_still and stage_mode == "studio" and media_path.is_file() and media_path != bg_png:
            framed_out = assets_dir / f"{clip_name}_studio.png"
            if reuse_cached_media and _is_cached_fresh(framed_out, media_path):
                v2_media = framed_out
            else:
                try:
                    v2_media = generate_studio_framed_card_png(media_path, framed_out, focus=is_focus)
                except Exception:
                    v2_media = media_path

        preset_name, preset_cfg = select_shot_motion_preset(
            sh,
            stage_mode=stage_mode,
            is_motion=is_motion,
            is_focus=is_focus,
            duration_sec=sp["duration_sec"],
            prev_preset_name=prev_preset,
            registry=registry,
        )
        prev_preset = preset_name

        sh_rid = register_asset(v2_media, has_video=True, duration_frames=total_frames if is_still else dur_f)
        tag = "video" if is_still else "asset-clip"
        sh_el = ET.SubElement(
            spine_clip,
            tag,
            {
                "ref": sh_rid,
                "lane": "1",
                "offset": _ft(start_f, eff_fps),
                "name": clip_name,
                "start": "0s",
                "duration": _ft(dur_f, eff_fps),
            },
        )
        motion_applied = _apply_motion_preset_xml(sh_el, preset_cfg, dur_f, eff_fps, is_still=is_still)
        current_preset_entry: dict[str, Any] | None = None
        if motion_applied:
            current_preset_entry = {"shot_id": shot_id, "card_id": card_id, "motion_preset": preset_name}
            shot_presets_used.append(current_preset_entry)
        elif is_still:
            shot_presets_skipped_still.append(
                {
                    "shot_id": shot_id,
                    "card_id": card_id,
                    "motion_preset": preset_name,
                    "reason": "still_keyframe_skipped",
                }
            )

        # V3_HIGHLIGHTS: micro sweep .mov + static hold .png
        hl_start_raw = sh.get("highlight_start_sec")
        raw_hl_meta = str(sh.get("highlight_meta") or "").strip()
        hl_meta_p: Path | None = None
        if raw_hl_meta:
            cand_hm = _resolve_episode_path(raw_hl_meta, ep_dir)
            if cand_hm.is_file():
                hl_meta_p = cand_hm
        elif is_still and media_path.with_suffix(".hl.json").is_file():
            hl_meta_p = media_path.with_suffix(".hl.json")

        if hl_meta_p is not None and hl_start_raw is not None:
            hl_start_val, hl_sweep_override = resolve_highlight_override(
                overrides,
                shot_key=shot_id,
                card_id=card_id,
                base_start_sec=float(hl_start_raw),
                default_sweep_dur_sec=0.48,
            )
            hl_ov_entry = (overrides.get("highlights") or {}).get(shot_id) or (overrides.get("highlights") or {}).get(card_id) or {}
            if hl_ov_entry.get("enabled") is False or hl_start_val is None:
                continue
            try:
                hl_meta_data = json.loads(hl_meta_p.read_text(encoding="utf-8"))
                rect_count = len(hl_meta_data.get("rects") or [])
            except Exception:
                hl_meta_data = {}
                rect_count = 1
            hl_preset_name, hl_preset_cfg = select_highlight_preset(sh, rect_count=rect_count, registry=registry)
            hl_start_f = max(start_f, min(end_f - 1, int(round(float(hl_start_val) * eff_fps))))
            hl_total_dur_f = max(1, end_f - hl_start_f)

            hl_word_ts = None
            if highlight_word_timestamps:
                hl_word_ts = highlight_word_timestamps.get(shot_id) or highlight_word_timestamps.get(card_id)
            if hl_word_ts is None:
                hl_word_ts = hl_meta_data.get("rect_timestamps") or hl_meta_data.get("word_timestamps")

            sweep_mov_p = assets_dir / f"{clip_name}_sweep.mov"
            default_sweep_dur = float(hl_preset_cfg.get("sweep_dur_sec", hl_sweep_override))
            if hl_ov_entry.get("sweep_dur_sec") is not None:
                sweep_dur_sec: float | None = float(hl_ov_entry["sweep_dur_sec"])
                sweep_f_expected = max(2, int(round(sweep_dur_sec * eff_fps)))
            elif hl_word_ts:
                parsed_segs, parsed_span = _compute_rect_progress_segments(rect_count, hl_word_ts, default_sweep_dur)
                sweep_dur_sec = parsed_span if parsed_segs is not None else default_sweep_dur
                sweep_f_expected = max(2, int(round(sweep_dur_sec * eff_fps)))
            else:
                sweep_dur_sec = default_sweep_dur
                sweep_f_expected = max(2, int(round(sweep_dur_sec * eff_fps)))
            sweep_mov: Path | None = None
            sweep_f = 0
            if reuse_cached_media and _is_cached_fresh(sweep_mov_p, hl_meta_p):
                sweep_mov = sweep_mov_p
                sweep_f = min(hl_total_dur_f, sweep_f_expected)
            else:
                sweep_mov, sweep_f = generate_highlight_sweep_mov(
                    hl_meta_p,
                    sweep_mov_p,
                    sweep_dur_sec=sweep_dur_sec,
                    fps=eff_fps,
                    preset_cfg=hl_preset_cfg,
                    word_timestamps=hl_word_ts,
                )

            hold_png_p = assets_dir / f"{clip_name}_hl.png"
            hold_png = (
                hold_png_p
                if (reuse_cached_media and _is_cached_fresh(hold_png_p, hl_meta_p) and hl_preset_cfg.get("style", "highlighter") == "highlighter")
                else _generate_highlight_hold_png(hl_meta_p, hold_png_p, preset_cfg=hl_preset_cfg)
            )

            if sweep_mov is not None and sweep_f > 0:
                actual_sweep_f = min(hl_total_dur_f, sweep_f)
                sw_rid = register_asset(sweep_mov, has_video=True, duration_frames=actual_sweep_f)
                ET.SubElement(
                    spine_clip,
                    "asset-clip",
                    {
                        "ref": sw_rid,
                        "lane": "2",
                        "offset": _ft(hl_start_f, eff_fps),
                        "name": f"{clip_name}_sweep_{hl_preset_name}",
                        "start": "0s",
                        "duration": _ft(actual_sweep_f, eff_fps),
                    },
                )
                hold_start_f = hl_start_f + actual_sweep_f
                hold_dur_f = end_f - hold_start_f
                highlight_sweep_count += 1
            else:
                hold_start_f = hl_start_f
                hold_dur_f = hl_total_dur_f

            if hold_png is not None and hold_dur_f > 0:
                hl_rid = register_asset(hold_png, has_video=True, duration_frames=total_frames)
                ET.SubElement(
                    spine_clip,
                    "video",
                    {
                        "ref": hl_rid,
                        "lane": "2",
                        "offset": _ft(hold_start_f, eff_fps),
                        "name": f"{clip_name}_hl",
                        "start": "0s",
                        "duration": _ft(hold_dur_f, eff_fps),
                    },
                )
            if current_preset_entry is not None:
                current_preset_entry["highlight_preset"] = hl_preset_name
            else:
                shot_presets_used.append({"shot_id": shot_id, "card_id": card_id, "highlight_preset": hl_preset_name})

    # V4_AVATARS (lane=3) & V5_CHROME (lane=4) & V6_PROGRESS (lane=5)
    avatar_clip_count = 0
    chrome_clip_count = 0
    has_progress_bar = False
    if include_stage_layers:
        av_fade_sec = float(((registry.get("avatar_presets") or {}).get("avatar_fade_soft") or {}).get("opacity_in_sec", 0.20))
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

        def _find_av(p_str: str) -> Path | None:
            cand = Path(str(p_str))
            if cand.is_file():
                return cand
            for base in (ep_dir, Path.cwd(), Path(__file__).resolve().parents[3]):
                c2 = base / cand
                if c2.is_file():
                    return c2
            return None

        left_av = _find_av(left_cfg["avatar"])
        right_av = _find_av(right_cfg["avatar"])
        if left_av is not None and right_av is not None and spans:
            av_cache: dict[tuple[str, bool], Path] = {}
            raw_v4: list[tuple[int, int, str | None, bool]] = []
            for sp in spans:
                sh = sp["shot"]
                raw_motion = str(sh.get("motion_clip") or "").strip()
                raw_asset = str(sh.get("asset") or "").strip()
                is_mot = bool(raw_motion and (_resolve_episode_path(raw_motion, ep_dir).is_file() or not raw_asset))
                sm = str(sh.get("stage_mode") or ("fullbleed" if is_mot else "studio")).strip().lower()
                if sm != "studio":
                    continue
                is_foc = bool(sh.get("focus", False))
                sf_shot, ef_shot = sp["start_frame"], sp["end_frame"]
                sub_cuts: list[tuple[int, int, str]] = []
                for sent in sentences:
                    ov_a = max(sf_shot, int(round(float(sent.get("a", 0.0)) * eff_fps)))
                    ov_b = min(ef_shot, int(round(float(sent.get("b", 0.0)) * eff_fps)))
                    if ov_b <= ov_a:
                        continue
                    spk = str(sent.get("speaker") or left_cfg["id"])
                    if spk not in (left_cfg["id"], right_cfg["id"]):
                        spk = left_cfg["id"]
                    sub_cuts.append((ov_a, ov_b, spk))
                if not sub_cuts:
                    raw_v4.append((sf_shot, ef_shot, left_cfg["id"], is_foc))
                else:
                    cur_pos = sf_shot
                    for idx_c, (_, cb, spk) in enumerate(sub_cuts):
                        seg_end = ef_shot if idx_c == len(sub_cuts) - 1 else cb
                        if seg_end > cur_pos:
                            raw_v4.append((cur_pos, seg_end, spk, is_foc))
                            cur_pos = seg_end

            merged_v4: list[tuple[int, int, str, bool]] = []
            for seg_a, seg_b, spk, is_foc in raw_v4:
                if spk is None or seg_b <= seg_a:
                    continue
                if merged_v4 and merged_v4[-1][2] == spk and merged_v4[-1][3] == is_foc and merged_v4[-1][1] == seg_a:
                    merged_v4[-1] = (merged_v4[-1][0], seg_b, spk, is_foc)
                else:
                    merged_v4.append((seg_a, seg_b, spk, is_foc))

            for seg_a, seg_b, spk, is_foc in merged_v4:
                key = (spk, is_foc)
                if key not in av_cache:
                    av_out = assets_dir / f"avatars_{spk}_{'foc' if is_foc else 'std'}.png"
                    if reuse_cached_media and _is_cached_fresh(av_out):
                        av_cache[key] = av_out
                    else:
                        av_cache[key] = generate_avatars_overlay_png(
                            av_out,
                            left_cfg=left_cfg,
                            right_cfg=right_cfg,
                            left_avatar=left_av,
                            right_avatar=right_av,
                            active_spk=spk,
                            focus=is_foc,
                            pal=full_pal,
                        )
                av_rid = register_asset(av_cache[key], has_video=True, duration_frames=total_frames)
                av_dur = seg_b - seg_a
                av_el = ET.SubElement(
                    spine_clip,
                    "video",
                    {
                        "ref": av_rid,
                        "lane": "3",
                        "offset": _ft(seg_a, eff_fps),
                        "name": f"avatars_{spk}_{'foc' if is_foc else 'std'}",
                        "start": "0s",
                        "duration": _ft(av_dur, eff_fps),
                    },
                )
                avatar_clip_count += 1

        # V5_CHROME
        from citeline.commentary.renderer import _compute_chapter_slots

        chap_spans = _compute_chapter_spans(sb, sentences, full_duration)
        if chap_spans:
            chap_slots = _compute_chapter_slots(chap_spans, full_duration, bar_w=1920, min_slot_w=140)
            c_cursor_f = 0
            for idx_ch, csp in enumerate(chap_spans):
                if idx_ch == len(chap_spans) - 1:
                    end_cf = total_frames
                else:
                    rem = len(chap_spans) - idx_ch - 1
                    end_cf = max(c_cursor_f + 1, min(total_frames - rem, int(round(float(csp["end"]) * eff_fps))))
                cdur_f = max(1, end_cf - c_cursor_f)
                ch_out = assets_dir / f"chrome_ch{int(csp['cid']):02d}.png"
                if not (reuse_cached_media and _is_cached_fresh(ch_out)):
                    generate_chrome_overlay_png(
                        ch_out,
                        show_name=str(sb.get("show_name") or "引线观察"),
                        subtitle=str(sb.get("header_subtitle") or "CITELINE · 深度观察"),
                        episode_tag=str(sb.get("episode_tag") or ""),
                        chapter_spans=chap_spans,
                        active_cid=int(csp["cid"]),
                        chapter_slots=chap_slots,
                        pal=full_pal,
                    )
                ch_rid = register_asset(ch_out, has_video=True, duration_frames=total_frames)
                ET.SubElement(
                    spine_clip,
                    "video",
                    {
                        "ref": ch_rid,
                        "lane": "4",
                        "offset": _ft(c_cursor_f, eff_fps),
                        "name": f"chrome_ch{int(csp['cid']):02d}",
                        "start": "0s",
                        "duration": _ft(cdur_f, eff_fps),
                    },
                )
                c_cursor_f += cdur_f
                chrome_clip_count += 1

        # V6_PROGRESS (smart-cached)
        if include_progress_bar and full_duration > 0.0:
            prog_out = assets_dir / "progress_bar_smooth.mov"
            prog_mov: Path | None = None
            if reuse_cached_media and _is_cached_fresh(prog_out):
                prog_mov = prog_out
            else:
                prog_mov = generate_progress_bar_mov(
                    prog_out,
                    duration_sec=total_frames / float(eff_fps),
                    fps=eff_fps,
                    bar_rgb=full_pal["accent_light"],
                )
            if prog_mov is not None:
                p_rid = register_asset(prog_mov, has_video=True, duration_frames=total_frames)
                ET.SubElement(
                    spine_clip,
                    "asset-clip",
                    {
                        "ref": p_rid,
                        "lane": "5",
                        "offset": "0s",
                        "name": "progress_bar_smooth",
                        "start": "0s",
                        "duration": _ft(total_frames, eff_fps),
                    },
                )
                has_progress_bar = True

        # V7_SUBTITLES (lane=6): pixel-identical transparent RGBA broadcast subtitles
        broadcast_sub_count = 0
        if include_broadcast_subtitles and sentences:
            import hashlib

            subs_dir = assets_dir / "subs"
            subs_dir.mkdir(parents=True, exist_ok=True)
            sub_font_cache: dict[int, Any] = {}
            ordered_sents = sorted(sentences, key=lambda s: float(s.get("a", 0.0)))
            sub_spans: list[tuple[int, int, str]] = []
            for s in ordered_sents:
                raw_txt = str(s.get("text") or "").strip()
                if not raw_txt:
                    continue
                sf = max(0, min(total_frames - 1, int(round(float(s.get("a", 0.0)) * eff_fps))))
                ef = max(sf + 1, min(total_frames, int(round(float(s.get("b", 0.0)) * eff_fps))))
                sub_spans.append((sf, ef, raw_txt))
            # Bridge micro-gaps (< 0.18s) to match renderer.py & export_srt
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
                        "lane": "6",
                        "offset": _ft(sf, eff_fps),
                        "name": f"sub_{idx_b:04d}",
                        "start": "0s",
                        "duration": _ft(max(1, ef - sf), eff_fps),
                    },
                )
                broadcast_sub_count += 1
        else:
            broadcast_sub_count = 0
    else:
        broadcast_sub_count = 0

    # A1_VO (48kHz Stereo PCM16 WAV, smart-cached)
    a_src = _resolve_audio_path(ep_dir, sb, audio_path)
    a_use = a_src
    if a_src is not None and a_src.is_file():
        st_out = assets_dir / f"{a_src.stem}_48k_stereo.wav"
        if reuse_cached_media and _is_cached_fresh(st_out, a_src):
            a_use = st_out
        else:
            a_use = prepare_resolve_stereo_wav(a_src, st_out, sample_rate=48000)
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

    # A2_MICRO_SFX (optional independent 48kHz Stereo PCM16 WAV on lane="-2")
    sfx_src = _resolve_micro_sfx_path(ep_dir, sb, micro_sfx_path)
    has_micro_sfx = False
    if sfx_src is not None and sfx_src.is_file():
        sfx_out = assets_dir / f"{sfx_src.stem}_48k_stereo.wav"
        if reuse_cached_media and _is_cached_fresh(sfx_out, sfx_src):
            sfx_use = sfx_out
        else:
            sfx_use = prepare_resolve_stereo_wav(sfx_src, sfx_out, sample_rate=48000)
        sfx_rid = register_asset(sfx_use, has_video=False, has_audio=True, duration_frames=total_frames)
        ET.SubElement(
            spine_clip,
            "asset-clip",
            {
                "ref": sfx_rid,
                "lane": "-2",
                "offset": "0s",
                "name": "A2_MICRO_SFX",
                "start": "0s",
                "duration": _ft(total_frames, eff_fps),
                "audioRole": "effects",
            },
        )
        has_micro_sfx = True

    # Pretty-print FCPXML 1.9
    ET.indent(fcpxml, space="  ")
    xml_body = ET.tostring(fcpxml, encoding="unicode")
    full_xml = '<?xml version="1.0" encoding="UTF-8"?>\n<!DOCTYPE fcpxml>\n' + xml_body + "\n"

    ep_stem = ep_dir.name
    fcpxml_path = target_dir / (fcpxml_name or f"{ep_stem}.fcpxml")
    srt_path = target_dir / (srt_name or f"{ep_stem}.srt")
    fcpxml_path.write_text(full_xml, encoding="utf-8")
    _, subtitle_count = export_srt(sentences, srt_path)

    return {
        "ok": True,
        "fcpxml_path": str(fcpxml_path),
        "srt_path": str(srt_path),
        "fps": eff_fps,
        "total_frames": total_frames,
        "duration_sec": round(full_duration, 3),
        "shot_count": len(spans),
        "highlight_sweep_count": highlight_sweep_count,
        "avatar_clip_count": avatar_clip_count,
        "chrome_clip_count": chrome_clip_count,
        "has_progress_bar": has_progress_bar,
        "has_micro_sfx": has_micro_sfx,
        "broadcast_sub_count": broadcast_sub_count,
        "subtitle_count": subtitle_count,
        "presets_used": shot_presets_used,
        "presets_skipped_still": shot_presets_skipped_still,
    }


__all__ = [
    "export_commentary_fcpxml",
    "generate_broadcast_subtitle_png",
    "generate_highlight_sweep_mov",
]
