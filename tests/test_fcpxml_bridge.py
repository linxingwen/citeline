"""Tests for extensible Resolve motion presets & FCPXML 1.9 animated exporter."""

from __future__ import annotations

import json
import shutil
import wave
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest
from PIL import Image

from citeline.commentary.fcpxml_bridge import (
    export_commentary_fcpxml,
    generate_highlight_sweep_mov,
)
from citeline.commentary.resolve_presets import (
    load_motion_presets,
    select_highlight_preset,
    select_shot_motion_preset,
)


def _write_silence_wav(path: Path, duration_sec: float = 6.0, sr: int = 24000) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    n = int(round(duration_sec * sr))
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sr)
        wf.writeframes(b"\x00\x00" * n)


def test_presets_loading_overlay_and_anti_repetition(tmp_path: Path) -> None:
    reg = load_motion_presets()
    assert "studio_rise_fade" in reg["motion_presets"]
    assert "documentary_push_in" in reg["motion_presets"]
    assert "underline_sweep" in reg["highlight_presets"]

    overlay = tmp_path / "custom.yaml"
    overlay.write_text(
        "motion_presets:\n  my_custom_pop:\n    opacity_in_sec: 0.15\n    scale_from: 0.9\n    scale_to: 1.0\n    scale_dur_sec: 0.2\n",
        encoding="utf-8",
    )
    reg2 = load_motion_presets(custom_overlay_path=overlay)
    assert "my_custom_pop" in reg2["motion_presets"]

    # Explicit AI director choice wins
    name, cfg = select_shot_motion_preset(
        {"motion_preset": "my_custom_pop"},
        stage_mode="studio",
        is_motion=False,
        is_focus=False,
        duration_sec=5.0,
        registry=reg2,
    )
    assert name == "my_custom_pop"
    assert cfg["scale_from"] == 0.9

    # Anti-repetition avoids consecutive documentary_push_in
    p1, _ = select_shot_motion_preset({}, stage_mode="fullbleed", is_motion=False, is_focus=False, duration_sec=20.0, prev_preset_name=None, registry=reg)
    p2, _ = select_shot_motion_preset({}, stage_mode="fullbleed", is_motion=False, is_focus=False, duration_sec=20.0, prev_preset_name=p1, registry=reg)
    assert p1 == "documentary_push_in"
    assert p2 == "fullbleed_crossfade"

    # Highlight preset honors explicit choice and dense fallback
    hp_exp, _ = select_highlight_preset({"highlight_preset": "underline_sweep"}, rect_count=3, registry=reg)
    hp_dense, _ = select_highlight_preset({}, rect_count=3, registry=reg)
    assert hp_exp == "underline_sweep"
    assert hp_dense == "highlighter_sweep_measured"


def test_highlight_sweep_mov_generation(tmp_path: Path) -> None:
    if not shutil.which("ffmpeg"):
        pytest.skip("ffmpeg not available")

    hl_meta = tmp_path / "sample.hl.json"
    hl_meta.write_text(
        json.dumps(
            {
                "schema_version": 2,
                "stage_size": [1920, 1080],
                "rects": [
                    {"x": 200, "y": 300, "w": 500, "h": 42},
                    {"x": 200, "y": 350, "w": 360, "h": 42},
                ],
            }
        ),
        encoding="utf-8",
    )
    mov_p, n_frames = generate_highlight_sweep_mov(
        hl_meta,
        tmp_path / "sweep_hl.mov",
        sweep_dur_sec=0.5,
        fps=30,
        preset_cfg={"style": "highlighter", "color_hex": "#F6E05E", "alpha": 0.38},
    )
    assert mov_p is not None and mov_p.is_file() and mov_p.stat().st_size > 0
    assert n_frames == 15

    mov_u, n_u = generate_highlight_sweep_mov(
        hl_meta,
        tmp_path / "sweep_ul.mov",
        sweep_dur_sec=0.4,
        fps=30,
        preset_cfg={"style": "underline", "color_hex": "#B6A0F0", "alpha": 0.92, "underline_height_px": 5},
    )
    assert mov_u is not None and mov_u.is_file() and mov_u.stat().st_size > 0
    assert n_u == 12


def test_export_fcpxml_structure_and_keyframes(tmp_path: Path) -> None:
    ep = tmp_path / "ep_fcpxml_demo"
    (ep / "cards").mkdir(parents=True)
    (ep / "audio").mkdir(parents=True)

    Image.new("RGB", (1920, 1080), (246, 247, 249)).save(ep / "cards" / "c1.png")
    Image.new("RGB", (1920, 1080), (246, 247, 249)).save(ep / "cards" / "c2.png")
    (ep / "cards" / "c2.hl.json").write_text(
        json.dumps({"schema_version": 2, "stage_size": [1920, 1080], "rects": [{"x": 180, "y": 240, "w": 600, "h": 44}]}),
        encoding="utf-8",
    )
    _write_silence_wav(ep / "audio" / "vo_full.wav", duration_sec=6.0)
    (ep / "audio" / "vo_manifest.json").write_text(
        json.dumps(
            {
                "duration_sec": 6.0,
                "sentences": [
                    {"id": "S001", "turn_idx": 1, "speaker": "xiaoxia", "a": 0.0, "b": 3.0, "text": "开场第一句"},
                    {"id": "S002", "turn_idx": 1, "speaker": "shenqing", "a": 3.0, "b": 6.0, "text": "全屏第二句"},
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
                "episode_tag": "DEMO",
                "fps": 30,
                "chapters": [{"id": 1, "label": "01 开场", "turns": [1]}],
                "shots": [
                    {"shot_id": "shot_01", "card_id": "c1", "from_s": 1, "to_s": 1, "asset": "cards/c1.png", "stage_mode": "studio"},
                    {
                        "shot_id": "shot_02",
                        "card_id": "c2",
                        "from_s": 2,
                        "to_s": 2,
                        "asset": "cards/c2.png",
                        "stage_mode": "fullbleed",
                        "focus": True,
                        "highlight_start_sec": 3.5,
                        "highlight_preset": "underline_sweep",
                    },
                ],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    res = export_commentary_fcpxml(
        episode_dir=ep,
        out_dir=tmp_path / "out",
        include_progress_bar=False,
    )
    assert res["ok"] is True
    assert res["shot_count"] == 2
    assert Path(res["srt_path"]).is_file()
    xml_path = Path(res["fcpxml_path"])
    assert xml_path.is_file()

    root = ET.parse(xml_path).getroot()
    assert root.tag == "fcpxml"
    assert root.attrib["version"] == "1.9"

    # Still PNGs must NOT emit Resolve 18.6-broken time="0s" adjust-blend opacity-0 traps
    assert len(root.findall(".//adjust-blend")) == 0

    # Verify highlight sweep lane="2", broadcast subtitles lane="6", and audio lane="-1"
    lane2 = [el for el in root.iter() if el.attrib.get("lane") == "2"]
    lane6 = [el for el in root.iter() if el.attrib.get("lane") == "6"]
    lane_a = [el for el in root.iter() if el.attrib.get("lane") == "-1"]
    assert len(lane2) >= 1
    assert len(lane6) == 2
    assert res["broadcast_sub_count"] == 2
    assert len(lane_a) == 1
    # Check subtitle PNG is transparent RGBA with visible pixels near y=924
    sub_pngs = sorted((tmp_path / "out" / "otio_assets" / "subs").glob("*.png"))
    assert len(sub_pngs) == 2
    sim = Image.open(sub_pngs[0])
    assert sim.mode == "RGBA"
    assert sim.getpixel((960, 540))[3] == 0
    band_alphas = [sim.getpixel((x, 924))[3] for x in range(600, 1320, 4)]
    assert max(band_alphas) > 200

    # Verify overrides.json + fcpxml_name support (disable shot_01 and disable highlight)
    ov_path = ep / "overrides.json"
    ov_path.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "shots": {"shot_01": {"enabled": False}},
                "highlights": {"shot_02": {"enabled": False}},
                "sentences": {"S001": {"display": "覆盖后字幕"}},
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    res_ov = export_commentary_fcpxml(
        episode_dir=ep,
        out_dir=tmp_path / "out_ov",
        overrides_path=ov_path,
        fcpxml_name="ep_fcpxml_demo_v02.fcpxml",
        include_progress_bar=False,
    )
    assert res_ov["ok"] is True
    assert Path(res_ov["fcpxml_path"]).name == "ep_fcpxml_demo_v02.fcpxml"
    root_ov = ET.parse(res_ov["fcpxml_path"]).getroot()
    lane1_ov = [el for el in root_ov.iter() if el.attrib.get("lane") == "1"]
    lane2_ov = [el for el in root_ov.iter() if el.attrib.get("lane") == "2"]
    assert len(lane1_ov) == 1
    assert len(lane2_ov) == 0
