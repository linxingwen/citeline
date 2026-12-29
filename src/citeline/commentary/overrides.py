"""Non-destructive `overrides.json` schema, validation, merge, and overlay helpers.

Follows Citeline's editable pipeline contract (`schema_version: 1`):
- Source artifacts (`script.md`, `storyboard.json`, `vo_manifest.json`) are NEVER mutated.
- Empty `{}` or missing `overrides.json` is a strict no-op.
- Sparse per-entry dicts allow overriding only the fields edited by a human or round-tripped
  from DaVinci Resolve OTIO timelines.
"""

from __future__ import annotations

import copy
import json
import re
from pathlib import Path
from typing import Any

OVERRIDES_SCHEMA_VERSION = 1
_VALID_STAGE_MODES = frozenset({"studio", "fullbleed"})
_VALID_EXTRA_TRACKS = frozenset({"V1", "V2", "V3", "A1", "A2"})

_SENTENCE_ALLOWED_KEYS = frozenset(
    {"pron", "display", "pause_after_sec", "speed", "skip_cache", "note"}
)
_SHOT_ALLOWED_KEYS = frozenset(
    {
        "card_id",
        "from_s",
        "to_s",
        "start_sec",
        "duration_sec",
        "delta_start_sec",
        "enabled",
        "asset_path",
        "motion_clip",
        "stage_mode",
        "focus",
        "order",
        "note",
    }
)
_HIGHLIGHT_ALLOWED_KEYS = frozenset(
    {"start_sec", "offset_sec", "enabled", "sweep_dur_sec", "note"}
)
_EXTRA_CLIP_ALLOWED_KEYS = frozenset(
    {"track", "name", "asset_path", "start_sec", "duration_sec", "stage_mode", "note"}
)


def default_overrides(*, fps: int = 30) -> dict[str, Any]:
    """Return an empty valid `overrides.json` structure (strict no-op)."""
    return {
        "schema_version": OVERRIDES_SCHEMA_VERSION,
        "fps": int(fps),
        "sentences": {},
        "shots": {},
        "highlights": {},
        "extra_clips": [],
    }


def _as_float(val: Any, field_name: str) -> float:
    if isinstance(val, bool) or not isinstance(val, (int, float)):
        raise ValueError(f"{field_name} must be a number, got {type(val).__name__}")
    return float(val)


def _as_int(val: Any, field_name: str) -> int:
    if isinstance(val, bool) or not isinstance(val, int):
        raise ValueError(f"{field_name} must be an int, got {type(val).__name__}")
    return int(val)


def validate_overrides(data: Any) -> dict[str, Any]:
    """Validate and normalize an `overrides.json` payload without mutating input."""
    if not isinstance(data, dict):
        raise ValueError(f"overrides payload must be a JSON object, got {type(data).__name__}")

    if not data:
        return default_overrides()

    raw_ver = data.get("schema_version", OVERRIDES_SCHEMA_VERSION)
    ver = _as_int(raw_ver, "schema_version")
    if ver != OVERRIDES_SCHEMA_VERSION:
        raise ValueError(
            f"Unsupported overrides schema_version={ver}; expected {OVERRIDES_SCHEMA_VERSION}"
        )

    raw_fps = data.get("fps", 30)
    fps = _as_int(raw_fps, "fps")
    if fps <= 0 or fps > 240:
        raise ValueError(f"fps must be in 1..240, got {fps}")

    raw_sents = data.get("sentences", {})
    if not isinstance(raw_sents, dict):
        raise ValueError("sentences must be an object mapping chunk ID -> override dict")
    norm_sents: dict[str, dict[str, Any]] = {}
    for sid, entry in raw_sents.items():
        if not isinstance(sid, str) or not sid.strip():
            raise ValueError(f"Invalid sentence override key: {sid!r}")
        if not isinstance(entry, dict):
            raise ValueError(f"sentences[{sid!r}] must be an object")
        out_e: dict[str, Any] = {}
        for k, v in entry.items():
            if k not in _SENTENCE_ALLOWED_KEYS:
                out_e[k] = copy.deepcopy(v)
                continue
            if v is None:
                continue
            if k in ("pron", "display", "note"):
                if not isinstance(v, str):
                    raise ValueError(f"sentences[{sid!r}].{k} must be a string")
                out_e[k] = v
            elif k == "pause_after_sec":
                fv = _as_float(v, f"sentences[{sid!r}].pause_after_sec")
                if fv < 0.0:
                    raise ValueError(f"sentences[{sid!r}].pause_after_sec must be >= 0")
                out_e[k] = fv
            elif k == "speed":
                fv = _as_float(v, f"sentences[{sid!r}].speed")
                if fv <= 0.0 or fv > 4.0:
                    raise ValueError(f"sentences[{sid!r}].speed must be in (0, 4.0]")
                out_e[k] = fv
            elif k == "skip_cache":
                if not isinstance(v, bool):
                    raise ValueError(f"sentences[{sid!r}].skip_cache must be a bool")
                out_e[k] = v
        norm_sents[sid.strip()] = out_e

    raw_shots = data.get("shots", {})
    if not isinstance(raw_shots, dict):
        raise ValueError("shots must be an object mapping shot_id -> override dict")
    norm_shots: dict[str, dict[str, Any]] = {}
    for sh_id, entry in raw_shots.items():
        if not isinstance(sh_id, str) or not sh_id.strip():
            raise ValueError(f"Invalid shot override key: {sh_id!r}")
        if not isinstance(entry, dict):
            raise ValueError(f"shots[{sh_id!r}] must be an object")
        out_e = {}
        for k, v in entry.items():
            if k not in _SHOT_ALLOWED_KEYS:
                out_e[k] = copy.deepcopy(v)
                continue
            if v is None:
                continue
            if k in ("card_id", "asset_path", "motion_clip", "note"):
                if not isinstance(v, str):
                    raise ValueError(f"shots[{sh_id!r}].{k} must be a string")
                out_e[k] = v
            elif k in ("from_s", "to_s", "order"):
                out_e[k] = _as_int(v, f"shots[{sh_id!r}].{k}")
            elif k == "start_sec":
                fv = _as_float(v, f"shots[{sh_id!r}].start_sec")
                if fv < 0.0:
                    raise ValueError(f"shots[{sh_id!r}].start_sec must be >= 0")
                out_e[k] = fv
            elif k == "duration_sec":
                fv = _as_float(v, f"shots[{sh_id!r}].duration_sec")
                if fv <= 0.0:
                    raise ValueError(f"shots[{sh_id!r}].duration_sec must be > 0")
                out_e[k] = fv
            elif k == "delta_start_sec":
                out_e[k] = _as_float(v, f"shots[{sh_id!r}].delta_start_sec")
            elif k in ("enabled", "focus"):
                if not isinstance(v, bool):
                    raise ValueError(f"shots[{sh_id!r}].{k} must be a bool")
                out_e[k] = v
            elif k == "stage_mode":
                if not isinstance(v, str):
                    raise ValueError(f"shots[{sh_id!r}].stage_mode must be a string")
                sm = v.strip().lower()
                if sm and sm not in _VALID_STAGE_MODES:
                    raise ValueError(
                        f"shots[{sh_id!r}].stage_mode must be one of {sorted(_VALID_STAGE_MODES)}, got {v!r}"
                    )
                if sm:
                    out_e[k] = sm
        norm_shots[sh_id.strip()] = out_e

    raw_hls = data.get("highlights", {})
    if not isinstance(raw_hls, dict):
        raise ValueError("highlights must be an object mapping shot_id/card_id -> override dict")
    norm_hls: dict[str, dict[str, Any]] = {}
    for hid, entry in raw_hls.items():
        if not isinstance(hid, str) or not hid.strip():
            raise ValueError(f"Invalid highlight override key: {hid!r}")
        if not isinstance(entry, dict):
            raise ValueError(f"highlights[{hid!r}] must be an object")
        out_e = {}
        for k, v in entry.items():
            if k not in _HIGHLIGHT_ALLOWED_KEYS:
                out_e[k] = copy.deepcopy(v)
                continue
            if v is None:
                continue
            if k == "start_sec":
                fv = _as_float(v, f"highlights[{hid!r}].start_sec")
                if fv < 0.0:
                    raise ValueError(f"highlights[{hid!r}].start_sec must be >= 0")
                out_e[k] = fv
            elif k == "offset_sec":
                out_e[k] = _as_float(v, f"highlights[{hid!r}].offset_sec")
            elif k == "sweep_dur_sec":
                fv = _as_float(v, f"highlights[{hid!r}].sweep_dur_sec")
                if fv <= 0.0:
                    raise ValueError(f"highlights[{hid!r}].sweep_dur_sec must be > 0")
                out_e[k] = fv
            elif k == "enabled":
                if not isinstance(v, bool):
                    raise ValueError(f"highlights[{hid!r}].enabled must be a bool")
                out_e[k] = v
            elif k == "note":
                if not isinstance(v, str):
                    raise ValueError(f"highlights[{hid!r}].note must be a string")
                out_e[k] = v
        norm_hls[hid.strip()] = out_e

    raw_extras = data.get("extra_clips", [])
    if not isinstance(raw_extras, list):
        raise ValueError("extra_clips must be a list of clip dicts")
    norm_extras: list[dict[str, Any]] = []
    for idx, clip in enumerate(raw_extras):
        if not isinstance(clip, dict):
            raise ValueError(f"extra_clips[{idx}] must be an object")
        if not isinstance(clip.get("asset_path"), str) or not clip["asset_path"].strip():
            raise ValueError(f"extra_clips[{idx}].asset_path must be a non-empty string")
        start_sec = _as_float(clip.get("start_sec"), f"extra_clips[{idx}].start_sec")
        dur_sec = _as_float(clip.get("duration_sec"), f"extra_clips[{idx}].duration_sec")
        if start_sec < 0.0:
            raise ValueError(f"extra_clips[{idx}].start_sec must be >= 0")
        if dur_sec <= 0.0:
            raise ValueError(f"extra_clips[{idx}].duration_sec must be > 0")
        track = str(clip.get("track", "V2")).strip().upper()
        if track not in _VALID_EXTRA_TRACKS:
            raise ValueError(
                f"extra_clips[{idx}].track must be one of {sorted(_VALID_EXTRA_TRACKS)}, got {track!r}"
            )
        sm = str(clip.get("stage_mode", "fullbleed")).strip().lower()
        if sm not in _VALID_STAGE_MODES:
            raise ValueError(
                f"extra_clips[{idx}].stage_mode must be one of {sorted(_VALID_STAGE_MODES)}, got {sm!r}"
            )
        norm_clip: dict[str, Any] = {
            "track": track,
            "name": str(clip.get("name") or Path(clip["asset_path"]).stem),
            "asset_path": clip["asset_path"].strip(),
            "start_sec": start_sec,
            "duration_sec": dur_sec,
            "stage_mode": sm,
        }
        if isinstance(clip.get("note"), str):
            norm_clip["note"] = clip["note"]
        for k, v in clip.items():
            if k not in _EXTRA_CLIP_ALLOWED_KEYS:
                norm_clip[k] = copy.deepcopy(v)
        norm_extras.append(norm_clip)

    out: dict[str, Any] = {
        "schema_version": ver,
        "fps": fps,
        "sentences": norm_sents,
        "shots": norm_shots,
        "highlights": norm_hls,
        "extra_clips": norm_extras,
    }
    return out


def load_overrides(path: Path | str | None) -> dict[str, Any]:
    """Load and validate `overrides.json`. Returns a strict no-op default if missing."""
    if path is None:
        return default_overrides()
    p = Path(path)
    if not p.is_file():
        return default_overrides()
    raw = json.loads(p.read_text(encoding="utf-8"))
    return validate_overrides(raw)


def save_overrides(path: Path | str, data: dict[str, Any]) -> Path:
    """Validate and atomically write `overrides.json` as UTF-8."""
    norm = validate_overrides(data)
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(norm, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return p


def merge_overrides(base: dict[str, Any], patch: dict[str, Any]) -> dict[str, Any]:
    """Non-destructively merge sparse `patch` overrides on top of `base` overrides."""
    b = validate_overrides(base)
    p_raw = copy.deepcopy(patch) if isinstance(patch, dict) else {}
    if not p_raw:
        return b
    p = validate_overrides(p_raw)

    merged = copy.deepcopy(b)
    if "fps" in p_raw:
        merged["fps"] = p["fps"]
    for section in ("sentences", "shots", "highlights"):
        for key, entry in p[section].items():
            cur = dict(merged[section].get(key) or {})
            cur.update(copy.deepcopy(entry))
            merged[section][key] = cur
    if "extra_clips" in p_raw:
        merged["extra_clips"] = copy.deepcopy(p["extra_clips"])
    return validate_overrides(merged)


def has_active_overrides(overrides: dict[str, Any] | None) -> bool:
    """Return True if any non-empty override entry exists."""
    if not overrides:
        return False
    return bool(
        overrides.get("sentences")
        or overrides.get("shots")
        or overrides.get("highlights")
        or overrides.get("extra_clips")
    )


def apply_sentence_overrides(
    items: list[dict[str, Any]],
    overrides: dict[str, Any] | None,
) -> list[dict[str, Any]]:
    """Return a new list of TTS chunk dicts with sentence overrides overlaid non-destructively."""
    sent_ovrs = (overrides or {}).get("sentences") or {}
    if not sent_ovrs:
        return [dict(it) for it in items]

    out: list[dict[str, Any]] = []
    for it in items:
        cid = str(it.get("id") or "")
        ovr = sent_ovrs.get(cid)
        new_it = dict(it)
        if isinstance(ovr, dict) and ovr:
            if "display" in ovr:
                new_it.setdefault("orig_display", it.get("display", ""))
                new_it["display"] = str(ovr["display"])
            if "pron" in ovr:
                new_it.setdefault("orig_pron", it.get("pron", ""))
                new_it["pron"] = str(ovr["pron"])
            if "pause_after_sec" in ovr:
                new_it["pause_after_sec_override"] = float(ovr["pause_after_sec"])
            if "speed" in ovr:
                new_it["speed_override"] = float(ovr["speed"])
            if "skip_cache" in ovr:
                new_it["skip_cache_override"] = bool(ovr["skip_cache"])
            new_it["override_applied"] = True
        out.append(new_it)
    return out


def shot_card_id(shot: dict[str, Any]) -> str:
    """Extract stable card stem/id for a storyboard shot."""
    cid = str(shot.get("card_id") or "").strip()
    if cid:
        return cid
    raw_asset = str(shot.get("asset") or shot.get("asset_path") or "").strip()
    if raw_asset:
        return Path(raw_asset).stem
    raw_clip = str(shot.get("motion_clip") or "").strip()
    if raw_clip:
        return Path(raw_clip).stem
    return ""


def find_shot_override(
    overrides: dict[str, Any] | None,
    shot: dict[str, Any],
    shot_idx_1based: int,
) -> tuple[str, dict[str, Any] | None]:
    """Match a storyboard shot to its override entry (by explicit `shot_id`, `shot_XX`, or `card_id`)."""
    shot_ovrs = (overrides or {}).get("shots") or {}
    explicit_id = str(shot.get("shot_id") or "").strip()
    default_key = explicit_id or f"shot_{shot_idx_1based:02d}"
    if not shot_ovrs:
        return default_key, None
    if explicit_id and explicit_id in shot_ovrs:
        return explicit_id, shot_ovrs[explicit_id]
    if default_key in shot_ovrs:
        return default_key, shot_ovrs[default_key]
    cid = shot_card_id(shot)
    if cid:
        for ok, ov in shot_ovrs.items():
            if isinstance(ov, dict) and str(ov.get("card_id") or "").strip() == cid:
                return ok, ov
    return default_key, None


def apply_shot_overrides(
    shots: list[dict[str, Any]],
    overrides: dict[str, Any] | None,
) -> list[dict[str, Any]]:
    """Return a new list of enriched shot dicts with sparse shot overrides applied non-destructively."""
    out: list[dict[str, Any]] = []
    for idx, sh in enumerate(shots, start=1):
        new_sh = copy.deepcopy(sh)
        key, ovr = find_shot_override(overrides, sh, idx)
        new_sh["_shot_key"] = key
        new_sh["_card_id"] = shot_card_id(sh)
        new_sh["_enabled"] = True
        if ovr:
            if "card_id" in ovr:
                new_sh["_card_id"] = ovr["card_id"]
            if "from_s" in ovr:
                new_sh["from_s"] = int(ovr["from_s"])
            if "to_s" in ovr:
                new_sh["to_s"] = int(ovr["to_s"])
            if "asset_path" in ovr:
                new_sh["asset"] = ovr["asset_path"]
            if "motion_clip" in ovr:
                new_sh["motion_clip"] = ovr["motion_clip"]
            if "stage_mode" in ovr:
                new_sh["stage_mode"] = ovr["stage_mode"]
            if "focus" in ovr:
                new_sh["focus"] = bool(ovr["focus"])
            if "enabled" in ovr:
                new_sh["_enabled"] = bool(ovr["enabled"])
            if "order" in ovr:
                new_sh["_order"] = int(ovr["order"])
            for timing_k in ("start_sec", "duration_sec", "delta_start_sec"):
                if timing_k in ovr:
                    new_sh[f"_ovr_{timing_k}"] = float(ovr[timing_k])
            new_sh["_override_applied"] = True
        out.append(new_sh)
    return out


def resolve_highlight_override(
    overrides: dict[str, Any] | None,
    *,
    shot_key: str,
    card_id: str,
    base_start_sec: float | None,
    default_sweep_dur_sec: float = 0.48,
) -> tuple[float | None, float]:
    """Resolve effective `(highlight_start_sec, sweep_dur_sec)` after applying highlight overrides."""
    hls = (overrides or {}).get("highlights") or {}
    ovr: dict[str, Any] | None = None
    if shot_key and shot_key in hls:
        ovr = hls[shot_key]
    elif card_id and card_id in hls:
        ovr = hls[card_id]

    if not ovr:
        return base_start_sec, float(default_sweep_dur_sec)
    if ovr.get("enabled") is False:
        return None, float(ovr.get("sweep_dur_sec", default_sweep_dur_sec))

    start = ovr["start_sec"] if "start_sec" in ovr else base_start_sec
    if start is not None and "offset_sec" in ovr:
        start = max(0.0, float(start) + float(ovr["offset_sec"]))
    sweep = float(ovr.get("sweep_dur_sec", default_sweep_dur_sec))
    return (float(start) if start is not None else None), sweep


def resolve_sentence_snum(sentence: dict[str, Any]) -> int:
    """Extract numeric chunk index `N` from `tts_group` like `S042`."""
    m = re.match(r"S(\d+)", str(sentence.get("tts_group") or ""))
    return int(m.group(1)) if m else 1
