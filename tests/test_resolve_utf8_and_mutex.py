"""Tests for D3-04: Windows UTF-8 Chinese path hardening and Resolve session mutex lock."""

from __future__ import annotations

import json
import os
import threading
import time
import wave
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest
from PIL import Image

from citeline.commentary.fcpxml_bridge import _fcpxml_src_uri, export_commentary_fcpxml
from citeline.commentary.otio_bridge import (
    export_commentary_otio,
    file_uri_to_path,
    import_otio_overrides,
    path_to_file_uri,
    path_to_otio_target_url,
)
from citeline.ops import resolve_mcp


def _write_silence_wav(path: Path, duration_sec: float = 2.0, sr: int = 24000) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    n = int(round(duration_sec * sr))
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sr)
        wf.writeframes(b"\x00\x00" * n)


def _make_chinese_episode(ep: Path, *, episode_tag: str = "第01期_测试&验证") -> Path:
    (ep / "cards").mkdir(parents=True, exist_ok=True)
    (ep / "audio").mkdir(parents=True, exist_ok=True)
    card_path = ep / "cards" / "证据卡 01_税收.png"
    Image.new("RGB", (1920, 1080), (246, 247, 249)).save(card_path)
    _write_silence_wav(ep / "audio" / "vo_full.wav", duration_sec=2.0)
    (ep / "audio" / "vo_manifest.json").write_text(
        json.dumps(
            {
                "duration_sec": 2.0,
                "sentences": [
                    {
                        "id": "S001",
                        "turn_idx": 1,
                        "speaker": "xiaoxia",
                        "a": 0.0,
                        "b": 2.0,
                        "text": "这是一条中文测试字幕，含特殊字符 A & B。",
                    },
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
                "episode_tag": episode_tag,
                "fps": 30,
                "chapters": [{"id": 1, "label": "01 中文测试", "turns": [1]}],
                "shots": [
                    {
                        "shot_id": "shot_01",
                        "card_id": "证据卡_01",
                        "from_s": 1,
                        "to_s": 1,
                        "asset": "cards/证据卡 01_税收.png",
                        "stage_mode": "studio",
                    },
                ],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    return ep


def test_lua_string_and_path_escaping_preserves_utf8_chinese() -> None:
    raw = 'C:\\视频项目\\第01期 "测试"\'样片\n第二行\t结尾\x07'
    escaped = resolve_mcp.escape_lua_string(raw)
    assert "C:\\\\视频项目\\\\第01期" in escaped
    assert '\\"测试\\"' in escaped
    assert "\\'样片" in escaped
    assert "\\n第二行\\t结尾" in escaped
    assert "\\007" in escaped
    assert "\n" not in escaped
    assert "\t" not in escaped

    literal = resolve_mcp.format_lua_string_literal(raw)
    assert literal.startswith('"') and literal.endswith('"')
    assert "视频项目" in literal


def test_uri_and_target_url_chinese_windows_roundtrip() -> None:
    win_path = r"C:\Users\张三\视频 项目\第#1期_证据卡.png"
    uri = path_to_file_uri(win_path)
    assert uri.startswith("file:///C:/")
    assert " " not in uri
    assert "#" not in uri
    assert "%E5%BC%A0%E4%B8%89" in uri
    assert file_uri_to_path(uri) == "C:/Users/张三/视频 项目/第#1期_证据卡.png"

    # Unencoded file:// URI with Chinese and spaces must be escaped, and re-encoding is idempotent
    raw_uri = "file:///C:/Users/张三/测试 视频/镜头 01.png"
    encoded_once = path_to_file_uri(raw_uri)
    assert " " not in encoded_once
    assert "%E5%BC%A0%E4%B8%89" in encoded_once
    assert path_to_file_uri(encoded_once) == encoded_once

    # Encoded backslashes in file:// URI normalize cleanly
    bs_uri = "file:///C:%5CUsers%5C%E5%BC%A0%E4%B8%89%5Ctest.png"
    assert file_uri_to_path(bs_uri) == "C:/Users/张三/test.png"

    # Plain OTIO target_url keeps Chinese UTF-8 with forward slashes
    assert path_to_otio_target_url(win_path) == "C:/Users/张三/视频 项目/第#1期_证据卡.png"
    assert path_to_otio_target_url(uri) == "C:/Users/张三/视频 项目/第#1期_证据卡.png"

    # FCPXML URI uses file://localhost/ prefix and escapes Chinese/spaces
    fcpxml_uri = _fcpxml_src_uri(win_path)
    assert fcpxml_uri.startswith("file://localhost/C:/")
    assert " " not in fcpxml_uri
    assert "%E5%BC%A0%E4%B8%89" in fcpxml_uri
    assert _fcpxml_src_uri(raw_uri).startswith("file://localhost/C:/")
    assert " " not in _fcpxml_src_uri(raw_uri)


def test_otio_and_fcpxml_chinese_episode_roundtrip(tmp_path: Path) -> None:
    ep = _make_chinese_episode(tmp_path / "ep_中文 测试期")

    otio_res = export_commentary_otio(
        episode_dir=ep,
        out_dir=tmp_path / "导出_otio",
        include_stage_layers=False,
        include_progress_bar=False,
    )
    assert otio_res["ok"] is True
    otio_path = Path(otio_res["otio_path"])
    otio_raw = otio_path.read_text(encoding="utf-8")
    assert "第01期_测试&验证" in otio_raw
    assert "证据卡 01_税收.png" in otio_raw
    assert "\\u7b2c" not in otio_raw  # ensure_ascii=False

    srt_raw = Path(otio_res["srt_path"]).read_text(encoding="utf-8")
    assert "这是一条中文测试字幕" in srt_raw

    ov_out = tmp_path / "导出_otio" / "overrides.json"
    overrides = import_otio_overrides(
        otio_path=otio_path,
        episode_dir=ep,
        out_overrides_path=ov_out,
    )
    assert "shot_01" in overrides["shots"]
    assert "证据卡 01_税收.png" in ov_out.read_text(encoding="utf-8")

    fcpxml_res = export_commentary_fcpxml(
        episode_dir=ep,
        out_dir=tmp_path / "导出_fcpxml",
        include_stage_layers=False,
        include_progress_bar=False,
    )
    assert fcpxml_res["ok"] is True
    fcpxml_path = Path(fcpxml_res["fcpxml_path"])
    xml_text = fcpxml_path.read_text(encoding="utf-8")
    assert xml_text.startswith('<?xml version="1.0" encoding="UTF-8"?>')
    assert "第01期_测试&amp;验证" in xml_text
    assert "证据卡 01_税收.png" in xml_text

    root = ET.parse(fcpxml_path).getroot()
    media_reps = list(root.iter("media-rep"))
    assert media_reps
    assert any(
        mr.attrib.get("src", "").startswith("file://localhost/")
        and " " not in mr.attrib.get("src", "")
        and "%E8%AF%81%E6%8D%AE%E5%8D%A1" in mr.attrib.get("src", "")
        for mr in media_reps
    )


def test_session_lock_metadata_and_release_on_exit_and_exception(tmp_path: Path) -> None:
    lock_path = tmp_path / "resolve_session.lock"
    with resolve_mcp.acquire_resolve_session_lock(
        lock_path=lock_path,
        session_label="会话_中文标签",
        timeout_sec=1.0,
    ) as meta:
        assert lock_path.is_file()
        raw_text = lock_path.read_text(encoding="utf-8")
        assert "会话_中文标签" in raw_text
        on_disk = json.loads(raw_text)
        assert on_disk["pid"] == os.getpid()
        assert on_disk["session_label"] == "会话_中文标签"
        assert on_disk["token"] == meta["token"]
        assert "created_at" in on_disk and on_disk["created_at"].endswith("Z")
    assert not lock_path.exists()

    with pytest.raises(RuntimeError, match="boom"):
        with resolve_mcp.acquire_resolve_session_lock(lock_path=lock_path, session_label="exc_case"):
            assert lock_path.is_file()
            raise RuntimeError("boom")
    assert not lock_path.exists()


def test_session_lock_mutual_exclusion_and_timeout(tmp_path: Path) -> None:
    lock_path = tmp_path / "resolve_session.lock"
    entered = threading.Event()
    release = threading.Event()
    errors: list[BaseException] = []

    def _holder() -> None:
        try:
            with resolve_mcp.acquire_resolve_session_lock(
                lock_path=lock_path,
                session_label="holder_thread",
                timeout_sec=2.0,
            ):
                entered.set()
                release.wait(timeout=3.0)
        except BaseException as exc:
            errors.append(exc)

    t = threading.Thread(target=_holder, daemon=True)
    t.start()
    assert entered.wait(timeout=1.5)
    try:
        with pytest.raises(TimeoutError, match="holder_thread"):
            with resolve_mcp.acquire_resolve_session_lock(
                lock_path=lock_path,
                session_label="contender_thread",
                timeout_sec=0.15,
                poll_interval_sec=0.02,
                stale_seconds=60.0,
            ):
                pytest.fail("contender should not acquire held lock")

        # Guarded mutating MCP tool call fails cleanly with lock_timeout
        res = resolve_mcp.handle_tool_call(
            "resolve_save_project",
            {},
            bridge_dir=tmp_path,
            timeout_sec=0.2,
        )
        assert res["ok"] is False
        assert res.get("lock_timeout") is True
    finally:
        release.set()
        t.join(timeout=2.0)

    assert not errors
    assert not lock_path.exists()


def test_session_lock_stale_recovery_and_owner_check(tmp_path: Path) -> None:
    lock_path = tmp_path / "resolve_session.lock"
    old_ts = time.time() - 600.0
    lock_path.write_text(
        json.dumps(
            {
                "pid": 999999,
                "session_label": "crashed_session",
                "token": "old-token",
                "created_ts": old_ts,
                "created_at": "2020-01-01T00:00:00Z",
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    with resolve_mcp.acquire_resolve_session_lock(
        lock_path=lock_path,
        session_label="recovered_session",
        timeout_sec=1.0,
        stale_seconds=30.0,
    ) as meta:
        assert meta["session_label"] == "recovered_session"
        assert meta["pid"] == os.getpid()
        # Simulate another owner replacing the lock file before we exit
        lock_path.write_text(
            json.dumps(
                {
                    "pid": os.getpid() + 1,
                    "session_label": "new_owner",
                    "token": "other-token",
                    "created_ts": time.time(),
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )

    # Lock owned by someone else must NOT be deleted on exit
    assert lock_path.is_file()
    remaining = json.loads(lock_path.read_text(encoding="utf-8"))
    assert remaining["token"] == "other-token"


def test_resolve_bridge_request_utf8_chinese_roundtrip(tmp_path: Path) -> None:
    bridge_dir = tmp_path / "bridge_中文"
    stop_evt = threading.Event()
    received: list[str] = []

    def _responder() -> None:
        req_dir = bridge_dir / "requests"
        resp_dir = bridge_dir / "responses"
        while not stop_evt.is_set():
            if req_dir.exists():
                for req_file in sorted(req_dir.glob("*.json")):
                    raw = req_file.read_text(encoding="utf-8")
                    received.append(raw)
                    req = json.loads(raw)
                    resp = {"ok": True, "project": req["args"]["project_name"]}
                    (resp_dir / f"{req['id']}.json").write_text(
                        json.dumps(resp, ensure_ascii=False), encoding="utf-8"
                    )
                    req_file.unlink(missing_ok=True)
            time.sleep(0.02)

    t = threading.Thread(target=_responder, daemon=True)
    t.start()
    try:
        res = resolve_mcp.handle_tool_call(
            "resolve_open_or_create_project",
            {"project_name": "引线观察_中文工程"},
            bridge_dir=bridge_dir,
            timeout_sec=2.0,
        )
    finally:
        stop_evt.set()
        t.join(timeout=1.0)

    assert res["ok"] is True
    assert res["project"] == "引线观察_中文工程"
    assert received and "引线观察_中文工程" in received[0]
    assert "\\u5f15" not in received[0]
