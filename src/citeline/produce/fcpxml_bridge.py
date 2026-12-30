"""FCPXML 1.9 exporter for 《引线简报》 (`produce`) targeting DaVinci Resolve 18.6.6.

Strictly follows `docs/resolve_collaboration_spec.md` Resolve 18.6.6 safety redlines:
- Sequence: 1920x1080, 30fps (`FFVideoFormat1080p30`), `1-1-1 (Rec. 709)`, `tcFormat="NDF"`.
- `A1_VO` (`lane="-1"`): smart-cached 48kHz Stereo PCM16 WAV.
- Every still image `<asset>` (`.png`/`.jpg`/`.jpeg`/`.webp`/`.bmp`/`.tif`/`.tiff`) declares
  `duration="0s"` and uses `<media-rep kind="original-media" src="file://localhost/..."/>`.
- ZERO `<adjust-transform>` or `<adjust-blend>` keyframes are ever emitted on still clips
  (avoids the Resolve 18.6.6 `682563307` / 0%-opacity bug).
- Track layout:
  - `V1_BG` (Spine)      : Clean theme grid background PNG (`otio_assets/bg_produce_grid.png`)
  - `V2_CARDS` (`lane=1`): Snapped per-shot evidence/data/photo cards & Remotion MP4 motion clips
  - `V3_SUBTITLES` (`lane=2`): Pixel-level transparent RGBA broadcast subtitle PNGs (`sub_XXXX_<sha1>.png`)
  - `V4_PROGRESS` (`lane=3`): Optional smart-cached 30fps transparent progress bar `.mov`
  - `A1_VO` (`lane=-1`)  : 48kHz Stereo PCM16 WAV voiceover
  - External `.srt`      : UTF-8 subtitles with `<0.18s` micro-gap anti-flicker bridge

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

from citeline.commentary.fcpxml_bridge import generate_broadcast_subtitle_png
from citeline.commentary.otio_bridge import (
    DEFAULT_FPS,
    DEFAULT_PALETTE,
    _hex_to_rgb,
    export_srt,
    generate_grid_bg_png,
    generate_progress_bar_mov,
    path_to_file_uri,
    prepare_resolve_stereo_wav,
)

_STILL_EXTENSIONS = frozenset({".png", ".jpg", ".jpeg", ".webp", ".bmp", ".tif", ".tiff"})
_DEFAULT_LIGHT_BG = (244, 241, 234)    # #F4F1EA warm editorial paper
_DEFAULT_LIGHT_GRID = (229, 223, 211)  # #E5DFD3 subtle grid
_DEFAULT_ACCENT_RGB = (230, 138, 62)   # #E68A3E reference amber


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
    """Locate the `produce` video output directory containing `manifest.json`.

    Accepts either:
    - `<episode_dir>/` containing `video/manifest.json`
    - `<video_dir>/` containing `manifest.json` directly
    """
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
            # Snap tiny gaps (<= 0.18s) between consecutive cards to avoid 1-frame background flash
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
        # Resolve 18.6.6 hard redline: still images MUST declare duration="0s"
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

    # Resolve episode stem name (prefer parent dir name when video_dir is named "video")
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

    # V2_CARDS (lane="1"): strictly NO adjust-transform / adjust-blend keyframes on stills
    images_map = manifest.get("images") or {}
    motion_clips_map = manifest.get("motion_clips") or {}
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
                    resolved_cards[ak] = (img_p, False)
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

    # V3_SUBTITLES (lane="2"): pixel-level transparent RGBA broadcast subtitle PNGs
    broadcast_sub_count = 0
    if include_broadcast_subtitles and sentences:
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

    # V4_PROGRESS (lane="3"): optional smart-cached 30fps smooth progress bar .mov
    has_progress_bar = False
    if include_progress_bar and manifest.get("show_chapter_bar", True) and full_duration > 0.0:
        prog_out = assets_dir / "progress_bar_smooth.mov"
        if reuse_cached_media and _is_cached_fresh(prog_out):
            prog_mov: Path | None = prog_out
        else:
            prog_mov = generate_progress_bar_mov(
                prog_out,
                duration_sec=total_frames / float(eff_fps),
                fps=eff_fps,
                bar_rgb=accent_rgb,
            )
        if prog_mov is not None and prog_mov.is_file():
            p_rid = register_asset(prog_mov, has_video=True, duration_frames=total_frames)
            ET.SubElement(
                spine_clip,
                "asset-clip",
                {
                    "ref": p_rid,
                    "lane": "3",
                    "offset": "0s",
                    "name": "progress_bar_smooth",
                    "start": "0s",
                    "duration": _ft(total_frames, eff_fps),
                },
            )
            has_progress_bar = True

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
    _, subtitle_count = export_srt(sentences, srt_path)

    return {
        "ok": True,
        "pipeline": "produce",
        "fcpxml_path": str(fcpxml_path),
        "srt_path": str(srt_path),
        "fps": eff_fps,
        "total_frames": total_frames,
        "duration_sec": round(full_duration, 3),
        "card_clip_count": card_clip_count,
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
    parser.add_argument("--no-progress-bar", action="store_true", help="Skip rendering V4_PROGRESS transparent .mov")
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
