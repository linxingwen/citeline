"""Pure-Python OpenTimelineIO (`.otio`) + UTF-8 `.srt` bridge for DaVinci Resolve 18.6.6 Free.

Exports a non-destructive, truly editable multi-track timeline (never flattened, never burned-in
subtitles) and imports Resolve-edited `.otio` timelines back into `overrides.json` (schema v1).

Track layout:
- ``V1_BG``         : Clean Midnight Indigo grid PNG (`#16182C` + 48px `#1E213B` grid)
- ``V2_SHOTS``      : Per-shot evidence cards, infographics, charts, and motion MP4 clips
- ``V3_HIGHLIGHTS`` : Optional transparent RGBA highlight overlays (mutable/adjustable)
- ``A1_VO``         : Voiceover audio (`vo_full.wav` or optional per-sentence clips)
- ``A2_BGM``        : Optional background music track (included only when present)
- External ``.srt`` : UTF-8 single-line subtitles with ``<0.18s`` micro-gap anti-flicker bridge

Zero external OTIO dependencies: emits and parses canonical OTIO JSON schemas
(`Timeline.1`, `Stack.1`, `Track.1`, `Clip.2`, `Gap.1`, `ExternalReference.1`,
`RationalTime.1`, `TimeRange.1`).
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any
from urllib.parse import quote, unquote, urlparse

from PIL import Image, ImageDraw

DEFAULT_FPS = 30
CANVAS_W = 1920
CANVAS_H = 1080
GRID_STEP = 48
MICRO_GAP_BRIDGE_SEC = 0.18
MIN_STILL_AVAIL_SECONDS = 60

DEFAULT_PALETTE: dict[str, tuple[int, int, int]] = {
    "paper_bg": (22, 24, 44),       # #16182C Midnight Indigo
    "paper_grid": (30, 33, 59),     # #1E213B subtle 48px grid
}

_STILL_EXTENSIONS = {".png", ".jpg", ".jpeg", ".webp", ".bmp", ".tif", ".tiff"}
_SHOT_NAME_RE = re.compile(r"^(shot_\d+)(?:_(.+))?$", re.IGNORECASE)


def _hex_to_rgb(hex_str: str, fallback: tuple[int, int, int]) -> tuple[int, int, int]:
    s = (hex_str or "").strip().lstrip("#")
    if len(s) == 6:
        try:
            return (int(s[0:2], 16), int(s[2:4], 16), int(s[4:6], 16))
        except ValueError:
            pass
    return fallback


def path_to_file_uri(path: Path | str) -> str:
    """Convert a local filesystem path (including Chinese/spaces/Windows drive) to RFC-3986 ``file:///`` URI."""
    raw = str(path).strip()
    if raw.lower().startswith("file://"):
        return raw
    # Handle synthetic Windows drive paths on any host cleanly as well as native paths.
    if re.match(r"^[A-Za-z]:[\\/]", raw):
        norm = raw.replace("\\", "/")
        drive = norm[:2]
        rest = norm[2:]
        encoded_rest = quote(rest, safe="/-._~")
        return f"file:///{drive}{encoded_rest}"
    p = Path(raw)
    try:
        return p.resolve().as_uri()
    except (OSError, ValueError):
        abs_posix = str(p.absolute()).replace("\\", "/")
        if not abs_posix.startswith("/"):
            abs_posix = "/" + abs_posix
        return "file://" + quote(abs_posix, safe="/:-._~")


def path_to_otio_target_url(path: Path | str) -> str:
    """Return a DaVinci Resolve 18.6-compatible ``target_url`` string.

    Verified live against DaVinci Resolve 18.6.6 on Windows:
    ``ImportTimelineFromFile`` rejects ``file:///C:/...`` URIs and returns ``nil``,
    while plain forward-slash filesystem paths (``C:/Users/...``) import cleanly.
    """
    raw = str(path).strip()
    if raw.lower().startswith("file://"):
        raw = file_uri_to_path(raw)
    if re.match(r"^[A-Za-z]:[\\/]", raw):
        return raw.replace("\\", "/")
    p = Path(raw)
    try:
        return str(p.resolve()).replace("\\", "/")
    except (OSError, ValueError):
        return str(p.absolute()).replace("\\", "/")


def file_uri_to_path(uri: str) -> str:
    """Decode an RFC-3986 ``file:///`` URI back into a normalized local path string."""
    raw = (uri or "").strip()
    if not raw.lower().startswith("file://"):
        return raw
    parsed = urlparse(raw)
    decoded = unquote(parsed.path or "")
    # Windows drive URI: file:///C:/... -> urlparse().path == '/C:/...'
    if re.match(r"^/[A-Za-z]:/", decoded):
        decoded = decoded[1:]
    if parsed.netloc and parsed.netloc.lower() not in ("", "localhost"):
        return f"//{parsed.netloc}{decoded}"
    return decoded


def _rational_time(value: int | float, rate: float) -> dict[str, Any]:
    return {
        "OTIO_SCHEMA": "RationalTime.1",
        "rate": float(rate),
        "value": value,
    }


def _time_range(start_value: int | float, duration_value: int | float, rate: float) -> dict[str, Any]:
    return {
        "OTIO_SCHEMA": "TimeRange.1",
        "duration": _rational_time(duration_value, rate),
        "start_time": _rational_time(start_value, rate),
    }


def _external_ref(
    target_url: str,
    *,
    name: str = "",
    available_frames: int,
    fps: float,
    metadata: dict[str, Any] | None = None,
) -> dict[str, Any]:
    return {
        "OTIO_SCHEMA": "ExternalReference.1",
        "metadata": dict(metadata or {}),
        "name": name,
        "available_range": _time_range(0, int(max(1, available_frames)), fps),
        "target_url": target_url,
    }


def _make_clip(
    *,
    name: str,
    target_url: str,
    source_start_frame: int,
    source_duration_frames: int,
    available_frames: int,
    fps: float,
    citeline_meta: dict[str, Any] | None = None,
) -> dict[str, Any]:
    dur_f = int(max(1, source_duration_frames))
    avail_f = int(max(dur_f, available_frames))
    meta: dict[str, Any] = {}
    if citeline_meta:
        meta["citeline"] = dict(citeline_meta)
    return {
        "OTIO_SCHEMA": "Clip.2",
        "metadata": meta,
        "name": name,
        "source_range": _time_range(int(max(0, source_start_frame)), dur_f, fps),
        "effects": [],
        "markers": [],
        "enabled": True,
        "media_references": {
            "DEFAULT_MEDIA": _external_ref(
                target_url,
                name=Path(file_uri_to_path(target_url)).name,
                available_frames=avail_f,
                fps=fps,
            )
        },
        "active_media_reference_key": "DEFAULT_MEDIA",
    }


def _make_gap(duration_frames: int, fps: float, name: str = "") -> dict[str, Any]:
    return {
        "OTIO_SCHEMA": "Gap.1",
        "metadata": {},
        "name": name,
        "source_range": _time_range(0, int(max(0, duration_frames)), fps),
        "effects": [],
        "markers": [],
        "enabled": True,
    }


def _make_track(
    name: str,
    kind: str,
    children: list[dict[str, Any]],
    *,
    metadata: dict[str, Any] | None = None,
) -> dict[str, Any]:
    return {
        "OTIO_SCHEMA": "Track.1",
        "metadata": dict(metadata or {}),
        "name": name,
        "source_range": None,
        "effects": [],
        "markers": [],
        "enabled": True,
        "children": children,
        "kind": kind,
    }


def _get_clip_media_url(clip: dict[str, Any]) -> str:
    refs = clip.get("media_references") or {}
    active_key = clip.get("active_media_reference_key") or "DEFAULT_MEDIA"
    ref = refs.get(active_key) or clip.get("media_reference") or {}
    if isinstance(ref, dict):
        return str(ref.get("target_url") or "")
    return ""


def _rt_to_seconds(rt: dict[str, Any] | None, fallback_fps: float) -> float:
    if not isinstance(rt, dict):
        return 0.0
    rate = float(rt.get("rate") or fallback_fps or DEFAULT_FPS)
    if rate <= 0:
        rate = float(DEFAULT_FPS)
    return float(rt.get("value") or 0.0) / rate


def _item_duration_seconds(item: dict[str, Any], fallback_fps: float) -> float:
    sr = item.get("source_range")
    if isinstance(sr, dict) and isinstance(sr.get("duration"), dict):
        return max(0.0, _rt_to_seconds(sr["duration"], fallback_fps))
    refs = item.get("media_references") or {}
    active_key = item.get("active_media_reference_key") or "DEFAULT_MEDIA"
    ref = refs.get(active_key) or item.get("media_reference") or {}
    if isinstance(ref, dict):
        ar = ref.get("available_range")
        if isinstance(ar, dict) and isinstance(ar.get("duration"), dict):
            return max(0.0, _rt_to_seconds(ar["duration"], fallback_fps))
    return 0.0


def _detect_timeline_fps(otio_data: dict[str, Any], default: int = DEFAULT_FPS) -> int:
    meta_fps = ((otio_data.get("metadata") or {}).get("citeline") or {}).get("fps")
    if meta_fps:
        try:
            v = int(round(float(meta_fps)))
            if v > 0:
                return v
        except (TypeError, ValueError):
            pass
    tracks = ((otio_data.get("tracks") or {}).get("children") or [])
    for tr in tracks:
        for child in tr.get("children") or []:
            sr = child.get("source_range") or {}
            dur = sr.get("duration") or {}
            rate = dur.get("rate")
            if rate:
                try:
                    v = int(round(float(rate)))
                    if v > 0:
                        return v
                except (TypeError, ValueError):
                    pass
    return default


def generate_grid_bg_png(
    out_path: Path,
    *,
    paper_bg: tuple[int, int, int] = DEFAULT_PALETTE["paper_bg"],
    paper_grid: tuple[int, int, int] = DEFAULT_PALETTE["paper_grid"],
    width: int = CANVAS_W,
    height: int = CANVAS_H,
    grid_step: int = GRID_STEP,
) -> Path:
    """Create a clean 1920x1080 Midnight Indigo grid background PNG for V1."""
    out_path.parent.mkdir(parents=True, exist_ok=True)
    img = Image.new("RGBA", (width, height), (*paper_bg, 255))
    draw = ImageDraw.Draw(img)
    for x in range(0, width + 1, grid_step):
        draw.line([(x, 0), (x, height)], fill=(*paper_grid, 255), width=1)
    for y in range(0, height + 1, grid_step):
        draw.line([(0, y), (width, y)], fill=(*paper_grid, 255), width=1)
    img.save(out_path, format="PNG")
    return out_path


def generate_highlight_overlay_png(
    hl_meta_path: Path,
    out_path: Path,
    *,
    size: tuple[int, int] = (CANVAS_W, CANVAS_H),
    fill_rgba: tuple[int, int, int, int] = (244, 211, 94, 108),
    underline_rgba: tuple[int, int, int, int] = (200, 50, 43, 238),
    underline_h: int = 4,
) -> Path | None:
    """Render a transparent RGBA PNG from a `.hl.json` highlight metadata file for V3."""
    if not hl_meta_path.is_file():
        return None
    try:
        data = json.loads(hl_meta_path.read_text(encoding="utf-8"))
    except Exception:
        return None
    rects = list(data.get("rects") or [])
    if not rects:
        return None

    stage_size = data.get("stage_size") or [size[0], size[1]]
    sw = float(stage_size[0] or size[0])
    sh = float(stage_size[1] or size[1])
    sx = size[0] / sw if sw > 0 else 1.0
    sy = size[1] / sh if sh > 0 else 1.0

    overlay = Image.new("RGBA", size, (0, 0, 0, 0))
    dr = ImageDraw.Draw(overlay)
    drawn = 0
    for r in rects:
        rw = float(r.get("w", 0.0))
        rh = float(r.get("h", 0.0))
        if rw <= 0 or rh <= 0:
            continue
        x0 = int(round((float(r.get("x", 0.0)) * sx))) - 3
        y0 = int(round((float(r.get("y", 0.0)) * sy))) - 2
        x1 = int(round((float(r.get("x", 0.0)) + rw) * sx)) + 3
        y1 = int(round((float(r.get("y", 0.0)) + rh) * sy)) + 2
        if x1 > x0 and y1 > y0:
            dr.rectangle([x0, y0, x1, y1], fill=fill_rgba)
            dr.rectangle([x0, y1 - underline_h, x1, y1], fill=underline_rgba)
            drawn += 1

    if drawn == 0:
        return None
    out_path.parent.mkdir(parents=True, exist_ok=True)
    overlay.save(out_path, format="PNG")
    return out_path


def _format_srt_timestamp(sec: float) -> str:
    ms_total = max(0, int(round(sec * 1000.0)))
    hh, rem = divmod(ms_total, 3_600_000)
    mm, rem = divmod(rem, 60_000)
    ss, ms = divmod(rem, 1000)
    return f"{hh:02d}:{mm:02d}:{ss:02d},{ms:03d}"


def export_srt(
    sentences: list[dict[str, Any]],
    out_srt: Path,
    *,
    micro_gap_bridge_sec: float = MICRO_GAP_BRIDGE_SEC,
) -> tuple[Path, int]:
    """Write external UTF-8 `.srt` subtitles using renderer's ``<0.18s`` anti-flicker bridge."""
    out_srt.parent.mkdir(parents=True, exist_ok=True)
    ordered = sorted(sentences, key=lambda s: float(s.get("a", 0.0)))
    blocks: list[str] = []
    idx = 0
    n = len(ordered)
    for i, sent in enumerate(ordered):
        text = str(sent.get("text") or "").strip()
        if not text:
            continue
        start_s = max(0.0, float(sent.get("a", 0.0)))
        end_s = max(start_s + 0.04, float(sent.get("b", start_s + 0.5)))
        if i + 1 < n:
            next_a = float(ordered[i + 1].get("a", end_s + 999.0))
            if 0.0 < (next_a - end_s) < micro_gap_bridge_sec:
                end_s = next_a
        idx += 1
        blocks.append(
            f"{idx}\n"
            f"{_format_srt_timestamp(start_s)} --> {_format_srt_timestamp(end_s)}\n"
            f"{text}\n"
        )
    content = "\n".join(blocks)
    if content and not content.endswith("\n"):
        content += "\n"
    out_srt.write_text(content, encoding="utf-8")
    return out_srt, idx


def _sentence_group_num(sent: dict[str, Any]) -> int:
    m = re.match(r"S(\d+)", str(sent.get("tts_group") or sent.get("id") or ""))
    return int(m.group(1)) if m else 1


def _resolve_shot_id(index: int, shot: dict[str, Any]) -> str:
    explicit = str(shot.get("shot_id") or "").strip()
    if explicit:
        return explicit
    return f"shot_{index + 1:02d}"


def _resolve_card_id(shot: dict[str, Any]) -> str:
    explicit = str(shot.get("card_id") or "").strip()
    if explicit:
        return explicit
    raw_clip = str(shot.get("motion_clip") or "").strip()
    if raw_clip:
        return Path(raw_clip).stem
    raw_asset = str(shot.get("asset") or "").strip()
    if raw_asset:
        return Path(raw_asset).stem
    return ""


def _resolve_shot_clip_name(shot_id: str, card_id: str) -> str:
    return f"{shot_id}_{card_id}" if card_id else shot_id


def _resolve_episode_path(raw: str, episode_dir: Path) -> Path:
    p = Path(raw)
    if p.is_absolute():
        return p
    return episode_dir / p


def _resolve_manifest_path(episode_dir: Path, sb: dict[str, Any], manifest_path: Path | None) -> Path:
    if manifest_path is not None:
        return manifest_path
    m_path = episode_dir / str(sb.get("manifest") or "audio/vo_manifest.json")
    if m_path.is_file():
        return m_path
    for alt in ("audio/vo_manifest_v3.json", "audio/vo_manifest.json"):
        cand = episode_dir / alt
        if cand.is_file():
            return cand
    return m_path


def _resolve_audio_path(episode_dir: Path, sb: dict[str, Any], audio_path: Path | None) -> Path:
    if audio_path is not None:
        return audio_path
    a_path = episode_dir / str(sb.get("audio") or "audio/vo_full.wav")
    if a_path.is_file():
        return a_path
    for alt in ("audio/vo_full.wav", "audio/vo_full_v2.wav"):
        cand = episode_dir / alt
        if cand.is_file():
            return cand
    return a_path


def _resolve_bgm_path(episode_dir: Path, sb: dict[str, Any], bgm_path: Path | None) -> Path | None:
    if bgm_path is not None:
        return bgm_path if bgm_path.is_file() else None
    raw_bgm = str(sb.get("bgm") or "").strip()
    if raw_bgm:
        cand = _resolve_episode_path(raw_bgm, episode_dir)
        if cand.is_file():
            return cand
    for rel in ("audio/bgm.wav", "audio/bgm.mp3", "audio/bgm.m4a", "audio/bgm_full.wav"):
        cand = episode_dir / rel
        if cand.is_file():
            return cand
    return None


def compute_snapped_shot_spans(
    shots: list[dict[str, Any]],
    sentences: list[dict[str, Any]],
    full_duration: float,
    fps: int,
) -> tuple[list[dict[str, Any]], int]:
    """Compute contiguous, zero-gap, integer-frame shot spans summing exactly to ``total_frames``."""
    total_frames = max(1, int(round(max(0.0, full_duration) * fps)))
    if not shots:
        return [], total_frames

    # Group sentence timestamps by S-number (e.g. S001 -> [0.18, 3.12])
    snum_bounds: dict[int, list[float]] = {}
    for s in sentences:
        snum = _sentence_group_num(s)
        a = float(s.get("a", 0.0))
        b = float(s.get("b", a))
        if snum not in snum_bounds:
            snum_bounds[snum] = [a, b]
        else:
            snum_bounds[snum][0] = min(snum_bounds[snum][0], a)
            snum_bounds[snum][1] = max(snum_bounds[snum][1], b)

    raw_bounds: list[tuple[float, float]] = []
    for sh in shots:
        from_s = int(sh.get("from_s", 1))
        to_s = int(sh.get("to_s", from_s))
        hit_a: list[float] = []
        hit_b: list[float] = []
        for snum, ab in snum_bounds.items():
            if from_s <= snum <= to_s:
                hit_a.append(ab[0])
                hit_b.append(ab[1])
        if hit_a and hit_b:
            raw_bounds.append((min(hit_a), max(hit_b)))
        else:
            raw_bounds.append((0.0, 0.0))

    # Build contiguous float end times (0 .. full_duration) before integer-frame snapping
    n = len(shots)
    float_ends: list[float] = []
    prev_end = 0.0
    for i in range(n):
        if i == n - 1:
            end_s = float(full_duration)
        else:
            next_start = raw_bounds[i + 1][0]
            cur_end = raw_bounds[i][1]
            if next_start > prev_end:
                end_s = next_start
            elif cur_end > prev_end:
                end_s = cur_end
            else:
                # Even fallback split of remaining timeline
                rem = max(0.0, float(full_duration) - prev_end)
                end_s = prev_end + rem / max(1, n - i)
            end_s = max(prev_end + (1.0 / fps), min(float(full_duration), end_s))
        float_ends.append(end_s)
        prev_end = end_s

    spans: list[dict[str, Any]] = []
    cur_f = 0
    for i, sh in enumerate(shots):
        remaining_shots = n - i - 1
        if i == n - 1:
            end_f = total_frames
        else:
            target_end_f = int(round(float_ends[i] * fps))
            # Guarantee every shot has >= 1 integer frame while keeping total_frames exact
            min_end_f = cur_f + 1
            max_end_f = max(min_end_f, total_frames - remaining_shots)
            end_f = max(min_end_f, min(max_end_f, target_end_f))
        dur_f = max(1, end_f - cur_f)
        shot_id = _resolve_shot_id(i, sh)
        card_id = _resolve_card_id(sh)
        spans.append(
            {
                "index": i,
                "shot_id": shot_id,
                "card_id": card_id,
                "clip_name": _resolve_shot_clip_name(shot_id, card_id),
                "shot": sh,
                "start_frame": cur_f,
                "end_frame": cur_f + dur_f,
                "duration_frames": dur_f,
                "start_sec": cur_f / fps,
                "duration_sec": dur_f / fps,
                "end_sec": (cur_f + dur_f) / fps,
            }
        )
        cur_f += dur_f

    return spans, total_frames


def export_commentary_otio(
    *,
    episode_dir: Path,
    out_dir: Path | None = None,
    storyboard_path: Path | None = None,
    manifest_path: Path | None = None,
    audio_path: Path | None = None,
    bgm_path: Path | None = None,
    fps: int | None = None,
    per_sentence_audio: bool = False,
    otio_name: str | None = None,
    srt_name: str | None = None,
) -> dict[str, Any]:
    """Export an editable multi-track `.otio` timeline + external UTF-8 `.srt` for DaVinci Resolve 18.6.6."""
    ep_dir = Path(episode_dir)
    sb_p = storyboard_path or (ep_dir / "storyboard.json")
    sb = json.loads(sb_p.read_text(encoding="utf-8"))

    m_p = _resolve_manifest_path(ep_dir, sb, manifest_path)
    manifest = json.loads(m_p.read_text(encoding="utf-8"))
    sentences: list[dict[str, Any]] = list(manifest.get("sentences") or [])
    full_duration = float(manifest.get("duration_sec") or 0.0)
    if full_duration <= 0.0 and sentences:
        full_duration = max(float(s.get("b", 0.0)) for s in sentences)

    eff_fps = int(fps or sb.get("fps") or DEFAULT_FPS)
    if eff_fps <= 0:
        eff_fps = DEFAULT_FPS

    target_dir = Path(out_dir) if out_dir is not None else (ep_dir / "otio")
    assets_dir = target_dir / "otio_assets"
    assets_dir.mkdir(parents=True, exist_ok=True)

    # Palette from storyboard (matching renderer.py Midnight Indigo defaults)
    pal_cfg = sb.get("palette") or {}
    paper_bg = _hex_to_rgb(str(pal_cfg.get("paper_bg") or ""), DEFAULT_PALETTE["paper_bg"])
    paper_grid = _hex_to_rgb(str(pal_cfg.get("paper_grid") or ""), DEFAULT_PALETTE["paper_grid"])

    # Compute zero-gap integer-frame shot spans
    shots: list[dict[str, Any]] = list(sb.get("shots") or [])
    spans, total_frames = compute_snapped_shot_spans(shots, sentences, full_duration, eff_fps)

    # V1: clean Midnight Indigo grid background PNG
    bg_png = generate_grid_bg_png(
        assets_dir / "bg_midnight_indigo.png",
        paper_bg=paper_bg,
        paper_grid=paper_grid,
    )
    v1_track = _make_track(
        "V1_BG",
        "Video",
        [
            _make_clip(
                name="bg_midnight_indigo",
                target_url=path_to_otio_target_url(bg_png),
                source_start_frame=0,
                source_duration_frames=total_frames,
                available_frames=total_frames,
                fps=eff_fps,
                citeline_meta={"role": "background", "track": "V1_BG"},
            )
        ],
        metadata={"citeline": {"role": "background"}},
    )

    # V2: editable per-shot cards / infographics / charts / motion clips
    v2_children: list[dict[str, Any]] = []
    # V3: optional transparent RGBA highlight overlays (mutable/adjustable)
    v3_children: list[dict[str, Any]] = []
    v3_cursor_f = 0
    highlight_count = 0

    for sp in spans:
        sh = sp["shot"]
        shot_id = sp["shot_id"]
        card_id = sp["card_id"]
        clip_name = sp["clip_name"]
        dur_f = sp["duration_frames"]
        start_f = sp["start_frame"]
        end_f = sp["end_frame"]

        raw_motion = str(sh.get("motion_clip") or "").strip()
        raw_asset = str(sh.get("asset") or "").strip()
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
        avail_f = max(dur_f, total_frames, eff_fps * MIN_STILL_AVAIL_SECONDS) if is_still else dur_f
        stage_mode = str(sh.get("stage_mode") or ("fullbleed" if is_motion else "studio")).strip().lower()

        v2_children.append(
            _make_clip(
                name=clip_name,
                target_url=path_to_otio_target_url(media_path),
                source_start_frame=0,
                source_duration_frames=dur_f,
                available_frames=avail_f,
                fps=eff_fps,
                citeline_meta={
                    "role": "shot",
                    "shot_id": shot_id,
                    "card_id": card_id,
                    "from_s": int(sh.get("from_s", 1)),
                    "to_s": int(sh.get("to_s", sh.get("from_s", 1))),
                    "stage_mode": stage_mode,
                    "focus": bool(sh.get("focus", False)),
                    "is_motion": is_motion,
                    "orig_start_sec": round(sp["start_sec"], 3),
                    "orig_duration_sec": round(sp["duration_sec"], 3),
                    "orig_asset_path": raw_motion if is_motion else raw_asset,
                },
            )
        )

        # Optional V3 highlight overlay
        hl_start_raw = sh.get("highlight_start_sec")
        raw_hl_meta = str(sh.get("highlight_meta") or "").strip()
        hl_meta_p: Path | None = None
        if raw_hl_meta:
            cand_hm = _resolve_episode_path(raw_hl_meta, ep_dir)
            if cand_hm.is_file():
                hl_meta_p = cand_hm
        elif not is_motion and media_path.with_suffix(".hl.json").is_file():
            hl_meta_p = media_path.with_suffix(".hl.json")

        if hl_meta_p is not None and hl_start_raw is not None:
            hl_png = generate_highlight_overlay_png(
                hl_meta_p,
                assets_dir / f"{clip_name}_hl.png",
            )
            if hl_png is not None:
                hl_start_f = int(round(float(hl_start_raw) * eff_fps))
                hl_start_f = max(start_f, min(end_f - 1, hl_start_f))
                hl_dur_f = max(1, end_f - hl_start_f)
                if hl_start_f > v3_cursor_f:
                    v3_children.append(_make_gap(hl_start_f - v3_cursor_f, eff_fps, name="gap"))
                    v3_cursor_f = hl_start_f
                v3_children.append(
                    _make_clip(
                        name=f"{clip_name}_hl",
                        target_url=path_to_otio_target_url(hl_png),
                        source_start_frame=0,
                        source_duration_frames=hl_dur_f,
                        available_frames=max(hl_dur_f, total_frames, eff_fps * MIN_STILL_AVAIL_SECONDS),
                        fps=eff_fps,
                        citeline_meta={
                            "role": "highlight",
                            "shot_id": shot_id,
                            "card_id": card_id,
                            "orig_start_sec": round(float(hl_start_raw), 3),
                            "orig_duration_sec": round(hl_dur_f / eff_fps, 3),
                        },
                    )
                )
                v3_cursor_f += hl_dur_f
                highlight_count += 1

    v2_track = _make_track("V2_SHOTS", "Video", v2_children, metadata={"citeline": {"role": "shots"}})
    tracks: list[dict[str, Any]] = [v1_track, v2_track]

    if v3_children:
        if v3_cursor_f < total_frames:
            v3_children.append(_make_gap(total_frames - v3_cursor_f, eff_fps, name="tail_gap"))
        tracks.append(
            _make_track(
                "V3_HIGHLIGHTS",
                "Video",
                v3_children,
                metadata={"citeline": {"role": "highlights"}},
            )
        )

    # A1: Voiceover (vo_full.wav or optional per-sentence clips if WAVs exist)
    a_path = _resolve_audio_path(ep_dir, sb, audio_path)
    a1_children: list[dict[str, Any]] = []
    if per_sentence_audio:
        sent_clips_built = 0
        a_cursor_f = 0
        ordered_sents = sorted(sentences, key=lambda s: float(s.get("a", 0.0)))
        for s in ordered_sents:
            raw_wav = str(s.get("wav_path") or s.get("audio_path") or "").strip()
            if not raw_wav:
                continue
            wav_p = _resolve_episode_path(raw_wav, ep_dir)
            if not wav_p.is_file():
                continue
            sf = max(a_cursor_f, int(round(float(s.get("a", 0.0)) * eff_fps)))
            ef = min(total_frames, max(sf + 1, int(round(float(s.get("b", 0.0)) * eff_fps))))
            if sf > a_cursor_f:
                a1_children.append(_make_gap(sf - a_cursor_f, eff_fps, name="gap"))
            a1_children.append(
                _make_clip(
                    name=str(s.get("id") or s.get("tts_group") or wav_p.stem),
                    target_url=path_to_otio_target_url(wav_p),
                    source_start_frame=0,
                    source_duration_frames=ef - sf,
                    available_frames=ef - sf,
                    fps=eff_fps,
                    citeline_meta={
                        "role": "vo_sentence",
                        "sentence_id": str(s.get("id") or ""),
                        "tts_group": str(s.get("tts_group") or ""),
                        "speaker": str(s.get("speaker") or ""),
                    },
                )
            )
            a_cursor_f = ef
            sent_clips_built += 1
        if sent_clips_built == 0:
            a1_children = []
        elif a_cursor_f < total_frames:
            a1_children.append(_make_gap(total_frames - a_cursor_f, eff_fps, name="tail_gap"))

    if not a1_children:
        a1_children.append(
            _make_clip(
                name=a_path.stem if a_path else "vo_full",
                target_url=path_to_otio_target_url(a_path),
                source_start_frame=0,
                source_duration_frames=total_frames,
                available_frames=total_frames,
                fps=eff_fps,
                citeline_meta={"role": "vo_full"},
            )
        )
    tracks.append(_make_track("A1_VO", "Audio", a1_children, metadata={"citeline": {"role": "vo"}}))

    # A2: Optional BGM track
    bgm_p = _resolve_bgm_path(ep_dir, sb, bgm_path)
    if bgm_p is not None:
        tracks.append(
            _make_track(
                "A2_BGM",
                "Audio",
                [
                    _make_clip(
                        name=bgm_p.stem,
                        target_url=path_to_otio_target_url(bgm_p),
                        source_start_frame=0,
                        source_duration_frames=total_frames,
                        available_frames=total_frames,
                        fps=eff_fps,
                        citeline_meta={"role": "bgm"},
                    )
                ],
                metadata={"citeline": {"role": "bgm"}},
            )
        )

    timeline_name = str(sb.get("episode_tag") or ep_dir.name)
    otio_doc: dict[str, Any] = {
        "OTIO_SCHEMA": "Timeline.1",
        "metadata": {
            "citeline": {
                "schema_version": 1,
                "episode_id": ep_dir.name,
                "episode_dir": str(ep_dir.resolve()) if ep_dir.exists() else str(ep_dir),
                "fps": eff_fps,
                "total_frames": total_frames,
                "duration_sec": round(full_duration, 3),
                "storyboard": str(sb_p),
                "manifest": str(m_p),
            }
        },
        "name": timeline_name,
        "global_start_time": _rational_time(0, eff_fps),
        "tracks": {
            "OTIO_SCHEMA": "Stack.1",
            "metadata": {},
            "name": "tracks",
            "source_range": None,
            "effects": [],
            "markers": [],
            "enabled": True,
            "children": tracks,
        },
    }

    ep_stem = ep_dir.name
    otio_path = target_dir / (otio_name or f"{ep_stem}.otio")
    srt_path = target_dir / (srt_name or f"{ep_stem}.srt")

    otio_path.write_text(json.dumps(otio_doc, ensure_ascii=False, indent=2), encoding="utf-8")
    _, subtitle_count = export_srt(sentences, srt_path)

    return {
        "ok": True,
        "otio_path": str(otio_path),
        "srt_path": str(srt_path),
        "bg_png_path": str(bg_png),
        "fps": eff_fps,
        "total_frames": total_frames,
        "duration_sec": round(full_duration, 3),
        "tracks": [t["name"] for t in tracks],
        "shot_count": len(spans),
        "highlight_count": highlight_count,
        "subtitle_count": subtitle_count,
    }


def _match_clip_to_baseline(
    clip: dict[str, Any],
    *,
    by_shot_id: dict[str, dict[str, Any]],
    by_card_id: dict[str, dict[str, Any]],
    by_clip_name: dict[str, dict[str, Any]],
    by_stem: dict[str, dict[str, Any]],
    strip_hl_suffix: bool = False,
) -> tuple[dict[str, Any] | None, str]:
    """Match an OTIO clip back to a baseline shot using 3-tier fallback.

    Tier 1: `clip.metadata["citeline"]["shot_id"]` / `["card_id"]`
    Tier 2: deterministic `clip.name` (`shot_02_web_mee_policy` or `shot_02`)
    Tier 3: `target_url` filename stem
    """
    c_meta = (clip.get("metadata") or {}).get("citeline") or {}
    if isinstance(c_meta, dict):
        sid = str(c_meta.get("shot_id") or "").strip()
        if sid and sid in by_shot_id:
            return by_shot_id[sid], "metadata.shot_id"
        cid = str(c_meta.get("card_id") or "").strip()
        if cid and cid in by_card_id:
            return by_card_id[cid], "metadata.card_id"

    cname = str(clip.get("name") or "").strip()
    if strip_hl_suffix and cname.lower().endswith("_hl"):
        cname = cname[:-3]
    if cname:
        if cname in by_clip_name:
            return by_clip_name[cname], "clip.name"
        if cname in by_shot_id:
            return by_shot_id[cname], "clip.name.shot_id"
        if cname in by_card_id:
            return by_card_id[cname], "clip.name.card_id"
        m = _SHOT_NAME_RE.match(cname)
        if m:
            m_sid = m.group(1).lower()
            m_cid = (m.group(2) or "").strip()
            if m_sid in by_shot_id:
                return by_shot_id[m_sid], "clip.name.prefix"
            if m_cid and m_cid in by_card_id:
                return by_card_id[m_cid], "clip.name.card"

    url = _get_clip_media_url(clip)
    if url:
        stem = Path(file_uri_to_path(url)).stem
        if strip_hl_suffix and stem.lower().endswith("_hl"):
            stem = stem[:-3]
        if stem in by_stem:
            return by_stem[stem], "target_url.stem"
        if stem in by_card_id:
            return by_card_id[stem], "target_url.card_id"
        if stem in by_clip_name:
            return by_clip_name[stem], "target_url.clip_name"
        m = _SHOT_NAME_RE.match(stem)
        if m and m.group(1).lower() in by_shot_id:
            return by_shot_id[m.group(1).lower()], "target_url.prefix"

    return None, "unmatched"


def _find_track(tracks: list[dict[str, Any]], *, role: str, name_prefixes: tuple[str, ...]) -> dict[str, Any] | None:
    for tr in tracks:
        tr_role = str(((tr.get("metadata") or {}).get("citeline") or {}).get("role") or "").lower()
        if tr_role == role:
            return tr
    for tr in tracks:
        nm = str(tr.get("name") or "").upper()
        if tr.get("kind") == "Video" and any(nm.startswith(p) for p in name_prefixes):
            return tr
    return None


def _relativize_asset_path(raw_path: str, episode_dir: Path | None) -> str:
    if not raw_path:
        return ""
    norm = raw_path.replace("\\", "/")
    if episode_dir is None:
        return norm
    try:
        ep_res = episode_dir.resolve()
        p_res = Path(raw_path).resolve()
        rel = p_res.relative_to(ep_res)
        return str(rel).replace("\\", "/")
    except (OSError, ValueError):
        return norm


def import_otio_overrides(
    *,
    otio_path: Path,
    out_overrides_path: Path | None = None,
    episode_dir: Path | None = None,
    storyboard_path: Path | None = None,
    manifest_path: Path | None = None,
    base_overrides_path: Path | None = None,
) -> dict[str, Any]:
    """Read a DaVinci Resolve-edited `.otio` timeline back into `overrides.json` (schema v1)."""
    otio_p = Path(otio_path)
    otio_data = json.loads(otio_p.read_text(encoding="utf-8"))
    fps = _detect_timeline_fps(otio_data, default=DEFAULT_FPS)
    otio_meta = ((otio_data.get("metadata") or {}).get("citeline") or {})

    ep_dir = episode_dir
    if ep_dir is None and otio_meta.get("episode_dir"):
        cand = Path(str(otio_meta["episode_dir"]))
        if cand.is_dir():
            ep_dir = cand

    sb: dict[str, Any] = {}
    sb_p = storyboard_path
    if sb_p is None and ep_dir is not None and (ep_dir / "storyboard.json").is_file():
        sb_p = ep_dir / "storyboard.json"
    elif sb_p is None and otio_meta.get("storyboard"):
        cand = Path(str(otio_meta["storyboard"]))
        if cand.is_file():
            sb_p = cand
    if sb_p is not None and sb_p.is_file():
        sb = json.loads(sb_p.read_text(encoding="utf-8"))

    manifest: dict[str, Any] = {}
    m_p = manifest_path
    if m_p is None and ep_dir is not None:
        cand_m = _resolve_manifest_path(ep_dir, sb, None)
        if cand_m.is_file():
            m_p = cand_m
    elif m_p is None and otio_meta.get("manifest"):
        cand_m = Path(str(otio_meta["manifest"]))
        if cand_m.is_file():
            m_p = cand_m
    if m_p is not None and m_p.is_file():
        manifest = json.loads(m_p.read_text(encoding="utf-8"))

    # Build baseline shot lookup tables
    baseline_shots: list[dict[str, Any]] = list(sb.get("shots") or [])
    baseline_spans: list[dict[str, Any]] = []
    if baseline_shots and manifest:
        full_dur = float(manifest.get("duration_sec") or 0.0)
        baseline_spans, _ = compute_snapped_shot_spans(
            baseline_shots,
            list(manifest.get("sentences") or []),
            full_dur,
            fps,
        )
    else:
        for i, sh in enumerate(baseline_shots):
            sid = _resolve_shot_id(i, sh)
            cid = _resolve_card_id(sh)
            baseline_spans.append(
                {
                    "index": i,
                    "shot_id": sid,
                    "card_id": cid,
                    "clip_name": _resolve_shot_clip_name(sid, cid),
                    "shot": sh,
                    "start_sec": 0.0,
                    "duration_sec": 0.0,
                }
            )

    by_shot_id: dict[str, dict[str, Any]] = {}
    by_card_id: dict[str, dict[str, Any]] = {}
    by_clip_name: dict[str, dict[str, Any]] = {}
    by_stem: dict[str, dict[str, Any]] = {}
    for sp in baseline_spans:
        sid = sp["shot_id"]
        cid = sp["card_id"]
        cname = sp["clip_name"]
        by_shot_id[sid] = sp
        if cid and cid not in by_card_id:
            by_card_id[cid] = sp
        by_clip_name[cname] = sp
        sh = sp["shot"]
        for k in ("asset", "motion_clip"):
            raw = str(sh.get(k) or "").strip()
            if raw:
                st = Path(raw).stem
                if st not in by_stem:
                    by_stem[st] = sp

    # Load existing overrides as base (preserve sentence overrides & unrelated edits)
    overrides: dict[str, Any] = {
        "schema_version": 1,
        "fps": fps,
        "sentences": {},
        "shots": {},
        "highlights": {},
        "extra_clips": [],
    }
    if base_overrides_path is not None and Path(base_overrides_path).is_file():
        existing = json.loads(Path(base_overrides_path).read_text(encoding="utf-8"))
        if isinstance(existing, dict):
            overrides["sentences"] = dict(existing.get("sentences") or {})
            overrides["shots"] = dict(existing.get("shots") or {})
            overrides["highlights"] = dict(existing.get("highlights") or {})

    tracks: list[dict[str, Any]] = list(((otio_data.get("tracks") or {}).get("children") or []))

    # Locate V2 shots track (fallback: first video track that isn't V1_BG / V3_HIGHLIGHTS)
    shots_track = _find_track(tracks, role="shots", name_prefixes=("V2", "SHOTS"))
    if shots_track is None:
        for tr in tracks:
            if tr.get("kind") != "Video":
                continue
            nm = str(tr.get("name") or "").upper()
            if nm.startswith(("V1", "V3", "BG", "HIGHLIGHT")):
                continue
            shots_track = tr
            break

    seen_shot_ids: set[str] = set()
    shots_out: dict[str, Any] = dict(overrides.get("shots") or {})
    extra_clips: list[dict[str, Any]] = []
    order_idx = 0

    if shots_track is not None:
        cursor_sec = 0.0
        for item in shots_track.get("children") or []:
            schema = str(item.get("OTIO_SCHEMA") or "")
            dur_sec = _item_duration_seconds(item, fps)
            if schema.startswith("Gap"):
                cursor_sec += dur_sec
                continue
            if not schema.startswith("Clip"):
                cursor_sec += dur_sec
                continue

            matched, _method = _match_clip_to_baseline(
                item,
                by_shot_id=by_shot_id,
                by_card_id=by_card_id,
                by_clip_name=by_clip_name,
                by_stem=by_stem,
            )
            url = _get_clip_media_url(item)
            decoded_path = file_uri_to_path(url) if url else ""
            rel_path = _relativize_asset_path(decoded_path, ep_dir)
            c_meta = (item.get("metadata") or {}).get("citeline") or {}
            enabled = bool(item.get("enabled", True))

            if matched is not None:
                sid = matched["shot_id"]
                sh = matched["shot"]
                seen_shot_ids.add(sid)
                base_start = float(matched.get("start_sec", 0.0))
                if not manifest and isinstance(c_meta, dict) and c_meta.get("orig_start_sec") is not None:
                    base_start = float(c_meta["orig_start_sec"])

                entry: dict[str, Any] = {
                    "card_id": matched["card_id"],
                    "from_s": int(sh.get("from_s", 1)),
                    "to_s": int(sh.get("to_s", sh.get("from_s", 1))),
                    "start_sec": round(cursor_sec, 3),
                    "duration_sec": round(dur_sec, 3),
                    "delta_start_sec": round(cursor_sec - base_start, 3),
                    "enabled": enabled,
                    "order": order_idx,
                }
                order_idx += 1

                if decoded_path:
                    is_motion = Path(decoded_path).suffix.lower() in {".mp4", ".mov", ".mkv", ".webm"}
                    if is_motion:
                        entry["motion_clip"] = rel_path
                    else:
                        entry["asset_path"] = rel_path

                if isinstance(c_meta, dict):
                    if c_meta.get("stage_mode"):
                        entry["stage_mode"] = str(c_meta["stage_mode"])
                    if "focus" in c_meta:
                        entry["focus"] = bool(c_meta["focus"])
                else:
                    if sh.get("stage_mode"):
                        entry["stage_mode"] = str(sh["stage_mode"])
                    if "focus" in sh:
                        entry["focus"] = bool(sh["focus"])

                shots_out[sid] = entry
            elif isinstance(c_meta, dict) and c_meta.get("shot_id"):
                # Metadata-only shot (no baseline storyboard supplied)
                sid = str(c_meta["shot_id"])
                seen_shot_ids.add(sid)
                orig_start = float(c_meta.get("orig_start_sec") or 0.0)
                entry = {
                    "card_id": str(c_meta.get("card_id") or ""),
                    "start_sec": round(cursor_sec, 3),
                    "duration_sec": round(dur_sec, 3),
                    "delta_start_sec": round(cursor_sec - orig_start, 3),
                    "enabled": enabled,
                    "order": order_idx,
                }
                order_idx += 1
                if c_meta.get("from_s") is not None:
                    entry["from_s"] = int(c_meta["from_s"])
                if c_meta.get("to_s") is not None:
                    entry["to_s"] = int(c_meta["to_s"])
                if decoded_path:
                    is_motion = Path(decoded_path).suffix.lower() in {".mp4", ".mov", ".mkv", ".webm"}
                    entry["motion_clip" if is_motion else "asset_path"] = rel_path
                if c_meta.get("stage_mode"):
                    entry["stage_mode"] = str(c_meta["stage_mode"])
                if "focus" in c_meta:
                    entry["focus"] = bool(c_meta["focus"])
                shots_out[sid] = entry
            else:
                # Newly inserted user B-roll / unmatched clip
                extra_clips.append(
                    {
                        "track": str(shots_track.get("name") or "V2"),
                        "name": str(item.get("name") or Path(decoded_path).stem or "extra_clip"),
                        "asset_path": rel_path or decoded_path,
                        "start_sec": round(cursor_sec, 3),
                        "duration_sec": round(dur_sec, 3),
                        "stage_mode": "fullbleed",
                    }
                )

            cursor_sec += dur_sec

    # Mark baseline shots deleted in Resolve as enabled: False
    for sp in baseline_spans:
        sid = sp["shot_id"]
        if sid not in seen_shot_ids:
            sh = sp["shot"]
            shots_out[sid] = {
                "card_id": sp["card_id"],
                "from_s": int(sh.get("from_s", 1)),
                "to_s": int(sh.get("to_s", sh.get("from_s", 1))),
                "enabled": False,
                "note": "removed_in_otio",
            }

    # Parse V3 highlights track
    hl_track = _find_track(tracks, role="highlights", name_prefixes=("V3", "HIGHLIGHT"))
    highlights_out: dict[str, Any] = dict(overrides.get("highlights") or {})
    seen_hl_ids: set[str] = set()
    if hl_track is not None:
        cursor_sec = 0.0
        for item in hl_track.get("children") or []:
            schema = str(item.get("OTIO_SCHEMA") or "")
            dur_sec = _item_duration_seconds(item, fps)
            if schema.startswith("Gap"):
                cursor_sec += dur_sec
                continue
            if not schema.startswith("Clip"):
                cursor_sec += dur_sec
                continue
            matched, _method = _match_clip_to_baseline(
                item,
                by_shot_id=by_shot_id,
                by_card_id=by_card_id,
                by_clip_name=by_clip_name,
                by_stem=by_stem,
                strip_hl_suffix=True,
            )
            c_meta = (item.get("metadata") or {}).get("citeline") or {}
            sid = None
            orig_hl_start = None
            if matched is not None:
                sid = matched["shot_id"]
                if matched["shot"].get("highlight_start_sec") is not None:
                    orig_hl_start = float(matched["shot"]["highlight_start_sec"])
            elif isinstance(c_meta, dict) and c_meta.get("shot_id"):
                sid = str(c_meta["shot_id"])
            if orig_hl_start is None and isinstance(c_meta, dict) and c_meta.get("orig_start_sec") is not None:
                orig_hl_start = float(c_meta["orig_start_sec"])

            if sid is not None:
                seen_hl_ids.add(sid)
                offset_sec = round(cursor_sec - orig_hl_start, 3) if orig_hl_start is not None else 0.0
                highlights_out[sid] = {
                    "start_sec": round(cursor_sec, 3),
                    "offset_sec": offset_sec,
                    "enabled": bool(item.get("enabled", True)),
                }
            else:
                url = _get_clip_media_url(item)
                decoded_path = file_uri_to_path(url) if url else ""
                extra_clips.append(
                    {
                        "track": str(hl_track.get("name") or "V3"),
                        "name": str(item.get("name") or "extra_overlay"),
                        "asset_path": _relativize_asset_path(decoded_path, ep_dir) or decoded_path,
                        "start_sec": round(cursor_sec, 3),
                        "duration_sec": round(dur_sec, 3),
                        "stage_mode": "overlay",
                    }
                )
            cursor_sec += dur_sec

    # If V3 existed, mark deleted baseline highlights as disabled
    if hl_track is not None:
        for sp in baseline_spans:
            if sp["shot"].get("highlight_start_sec") is not None and sp["shot_id"] not in seen_hl_ids:
                highlights_out[sp["shot_id"]] = {"enabled": False}

    overrides["fps"] = fps
    overrides["shots"] = shots_out
    overrides["highlights"] = highlights_out
    overrides["extra_clips"] = extra_clips

    if out_overrides_path is not None:
        out_p = Path(out_overrides_path)
        out_p.parent.mkdir(parents=True, exist_ok=True)
        out_p.write_text(json.dumps(overrides, ensure_ascii=False, indent=2), encoding="utf-8")

    return overrides


__all__ = [
    "DEFAULT_FPS",
    "DEFAULT_PALETTE",
    "compute_snapped_shot_spans",
    "export_commentary_otio",
    "export_srt",
    "file_uri_to_path",
    "generate_grid_bg_png",
    "generate_highlight_overlay_png",
    "import_otio_overrides",
    "path_to_file_uri",
    "path_to_otio_target_url",
]
