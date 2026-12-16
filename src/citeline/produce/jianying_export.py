"""Export Citeline render manifests into fully decoupled multi-track JianYing Pro drafts."""

from __future__ import annotations

import base64
import json
import os
import shutil
import wave
import time
from pathlib import Path
from typing import Any, Optional

import numpy as np
from PIL import Image, ImageDraw, ImageFont

from citeline.produce.audio_sfx import synthesize_intro_chime, synthesize_page_turn_sfx

_SEC = 1_000_000


def _sec_to_us(sec: float) -> int:
    return max(0, int(round(float(sec) * _SEC)))


def _hex_to_rgb(hex_str: str, fallback: tuple[int, int, int]) -> tuple[int, int, int]:
    s = (hex_str or "").strip().lstrip("#")
    if len(s) == 6:
        try:
            return (int(s[0:2], 16), int(s[2:4], 16), int(s[4:6], 16))
        except ValueError:
            pass
    return fallback


def _load_cjk_font(size: int, *, bold: bool = False) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    candidates = [
        r"C:\Windows\Fonts\msyhbd.ttc" if bold else r"C:\Windows\Fonts\msyh.ttc",
        r"C:\Windows\Fonts\simhei.ttf",
        r"C:\Windows\Fonts\simsun.ttc",
        "/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc" if bold else "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
    ]
    for fp in candidates:
        if Path(fp).is_file():
            try:
                return ImageFont.truetype(fp, size=size)
            except Exception:
                continue
    return ImageFont.load_default()


def _generate_paper_bg_png(out_path: Path, manifest: dict[str, Any], width: int = 1920, height: int = 1080) -> Path:
    """Render the static editorial paper-grid background as a standalone 1920x1080 PNG."""
    pal = manifest.get("palette") or {}
    bg_rgb = _hex_to_rgb(str(pal.get("paper_bg") or "#e8dfd3"), (232, 223, 211))
    grid_rgb = _hex_to_rgb(str(pal.get("paper_grid") or "#dcd1c1"), (220, 209, 193))
    img = Image.new("RGB", (width, height), bg_rgb)
    draw = ImageDraw.Draw(img)
    step = 48
    for x in range(0, width + 1, step):
        draw.line([(x, 0), (x, height)], fill=grid_rgb, width=1)
    for y in range(0, height + 1, step):
        draw.line([(0, y), (width, y)], fill=grid_rgb, width=1)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    img.save(out_path, format="PNG")
    return out_path


def _generate_framed_card_png(
    src_img_path: Path,
    out_path: Path,
    *,
    is_transparent: Optional[bool] = None,
) -> Path:
    """Add a subtle drop shadow around opaque cards, or preserve clean RGBA floating cards directly."""
    im = Image.open(src_img_path).convert("RGBA")
    pad = 24
    canvas = Image.new("RGBA", (im.width + pad * 2, im.height + pad * 2), (0, 0, 0, 0))
    if is_transparent is None:
        w, h = im.size
        is_transparent = (
            w >= 16
            and h >= 16
            and all(
                int(im.getpixel(pt)[3]) == 0
                for pt in ((0, 0), (w - 1, 0), (0, h - 1), (w - 1, h - 1))
            )
        )
    if not is_transparent:
        shadow = Image.new("RGBA", (im.width + 8, im.height + 8), (15, 23, 42, 42))
        canvas.paste(shadow, (pad - 2, pad + 6), shadow)
    canvas.paste(im, (pad, pad), im)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    canvas.save(out_path, format="PNG")
    return out_path


def _generate_host_badge_png(
    avatar_src: Optional[Path],
    out_path: Path,
    *,
    show_name: str,
    accent_hex: str = "#7c1d24",
) -> Optional[Path]:
    """Generate a transparent circular host-avatar badge PNG with show title above it."""
    if avatar_src is None or not avatar_src.is_file():
        return None
    size = 520
    canvas = Image.new("RGBA", (size, size + 90), (0, 0, 0, 0))
    draw = ImageDraw.Draw(canvas)

    # Draw show_name above circle
    font = _load_cjk_font(44, bold=True)
    accent_rgb = _hex_to_rgb(accent_hex, (124, 29, 36))
    bbox = draw.textbbox((0, 0), show_name, font=font)
    tw = bbox[2] - bbox[0]
    tx = (size - tw) // 2
    ty = 12
    for dx in (-2, 0, 2):
        for dy in (-2, 0, 2):
            if dx or dy:
                draw.text((tx + dx, ty + dy), show_name, font=font, fill=(255, 255, 255, 235))
    draw.text((tx, ty), show_name, font=font, fill=(*accent_rgb, 255))

    # Circular avatar with crisp white + accent ring
    ring_y = 86
    ring_d = 460
    ring_x = (size - ring_d) // 2
    draw.ellipse((ring_x - 8, ring_y - 8, ring_x + ring_d + 8, ring_y + ring_d + 8), fill=(*accent_rgb, 75))
    draw.ellipse((ring_x - 4, ring_y - 4, ring_x + ring_d + 4, ring_y + ring_d + 4), fill=(255, 255, 255, 255))

    av = Image.open(avatar_src).convert("RGBA")
    # Center-crop to square
    side = min(av.width, av.height)
    left = (av.width - side) // 2
    top = (av.height - side) // 2
    av = av.crop((left, top, left + side, top + side)).resize((ring_d, ring_d), Image.Resampling.LANCZOS)
    mask = Image.new("L", (ring_d, ring_d), 0)
    ImageDraw.Draw(mask).ellipse((0, 0, ring_d, ring_d), fill=255)
    canvas.paste(av, (ring_x, ring_y), mask)

    out_path.parent.mkdir(parents=True, exist_ok=True)
    canvas.save(out_path, format="PNG")
    return out_path


def _generate_chapter_bar_png(
    chapters: list[dict[str, Any]],
    active_ch_id: str,
    out_path: Path,
    *,
    palette: dict[str, Any],
    width: int = 1920,
    bar_h: int = 68,
) -> Path:
    """Render a transparent-friendly 1920x68 bottom chapter bar PNG with `active_ch_id` highlighted."""
    img = Image.new("RGBA", (width, bar_h), (20, 24, 31, 245))
    draw = ImageDraw.Draw(img)
    active_rgb = _hex_to_rgb(str(palette.get("chapter_active_bg") or "#7c1d24"), (124, 29, 36))
    accent_rgb = _hex_to_rgb(str(palette.get("accent_color") or "#e68a3e"), (230, 138, 62))
    # Subtle top accent rule
    draw.rectangle([(0, 0), (width, 3)], fill=(*accent_rgb, 210))

    n = max(1, len(chapters))
    seg_w = width / n
    font_size = 18 if n >= 8 else (20 if n >= 6 else 22)
    font_reg = _load_cjk_font(font_size, bold=False)
    font_bold = _load_cjk_font(font_size, bold=True)

    for idx, ch in enumerate(chapters):
        x0 = int(round(idx * seg_w))
        x1 = int(round((idx + 1) * seg_w))
        is_active = str(ch.get("chapter_id") or "") == active_ch_id
        if is_active:
            draw.rectangle([(x0, 3), (x1, bar_h)], fill=(*active_rgb, 255))
        if idx > 0:
            draw.line([(x0, 10), (x0, bar_h - 10)], fill=(70, 78, 92, 180), width=1)
        label = str(ch.get("label") or f"第{idx + 1}条")
        fnt = font_bold if is_active else font_reg
        bbox = draw.textbbox((0, 0), label, font=fnt)
        tw = bbox[2] - bbox[0]
        th = bbox[3] - bbox[1]
        tx = x0 + max(6, (x1 - x0 - tw) // 2)
        ty = 3 + max(4, (bar_h - 3 - th) // 2 - 2)
        fill_col = (255, 255, 255, 255) if is_active else (188, 196, 208, 220)
        draw.text((tx, ty), label, font=fnt, fill=fill_col)

    out_path.parent.mkdir(parents=True, exist_ok=True)
    img.save(out_path, format="PNG")
    return out_path


def _write_mono_wav(path: Path, samples: np.ndarray, sr: int = 24000) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    pcm = np.clip(samples * 32767.0, -32768, 32767).astype(np.int16)
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sr)
        wf.writeframes(pcm.tobytes())
    return path


def _materialize_manifest_image(
    key: str,
    manifest: dict[str, Any],
    video_dir: Path,
    assets_dir: Path,
) -> Optional[Path]:
    """Ensure a manifest image asset exists as a standalone PNG inside `assets_dir`."""
    out_raw = assets_dir / f"{key}.png"
    if out_raw.is_file() and out_raw.stat().st_size > 256:
        return out_raw

    # 1. Prefer direct file from evidence_cards/
    cand = video_dir / "evidence_cards" / f"{key}.png"
    if cand.is_file() and cand.stat().st_size > 256:
        shutil.copy2(cand, out_raw)
        return out_raw

    # 2. Decode data URI from manifest["images"][key]
    uri = str((manifest.get("images") or {}).get(key) or "")
    if uri.startswith("data:image/") and "," in uri:
        b64_part = uri.split(",", 1)[1]
        out_raw.parent.mkdir(parents=True, exist_ok=True)
        out_raw.write_bytes(base64.b64decode(b64_part))
        return out_raw
    if uri.startswith("file://"):
        from urllib.parse import unquote, urlparse

        p_str = unquote(urlparse(uri).path)
        if os.name == "nt" and p_str.startswith("/") and len(p_str) > 2 and p_str[2] == ":":
            p_str = p_str[1:]
        src_p = Path(p_str)
        if src_p.is_file():
            shutil.copy2(src_p, out_raw)
            return out_raw
    return None


def resolve_jianying_drafts_dir(explicit: Optional[Path] = None) -> Path:
    """Resolve JianYing Pro drafts root directory via CLI arg, env var, or standard Windows AppData path."""
    if explicit is not None:
        return Path(explicit)
    env_dir = (os.getenv("CITELINE_JIANYING_DRAFTS_DIR") or "").strip()
    if env_dir:
        return Path(env_dir)
    local_app = os.getenv("LOCALAPPDATA") or ""
    if local_app:
        default_dir = Path(local_app) / "JianyingPro" / "User Data" / "Projects" / "com.lveditor.draft"
        if default_dir.is_dir():
            return default_dir
    raise RuntimeError(
        "JianYing drafts directory not found. Pass --drafts-dir or set CITELINE_JIANYING_DRAFTS_DIR in .env."
    )


def export_jianying_draft(
    video_dir: Path,
    *,
    draft_name: Optional[str] = None,
    drafts_dir: Optional[Path] = None,
    host_avatar_path: Optional[Path] = None,
    allow_replace: bool = True,
    enable_ken_burns: bool = True,
) -> dict[str, Any]:
    """Export a Citeline `video_dir` (manifest.json + audio + cards) into a decoupled multi-track JianYing draft.

    Tracks created (all fully decoupled & independently editable in JianYing):
    - Video Track 1 (`bg_paper`): Paper-grid background image
    - Video Track 2 (`evidence_cards`): One independent VideoSegment per visual shot with transitions
    - Video Track 3 (`host_avatar`): Independent circular host avatar (centered on intro/outro, right-docked in body)
    - Video Track 4 (`chapter_bar`): One independent bottom chapter bar PNG per chapter
    - Text Track (`subtitles`): One independent native TextSegment per subtitle clause
    - Audio Track 1 (`voiceover`): Clean voiceover audio track
    - Audio Track 2 (`broadcast_sfx`): Independent intro chime + per-chapter page-turn SFX clips
    """
    try:
        import pyJianYingDraft as draft
    except ImportError as exc:
        raise RuntimeError(
            "pyJianYingDraft is not installed in the current Python environment. "
            "Install it in your project venv: pip install pyJianYingDraft"
        ) from exc

    video_dir = Path(video_dir).resolve()
    manifest_path = video_dir / "manifest.json"
    if not manifest_path.is_file():
        raise FileNotFoundError(f"manifest.json not found in {video_dir}")
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))

    # Prefer raw voiceover so broadcast SFX live on their own decoupled audio track
    vo_audio: Optional[Path] = None
    for name in ("voiceover_raw.wav", "vo.wav", "voiceover_mixed.wav", "vo_mixed.wav"):
        cand = video_dir / name
        if cand.is_file() and cand.stat().st_size > 1024:
            vo_audio = cand
            break
    if vo_audio is None:
        raise FileNotFoundError(f"Voiceover WAV not found in {video_dir}")

    resolved_drafts_dir = resolve_jianying_drafts_dir(drafts_dir)
    resolved_drafts_dir.mkdir(parents=True, exist_ok=True)

    safe_name = (draft_name or f"citeline_{manifest.get('topic_id') or video_dir.parent.name}").strip()
    df = draft.DraftFolder(str(resolved_drafts_dir))
    try:
        script_file = df.create_draft(
            safe_name,
            1920,
            1080,
            fps=30,
            maintrack_adsorb=False,
            allow_replace=allow_replace,
        )
    except PermissionError:
        # JianYing Pro may hold an open file lock on the existing draft folder; fall back to a timestamped folder name.
        safe_name = f"{safe_name}_{time.strftime('%H%M%S')}"
        script_file = df.create_draft(
            safe_name,
            1920,
            1080,
            fps=30,
            maintrack_adsorb=False,
            allow_replace=True,
        )

    draft_root = resolved_drafts_dir / safe_name
    assets_dir = draft_root / "citeline_assets"
    assets_dir.mkdir(parents=True, exist_ok=True)

    sentences: list[dict[str, Any]] = manifest.get("sentences") or []
    chapters: list[dict[str, Any]] = manifest.get("chapters") or []
    duration_sec = float(manifest.get("duration") or (sentences[-1]["b"] if sentences else 10.0))
    total_us = max(_sec_to_us(duration_sec), _sec_to_us(1.0))

    # Declare decoupled tracks (order = bottom to top for video)
    tr_bg = script_file.append_track(draft.TrackSpec(draft.TrackType.video, name="背景纸面"))
    tr_cards = script_file.append_track(draft.TrackSpec(draft.TrackType.video, name="新闻证据卡"))
    tr_host = script_file.append_track(draft.TrackSpec(draft.TrackType.video, name="主持人头像"))
    tr_chbar = script_file.append_track(draft.TrackSpec(draft.TrackType.video, name="底部章节栏"))
    tr_sub = script_file.append_track(draft.TrackSpec(draft.TrackType.text, name="口播字幕"))
    tr_vo = script_file.append_track(draft.TrackSpec(draft.TrackType.audio, name="口播人声"))
    tr_sfx = script_file.append_track(draft.TrackSpec(draft.TrackType.audio, name="广播音效"))

    # 1. Background paper grid
    bg_png = _generate_paper_bg_png(assets_dir / "bg_paper.png", manifest)
    script_file.add_segment(
        draft.VideoSegment(str(bg_png), draft.Timerange(0, total_us)),
        track=tr_bg,
    )

    # 2. Evidence cards (group consecutive sentences with identical (chapter_id, asset_key, shot_type) into clean clips)
    visual_runs: list[dict[str, Any]] = []
    i = 0
    while i < len(sentences):
        s0 = sentences[i]
        ch = str(s0.get("chapter_id") or "")
        ak = str(s0.get("asset_key") or "")
        st = str(s0.get("shot_type") or "")
        j = i
        while (
            j + 1 < len(sentences)
            and str(sentences[j + 1].get("chapter_id") or "") == ch
            and str(sentences[j + 1].get("asset_key") or "") == ak
            and str(sentences[j + 1].get("shot_type") or "") == st
        ):
            j += 1
        a_s = float(sentences[i]["a"])
        # Extend seamlessly to next clip start so there are no blank-gap flashes between sentences
        b_s = float(sentences[j + 1]["a"]) if (j + 1 < len(sentences)) else duration_sec
        visual_runs.append({"ch": ch, "ak": ak, "st": st, "a": a_s, "b": max(a_s + 0.2, b_s)})
        i = j + 1

    card_clip_count = 0
    framed_cache: dict[str, Path] = {}
    transparent_set = set(manifest.get("transparent_cards") or [])
    card_segments: list[tuple[Any, bool]] = []
    for r_idx, run in enumerate(visual_runs):
        if run["st"] == "host_center" or not run["ak"]:
            continue
        ak = run["ak"]
        if ak not in framed_cache:
            raw_p = _materialize_manifest_image(ak, manifest, video_dir, assets_dir)
            if raw_p is None:
                continue
            framed_cache[ak] = _generate_framed_card_png(
                raw_p,
                assets_dir / f"framed_{ak}.png",
                is_transparent=(ak in transparent_set) if transparent_set else None,
            )
        start_us = _sec_to_us(run["a"])
        dur_us = max(_sec_to_us(0.2), _sec_to_us(run["b"]) - start_us)
        if start_us + dur_us > total_us:
            dur_us = max(_sec_to_us(0.1), total_us - start_us)

        seg = draft.VideoSegment(
            str(framed_cache[ak]),
            draft.Timerange(start_us, dur_us),
            clip_settings=draft.ClipSettings(
                scale_x=0.72,
                scale_y=0.72,
                transform_x=-0.16,
                transform_y=0.07,
            ),
        )
        # Restrained slow push-in (Ken Burns) keyframes for >= 3.0s card holds
        if enable_ken_burns and dur_us >= _sec_to_us(3.0) and hasattr(seg, "add_keyframe"):
            kf_prop = getattr(draft, "KeyframeProperty", None)
            if kf_prop is not None and hasattr(kf_prop, "uniform_scale"):
                try:
                    seg.add_keyframe(kf_prop.uniform_scale, 0, 0.72)
                    seg.add_keyframe(kf_prop.uniform_scale, dur_us, 0.745)
                except Exception:
                    pass
        # Check if next non-host visual run starts immediately and belongs to next chapter
        next_is_ch_change = False
        if r_idx + 1 < len(visual_runs) and visual_runs[r_idx + 1]["st"] != "host_center":
            next_is_ch_change = visual_runs[r_idx + 1]["ch"] != run["ch"]
            trans_type = draft.TransitionType.左移 if next_is_ch_change else draft.TransitionType.叠化
            trans_dur = 350_000 if next_is_ch_change else 180_000
            if dur_us > trans_dur * 2:
                try:
                    seg.add_transition(trans_type, duration=trans_dur)
                except Exception:
                    pass
        script_file.add_segment(seg, track=tr_cards)
        card_segments.append((seg, next_is_ch_change))
        card_clip_count += 1

    # 3. Host avatar (centered on host_center runs, right-docked during body)
    avatar_png: Optional[Path] = None
    if host_avatar_path is not None and Path(host_avatar_path).is_file():
        avatar_src = Path(host_avatar_path)
    else:
        avatar_src = _materialize_manifest_image("__host_avatar__", manifest, video_dir, assets_dir)
    if avatar_src is not None:
        pal = manifest.get("palette") or {}
        avatar_png = _generate_host_badge_png(
            avatar_src,
            assets_dir / "host_badge.png",
            show_name=str(manifest.get("show_name") or "引线简报"),
            accent_hex=str(pal.get("chapter_active_bg") or "#7c1d24"),
        )

    if avatar_png is not None:
        # Merge runs by host_mode ("center" vs "side")
        host_spans: list[tuple[str, float, float]] = []
        for run in visual_runs:
            mode = "center" if run["st"] == "host_center" else "side"
            if host_spans and host_spans[-1][0] == mode:
                host_spans[-1] = (mode, host_spans[-1][1], run["b"])
            else:
                host_spans.append((mode, run["a"], run["b"]))
        for mode, a_s, b_s in host_spans:
            s_us = _sec_to_us(a_s)
            d_us = max(_sec_to_us(0.2), min(total_us, _sec_to_us(b_s)) - s_us)
            if mode == "center":
                cs = draft.ClipSettings(scale_x=0.46, scale_y=0.46, transform_x=0.0, transform_y=0.06)
            else:
                cs = draft.ClipSettings(scale_x=0.28, scale_y=0.28, transform_x=0.69, transform_y=0.06)
            script_file.add_segment(
                draft.VideoSegment(str(avatar_png), draft.Timerange(s_us, d_us), clip_settings=cs),
                track=tr_host,
            )

    # 4. Bottom chapter bar (one independent PNG segment per chapter)
    if chapters and manifest.get("show_chapter_bar", True):
        pal = manifest.get("palette") or {}
        ch_spans: list[tuple[str, float, float]] = []
        for run in visual_runs:
            ch = run["ch"]
            if ch_spans and ch_spans[-1][0] == ch:
                ch_spans[-1] = (ch, ch_spans[-1][1], run["b"])
            else:
                ch_spans.append((ch, run["a"], run["b"]))
        for idx, (ch_id, a_s, b_s) in enumerate(ch_spans):
            bar_png = _generate_chapter_bar_png(
                chapters,
                ch_id,
                assets_dir / f"chapter_bar_{idx:02d}_{ch_id}.png",
                palette=pal,
            )
            s_us = _sec_to_us(a_s)
            d_us = max(_sec_to_us(0.2), min(total_us, _sec_to_us(b_s)) - s_us)
            script_file.add_segment(
                draft.VideoSegment(
                    str(bar_png),
                    draft.Timerange(s_us, d_us),
                    clip_settings=draft.ClipSettings(scale_x=1.0, scale_y=1.0, transform_x=0.0, transform_y=-0.937),
                ),
                track=tr_chbar,
            )

    # 5. Subtitles (one independent editable TextSegment per subtitle clause)
    sub_count = 0
    for s in sentences:
        txt = str(s.get("text") or "").strip()
        if not txt:
            continue
        s_us = _sec_to_us(float(s["a"]))
        e_us = _sec_to_us(float(s["b"]))
        d_us = max(_sec_to_us(0.15), min(total_us, e_us) - s_us)
        t_seg = draft.TextSegment(
            txt,
            draft.Timerange(s_us, d_us),
            style=draft.TextStyle(
                size=6.5,
                bold=True,
                color=(1.0, 1.0, 1.0),
                align=1,
                auto_wrapping=False,
                max_line_width=0.92,
            ),
            border=draft.TextBorder(color=(0.08, 0.09, 0.12), width=24.0),
            clip_settings=draft.ClipSettings(transform_x=0.0, transform_y=-0.76),
        )
        script_file.add_segment(t_seg, track=tr_sub)
        sub_count += 1

    # 6. Voiceover audio track (copied locally into draft assets)
    local_vo = assets_dir / vo_audio.name
    shutil.copy2(vo_audio, local_vo)
    script_file.add_segment(
        draft.AudioSegment(str(local_vo), draft.Timerange(0, total_us), volume=1.0),
        track=tr_vo,
    )

    # 7. Decoupled broadcast SFX track (intro chime + per-chapter page-turn SFX)
    sfx_count = 0
    chime_wav = _write_mono_wav(assets_dir / "sfx_intro_chime.wav", synthesize_intro_chime(24000), sr=24000)
    script_file.add_segment(
        draft.AudioSegment(str(chime_wav), draft.Timerange(0, min(total_us, _sec_to_us(0.55))), volume=0.75),
        track=tr_sfx,
    )
    sfx_count += 1

    turn_wav = _write_mono_wav(assets_dir / "sfx_page_turn.wav", synthesize_page_turn_sfx(24000), sr=24000)
    prev_ch = sentences[0].get("chapter_id") if sentences else None
    last_sfx_end = _sec_to_us(0.6)
    for s in sentences[1:]:
        cur_ch = s.get("chapter_id")
        if cur_ch != prev_ch:
            t_us = max(last_sfx_end + 10_000, _sec_to_us(max(0.0, float(s["a"]) - 0.08)))
            d_us = min(_sec_to_us(0.36), max(0, total_us - t_us))
            if d_us >= _sec_to_us(0.15):
                script_file.add_segment(
                    draft.AudioSegment(str(turn_wav), draft.Timerange(t_us, d_us), volume=0.8),
                    track=tr_sfx,
                )
                last_sfx_end = t_us + d_us
                sfx_count += 1
            prev_ch = cur_ch

    script_file.save()

    return {
        "draft_name": safe_name,
        "draft_path": str(draft_root),
        "drafts_dir": str(resolved_drafts_dir),
        "duration_sec": round(duration_sec, 2),
        "tracks": {
            "evidence_card_clips": card_clip_count,
            "subtitle_clips": sub_count,
            "chapter_bar_clips": len(chapters) if chapters else 0,
            "sfx_clips": sfx_count,
            "has_host_avatar": avatar_png is not None,
        },
    }
