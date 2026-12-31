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
        parsed = urlparse(raw)
        decoded = unquote(parsed.path or "")
        if re.match(r"^/[A-Za-z]:[\\/]", decoded):
            decoded = decoded.replace("\\", "/")
            drive = decoded[1:3]
            rest = decoded[3:]
            encoded = f"/{drive}{quote(rest, safe='/-._~')}"
        else:
            encoded = quote(decoded.replace("\\", "/"), safe="/:-._~")
        netloc = parsed.netloc or ""
        return f"file://{netloc}{encoded}"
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
    if re.match(r"^/[A-Za-z]:[\\/]", decoded):
        decoded = decoded[1:].replace("\\", "/")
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


def _load_commentary_profile(profile_path: Path | str | None = None) -> dict[str, Any]:
    """Load `profiles/yinxian_guancha.yaml` if present; return `{}` otherwise."""
    import yaml  # local optional import; PyYAML is a core dep

    candidates: list[Path] = []
    if profile_path is not None:
        candidates.append(Path(profile_path))
    else:
        candidates.append(Path("profiles") / "yinxian_guancha.yaml")
        candidates.append(Path(__file__).resolve().parents[3] / "profiles" / "yinxian_guancha.yaml")
    for cand in candidates:
        if cand.is_file():
            try:
                data = yaml.safe_load(cand.read_text(encoding="utf-8"))
                return data if isinstance(data, dict) else {}
            except Exception:
                return {}
    return {}


def _build_full_palette(sb: dict[str, Any], prof: dict[str, Any]) -> dict[str, tuple[int, int, int]]:
    from citeline.commentary.renderer import DEFAULT_PALETTE as _RENDERER_PAL

    merged: dict[str, Any] = {}
    if isinstance(prof.get("palette"), dict):
        merged.update(prof["palette"])
    if isinstance(sb.get("palette"), dict):
        merged.update(sb["palette"])
    out: dict[str, tuple[int, int, int]] = dict(_RENDERER_PAL)
    for k, v in merged.items():
        if k in out and isinstance(v, str):
            out[k] = _hex_to_rgb(v, out[k])
    return out


def _compute_chapter_spans(
    sb: dict[str, Any],
    sentences: list[dict[str, Any]],
    full_duration: float,
) -> list[dict[str, Any]]:
    chapters_cfg = sb.get("chapters") or [{"id": 1, "label": "正文", "turns": [1]}]
    turn_to_cid: dict[int, int] = {}
    for ch in chapters_cfg:
        for t_i in ch.get("turns", []):
            turn_to_cid[int(t_i)] = int(ch["id"])

    bounds: dict[int, list[float]] = {}
    for s in sentences:
        turn_raw = s.get("turn_idx", 1)
        cid = turn_to_cid.get(int(turn_raw), int(chapters_cfg[0]["id"]))
        s_a = float(s.get("a", 0.0))
        s_b = float(s.get("b", 0.0))
        if cid not in bounds:
            bounds[cid] = [s_a, s_b]
        else:
            bounds[cid][0] = min(bounds[cid][0], s_a)
            bounds[cid][1] = max(bounds[cid][1], s_b)

    spans: list[dict[str, Any]] = []
    cursor = 0.0
    for i, ch in enumerate(chapters_cfg):
        cid = int(ch["id"])
        st = 0.0 if i == 0 else cursor
        en = (
            full_duration
            if i == len(chapters_cfg) - 1
            else (
                bounds[cid][1]
                if cid in bounds
                else st + full_duration / max(1, len(chapters_cfg))
            )
        )
        if i < len(chapters_cfg) - 1:
            next_cid = int(chapters_cfg[i + 1]["id"])
            if next_cid in bounds:
                en = max(en, bounds[next_cid][0])
        en = min(full_duration, max(st + 1.0, en))
        spans.append({"cid": cid, "label": str(ch.get("label") or f"章节 {cid}"), "start": st, "end": en})
        cursor = en
    return spans


def generate_studio_framed_card_png(
    src_path: Path,
    out_path: Path,
    *,
    focus: bool = False,
    width: int = 1920,
    height: int = 1080,
) -> Path:
    """Place a static card into the exact `renderer.py` studio frame on a transparent RGBA canvas."""
    from citeline.commentary.renderer import _make_shadow, _round_card_image

    out_path.parent.mkdir(parents=True, exist_ok=True)
    canvas = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    if focus:
        x, y, cw, ch = 180, 56, 1560, 796
    else:
        x, y, cw, ch = 330, 96, 1260, 708
    canvas.alpha_composite(_make_shadow(x, y, cw, ch))
    src_im = Image.open(src_path).convert("RGBA")
    card_im = _round_card_image(src_im, cw, ch, radius=12)
    canvas.alpha_composite(card_im, (x, y))
    canvas.save(out_path, format="PNG")
    return out_path


def generate_avatars_overlay_png(
    out_path: Path,
    *,
    left_cfg: dict[str, Any],
    right_cfg: dict[str, Any],
    left_avatar: Path,
    right_avatar: Path,
    active_spk: str,
    focus: bool,
    pal: dict[str, tuple[int, int, int]],
    width: int = 1920,
    height: int = 1080,
) -> Path:
    """Render both host avatars + name pills onto a transparent 1920x1080 RGBA overlay PNG."""
    from citeline.commentary.renderer import _build_round_avatar_sprite

    out_path.parent.mkdir(parents=True, exist_ok=True)
    canvas = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    l_act = active_spk == left_cfg["id"]
    r_act = active_spk == right_cfg["id"]
    if focus:
        lsp, lax, lay = _build_round_avatar_sprite(
            left_avatar, r=68 if l_act else 62, name=left_cfg["name"], active=l_act,
            h_ratio=left_cfg["h_ratio"], top_pad_ratio=left_cfg["top_pad"],
            pal=pal, compact=True, x_offset_ratio=left_cfg["x_offset_ratio"],
        )
        rsp, rax, ray = _build_round_avatar_sprite(
            right_avatar, r=68 if r_act else 62, name=right_cfg["name"], active=r_act,
            h_ratio=right_cfg["h_ratio"], top_pad_ratio=right_cfg["top_pad"],
            pal=pal, compact=True, x_offset_ratio=right_cfg["x_offset_ratio"],
        )
        canvas.alpha_composite(lsp, (90 - lax, 732 - lay))
        canvas.alpha_composite(rsp, (1830 - rax, 732 - ray))
    else:
        lsp, lax, lay = _build_round_avatar_sprite(
            left_avatar, r=114 if l_act else 108, name=left_cfg["name"], active=l_act,
            h_ratio=left_cfg["h_ratio"], top_pad_ratio=left_cfg["top_pad"],
            pal=pal, compact=False, x_offset_ratio=left_cfg["x_offset_ratio"],
        )
        rsp, rax, ray = _build_round_avatar_sprite(
            right_avatar, r=114 if r_act else 108, name=right_cfg["name"], active=r_act,
            h_ratio=right_cfg["h_ratio"], top_pad_ratio=right_cfg["top_pad"],
            pal=pal, compact=False, x_offset_ratio=right_cfg["x_offset_ratio"],
        )
        canvas.alpha_composite(lsp, (165 - lax, 450 - lay))
        canvas.alpha_composite(rsp, (1755 - rax, 450 - ray))
    canvas.save(out_path, format="PNG")
    return out_path


def generate_chrome_overlay_png(
    out_path: Path,
    *,
    show_name: str,
    subtitle: str,
    episode_tag: str,
    chapter_spans: list[dict[str, Any]],
    active_cid: int,
    chapter_slots: list[tuple[int, int]],
    pal: dict[str, tuple[int, int, int]],
    width: int = 1920,
    height: int = 1080,
) -> Path:
    """Render top brand header + bottom chapter bar onto a transparent 1920x1080 RGBA overlay PNG."""
    from citeline.commentary.renderer import _fit_chapter_label
    from citeline.commentary.cards import load_cjk_font

    out_path.parent.mkdir(parents=True, exist_ok=True)
    canvas = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    dr = ImageDraw.Draw(canvas)

    # Top-left show header (keep top-right 100% clear for Bilibili watermark)
    f_show = load_cjk_font(28, True)
    f_sub = load_cjk_font(19, False)
    x0, y0 = 52, 16
    for dx in (-2, 0, 2):
        for dy in (-2, 0, 2):
            if dx or dy:
                dr.text((x0 + dx, y0 + dy), show_name, font=f_show, fill=(*pal["chapter_active"], 190))
    dr.text((x0, y0), show_name, font=f_show, fill=(255, 253, 248, 255))
    sw = int(dr.textlength(show_name, font=f_show))
    left_meta = f"{subtitle}  ｜  {episode_tag}" if episode_tag else subtitle
    dr.text((x0 + sw + 16, 23), left_meta, font=f_sub, fill=(235, 229, 248, 210))

    # Bottom chapter bar (y=1012..1080)
    bar_y, bar_h = 1012, 68
    dr.rectangle([0, bar_y, width, height], fill=(*pal["chapter_bg"], 255))
    chap_fonts = {21: load_cjk_font(21, True)}
    for i, sp in enumerate(chapter_spans):
        sx, ex = chapter_slots[i]
        slot_w = max(1, ex - sx)
        is_act = sp["cid"] == active_cid
        if is_act:
            dr.rectangle([sx, bar_y + 4, ex, height], fill=(*pal["chapter_active"], 255))
        if i > 0:
            dr.rectangle([sx - 1, bar_y + 10, sx + 1, height - 10], fill=(*pal["divider"], 255))
        fit_lbl, f_lbl, tw, th = _fit_chapter_label(dr, sp["label"], slot_w, chap_fonts)
        raw_tx = sx + (slot_w - tw) / 2.0
        tx = max(sx + 6.0, min(ex - 6.0 - tw, raw_tx)) if tw + 12.0 <= slot_w else sx + 4.0
        dr.text(
            (tx, bar_y + (bar_h - th) // 2 - 2),
            fit_lbl,
            font=f_lbl,
            fill=(255, 255, 255, 255) if is_act else (163, 170, 181, 255),
        )
    # Clean divider line only; smooth continuous progress lives on V6_PROGRESS.
    dr.rectangle([0, bar_y, width, bar_y + 4], fill=(*pal["divider"], 255))

    canvas.save(out_path, format="PNG")
    return out_path


def generate_progress_bar_mov(
    out_path: Path,
    *,
    duration_sec: float,
    fps: int = DEFAULT_FPS,
    bar_rgb: tuple[int, int, int] = (182, 160, 240),
    bar_y: int = 1012,
    bar_h: int = 4,
    width: int = 1920,
    height: int = 1080,
) -> Path | None:
    """Render a transparent 30fps `qtrle` RGBA `.mov` with a smooth 0%->100% progress bar."""
    import shutil
    import subprocess

    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg or duration_sec <= 0.0:
        return None
    out_path.parent.mkdir(parents=True, exist_ok=True)
    bar_png = out_path.with_suffix(".bar_tmp.png")
    bar_im = Image.new("RGBA", (width, bar_h), (*bar_rgb, 255))
    bar_im.save(bar_png, format="PNG")
    dur = max(0.1, float(duration_sec))
    fc = (
        f"[0:v][1:v]overlay=x='-W+(W*t/{dur:.6f})':y={int(bar_y)}:shortest=1:format=auto,"
        "format=argb"
    )
    cmd = [
        ffmpeg,
        "-y",
        "-hide_banner",
        "-loglevel",
        "error",
        "-f",
        "lavfi",
        "-i",
        f"color=c=black@0.0:s={width}x{height}:r={int(fps)}:d={dur:.6f},format=argb",
        "-loop",
        "1",
        "-i",
        str(bar_png),
        "-filter_complex",
        fc,
        "-c:v",
        "qtrle",
        "-pix_fmt",
        "argb",
        "-r",
        str(int(fps)),
        "-t",
        f"{dur:.6f}",
        str(out_path),
    ]
    try:
        proc = subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=180)
        if proc.returncode != 0 or not out_path.is_file() or out_path.stat().st_size == 0:
            return None
        return out_path
    except Exception:
        return None
    finally:
        try:
            bar_png.unlink(missing_ok=True)
        except OSError:
            pass


def prepare_resolve_stereo_wav(src_wav: Path, out_wav: Path, *, sample_rate: int = 48000) -> Path:
    """Convert mono/24kHz/unknown-layout WAV into Resolve-friendly 48kHz Stereo PCM16 WAV."""
    import shutil
    import subprocess

    if not src_wav or not src_wav.is_file():
        return src_wav
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        return src_wav
    out_wav.parent.mkdir(parents=True, exist_ok=True)
    cmd = [
        ffmpeg,
        "-y",
        "-hide_banner",
        "-loglevel",
        "error",
        "-i",
        str(src_wav),
        "-ar",
        str(int(sample_rate)),
        "-ac",
        "2",
        "-c:a",
        "pcm_s16le",
        str(out_wav),
    ]
    try:
        proc = subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=120)
        if proc.returncode == 0 and out_wav.is_file() and out_wav.stat().st_size > 0:
            return out_wav
    except Exception:
        pass
    return src_wav


def _resolve_micro_sfx_path(
    episode_dir: Path,
    sb: dict[str, Any],
    micro_sfx_path: Path | None = None,
) -> Path | None:
    if micro_sfx_path is not None:
        return micro_sfx_path if micro_sfx_path.is_file() else None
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


def export_commentary_otio(
    *,
    episode_dir: Path,
    out_dir: Path | None = None,
    storyboard_path: Path | None = None,
    manifest_path: Path | None = None,
    audio_path: Path | None = None,
    bgm_path: Path | None = None,
    micro_sfx_path: Path | None = None,
    fps: int | None = None,
    per_sentence_audio: bool = False,
    otio_name: str | None = None,
    srt_name: str | None = None,
    include_stage_layers: bool = True,
    include_progress_bar: bool = True,
    profile_path: Path | str | None = None,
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
        is_focus = bool(sh.get("focus", False))

        # Pre-frame static studio cards onto transparent 1920x1080 RGBA so V1_BG shows around them
        # and V4_AVATARS never collide with the card inside DaVinci Resolve.
        v2_media_path = media_path
        if include_stage_layers and is_still and stage_mode == "studio" and media_path.is_file() and media_path != bg_png:
            try:
                v2_media_path = generate_studio_framed_card_png(
                    media_path,
                    assets_dir / f"{clip_name}_studio.png",
                    focus=is_focus,
                )
            except Exception:
                v2_media_path = media_path

        v2_children.append(
            _make_clip(
                name=clip_name,
                target_url=path_to_otio_target_url(v2_media_path),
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
                    "focus": is_focus,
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

    # V4_AVATARS + V5_CHROME: WYSIWYG transparent stage overlays
    avatar_clip_count = 0
    chrome_clip_count = 0
    if include_stage_layers:
        prof = _load_commentary_profile(profile_path)
        full_pal = _build_full_palette(sb, prof)

        # V4_AVATARS (only when both host avatar files exist on disk)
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

        def _find_avatar(p_str: str) -> Path | None:
            cand = Path(str(p_str))
            if cand.is_file():
                return cand
            for base in (ep_dir, Path.cwd(), Path(__file__).resolve().parents[3]):
                c2 = base / cand
                if c2.is_file():
                    return c2
            return None

        left_av = _find_avatar(left_cfg["avatar"])
        right_av = _find_avatar(right_cfg["avatar"])
        if left_av is not None and right_av is not None and spans:
            avatar_png_cache: dict[tuple[str, bool], Path] = {}
            raw_v4_segments: list[tuple[int, int, str | None, bool]] = []
            for sp in spans:
                sh = sp["shot"]
                raw_motion = str(sh.get("motion_clip") or "").strip()
                raw_asset = str(sh.get("asset") or "").strip()
                is_mot = bool(raw_motion and (_resolve_episode_path(raw_motion, ep_dir).is_file() or not raw_asset))
                sm = str(sh.get("stage_mode") or ("fullbleed" if is_mot else "studio")).strip().lower()
                if sm != "studio":
                    raw_v4_segments.append((sp["start_frame"], sp["end_frame"], None, False))
                    continue
                is_foc = bool(sh.get("focus", False))
                sf_shot, ef_shot = sp["start_frame"], sp["end_frame"]
                # Split studio shot by speaker turns from manifest sentences
                sub_cuts: list[tuple[int, int, str]] = []
                for sent in sentences:
                    sa_f = int(round(float(sent.get("a", 0.0)) * eff_fps))
                    sb_f = int(round(float(sent.get("b", 0.0)) * eff_fps))
                    ov_a = max(sf_shot, sa_f)
                    ov_b = min(ef_shot, sb_f)
                    if ov_b <= ov_a:
                        continue
                    spk = str(sent.get("speaker") or left_cfg["id"])
                    if spk not in (left_cfg["id"], right_cfg["id"]):
                        spk = left_cfg["id"]
                    sub_cuts.append((ov_a, ov_b, spk))
                if not sub_cuts:
                    raw_v4_segments.append((sf_shot, ef_shot, left_cfg["id"], is_foc))
                else:
                    # Fill entire studio shot cleanly with no micro-gaps
                    cur_pos = sf_shot
                    for idx_c, (ca, cb, spk) in enumerate(sub_cuts):
                        seg_start = cur_pos
                        seg_end = ef_shot if idx_c == len(sub_cuts) - 1 else cb
                        if seg_end <= seg_start:
                            continue
                        raw_v4_segments.append((seg_start, seg_end, spk, is_foc))
                        cur_pos = seg_end

            # Merge adjacent identical states
            merged_v4: list[tuple[int, int, str | None, bool]] = []
            for seg_a, seg_b, spk, is_foc in raw_v4_segments:
                if seg_b <= seg_a:
                    continue
                if merged_v4 and merged_v4[-1][2] == spk and merged_v4[-1][3] == is_foc and merged_v4[-1][1] == seg_a:
                    prev_a, _, _, _ = merged_v4[-1]
                    merged_v4[-1] = (prev_a, seg_b, spk, is_foc)
                else:
                    merged_v4.append((seg_a, seg_b, spk, is_foc))

            v4_children: list[dict[str, Any]] = []
            for seg_a, seg_b, spk, is_foc in merged_v4:
                seg_dur = seg_b - seg_a
                if spk is None:
                    v4_children.append(_make_gap(seg_dur, eff_fps, name="fullbleed_gap"))
                    continue
                key = (spk, is_foc)
                if key not in avatar_png_cache:
                    mode_tag = "foc" if is_foc else "std"
                    avatar_png_cache[key] = generate_avatars_overlay_png(
                        assets_dir / f"avatars_{spk}_{mode_tag}.png",
                        left_cfg=left_cfg,
                        right_cfg=right_cfg,
                        left_avatar=left_av,
                        right_avatar=right_av,
                        active_spk=spk,
                        focus=is_foc,
                        pal=full_pal,
                    )
                av_png = avatar_png_cache[key]
                v4_children.append(
                    _make_clip(
                        name=f"avatars_{spk}_{'foc' if is_foc else 'std'}",
                        target_url=path_to_otio_target_url(av_png),
                        source_start_frame=0,
                        source_duration_frames=seg_dur,
                        available_frames=max(seg_dur, total_frames, eff_fps * MIN_STILL_AVAIL_SECONDS),
                        fps=eff_fps,
                        citeline_meta={"role": "avatars", "speaker": spk, "focus": is_foc},
                    )
                )
                avatar_clip_count += 1
            if v4_children:
                tracks.append(
                    _make_track("V4_AVATARS", "Video", v4_children, metadata={"citeline": {"role": "avatars"}})
                )

        # V5_CHROME (top header + bottom chapter bar, 1 reusable RGBA PNG per chapter)
        from citeline.commentary.renderer import _compute_chapter_slots

        chap_spans = _compute_chapter_spans(sb, sentences, full_duration)
        if chap_spans:
            chap_slots = _compute_chapter_slots(chap_spans, full_duration, bar_w=1920, min_slot_w=140)
            v5_children: list[dict[str, Any]] = []
            c_cursor_f = 0
            for idx_ch, csp in enumerate(chap_spans):
                if idx_ch == len(chap_spans) - 1:
                    end_cf = total_frames
                else:
                    rem = len(chap_spans) - idx_ch - 1
                    end_cf = max(c_cursor_f + 1, min(total_frames - rem, int(round(float(csp["end"]) * eff_fps))))
                cdur_f = max(1, end_cf - c_cursor_f)
                ch_png = generate_chrome_overlay_png(
                    assets_dir / f"chrome_ch{int(csp['cid']):02d}.png",
                    show_name=str(sb.get("show_name") or "引线观察"),
                    subtitle=str(sb.get("header_subtitle") or "CITELINE · 深度观察"),
                    episode_tag=str(sb.get("episode_tag") or ""),
                    chapter_spans=chap_spans,
                    active_cid=int(csp["cid"]),
                    chapter_slots=chap_slots,
                    pal=full_pal,
                )
                v5_children.append(
                    _make_clip(
                        name=f"chrome_ch{int(csp['cid']):02d}",
                        target_url=path_to_otio_target_url(ch_png),
                        source_start_frame=0,
                        source_duration_frames=cdur_f,
                        available_frames=max(cdur_f, total_frames, eff_fps * MIN_STILL_AVAIL_SECONDS),
                        fps=eff_fps,
                        citeline_meta={"role": "chrome", "chapter_id": int(csp["cid"])},
                    )
                )
                c_cursor_f += cdur_f
                chrome_clip_count += 1
            tracks.append(
                _make_track("V5_CHROME", "Video", v5_children, metadata={"citeline": {"role": "chrome"}})
            )

        # V6_PROGRESS: smooth 30fps transparent RGBA progress bar (0% -> 100%)
        if include_progress_bar and full_duration > 0.0:
            prog_mov = generate_progress_bar_mov(
                assets_dir / "progress_bar_smooth.mov",
                duration_sec=total_frames / float(eff_fps),
                fps=eff_fps,
                bar_rgb=full_pal["accent_light"],
            )
            if prog_mov is not None:
                tracks.append(
                    _make_track(
                        "V6_PROGRESS",
                        "Video",
                        [
                            _make_clip(
                                name="progress_bar_smooth",
                                target_url=path_to_otio_target_url(prog_mov),
                                source_start_frame=0,
                                source_duration_frames=total_frames,
                                available_frames=total_frames,
                                fps=eff_fps,
                                citeline_meta={"role": "progress_bar"},
                            )
                        ],
                        metadata={"citeline": {"role": "progress_bar"}},
                    )
                )

    # A1: Voiceover (converted to 48kHz Stereo PCM16 WAV for DaVinci Resolve channel mapping)
    a_path = _resolve_audio_path(ep_dir, sb, audio_path)
    if a_path is not None and a_path.is_file():
        a_path = prepare_resolve_stereo_wav(
            a_path,
            assets_dir / f"{a_path.stem}_48k_stereo.wav",
            sample_rate=48000,
        )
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
    tracks.append(
        _make_track(
            "A1_VO",
            "Audio",
            a1_children,
            metadata={
                "citeline": {"role": "vo"},
                "Resolve_OTIO": {"Audio Type": "Stereo"},
            },
        )
    )

    # A2_MICRO_SFX: Optional independent micro-SFX audio track
    sfx_p = _resolve_micro_sfx_path(ep_dir, sb, micro_sfx_path)
    if sfx_p is not None:
        sfx_use = prepare_resolve_stereo_wav(
            sfx_p,
            assets_dir / f"{sfx_p.stem}_48k_stereo.wav",
            sample_rate=48000,
        )
        tracks.append(
            _make_track(
                "A2_MICRO_SFX",
                "Audio",
                [
                    _make_clip(
                        name=sfx_use.stem,
                        target_url=path_to_otio_target_url(sfx_use),
                        source_start_frame=0,
                        source_duration_frames=total_frames,
                        available_frames=total_frames,
                        fps=eff_fps,
                        citeline_meta={"role": "micro_sfx"},
                    )
                ],
                metadata={
                    "citeline": {"role": "micro_sfx"},
                    "Resolve_OTIO": {"Audio Type": "Stereo"},
                },
            )
        )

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
        "avatar_clip_count": avatar_clip_count,
        "chrome_clip_count": chrome_clip_count,
        "has_micro_sfx": sfx_p is not None,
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
