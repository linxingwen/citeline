"""Unit & protocol tests for Citeline DaVinci Resolve 18.6 Free MCP server."""

from __future__ import annotations

import json
import subprocess
import sys
import threading
import time
from pathlib import Path

from citeline.ops import resolve_mcp


def test_mcp_stdio_handshake_and_tools_list() -> None:
    """Server responds cleanly to initialize and tools/list over stdio."""
    payload = "\n".join(
        [
            json.dumps(
                {
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "initialize",
                    "params": {
                        "protocolVersion": "2024-11-05",
                        "capabilities": {},
                        "clientInfo": {"name": "pytest", "version": "1.0"},
                    },
                }
            ),
            json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}),
            json.dumps({"jsonrpc": "2.0", "id": 2, "method": "tools/list"}),
        ]
    ) + "\n"

    proc = subprocess.run(
        [sys.executable, "-m", "citeline.ops.resolve_mcp"],
        input=payload,
        text=True,
        capture_output=True,
        timeout=10,
        encoding="utf-8",
    )
    assert proc.returncode == 0, proc.stderr
    lines = [json.loads(line) for line in proc.stdout.strip().splitlines() if line.strip()]
    assert len(lines) == 2

    init_resp, list_resp = lines
    assert init_resp["id"] == 1
    assert init_resp["result"]["serverInfo"]["name"] == "citeline-resolve"
    assert list_resp["id"] == 2
    tool_names = {t["name"] for t in list_resp["result"]["tools"]}
    assert {
        "resolve_status",
        "resolve_list_projects",
        "resolve_open_or_create_project",
        "resolve_import_otio",
        "resolve_import_citeline_episode",
        "resolve_replace_clip",
        "resolve_get_timeline_info",
        "resolve_export_current_otio",
        "resolve_add_markers",
        "resolve_render_mp4",
        "resolve_save_project",
        "resolve_stop_bridge",
    }.issubset(tool_names)


def test_resolve_status_offline_and_online(tmp_path: Path) -> None:
    offline = resolve_mcp.handle_tool_call("resolve_status", {}, bridge_dir=tmp_path)
    assert offline["ok"] is False
    assert offline["online"] is False
    assert "citeline_resolve_bridge" in offline["hint"]

    hb_path = tmp_path / "heartbeat.json"
    hb_path.write_text(
        json.dumps(
            {
                "ts": time.time(),
                "bridge_version": "1.0",
                "project": "ep03_春秋假",
                "timeline": "ep03_main",
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    stop_evt = threading.Event()

    def _responder() -> None:
        req_dir = tmp_path / "requests"
        resp_dir = tmp_path / "responses"
        while not stop_evt.is_set():
            if req_dir.exists():
                for req_file in req_dir.glob("*.json"):
                    req = json.loads(req_file.read_text(encoding="utf-8"))
                    resp = {
                        "ok": True,
                        "bridge_version": "1.0",
                        "resolve_version": "18.6.6",
                        "project": "ep03_春秋假",
                        "timeline": "ep03_main",
                    }
                    (resp_dir / f"{req['id']}.json").write_text(
                        json.dumps(resp, ensure_ascii=False), encoding="utf-8"
                    )
                    req_file.unlink(missing_ok=True)
            time.sleep(0.05)

    t = threading.Thread(target=_responder, daemon=True)
    t.start()
    try:
        online = resolve_mcp.handle_tool_call("resolve_status", {}, bridge_dir=tmp_path, timeout_sec=3.0)
    finally:
        stop_evt.set()
        t.join(timeout=1.0)

    assert online["ok"] is True
    assert online["online"] is True
    assert online["project"] == "ep03_春秋假"
    assert online["resolve_version"] == "18.6.6"


def test_import_otio_and_episode_roundtrip_mock_ipc(tmp_path: Path) -> None:
    ep_dir = tmp_path / "ep03_春秋假"
    otio_dir = ep_dir / "otio"
    otio_dir.mkdir(parents=True)
    otio_path = otio_dir / f"{ep_dir.name}.otio"
    srt_path = otio_dir / f"{ep_dir.name}.srt"
    otio_path.write_text('{"OTIO_SCHEMA": "Timeline.1"}', encoding="utf-8")
    srt_path.write_text("1\n00:00:00,000 --> 00:00:02,000\n大家好\n", encoding="utf-8")

    bridge_dir = tmp_path / "bridge"
    seen_commands: list[dict] = []
    stop_evt = threading.Event()

    def _responder() -> None:
        req_dir = bridge_dir / "requests"
        resp_dir = bridge_dir / "responses"
        while not stop_evt.is_set():
            if req_dir.exists():
                for req_file in sorted(req_dir.glob("*.json")):
                    req = json.loads(req_file.read_text(encoding="utf-8"))
                    seen_commands.append(req)
                    cmd = req["command"]
                    if cmd == "open_or_create_project":
                        resp = {"ok": True, "project": req["args"]["project_name"], "created": True}
                    elif cmd == "import_otio":
                        resp = {
                            "ok": True,
                            "project": "ep03_春秋假",
                            "timeline": req["args"].get("timeline_name", "ep03"),
                            "video_tracks": 3,
                            "audio_tracks": 1,
                            "srt_imported": True,
                        }
                    elif cmd == "save_project":
                        resp = {"ok": True, "project": "ep03_春秋假"}
                    else:
                        resp = {"ok": False, "error": f"unexpected {cmd}"}
                    (resp_dir / f"{req['id']}.json").write_text(
                        json.dumps(resp, ensure_ascii=False), encoding="utf-8"
                    )
                    req_file.unlink(missing_ok=True)
            time.sleep(0.05)

    t = threading.Thread(target=_responder, daemon=True)
    t.start()
    try:
        imp = resolve_mcp.handle_tool_call(
            "resolve_import_otio",
            {"otio_path": str(otio_path), "srt_path": str(srt_path), "timeline_name": "测试时间轴"},
            bridge_dir=bridge_dir,
            timeout_sec=3.0,
        )
        assert imp["ok"] is True
        assert imp["srt_imported"] is True

        ep_res = resolve_mcp.handle_tool_call(
            "resolve_import_citeline_episode",
            {"episode_dir": str(ep_dir), "project_name": "ep03_春秋假", "format": "otio"},
            bridge_dir=bridge_dir,
            timeout_sec=3.0,
        )
    finally:
        stop_evt.set()
        t.join(timeout=1.0)

    assert ep_res["ok"] is True
    assert ep_res["exported"] is False
    assert [c["command"] for c in seen_commands] == [
        "import_otio",
        "open_or_create_project",
        "import_otio",
        "save_project",
    ]
    assert seen_commands[2]["args"]["otio_path"] == str(otio_path.resolve())
    assert seen_commands[2]["args"]["srt_path"] == str(srt_path.resolve())
    assert seen_commands[2]["args"]["organize_bins"] is True


def test_install_lua_bridge_to_temp_dir(tmp_path: Path) -> None:
    res = resolve_mcp.install_lua_bridge(target_dir=tmp_path / "Utility")
    assert res["ok"] is True
    installed = Path(res["installed_to"])
    assert installed.exists()
    content = installed.read_text(encoding="utf-8")
    assert "ImportTimelineFromFile" in content
    assert "CITELINE_RESOLVE_BRIDGE_DIR" in content
    assert "AddMarker" in content
    assert "AddRenderJob" in content


def test_add_markers_and_render_mp4_mock_ipc(tmp_path: Path) -> None:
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
                    if req["command"] == "add_markers":
                        resp = {"ok": True, "added": len(req["args"]["markers"]), "requested": len(req["args"]["markers"])}
                    elif req["command"] == "render_mp4":
                        resp = {"ok": True, "job_id": "job-1", "started": True, "target_dir": req["args"]["target_dir"]}
                    else:
                        resp = {"ok": False, "error": "unexpected"}
                    (resp_dir / f"{req['id']}.json").write_text(json.dumps(resp), encoding="utf-8")
                    req_file.unlink(missing_ok=True)
            time.sleep(0.05)

    t = threading.Thread(target=_responder, daemon=True)
    t.start()
    try:
        m_res = resolve_mcp.handle_tool_call(
            "resolve_add_markers",
            {"markers": [{"sec": 12.5, "color": "Yellow", "name": "Check cut", "note": "Verify sync"}]},
            bridge_dir=bridge_dir,
            timeout_sec=3.0,
        )
        r_res = resolve_mcp.handle_tool_call(
            "resolve_render_mp4",
            {"target_dir": str(tmp_path / "out"), "custom_name": "ep03_final"},
            bridge_dir=bridge_dir,
            timeout_sec=3.0,
        )
    finally:
        stop_evt.set()
        t.join(timeout=1.0)

    assert m_res["ok"] is True and m_res["added"] == 1
    assert r_res["ok"] is True and r_res["job_id"] == "job-1" and r_res["started"] is True
    assert [c["command"] for c in seen] == ["add_markers", "render_mp4"]


def test_replace_clip_and_fcpxml_episode_import(tmp_path: Path) -> None:
    ep_dir = tmp_path / "ep_hot"
    otio_dir = ep_dir / "otio"
    otio_dir.mkdir(parents=True)
    fcpxml_path = otio_dir / f"{ep_dir.name}.fcpxml"
    fcpxml_path.write_text('<?xml version="1.0"?><fcpxml version="1.9"/>', encoding="utf-8")
    new_png = tmp_path / "sub_0042_newhash.png"
    new_png.write_bytes(b"\x89PNG\r\n\x1a\n")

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
                        resp = {"ok": True, "project": req["args"]["project_name"], "created": True}
                    elif cmd == "import_otio":
                        resp = {"ok": True, "timeline": req["args"]["timeline_name"], "organized_bins": True, "video_tracks": 7, "audio_tracks": 1}
                    elif cmd == "save_project":
                        resp = {"ok": True}
                    elif cmd == "replace_clip":
                        resp = {"ok": True, "replaced": True, "clip_name": req["args"]["clip_name"], "new_path": req["args"]["new_path"]}
                    else:
                        resp = {"ok": False, "error": f"unexpected {cmd}"}
                    (resp_dir / f"{req['id']}.json").write_text(json.dumps(resp), encoding="utf-8")
                    req_file.unlink(missing_ok=True)
            time.sleep(0.05)

    t = threading.Thread(target=_responder, daemon=True)
    t.start()
    try:
        ep_res = resolve_mcp.handle_tool_call(
            "resolve_import_citeline_episode",
            {"episode_dir": str(ep_dir)},
            bridge_dir=bridge_dir,
            timeout_sec=3.0,
        )
        rep_res = resolve_mcp.handle_tool_call(
            "resolve_replace_clip",
            {"clip_name": "sub_0042", "new_path": str(new_png), "track_type": "video", "track_index": 7},
            bridge_dir=bridge_dir,
            timeout_sec=3.0,
        )
    finally:
        stop_evt.set()
        t.join(timeout=1.0)

    assert ep_res["ok"] is True and ep_res["format"] == "fcpxml"
    assert ep_res["fcpxml_path"] == str(fcpxml_path.resolve())
    assert rep_res["ok"] is True and rep_res["replaced"] is True
    assert [c["command"] for c in seen] == ["open_or_create_project", "import_otio", "save_project", "replace_clip"]
    assert seen[1]["args"]["organize_bins"] is True
    assert seen[1]["args"]["timeline_name"] == "ep_hot_main_16x9_v01"
