"""Declarative card specs and anchor-driven storyboard compiler for 《引线观察》.

Eliminates manual ``from_s``/``to_s`` sentence counting and repetitive 400-line
per-episode Pillow scripts while remaining 100% backwards-compatible with
existing ``renderer.py`` storyboards and ``visual_gate.py``.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any, Optional

import yaml

from citeline.commentary.audio import parse_dual_host_script
from citeline.commentary.cards import (
    render_dark_chapter_card,
    render_horizontal_bar_chart,
    render_two_col_contrast,
)
from citeline.commentary.evidence import capture_official_redline_card, capture_webpage_context_card
from citeline.commentary.visual_gate import run_visual_gate


def load_cards_spec(spec_path: Path) -> dict[str, Any]:
    """Load ``cards_spec.yaml`` / ``cards_spec.json`` into a normalized dict."""
    p = Path(spec_path)
    if not p.is_file():
        raise FileNotFoundError(f"cards_spec file not found: {p}")
    raw_text = p.read_text(encoding="utf-8")
    data = json.loads(raw_text) if p.suffix.lower() == ".json" else (yaml.safe_load(raw_text) or {})
    if not isinstance(data, dict) or not isinstance(data.get("cards"), list):
        raise ValueError(f"cards_spec must be a mapping containing a 'cards' list: {p}")
    return data


def render_html_svg_to_png(
    html_content: str,
    out_png: Path,
    *,
    width: int = 1920,
    height: int = 1080,
    device_scale_factor: int = 2,
) -> Path:
    """Render an arbitrary self-contained HTML/SVG infographic to a crisp PNG via Playwright."""
    from playwright.sync_api import sync_playwright

    out_path = Path(out_png)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile("w", suffix=".html", encoding="utf-8", delete=False) as tf:
        tf.write(html_content)
        html_path = Path(tf.name)
    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch(
                channel="msedge",
                headless=True,
                args=["--no-proxy-server"],
            )
            context = browser.new_context(
                viewport={"width": width, "height": height},
                device_scale_factor=device_scale_factor,
                locale="zh-CN",
            )
            page = context.new_page()
            page.goto(html_path.resolve().as_uri(), wait_until="load", timeout=15000)
            page.wait_for_timeout(150)
            page.screenshot(path=str(out_path), full_page=False)
            browser.close()
    finally:
        html_path.unlink(missing_ok=True)
    # Downscale 2x capture cleanly back to exact target (width, height) expected by visual_gate/renderer
    from PIL import Image

    with Image.open(out_path) as im:
        if im.size != (width, height):
            im.resize((width, height), Image.Resampling.LANCZOS).save(out_path)
    return out_path


def _card_asset_relpath(spec_entry: dict[str, Any]) -> str:
    ctype = str(spec_entry.get("type") or "").strip().lower()
    cid = str(spec_entry.get("id") or "").strip()
    if ctype == "motion_clip":
        src = str(spec_entry.get("src") or spec_entry.get("motion_clip") or f"motion/{cid}.mp4").strip()
        return src.replace("\\", "/")
    if ctype == "layered_svg_scene":
        src = str(spec_entry.get("src") or spec_entry.get("motion_clip") or f"motion/{cid}.mp4").strip()
        return src.replace("\\", "/")
    if ctype in ("webpage_evidence",):
        return str(spec_entry.get("out") or f"cards/{cid}.png").replace("\\", "/")
    if ctype in ("custom_png", "cutout_annotated", "html_svg"):
        src = str(spec_entry.get("src") or spec_entry.get("out") or f"cards/{cid}.png").strip()
        return src.replace("\\", "/")
    if ctype == "bar_chart":
        return str(spec_entry.get("out") or f"charts/{cid}.png").replace("\\", "/")
    return str(spec_entry.get("out") or f"cards/{cid}.png").replace("\\", "/")


def _norm_match_text(s: str) -> str:
    return re.sub(r"[\s，。！？；：、“”‘’（）()\[\]【】,.;:!?\"'`·—\-]+", "", str(s or ""))


def resolve_keyword_time_sec(
    vo_manifest: Optional[dict[str, Any]],
    from_s: int,
    to_s: int,
    keyword: str,
) -> Optional[float]:
    """Resolve the exact spoken timestamp (in seconds) of ``keyword`` within ``[from_s, to_s]``.

    Prefers word-level forced-aligner timestamps when present on sentences; falls
    back cleanly to proportional character interpolation inside the matched sentence.
    """
    if not vo_manifest or not keyword:
        return None
    target_raw = str(keyword).strip()
    target_norm = _norm_match_text(target_raw)
    if not target_norm:
        return None

    sents = vo_manifest.get("sentences") or []
    in_range: list[dict[str, Any]] = []
    for s in sents:
        m = re.match(r"S(\d+)", str(s.get("tts_group") or ""))
        if not m:
            continue
        sn = int(m.group(1))
        if from_s <= sn <= to_s:
            in_range.append(s)

    if not in_range:
        return None

    for s in in_range:
        text = str(s.get("text") or "")
        text_norm = _norm_match_text(text)
        pos_norm = text_norm.find(target_norm)
        if pos_norm < 0:
            # Try a shorter leading prefix (4 chars) for robust ASR/punctuation alignment
            if len(target_norm) >= 4:
                pos_norm = text_norm.find(target_norm[:4])
            if pos_norm < 0:
                continue

        a = float(s.get("a", 0.0))
        b = float(s.get("b", a))
        words = s.get("words") or []
        if words:
            cursor = 0
            for w in words:
                wt = _norm_match_text(str(w.get("word") or w.get("text") or ""))
                if not wt:
                    continue
                if cursor + len(wt) > pos_norm:
                    ws = w.get("start", w.get("a"))
                    if ws is not None:
                        return round(float(ws), 3)
                    break
                cursor += len(wt)

        frac = pos_norm / max(1, len(text_norm))
        return round(a + (b - a) * frac, 3)
    return None


def _shot_time_bounds(
    vo_manifest: Optional[dict[str, Any]],
    from_s: int,
    to_s: int,
) -> Optional[tuple[float, float]]:
    if not vo_manifest:
        return None
    vals: list[tuple[float, float]] = []
    for s in vo_manifest.get("sentences") or []:
        m = re.match(r"S(\d+)", str(s.get("tts_group") or ""))
        if m and from_s <= int(m.group(1)) <= to_s:
            vals.append((float(s.get("a", 0.0)), float(s.get("b", 0.0))))
    if not vals:
        return None
    return min(v[0] for v in vals), max(v[1] for v in vals)


# Remotion compositions whose per-item timing props are expressed in SECONDS (``enterSec`` / ``blurSec``);
# every other keyword-synced composition (ProgressiveLedger / TimelineProgression / FlowDiagram) uses FRAMES.
_SEC_TIMED_COMPOSITIONS = {"subtractivebarchart", "layeredsvgscene", "cutoutannotated", "microbillledger"}
_FRAME_TIMED_COMPOSITIONS = {"progressiveledger", "timelineprogression", "flowdiagram", "docscrollhighlight"}
_SEC_TIMED_CARD_TYPES = {"layered_svg_scene", "cutout_annotated"}


def _items_use_seconds(card_entry: dict[str, Any], items: list[Any]) -> bool:
    """Decide whether ``rows`` / ``nodes`` carry ``enterSec`` (seconds) or ``enterFrame`` (frames).

    ``nodes`` means MechanismNode (seconds) for LayeredSvgScene but TimelineNode (frames) for TimelineProgression, and
    ``rows`` means seconds for SubtractiveBarChart but frames for ProgressiveLedger, so the composition name wins;
    without one we fall back to which timing key the items already use.
    """
    comp = str(card_entry.get("remotion_composition") or "").strip().lower()
    if comp in _SEC_TIMED_COMPOSITIONS:
        return True
    if comp in _FRAME_TIMED_COMPOSITIONS:
        return False
    if str(card_entry.get("type") or "").strip().lower() in _SEC_TIMED_CARD_TYPES:
        return True
    dict_items = [it for it in items if isinstance(it, dict)]
    has_sec = any("enterSec" in it for it in dict_items)
    has_frame = any("enterFrame" in it for it in dict_items)
    return has_sec and not has_frame


def _sync_items_seconds(
    items: list[Any],
    vo_manifest: Optional[dict[str, Any]],
    from_s: int,
    to_s: int,
    *,
    shot_a: float,
    dur_sec: float,
    eff_fps: int,
    fps_scale: float,
) -> Optional[float]:
    """Resolve ``trigger_keyword`` -> ``enterSec`` / ``blurSec`` (seconds relative to shot start) in place.

    Returns the last resolved ``enterSec`` (or ``None`` when no keyword resolved) so callers can anchor ``restoreAllAtSec``.
    """
    min_enter = max(1, int(round(6 * fps_scale))) / eff_fps
    tail_pad = max(1, int(round(24 * fps_scale))) / eff_fps
    hold_min = max(1, int(round(18 * fps_scale))) / eff_fps
    blur_gap = max(1, int(round(4 * fps_scale))) / eff_fps
    min_step = max(1, int(round(10 * fps_scale))) / eff_fps

    any_resolved = False
    enters: list[float] = []
    for it in items:
        if not isinstance(it, dict):
            enters.append(0.0)
            continue
        kw = it.get("trigger_keyword") or it.get("trigger")
        if isinstance(kw, str) and kw.strip():
            t_kw = resolve_keyword_time_sec(vo_manifest, from_s, to_s, kw)
            if t_kw is not None:
                it["enterSec"] = round(max(min_enter, min(dur_sec - tail_pad, t_kw - shot_a)), 3)
                any_resolved = True
        enters.append(float(it.get("enterSec", 0.0)))
    if not any_resolved:
        return None
    for i in range(1, len(enters)):
        if enters[i] <= enters[i - 1]:
            enters[i] = enters[i - 1] + min_step
            if isinstance(items[i], dict):
                items[i]["enterSec"] = round(enters[i], 3)
    for i in range(len(items) - 1):
        it = items[i]
        if isinstance(it, dict) and (it.get("trigger_keyword") or it.get("trigger")):
            it["blurSec"] = round(max(enters[i] + hold_min, enters[i + 1] - blur_gap), 3)
    last = items[-1]
    if isinstance(last, dict) and (last.get("trigger_keyword") or last.get("trigger")):
        last["blurSec"] = None
    return enters[-1]


def sync_motion_props_with_vo(
    card_entry: dict[str, Any],
    vo_manifest: Optional[dict[str, Any]],
    from_s: int,
    to_s: int,
    *,
    fps: Optional[int] = None,
) -> dict[str, Any]:
    """Return a copy of ``card_entry['props']`` with ``trigger_keyword`` fields resolved to exact frames.

    Respects explicit ``fps`` > ``card_entry['fps']`` > ``props['fps']`` > ``30`` and scales
    minimum enter/blur/highlight margins proportionally so 60fps masters never suffer 30fps hardcoding.
    """
    props_raw = card_entry.get("props")
    if not isinstance(props_raw, dict):
        return {}
    props = json.loads(json.dumps(props_raw, ensure_ascii=False))
    raw_fps = fps if fps is not None else card_entry.get("fps")
    if raw_fps is None:
        raw_fps = props.get("fps")
    eff_fps = int(raw_fps) if raw_fps is not None else 30
    if eff_fps <= 0:
        raise ValueError(f"fps must be a positive integer, got {eff_fps}")
    fps_scale = eff_fps / 30.0
    min_dur_frames = max(1, int(round(15 * fps_scale)))
    hl_min_frame = max(1, int(round(12 * fps_scale)))
    hl_tail_pad = max(1, int(round(18 * fps_scale)))
    item_min_frame = max(1, int(round(6 * fps_scale)))
    item_tail_pad = max(1, int(round(24 * fps_scale)))
    item_hold_min = max(1, int(round(18 * fps_scale)))
    item_blur_gap = max(1, int(round(4 * fps_scale)))
    node_min_step = max(1, int(round(10 * fps_scale)))

    bounds = _shot_time_bounds(vo_manifest, from_s, to_s)
    if bounds is None:
        return props
    shot_a, shot_b = bounds
    dur_frames = max(min_dur_frames, int(round((shot_b - shot_a) * eff_fps)))
    props["durationInFrames"] = dur_frames
    props["fps"] = eff_fps

    # DocScrollHighlight trigger
    hl_kw = props.get("highlight_trigger") or card_entry.get("highlight_trigger")
    if isinstance(hl_kw, str) and hl_kw.strip():
        t_kw = resolve_keyword_time_sec(vo_manifest, from_s, to_s, hl_kw)
        if t_kw is not None:
            props["highlightStartFrame"] = max(
                hl_min_frame, min(dur_frames - hl_tail_pad, int(round((t_kw - shot_a) * eff_fps)))
            )

    # Seconds-timed compositions (SubtractiveBarChart rows / LayeredSvgScene nodes / CutoutAnnotated annotations / MicroBillLedger items)
    sec_last_enter: Optional[float] = None
    for sec_key in ("rows", "nodes", "annotations", "items"):
        sec_items = props.get(sec_key)
        if not (isinstance(sec_items, list) and sec_items):
            continue
        if sec_key == "annotations" or _items_use_seconds(card_entry, sec_items):
            last_e = _sync_items_seconds(
                sec_items,
                vo_manifest,
                from_s,
                to_s,
                shot_a=shot_a,
                dur_sec=dur_frames / eff_fps,
                eff_fps=eff_fps,
                fps_scale=fps_scale,
            )
            if last_e is not None:
                sec_last_enter = last_e
    # Keep the "restore all" beat after the final keyword-driven node unless the author pinned it explicitly
    if sec_last_enter is not None and "restoreAllAtSec" not in props:
        comp_l = str(card_entry.get("remotion_composition") or "").strip().lower()
        if comp_l in ("layeredsvgscene", "cutoutannotated"):
            props["restoreAllAtSec"] = round(min(dur_frames / eff_fps - 0.3, sec_last_enter + 1.6), 3)

    # ProgressiveLedger rows (frame-timed)
    rows = props.get("rows")
    if isinstance(rows, list) and rows and not _items_use_seconds(card_entry, rows):
        enters: list[int] = []
        for r in rows:
            kw = r.get("trigger_keyword")
            if isinstance(kw, str) and kw.strip():
                t_kw = resolve_keyword_time_sec(vo_manifest, from_s, to_s, kw)
                if t_kw is not None:
                    r["enterFrame"] = max(
                        item_min_frame, min(dur_frames - item_tail_pad, int(round((t_kw - shot_a) * eff_fps)))
                    )
            enters.append(int(r.get("enterFrame", 0)))
        for i in range(len(rows) - 1):
            if rows[i].get("trigger_keyword"):
                rows[i]["blurFrame"] = max(enters[i] + item_hold_min, enters[i + 1] - item_blur_gap)
        if rows[-1].get("trigger_keyword"):
            rows[-1]["blurFrame"] = None

    # FlowDiagram boxes
    boxes = props.get("boxes")
    if isinstance(boxes, list) and boxes:
        b_enters: list[int] = []
        for b in boxes:
            kw = b.get("trigger_keyword")
            if isinstance(kw, str) and kw.strip():
                t_kw = resolve_keyword_time_sec(vo_manifest, from_s, to_s, kw)
                if t_kw is not None:
                    b["enterFrame"] = max(
                        item_min_frame, min(dur_frames - item_tail_pad, int(round((t_kw - shot_a) * eff_fps)))
                    )
            b_enters.append(int(b.get("enterFrame", 0)))
        for i in range(len(boxes) - 1):
            if boxes[i].get("trigger_keyword"):
                boxes[i]["blurFrame"] = max(b_enters[i] + item_hold_min, b_enters[i + 1] - item_blur_gap)
        if boxes[-1].get("trigger_keyword"):
            boxes[-1]["blurFrame"] = None

    # TimelineProgression nodes (frame-timed)
    nodes = props.get("nodes")
    if isinstance(nodes, list) and nodes and not _items_use_seconds(card_entry, nodes):
        n_enters: list[int] = []
        for n in nodes:
            kw = n.get("trigger_keyword")
            if isinstance(kw, str) and kw.strip():
                t_kw = resolve_keyword_time_sec(vo_manifest, from_s, to_s, kw)
                if t_kw is not None:
                    n["enterFrame"] = max(
                        item_min_frame, min(dur_frames - item_tail_pad, int(round((t_kw - shot_a) * eff_fps)))
                    )
            n_enters.append(int(n.get("enterFrame", 0)))
        # Ensure strictly ascending enterFrames for Remotion interpolate()
        for i in range(1, len(n_enters)):
            if n_enters[i] <= n_enters[i - 1]:
                n_enters[i] = n_enters[i - 1] + node_min_step
                nodes[i]["enterFrame"] = n_enters[i]
        for i in range(len(nodes) - 1):
            if nodes[i].get("trigger_keyword"):
                nodes[i]["blurFrame"] = max(n_enters[i] + item_hold_min, n_enters[i + 1] - item_blur_gap)
        if nodes[-1].get("trigger_keyword"):
            nodes[-1]["blurFrame"] = None

    return props


def _build_shot_entry(
    from_s: int,
    to_s: int,
    card_entry: dict[str, Any],
    focus: bool,
    *,
    vo_manifest: Optional[dict[str, Any]] = None,
) -> dict[str, Any]:
    ctype = str(card_entry.get("type") or "").strip().lower()
    rel_path = _card_asset_relpath(card_entry)
    if ctype in ("motion_clip", "layered_svg_scene"):
        shot: dict[str, Any] = {
            "from_s": from_s,
            "to_s": to_s,
            "motion_clip": rel_path,
            "stage_mode": str(card_entry.get("stage_mode") or "fullbleed"),
            "focus": focus,
        }
        fallback_asset = str(card_entry.get("fallback_asset") or "").strip()
        if fallback_asset:
            shot["asset"] = fallback_asset.replace("\\", "/")
        motion_kind = str(card_entry.get("motion_kind") or ("layered_svg_scene" if ctype == "layered_svg_scene" else "")).strip()
        if motion_kind:
            shot["motion_kind"] = motion_kind
        if ctype == "layered_svg_scene":
            shot["illustrative"] = True
            shot["diagram_badge"] = str(card_entry.get("diagram_badge") or "分层示意图").strip()
        return shot
    shot = {
        "from_s": from_s,
        "to_s": to_s,
        "asset": rel_path,
        "focus": focus,
    }
    if ctype == "cutout_annotated":
        shot["illustrative"] = True
        shot["diagram_badge"] = str(card_entry.get("diagram_badge") or "示意图").strip()
    elif ctype == "html_svg":
        shot["render_engine"] = "html_svg_2x"
        shot["stage_mode"] = str(card_entry.get("stage_mode") or "fullbleed").strip().lower()
    elif ctype == "webpage_evidence":
        shot["stage_mode"] = str(card_entry.get("stage_mode") or "fullbleed").strip().lower()
    elif card_entry.get("stage_mode"):
        shot["stage_mode"] = str(card_entry.get("stage_mode")).strip().lower()

    hl_trigger = card_entry.get("highlight_trigger")
    if hl_trigger:
        kws = [hl_trigger] if isinstance(hl_trigger, str) else list(hl_trigger)
        shot["highlight_trigger"] = kws[0]
        if vo_manifest is not None:
            for kw in kws:
                t_hl = resolve_keyword_time_sec(vo_manifest, from_s, to_s, str(kw))
                if t_hl is not None:
                    shot["highlight_start_sec"] = t_hl
                    shot["highlight_meta"] = str(Path(rel_path).with_suffix(".hl.json")).replace("\\", "/")
                    break

    extra_clip = str(card_entry.get("motion_clip") or "").strip()
    if extra_clip:
        shot["motion_clip"] = extra_clip.replace("\\", "/")
        shot["stage_mode"] = str(card_entry.get("stage_mode") or "fullbleed")
    return shot


def _resolve_card_map(spec: dict[str, Any]) -> dict[str, dict[str, Any]]:
    card_map: dict[str, dict[str, Any]] = {}
    for entry in spec.get("cards") or []:
        if not isinstance(entry, dict):
            continue
        cid = str(entry.get("id") or "").strip()
        if not cid:
            raise ValueError(f"Card entry missing 'id': {entry!r}")
        if cid in card_map:
            raise ValueError(f"Duplicate card id in cards_spec: '{cid}'")
        card_map[cid] = entry
    return card_map


def compile_storyboard_from_script(
    script_md: Path,
    cards_spec: dict[str, Any],
    *,
    out_storyboard: Optional[Path] = None,
    episode_meta: Optional[dict[str, Any]] = None,
    vo_manifest: Optional[dict[str, Any]] = None,
    max_tts_len: int = 72,
    extra_replacements: Optional[dict[str, str]] = None,
) -> tuple[dict[str, Any], list[str]]:
    """Compile ``<!-- CARD/CHAPTER -->`` anchors in ``script_md`` into ``storyboard.json``.

    Guardrails:
    - Raises ``ValueError`` if ``S001`` has no active card anchor.
    - Raises ``ValueError`` if any anchor references an undefined ``card_id``.
    - ``focus`` precedence: explicit anchor ``focus=true|false`` overrides spec;
      omitting ``focus`` in anchor inherits ``cards_spec`` (default ``False``).
    - Emits gentle warnings for cards defined in ``cards_spec`` but never referenced.
    """
    card_map = _resolve_card_map(cards_spec)
    chunks = parse_dual_host_script(
        Path(script_md),
        max_tts_len=max_tts_len,
        extra_replacements=extra_replacements,
    )
    if not chunks:
        raise ValueError(f"No spoken turns parsed from commentary script: {script_md}")

    first_card = str(chunks[0].get("card_id") or "").strip()
    if not first_card:
        raise ValueError(
            "首句 S001 前缺少任何卡片锚点（请添加 `<!-- CARD: <card_id> -->`）"
        )

    shots: list[dict[str, Any]] = []
    referenced_ids: set[str] = set()
    chapters_seen: list[str] = []
    chapter_turns: dict[str, list[int]] = {}

    cur_card = ""
    cur_focus = False
    cur_from = 0

    # Auto-load sibling vo_manifest.json when available so word-level triggers resolve automatically
    eff_manifest = vo_manifest
    if eff_manifest is None:
        manifest_rel = str((episode_meta or {}).get("manifest") or cards_spec.get("manifest") or "audio/vo_manifest.json")
        cand_m = Path(script_md).parent / manifest_rel
        if cand_m.is_file():
            try:
                eff_manifest = json.loads(cand_m.read_text(encoding="utf-8"))
            except Exception:
                eff_manifest = None

    for idx, ch in enumerate(chunks, start=1):
        cid = str(ch.get("card_id") or "").strip()
        if cid not in card_map:
            raise ValueError(f"锚点引用了未在 cards_spec 中定义的 card_id: '{cid}' (at S{idx:03d})")
        referenced_ids.add(cid)

        # Single precedence rule: explicit anchor override wins, else inherit cards_spec
        anc_focus = ch.get("card_focus")
        spec_focus = bool(card_map[cid].get("focus", False))
        eff_focus = anc_focus if anc_focus is not None else spec_focus

        ch_label = str(ch.get("chapter_label") or "").strip()
        if ch_label:
            if ch_label not in chapter_turns:
                chapters_seen.append(ch_label)
                chapter_turns[ch_label] = []
            t_idx = int(ch.get("turn_idx") or 0)
            if t_idx > 0 and t_idx not in chapter_turns[ch_label]:
                chapter_turns[ch_label].append(t_idx)

        if idx == 1:
            cur_card = cid
            cur_focus = eff_focus
            cur_from = idx
        elif cid != cur_card or eff_focus != cur_focus:
            shots.append(_build_shot_entry(cur_from, idx - 1, card_map[cur_card], cur_focus, vo_manifest=eff_manifest))
            cur_card = cid
            cur_focus = eff_focus
            cur_from = idx

    shots.append(_build_shot_entry(cur_from, len(chunks), card_map[cur_card], cur_focus, vo_manifest=eff_manifest))

    warnings: list[str] = []
    for defined_id in card_map:
        if defined_id not in referenced_ids:
            warnings.append(f"[WARN] cards_spec 中定义的卡片 '{defined_id}' 未被文稿锚点引用")

    chapters = [
        {"id": i + 1, "label": lbl, "turns": chapter_turns[lbl]}
        for i, lbl in enumerate(chapters_seen)
    ]
    if not chapters:
        all_turns = sorted({int(c.get("turn_idx") or 1) for c in chunks})
        chapters = [{"id": 1, "label": "01 正文", "turns": all_turns}]

    meta = episode_meta or {}
    storyboard: dict[str, Any] = {
        "show_name": str(meta.get("show_name") or cards_spec.get("show_name") or "引线观察"),
        "header_subtitle": str(meta.get("header_subtitle") or cards_spec.get("header_subtitle") or "CITELINE · 深度观察"),
        "episode_tag": str(meta.get("episode_tag") or cards_spec.get("episode_tag") or Path(script_md).parent.name),
        "manifest": str(meta.get("manifest") or cards_spec.get("manifest") or "audio/vo_manifest.json"),
        "audio": str(meta.get("audio") or cards_spec.get("audio") or "audio/vo_full.wav"),
        "output_video": str(meta.get("output_video") or cards_spec.get("output_video") or f"{Path(script_md).parent.name}.mp4"),
        "chapters": chapters,
        "shots": shots,
    }
    raw_fps = meta.get("fps") if meta.get("fps") is not None else cards_spec.get("fps")
    if raw_fps is not None:
        storyboard["fps"] = int(raw_fps)

    if out_storyboard is not None:
        out_storyboard.parent.mkdir(parents=True, exist_ok=True)
        out_storyboard.write_text(
            json.dumps(storyboard, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
    return storyboard, warnings


def resolve_remotion_runtime(studio_dir: Optional[Path] = None) -> tuple[Path, Path]:
    """Return ``(studio_source_dir, remotion_bin_path)`` keeping ``motion_studio/`` pure-source.

    Prefers ``<studio_dir>/node_modules/.bin/remotion`` when explicitly present;
    otherwise falls back to ``data/motion_studio/node_modules/.bin/remotion`` so the
    tracked ``motion_studio/`` directory stays free of ``node_modules`` artifacts.
    """
    repo_root = Path(__file__).resolve().parents[3]
    sdir = Path(studio_dir) if studio_dir is not None else (repo_root / "motion_studio")
    bin_name = "remotion.cmd" if os.name == "nt" else "remotion"

    candidates = [sdir / "node_modules" / ".bin" / bin_name]
    if studio_dir is None:
        candidates.append(repo_root / "data" / "motion_studio" / "node_modules" / ".bin" / bin_name)

    for cand in candidates:
        if cand.is_file():
            return sdir, cand

    raise FileNotFoundError(
        f"Remotion CLI not found. Checked: {[str(c) for c in candidates]}"
    )


def render_remotion_clip(
    composition_id: str,
    out_mp4: Path,
    *,
    props: Optional[dict[str, Any]] = None,
    studio_dir: Optional[Path] = None,
    crf: int = 18,
    timeout_sec: int = 300,
) -> Path:
    """Render a Remotion composition directly from canonical ``motion_studio/src/index.ts`` into ``out_mp4``."""
    sdir, remotion_bin = resolve_remotion_runtime(studio_dir)

    out_path = Path(out_mp4).resolve()
    out_path.parent.mkdir(parents=True, exist_ok=True)
    entry_file = (sdir / "src" / "index.ts").resolve()
    runtime_cwd = remotion_bin.parents[2]  # directory containing node_modules/

    props_file: Optional[Path] = None
    try:
        cmd = [
            str(remotion_bin),
            "render",
            str(entry_file),
            composition_id,
            str(out_path),
            "--codec=h264",
            f"--crf={crf}",
            "--overwrite",
        ]
        if props is not None:
            fd, tmp_name = tempfile.mkstemp(prefix="citeline_remotion_props_", suffix=".json")
            os.close(fd)
            props_file = Path(tmp_name)
            props_file.write_text(json.dumps(props, ensure_ascii=False, indent=2), encoding="utf-8")
            cmd.append(f"--props={props_file}")

        proc = subprocess.run(
            cmd,
            cwd=str(runtime_cwd),
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            timeout=timeout_sec,
            check=False,
        )
        if proc.returncode != 0:
            tail = "\n".join((proc.stdout or "").splitlines()[-15:])
            raise RuntimeError(
                f"Remotion render failed for composition '{composition_id}' (exit {proc.returncode}):\n{tail}"
            )
    finally:
        if props_file is not None and props_file.is_file():
            try:
                props_file.unlink()
            except OSError:
                pass

    return out_path


def _load_motion_sync_context(
    out_root: Path,
    cards_spec: dict[str, Any],
    storyboard: Optional[dict[str, Any]],
    vo_manifest: Optional[dict[str, Any]],
) -> tuple[Optional[dict[str, Any]], Optional[dict[str, Any]]]:
    """Return ``(storyboard, vo_manifest)``; auto-load siblings from ``out_root`` when not passed explicitly."""
    sb_obj = storyboard
    if sb_obj is None:
        sb_p = out_root / "storyboard.json"
        if sb_p.is_file():
            try:
                sb_obj = json.loads(sb_p.read_text(encoding="utf-8"))
            except Exception:
                sb_obj = None
    vo_obj = vo_manifest
    if vo_obj is None and sb_obj is not None:
        vo_p = out_root / str(sb_obj.get("manifest") or cards_spec.get("manifest") or "audio/vo_manifest.json")
        if vo_p.is_file():
            try:
                vo_obj = json.loads(vo_p.read_text(encoding="utf-8"))
            except Exception:
                vo_obj = None
    return sb_obj, vo_obj


def _find_shot_range(storyboard: Optional[dict[str, Any]], rel_path: str) -> Optional[tuple[int, int]]:
    """First ``(from_s, to_s)`` whose ``motion_clip`` / ``asset`` equals the card's output ``rel_path``."""
    if not storyboard:
        return None
    want = rel_path.replace("\\", "/")
    for sh in storyboard.get("shots") or []:
        got = str(sh.get("motion_clip") or sh.get("asset") or "").replace("\\", "/")
        if got == want and sh.get("from_s") is not None and sh.get("to_s") is not None:
            return int(sh["from_s"]), int(sh["to_s"])
    return None


def build_cards_from_spec(
    cards_spec: dict[str, Any],
    *,
    out_dir: Path,
    source_root: Optional[Path] = None,
    force: bool = False,
    only_id: Optional[str] = None,
    run_gate: bool = True,
    motion_studio_dir: Optional[Path] = None,
    storyboard: Optional[dict[str, Any]] = None,
    vo_manifest: Optional[dict[str, Any]] = None,
) -> dict[str, Any]:
    """Render declarative commentary cards into ``out_dir`` and validate ``custom_png`` escape hatches.

    By default, existing ``official_redline`` PNGs are skipped to avoid redundant
    live webpage captures unless ``force=True`` or ``only_id=<card_id>``.

    Remotion cards whose ``props`` contain ``trigger_keyword`` items are synced to the real voice-over timeline via
    :func:`sync_motion_props_with_vo` whenever a storyboard shot + ``vo_manifest`` are available (explicit arguments, or
    ``out_dir/storyboard.json`` auto-loaded); otherwise props are passed through verbatim.
    """
    out_root = Path(out_dir)
    src_root = Path(source_root) if source_root is not None else out_root
    card_map = _resolve_card_map(cards_spec)
    sync_sb, sync_vo = _load_motion_sync_context(out_root, cards_spec, storyboard, vo_manifest)

    if only_id and only_id not in card_map:
        raise ValueError(f"--only 指定的 card_id 不存在: '{only_id}'")

    generated: list[str] = []
    skipped: list[str] = []
    custom_checked: list[str] = []
    warnings: list[str] = []

    for cid, entry in card_map.items():
        if only_id and cid != only_id:
            continue
        ctype = str(entry.get("type") or "").strip().lower()
        rel_path = _card_asset_relpath(entry)
        target_path = out_root / rel_path

        if ctype in ("custom_png", "motion_clip", "cutout_annotated", "layered_svg_scene", "html_svg"):
            if ctype == "html_svg":
                raw_html = str(entry.get("html") or "")
                html_file = str(entry.get("html_file") or "").strip()
                if html_file and not raw_html:
                    hf = Path(html_file) if Path(html_file).is_absolute() else (src_root / html_file)
                    if not hf.is_file():
                        raise FileNotFoundError(f"html_svg html_file missing (card_id='{cid}'): {hf}")
                    raw_html = hf.read_text(encoding="utf-8")
                if raw_html:
                    should_skip = target_path.is_file() and (not force) and (only_id != cid)
                    if should_skip:
                        skipped.append(cid)
                        continue
                    is_foc = bool(entry.get("focus", False))
                    rw, rh = (1560, 796) if is_foc else (1920, 1080)
                    render_html_svg_to_png(raw_html, target_path, width=rw, height=rh)
                    generated.append(cid)
                    continue

            remotion_comp = str(entry.get("remotion_composition") or "").strip()
            if remotion_comp and ctype in ("motion_clip", "layered_svg_scene", "cutout_annotated"):
                should_skip = target_path.is_file() and (not force) and (only_id != cid)
                if should_skip:
                    skipped.append(cid)
                    continue
                props = entry.get("props")
                if props is not None and not isinstance(props, dict):
                    raise ValueError(f"Card '{cid}' props must be a mapping/dict, got {type(props).__name__}")
                # fps precedence (single rule): props.fps > card.fps > cards_spec.fps > 30 (sync default)
                raw_fps = None
                if isinstance(props, dict) and props.get("fps") is not None:
                    raw_fps = props.get("fps")
                elif entry.get("fps") is not None:
                    raw_fps = entry.get("fps")
                elif cards_spec.get("fps") is not None:
                    raw_fps = cards_spec.get("fps")
                if raw_fps is not None:
                    props = dict(props) if isinstance(props, dict) else {}
                    props["fps"] = int(raw_fps)
                shot_rng = _find_shot_range(sync_sb, rel_path)
                if sync_vo is not None and shot_rng is not None and isinstance(props, dict) and props:
                    props = sync_motion_props_with_vo(
                        {**entry, "props": props},
                        sync_vo,
                        shot_rng[0],
                        shot_rng[1],
                        fps=int(raw_fps) if raw_fps is not None else None,
                    )
                render_remotion_clip(
                    remotion_comp,
                    target_path,
                    props=props,
                    studio_dir=motion_studio_dir,
                    crf=int(entry.get("crf") or 18),
                )
                generated.append(cid)
                continue

            cand = Path(rel_path) if Path(rel_path).is_absolute() else (src_root / rel_path)
            if not cand.is_file():
                cand_out = out_root / rel_path
                if cand_out.is_file():
                    cand = cand_out
                else:
                    raise FileNotFoundError(f"{ctype} 源文件缺失（card_id='{cid}'）: {cand}")
            if ctype in ("cutout_annotated", "layered_svg_scene"):
                badge = str(entry.get("diagram_badge") or ("分层示意图" if ctype == "layered_svg_scene" else "示意图")).strip()
                if not badge:
                    warnings.append(f"[WARN] {ctype} 卡片 '{cid}' 缺少 diagram_badge（建议标明“示意图”）")
            custom_checked.append(str(cand))
            continue

        if ctype == "webpage_evidence":
            url = str(entry.get("url") or "").strip()
            quotes = entry.get("quotes") or entry.get("highlight_quote") or []
            if isinstance(quotes, str):
                quotes = [quotes]
            from citeline.commentary.evidence import compute_evidence_fingerprint
            want_fp = compute_evidence_fingerprint(url, quotes)
            hl_path = target_path.with_suffix(".hl.json")
            hl_ok = False
            if hl_path.is_file():
                try:
                    hl_meta = json.loads(hl_path.read_text(encoding="utf-8"))
                    ver_ok = int(hl_meta.get("schema_version") or 1) >= 2
                    fp_val = hl_meta.get("content_fingerprint")
                    fp_ok = (fp_val is None) or (fp_val == want_fp)
                    hl_ok = ver_ok and fp_ok
                except Exception:
                    hl_ok = False
            should_skip = target_path.is_file() and hl_ok and (not force) and (only_id != cid)
            if should_skip:
                skipped.append(cid)
                continue
            footer = str(entry.get("source_footer") or entry.get("source") or "").strip()
            title_hint = str(entry.get("title_hint") or "").strip()
            kicker = str(entry.get("kicker") or "一手信源原件 · 正文摘录").strip()
            proxy = str(entry.get("proxy") or "").strip() or None
            target_path.parent.mkdir(parents=True, exist_ok=True)
            ok = capture_webpage_context_card(
                url,
                quotes,
                footer,
                target_path,
                title_hint=title_hint,
                kicker=kicker,
                proxy=proxy,
                fallback_to_redline=bool(entry.get("fallback_to_redline", True)),
            )
            if not ok:
                raise RuntimeError(f"webpage_evidence 抓拍失败（card_id='{cid}'）: {url}")
            generated.append(cid)
            continue

        if ctype == "official_redline":
            should_skip = target_path.is_file() and (not force) and (only_id != cid)
            if should_skip:
                skipped.append(cid)
                continue
            url = str(entry.get("url") or "").strip()
            quotes = entry.get("quotes") or entry.get("highlight_quote") or []
            if isinstance(quotes, str):
                quotes = [quotes]
            footer = str(entry.get("source_footer") or entry.get("source") or "").strip()
            target_path.parent.mkdir(parents=True, exist_ok=True)
            ok = capture_official_redline_card(url, quotes, footer, target_path)
            if not ok:
                raise RuntimeError(f"official_redline 抓拍失败（card_id='{cid}'）: {url}")
            generated.append(cid)
            continue

        target_path.parent.mkdir(parents=True, exist_ok=True)
        if ctype == "dark_chapter":
            im = render_dark_chapter_card(
                num=str(entry.get("num") or ""),
                kicker=str(entry.get("kicker") or ""),
                headline=str(entry.get("headline") or entry.get("title") or ""),
                gold_lines=list(entry.get("gold_lines") or []),
                sub_note=str(entry.get("sub_note") or entry.get("subtitle") or ""),
            )
            im.save(target_path)
            generated.append(cid)
        elif ctype == "two_col_contrast":
            left_raw = entry.get("left") or {}
            right_raw = entry.get("right") or {}
            left_tup = (
                str(left_raw.get("tag") or ""),
                str(left_raw.get("title") or ""),
                list(left_raw.get("bullets") or left_raw.get("items") or []),
                str(left_raw.get("color") or "indigo"),
            )
            right_tup = (
                str(right_raw.get("tag") or ""),
                str(right_raw.get("title") or ""),
                list(right_raw.get("bullets") or right_raw.get("items") or []),
                str(right_raw.get("color") or "crimson"),
            )
            im = render_two_col_contrast(
                kicker=str(entry.get("kicker") or ""),
                headline=str(entry.get("headline") or entry.get("title") or ""),
                left=left_tup,
                right=right_tup,
                source=str(entry.get("source") or ""),
            )
            im.save(target_path)
            generated.append(cid)
        elif ctype == "bar_chart":
            raw_items = entry.get("items") or entry.get("bars") or []
            norm_items = [
                (
                    str(it.get("label") or ""),
                    str(it.get("sub") or ""),
                    float(it.get("value") or 0.0),
                    str(it.get("color") or "indigo"),
                )
                for it in raw_items
            ]
            max_val = float(entry.get("max_val") or max((v for _, _, v, _ in norm_items), default=100.0) * 1.15)
            im = render_horizontal_bar_chart(
                kicker=str(entry.get("kicker") or ""),
                title=str(entry.get("title") or ""),
                items=norm_items,
                max_val=max_val,
                unit=str(entry.get("unit") or ""),
                source=str(entry.get("source") or ""),
            )
            im.save(target_path)
            generated.append(cid)
        else:
            raise ValueError(f"Unsupported card type '{ctype}' for card_id='{cid}'")

    gate_report: Optional[dict[str, Any]] = None
    if run_gate:
        cards_dir = out_root / "cards"
        charts_dir = out_root / "charts"
        report_path = out_root / "visual_gate_report.json"
        sb_obj: Optional[dict[str, Any]] = None
        vo_obj: Optional[dict[str, Any]] = None
        sb_p = out_root / "storyboard.json"
        if sb_p.is_file():
            try:
                sb_obj = json.loads(sb_p.read_text(encoding="utf-8"))
            except Exception:
                sb_obj = None
        vo_p = out_root / str((sb_obj or {}).get("manifest") or cards_spec.get("manifest") or "audio/vo_manifest.json")
        if vo_p.is_file():
            try:
                vo_obj = json.loads(vo_p.read_text(encoding="utf-8"))
            except Exception:
                vo_obj = None
        if cards_dir.is_dir() or charts_dir.is_dir():
            gate_report = run_visual_gate(
                cards_dir=cards_dir,
                charts_dir=charts_dir,
                report_path=report_path,
                storyboard=sb_obj,
                episode_dir=out_root if sb_obj is not None else None,
                cards_spec=cards_spec,
                vo_manifest=vo_obj,
            )

    for w in warnings:
        print(w, file=sys.stderr, flush=True)

    return {
        "ok": True if (gate_report is None or gate_report.get("fail_count", 0) == 0) else False,
        "generated": generated,
        "skipped_redlines": skipped,
        "custom_checked": custom_checked,
        "warnings": warnings,
        "visual_gate": gate_report,
    }
