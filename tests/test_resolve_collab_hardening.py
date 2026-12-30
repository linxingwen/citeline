"""Hardening tests for DaVinci Resolve bridge, FCPXML, and OTIO collaboration safeguards."""

from __future__ import annotations

import inspect
import json
import shutil
import threading
import time
import wave
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest
from PIL import Image

from citeline.commentary.fcpxml_bridge import (
    _compute_rect_progress_segments,
    export_commentary_fcpxml,
    generate_highlight_sweep_mov,
)
from citeline.commentary.otio_bridge import export_commentary_otio
from citeline.ops import resolve_mcp
from citeline.produce import fcpxml_bridge as produce_fcpxml


def _write_silence_wav(path: Path, duration_sec: float = 4.0, sr: int = 24000) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    n = int(round(duration_sec * sr))
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sr)
        wf.writeframes(b"\x00\x00" * n)


def _make_minimal_episode(ep: Path, *, with_micro_sfx: bool = False, with_word_ts: bool = False) -> Path:
    (ep / "cards").mkdir(parents=True, exist_ok=True)
    (ep / "audio").mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (1920, 1080), (246, 247, 249)).save(ep / "cards" / "c1.png")
    hl_payload: dict = {
        "schema_version": 2,
        "stage_size": [1920, 1080],
        "rects": [
            {"x": 160, "y": 240, "w": 420, "h": 42},
            {"x": 160, "y": 300, "w": 520, "h": 42},
        ],
    }
    if with_word_ts:
        hl_payload["word_timestamps"] = [
            {"start": 0.0, "end": 0.2},
            {"start": 0.2, "end": 1.0},
        ]
    (ep / "cards" / "c1.hl.json").write_text(json.dumps(hl_payload), encoding="utf-8")
    _write_silence_wav(ep / "audio" / "vo_full.wav", duration_sec=4.0)
    if with_micro_sfx:
        _write_silence_wav(ep / "audio" / "micro_sfx.wav", duration_sec=4.0)
    (ep / "audio" / "vo_manifest.json").write_text(
        json.dumps(
            {
                "duration_sec": 4.0,
                "sentences": [
                    {"id": "S001", "turn_idx": 1, "speaker": "xiaoxia", "a": 0.0, "b": 4.0, "text": "测试第一句"},
                ],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    (ep / "storyboard.json").write_text(
        json.dumps(
            {
                "show_name": "引线观察",
                "episode_tag": "HARDEN",
                "fps": 30,
                "chapters": [{"id": 1, "label": "01 测试", "turns": [1]}],
                "shots": [
                    {
                        "shot_id": "shot_01",
                        "card_id": "c1",
                        "from_s": 1,
                        "to_s": 1,
                        "asset": "cards/c1.png",
                        "stage_mode": "studio",
                        "highlight_start_sec": 0.5,
                    },
                ],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    return ep


def test_produce_fcpxml_docstring_matches_actual_lanes() -> None:
    doc = inspect.getdoc(produce_fcpxml) or ""
    assert "V3_SUBTITLES" in doc and "lane=2" in doc
    assert "V4_AVATAR" in doc and "lane=3" in doc
    assert "V5_CHAPTER_BAR" in doc and "lane=4" in doc
    assert doc.index("V3_SUBTITLES") < doc.index("V4_AVATAR") < doc.index("V5_CHAPTER_BAR")


def test_still_motion_preset_honestly_reported_as_skipped(tmp_path: Path) -> None:
    ep = _make_minimal_episode(tmp_path / "ep_still")
    res = export_commentary_fcpxml(
        episode_dir=ep,
        out_dir=tmp_path / "out",
        include_progress_bar=False,
        include_stage_layers=False,
    )
    assert res["ok"] is True
    assert len(res["presets_skipped_still"]) == 1
    skipped = res["presets_skipped_still"][0]
    assert skipped["shot_id"] == "shot_01"
    assert skipped["reason"] == "still_keyframe_skipped"
    assert skipped["motion_preset"]
    # Still shots must NOT claim a motion_preset was applied inside presets_used
    for entry in res["presets_used"]:
        assert "motion_preset" not in entry


def test_word_level_highlight_timestamps_and_fallback(tmp_path: Path) -> None:
    segs, span = _compute_rect_progress_segments(
        2,
        [{"start": 1.0, "end": 1.2}, {"start": 1.2, "end": 2.0}],
        0.48,
    )
    assert segs is not None
    assert span == pytest.approx(1.0)
    assert segs[0] == pytest.approx((0.0, 0.2))
    assert segs[1] == pytest.approx((0.2, 1.0))

    # Numeric start-offset list
    segs_num, span_num = _compute_rect_progress_segments(2, [0.0, 0.3, 1.2], 0.48)
    assert segs_num is not None
    assert span_num == pytest.approx(1.2)
    assert segs_num[0] == pytest.approx((0.0, 0.25))
    assert segs_num[1] == pytest.approx((0.25, 1.0))

    # Absent/invalid timestamps fall back cleanly
    segs_none, span_none = _compute_rect_progress_segments(2, None, 0.48)
    assert segs_none is None and span_none == pytest.approx(0.48)
    segs_bad, span_bad = _compute_rect_progress_segments(2, [0.1], 0.48)
    assert segs_bad is None and span_bad == pytest.approx(0.48)

    if not shutil.which("ffmpeg"):
        pytest.skip("ffmpeg not available")
    ep = _make_minimal_episode(tmp_path / "ep_ts", with_word_ts=True)
    mov_p, n_frames = generate_highlight_sweep_mov(
        ep / "cards" / "c1.hl.json",
        tmp_path / "sweep_ts.mov",
        fps=30,
    )
    assert mov_p is not None and mov_p.is_file() and mov_p.stat().st_size > 0
    assert n_frames == 30  # 1.0s span at 30fps


def test_micro_sfx_track_optional_fcpxml_and_otio(tmp_path: Path) -> None:
    ep_no = _make_minimal_episode(tmp_path / "ep_no_sfx", with_micro_sfx=False)
    r_f_no = export_commentary_fcpxml(
        episode_dir=ep_no,
        out_dir=tmp_path / "out_f_no",
        include_progress_bar=False,
        include_stage_layers=False,
    )
    assert r_f_no["has_micro_sfx"] is False
    root_no = ET.parse(r_f_no["fcpxml_path"]).getroot()
    assert not [el for el in root_no.iter() if el.attrib.get("lane") == "-2"]

    r_o_no = export_commentary_otio(
        episode_dir=ep_no,
        out_dir=tmp_path / "out_o_no",
        include_progress_bar=False,
        include_stage_layers=False,
    )
    assert r_o_no["has_micro_sfx"] is False
    assert "A2_MICRO_SFX" not in r_o_no["tracks"]

    ep_yes = _make_minimal_episode(tmp_path / "ep_yes_sfx", with_micro_sfx=True)
    r_f_yes = export_commentary_fcpxml(
        episode_dir=ep_yes,
        out_dir=tmp_path / "out_f_yes",
        include_progress_bar=False,
        include_stage_layers=False,
    )
    assert r_f_yes["has_micro_sfx"] is True
    root_yes = ET.parse(r_f_yes["fcpxml_path"]).getroot()
    lane_m2 = [el for el in root_yes.iter() if el.attrib.get("lane") == "-2"]
    assert len(lane_m2) == 1
    assert lane_m2[0].attrib["name"] == "A2_MICRO_SFX"
    assert lane_m2[0].attrib["audioRole"] == "effects"

    r_o_yes = export_commentary_otio(
        episode_dir=ep_yes,
        out_dir=tmp_path / "out_o_yes",
        include_progress_bar=False,
        include_stage_layers=False,
    )
    assert r_o_yes["has_micro_sfx"] is True
    assert "A2_MICRO_SFX" in r_o_yes["tracks"]


def test_resolve_lock_blocks_writes_until_force_unlock(tmp_path: Path) -> None:
    ep_dir = tmp_path / "ep_locked"
    otio_dir = ep_dir / "otio"
    otio_dir.mkdir(parents=True)
    otio_file = otio_dir / f"{ep_dir.name}.otio"
    otio_file.write_text('{"OTIO_SCHEMA": "Timeline.1"}', encoding="utf-8")
    fcpxml_file = otio_dir / f"{ep_dir.name}.fcpxml"
    fcpxml_file.write_text('<?xml version="1.0"?><fcpxml version="1.9"/>', encoding="utf-8")
    new_png = tmp_path / "shot_01_v2.png"
    new_png.write_bytes(b"\x89PNG\r\n\x1a\n")
    bridge_dir = tmp_path / "bridge"

    lock_res = resolve_mcp.handle_tool_call(
        "resolve_lock_timeline",
        {"episode_dir": str(ep_dir), "reason": "manual grading in progress"},
        bridge_dir=bridge_dir,
    )
    assert lock_res["ok"] is True and lock_res["locked"] is True
    assert resolve_mcp.check_timeline_lock(episode_dir=ep_dir)["locked"] is True

    # Blocked without force_unlock
    b1 = resolve_mcp.handle_tool_call(
        "resolve_import_otio",
        {"otio_path": str(otio_file), "episode_dir": str(ep_dir)},
        bridge_dir=bridge_dir,
    )
    b2 = resolve_mcp.handle_tool_call(
        "resolve_import_citeline_episode",
        {"episode_dir": str(ep_dir)},
        bridge_dir=bridge_dir,
    )
    b3 = resolve_mcp.handle_tool_call(
        "resolve_replace_clip",
        {"clip_name": "shot_01_card", "new_path": str(new_png), "episode_dir": str(ep_dir)},
        bridge_dir=bridge_dir,
    )
    for blocked in (b1, b2, b3):
        assert blocked["ok"] is False
        assert blocked.get("locked") is True
        assert blocked.get("blocked") is True

    # Allowed with force_unlock=True (mock IPC)
    seen: list[str] = []
    stop_evt = threading.Event()

    def _responder() -> None:
        req_dir = bridge_dir / "requests"
        resp_dir = bridge_dir / "responses"
        while not stop_evt.is_set():
            if req_dir.exists():
                for req_file in sorted(req_dir.glob("*.json")):
                    req = json.loads(req_file.read_text(encoding="utf-8"))
                    seen.append(req["command"])
                    resp = {"ok": True, "replaced": True}
                    (resp_dir / f"{req['id']}.json").write_text(json.dumps(resp), encoding="utf-8")
                    req_file.unlink(missing_ok=True)
            time.sleep(0.03)

    t = threading.Thread(target=_responder, daemon=True)
    t.start()
    try:
        allowed = resolve_mcp.handle_tool_call(
            "resolve_replace_clip",
            {
                "clip_name": "shot_01_card",
                "new_path": str(new_png),
                "episode_dir": str(ep_dir),
                "force_unlock": True,
            },
            bridge_dir=bridge_dir,
            timeout_sec=3.0,
        )
    finally:
        stop_evt.set()
        t.join(timeout=1.0)
    assert allowed["ok"] is True
    assert seen == ["replace_clip"]

    # Unlock cleanly
    un_res = resolve_mcp.handle_tool_call(
        "resolve_lock_timeline",
        {"episode_dir": str(ep_dir), "locked": False},
        bridge_dir=bridge_dir,
    )
    assert un_res["ok"] is True and un_res["locked"] is False
    assert resolve_mcp.check_timeline_lock(episode_dir=ep_dir)["locked"] is False


def test_replace_clip_shared_asset_protection_python_and_lua(tmp_path: Path) -> None:
    new_png = tmp_path / "replacement_v2.png"
    new_png.write_bytes(b"\x89PNG\r\n\x1a\n")
    bridge_dir = tmp_path / "bridge"

    for shared_name in ("avatars_xiaoxia_std", "host_center", "chapter_bar_01_ch1", "bg_midnight_indigo"):
        blocked = resolve_mcp.handle_tool_call(
            "resolve_replace_clip",
            {"clip_name": shared_name, "new_path": str(new_png)},
            bridge_dir=bridge_dir,
        )
        assert blocked["ok"] is False
        assert blocked.get("shared_asset") is True
        assert blocked.get("blocked") is True

    # allow_shared_replace=True bypasses guard and sends IPC
    seen: list[dict] = []
    stop_evt = threading.Event()

    def _responder() -> None:
        req_dir = bridge_dir / "requests"
        resp_dir = bridge_dir / "responses"
        while not stop_evt.is_set():
            if req_dir.exists():
                for req_file in sorted(req_dir.glob("*.json")):
                    req = json.loads(req_file.read_text(encoding="utf-8"))
                    seen.append(req)
                    (resp_dir / f"{req['id']}.json").write_text(json.dumps({"ok": True, "replaced": True}), encoding="utf-8")
                    req_file.unlink(missing_ok=True)
            time.sleep(0.03)

    t = threading.Thread(target=_responder, daemon=True)
    t.start()
    try:
        ok_res = resolve_mcp.handle_tool_call(
            "resolve_replace_clip",
            {
                "clip_name": "bg_midnight_indigo",
                "new_path": str(new_png),
                "allow_shared_replace": True,
            },
            bridge_dir=bridge_dir,
            timeout_sec=3.0,
        )
    finally:
        stop_evt.set()
        t.join(timeout=1.0)
    assert ok_res["ok"] is True
    assert seen and seen[0]["args"]["allow_shared_replace"] is True

    # Verify Lua bridge also enforces shared-asset + multi-reference checks
    lua_src = resolve_mcp.get_default_lua_source_path().read_text(encoding="utf-8")
    assert "allow_shared_replace" in lua_src
    assert "'avatar', 'host', 'chapter_bar', 'bg'" in lua_src
    assert "ref_count > 1" in lua_src
    assert "shared_asset = true" in lua_src
