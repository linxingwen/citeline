"""Unit tests for 《引线简报》 FCPXML 1.9 bridge and Resolve MCP produce auto-detection."""

from __future__ import annotations

import argparse
import base64
import io
import json
import subprocess
import sys
import threading
import time
import wave
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest
from PIL import Image

from citeline.cli import produce_cmd
from citeline.config import CitelineConfig
from citeline.ops import resolve_mcp
from citeline.produce.fcpxml_bridge import export_produce_fcpxml, resolve_produce_video_dir


def _write_png(path: Path, color: tuple[int, int, int] = (200, 180, 150), size: tuple[int, int] = (64, 64)) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", size, color).save(path, format="PNG")
    return path


def _write_wav(path: Path, duration_sec: float = 3.0, sample_rate: int = 24000, channels: int = 1) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    n_frames = int(round(duration_sec * sample_rate))
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(channels)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(b"\x00\x00" * n_frames * channels)
    return path


def _build_fake_produce_episode(root: Path, *, inline_b64: bool = False) -> tuple[Path, Path]:
    ep_dir = root / "yinxian_测试期"
    video_dir = ep_dir / "video"
    cards_dir = video_dir / "evidence_cards"
    c1 = _write_png(cards_dir / "card_ch1.png", (180, 60, 60))
    c2 = _write_png(cards_dir / "card_ch2.png", (60, 120, 180))
    _write_wav(video_dir / "vo_mixed.wav", duration_sec=4.0, sample_rate=24000, channels=1)

    if inline_b64:
        buf = io.BytesIO()
        Image.open(c1).save(buf, format="PNG")
        img1_ref = "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode("ascii")
    else:
        img1_ref = "evidence_cards/card_ch1.png"

    manifest = {
        "topic_id": "yinxian_test_ep",
        "title": "测试简报期次",
        "show_name": "引线简报",
        "visual_theme": "reference_paper",
        "show_chapter_bar": True,
        "palette": {"accent_color": "#e68a3e"},
        "duration": 4.0,
        "chapters": [
            {"chapter_id": "ch1", "label": "第一条"},
            {"chapter_id": "ch2", "label": "第二条"},
        ],
        "sentences": [
            {
                "i": 0,
                "text": "欢迎收看引线简报。",
                "a": 0.0,
                "b": 1.0,
                "chapter_id": "ch1",
                "asset_key": "",
                "shot_type": "host_center",
            },
            {
                "i": 1,
                "text": "第一条新闻关注政策落地。",
                "a": 1.0,
                "b": 2.4,
                "chapter_id": "ch1",
                "asset_key": "k_ch1",
                "shot_type": "editorial_clipping",
            },
            {
                "i": 2,
                "text": "第二条来看产业数据。",
                "a": 2.5,
                "b": 4.0,
                "chapter_id": "ch2",
                "asset_key": "k_ch2",
                "shot_type": "editorial_clipping",
            },
        ],
        "images": {
            "k_ch1": img1_ref,
            "k_ch2": "evidence_cards/card_ch2.png",
        },
    }
    (video_dir / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    return ep_dir, video_dir


def test_export_produce_fcpxml_resolve_redlines(tmp_path: Path) -> None:
    ep_dir, video_dir = _build_fake_produce_episode(tmp_path)
    assert resolve_produce_video_dir(ep_dir) == video_dir
    assert resolve_produce_video_dir(video_dir) == video_dir

    res = export_produce_fcpxml(
        episode_dir=ep_dir,
        include_progress_bar=False,
        include_broadcast_subtitles=True,
    )
    assert res["ok"] is True
    assert res["pipeline"] == "produce"
    assert res["fps"] == 30
    assert res["card_clip_count"] == 2
    assert res["broadcast_sub_count"] == 3
    assert res["has_audio"] is True

    fcpxml_path = Path(res["fcpxml_path"])
    srt_path = Path(res["srt_path"])
    assert fcpxml_path.is_file()
    assert srt_path.is_file()
    assert "欢迎收看引线简报" in srt_path.read_text(encoding="utf-8")

    raw_xml = fcpxml_path.read_text(encoding="utf-8")
    assert "<!DOCTYPE fcpxml>" in raw_xml
    root = ET.fromstring(raw_xml)
    assert root.tag == "fcpxml"
    assert root.attrib["version"] == "1.9"

    # Format redline: 1920x1080, 30fps, Rec. 709
    fmt = root.find("./resources/format")
    assert fmt is not None
    assert fmt.attrib["name"] == "FFVideoFormat1080p30"
    assert fmt.attrib["frameDuration"] == "1/30s"
    assert fmt.attrib["width"] == "1920"
    assert fmt.attrib["height"] == "1080"
    assert fmt.attrib["colorSpace"] == "1-1-1 (Rec. 709)"

    # Sequence redline: NDF, stereo, 48k
    seq = root.find("./library/event/project/sequence")
    assert seq is not None
    assert seq.attrib["tcFormat"] == "NDF"
    assert seq.attrib["audioLayout"] == "stereo"
    assert seq.attrib["audioRate"] == "48k"

    # Asset redlines: stills must have duration="0s" and file://localhost/... media-rep
    still_ids: set[str] = set()
    audio_assets: list[ET.Element] = []
    for asset in root.findall("./resources/asset"):
        mr = asset.find("./media-rep")
        assert mr is not None
        assert mr.attrib["kind"] == "original-media"
        assert mr.attrib["src"].startswith("file://localhost/")
        if asset.attrib.get("hasAudio") == "1":
            audio_assets.append(asset)
        else:
            still_ids.add(asset.attrib["id"])
            assert asset.attrib["duration"] == "0s", f"Still asset must have duration=0s: {asset.attrib}"
            # Verify Chinese path was RFC-3986 percent-encoded
            assert "yinxian_%E6%B5%8B%E8%AF%95%E6%9C%9F" in mr.attrib["src"]

    # Audio redline: 48kHz Stereo
    assert len(audio_assets) == 1
    assert audio_assets[0].attrib["audioChannels"] == "2"
    assert audio_assets[0].attrib["audioRate"] == "48000"

    # Resolve 18.6.6 fatal trap: ZERO adjust-transform / adjust-blend on still clips
    spine_clip = root.find("./library/event/project/sequence/spine/video")
    assert spine_clip is not None
    assert spine_clip.attrib["ref"] in still_ids
    v2_cards = [el for el in spine_clip if el.attrib.get("lane") == "1"]
    v3_subs = [el for el in spine_clip if el.attrib.get("lane") == "2"]
    a1_vo = [el for el in spine_clip if el.attrib.get("lane") == "-1"]

    assert len(v2_cards) == 2
    assert len(v3_subs) == 3
    assert len(a1_vo) == 1
    assert a1_vo[0].attrib["audioRole"] == "dialogue"

    for el in [spine_clip, *v2_cards, *v3_subs]:
        if el.attrib.get("ref") in still_ids:
            assert el.find(".//adjust-transform") is None
            assert el.find(".//adjust-blend") is None

    # Verify broadcast subtitle PNGs are RGBA transparent
    subs_dir = video_dir / "otio" / "otio_assets" / "subs"
    sub_pngs = sorted(subs_dir.glob("sub_*.png"))
    assert len(sub_pngs) == 3
    with Image.open(sub_pngs[0]) as im:
        assert im.mode == "RGBA"
        assert im.size == (1920, 1080)


def test_export_produce_fcpxml_inline_base64_and_cli(tmp_path: Path) -> None:
    ep_dir, _ = _build_fake_produce_episode(tmp_path, inline_b64=True)
    out_dir = tmp_path / "custom_out"

    import os

    src_dir = str(Path(__file__).resolve().parents[1] / "src")
    env = dict(os.environ)
    env["PYTHONPATH"] = src_dir + (os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")

    proc = subprocess.run(
        [
            sys.executable,
            "-m",
            "citeline.produce.fcpxml_bridge",
            "--episode-dir",
            str(ep_dir),
            "--out-dir",
            str(out_dir),
            "--fcpxml-name",
            "yinxian_v02.fcpxml",
            "--no-progress-bar",
            "--no-broadcast-subtitles",
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=30,
        env=env,
    )
    assert proc.returncode == 0, proc.stderr
    payload = json.loads(proc.stdout)
    assert payload["ok"] is True
    assert payload["card_clip_count"] == 2
    assert Path(payload["fcpxml_path"]) == out_dir / "yinxian_v02.fcpxml"
    assert (out_dir / "yinxian_v02.fcpxml").is_file()

    # Also verify produce_cmd wrapper + dispatch
    res2 = produce_cmd.export_fcpxml_cmd(
        ep_dir,
        out_dir=tmp_path / "cmd_out",
        fcpxml_name="via_cmd.fcpxml",
        include_progress_bar=False,
        include_broadcast_subtitles=False,
    )
    assert res2["ok"] is True
    assert Path(res2["fcpxml_path"]).is_file()

    ns = argparse.Namespace(
        command="export-fcpxml",
        data_dir=None,
        episode_dir=ep_dir,
        out_dir=tmp_path / "dispatch_out",
        fcpxml_out_dir=None,
        manifest=None,
        audio=None,
        fps=30,
        fcpxml_name="via_dispatch.fcpxml",
        srt_name=None,
        no_progress_bar=True,
        no_broadcast_subtitles=True,
        no_cache=False,
    )
    rc = produce_cmd.dispatch(ns, CitelineConfig(data_dir=tmp_path), tmp_path / ".env")
    assert rc == 0
    assert (tmp_path / "dispatch_out" / "via_dispatch.fcpxml").is_file()


def test_resolve_mcp_auto_detects_produce_episode(tmp_path: Path) -> None:
    ep_dir, video_dir = _build_fake_produce_episode(tmp_path)
    # Pre-write fcpxml? No, let resolve_mcp call export_produce_fcpxml automatically!
    # Also test that OTIO format is rejected cleanly for produce episodes.
    bad = resolve_mcp.handle_tool_call(
        "resolve_import_citeline_episode",
        {"episode_dir": str(ep_dir), "format": "otio"},
        bridge_dir=tmp_path / "bridge_bad",
    )
    assert bad["ok"] is False
    assert "fcpxml" in bad["error"].lower()

    bridge_dir = tmp_path / "bridge"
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
                    cmd = req["command"]
                    if cmd == "open_or_create_project":
                        resp = {"ok": True, "project": req["args"]["project_name"]}
                    elif cmd == "import_otio":
                        resp = {"ok": True, "timeline": req["args"]["timeline_name"], "organized_bins": True}
                    elif cmd == "save_project":
                        resp = {"ok": True}
                    else:
                        resp = {"ok": False, "error": f"unexpected {cmd}"}
                    (resp_dir / f"{req['id']}.json").write_text(json.dumps(resp), encoding="utf-8")
                    req_file.unlink(missing_ok=True)
            time.sleep(0.05)

    t = threading.Thread(target=_responder, daemon=True)
    t.start()
    try:
        res = resolve_mcp.handle_tool_call(
            "resolve_import_citeline_episode",
            {"episode_dir": str(ep_dir)},
            bridge_dir=bridge_dir,
            timeout_sec=5.0,
        )
    finally:
        stop_evt.set()
        t.join(timeout=1.0)

    assert res["ok"] is True
    assert res["pipeline"] == "produce"
    assert res["format"] == "fcpxml"
    assert res["exported"] is True
    assert Path(res["fcpxml_path"]).is_file()
    assert Path(res["fcpxml_path"]).parent == video_dir / "otio"
    assert [c["command"] for c in seen] == ["open_or_create_project", "import_otio", "save_project"]
    assert seen[1]["args"]["timeline_name"] == f"{ep_dir.name}_main_16x9_v01"
    assert seen[1]["args"]["organize_bins"] is True
