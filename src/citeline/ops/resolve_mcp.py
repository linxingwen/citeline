"""Local MCP stdio server + file-IPC bridge for DaVinci Resolve 18.6 Free.

DaVinci Resolve Free blocks external socket connections to ``DaVinciResolveScript``.
This module implements a zero-dependency MCP JSON-RPC 2.0 server over stdio that
communicates with an internal Lua bridge script running inside Resolve:
    Workspace (工作区) -> Scripts (脚本) -> Utility -> citeline_resolve_bridge

CLI helpers:
    python -m citeline.ops.resolve_mcp --install-bridge
    python -m citeline.ops.resolve_mcp --bridge-status
"""

from __future__ import annotations

import argparse
from contextlib import contextmanager
import json
import os
import shutil
import sys
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Iterator

BRIDGE_SCRIPT_NAME = "citeline_resolve_bridge.lua"
MCP_PROTOCOL_VERSION = "2024-11-05"
SERVER_NAME = "citeline-resolve"
SERVER_VERSION = "0.1.0"
HEARTBEAT_MAX_AGE_SEC = 5.0
LOCK_FILENAME = "resolve_timeline.lock"
SESSION_LOCK_FILENAME = "resolve_session.lock"
DEFAULT_SESSION_LOCK_TIMEOUT_SEC = 10.0
DEFAULT_SESSION_LOCK_POLL_SEC = 0.05
DEFAULT_SESSION_LOCK_STALE_SEC = 120.0
SHARED_ASSET_KEYWORDS = ("avatar", "host", "chapter_bar", "bg")
MUTATING_BRIDGE_COMMANDS = frozenset(
    {
        "open_or_create_project",
        "import_otio",
        "replace_clip",
        "add_markers",
        "render_mp4",
        "save_project",
        "export_current_otio",
        "stop_bridge",
    }
)
MUTATING_BRIDGE_TOOLS = frozenset(
    {
        "resolve_open_or_create_project",
        "resolve_import_otio",
        "resolve_import_citeline_episode",
        "resolve_replace_clip",
        "resolve_export_current_otio",
        "resolve_add_markers",
        "resolve_render_mp4",
        "resolve_save_project",
        "resolve_stop_bridge",
    }
)
_THREAD_SESSION_LOCKS = threading.local()


def escape_lua_string(value: str | Path) -> str:
    """Escape a string or filesystem path for safe embedding in a Lua double-quoted literal.

    Escapes backslashes, quotes, and control characters while preserving UTF-8
    characters (such as Chinese directory/file names) verbatim.
    """
    text = str(value)
    out: list[str] = []
    for ch in text:
        if ch == "\\":
            out.append("\\\\")
        elif ch == '"':
            out.append('\\"')
        elif ch == "'":
            out.append("\\'")
        elif ch == "\n":
            out.append("\\n")
        elif ch == "\r":
            out.append("\\r")
        elif ch == "\t":
            out.append("\\t")
        elif ch == "\0":
            out.append("\\0")
        elif ord(ch) < 0x20:
            out.append(f"\\{ord(ch):03d}")
        else:
            out.append(ch)
    return "".join(out)


def format_lua_string_literal(value: str | Path) -> str:
    """Return a UTF-8 safe Lua double-quoted string literal."""
    return f'"{escape_lua_string(value)}"'


def get_session_lock_path(bridge_dir: Path | None = None) -> Path:
    """Return the cross-process session mutex lock path for a Resolve bridge directory."""
    bdir = Path(bridge_dir) if bridge_dir is not None else get_bridge_dir()
    return bdir / SESSION_LOCK_FILENAME


def _get_held_lock_set() -> set[str]:
    held = getattr(_THREAD_SESSION_LOCKS, "paths", None)
    if held is None:
        held = set()
        _THREAD_SESSION_LOCKS.paths = held
    return held


def _read_session_lock_metadata(lock_path: Path) -> dict[str, Any]:
    try:
        raw = lock_path.read_text(encoding="utf-8").strip()
        if raw:
            parsed = json.loads(raw)
            if isinstance(parsed, dict):
                return parsed
    except (OSError, json.JSONDecodeError):
        pass
    return {}


def _is_session_lock_stale(lock_path: Path, stale_seconds: float) -> bool:
    if stale_seconds <= 0:
        return False
    now = time.time()
    meta = _read_session_lock_metadata(lock_path)
    ts_val = meta.get("created_ts")
    if isinstance(ts_val, (int, float)):
        return (now - float(ts_val)) >= stale_seconds
    try:
        mtime = lock_path.stat().st_mtime
        return (now - mtime) >= stale_seconds
    except OSError:
        return False


def _remove_owned_session_lock(lock_path: Path, owner_token: str) -> bool:
    meta = _read_session_lock_metadata(lock_path)
    if not meta:
        return False
    if meta.get("token") != owner_token or meta.get("pid") != os.getpid():
        return False
    try:
        lock_path.unlink(missing_ok=True)
        return True
    except OSError:
        return False


@contextmanager
def acquire_resolve_session_lock(
    *,
    bridge_dir: Path | None = None,
    lock_path: Path | str | None = None,
    session_label: str = "",
    timeout_sec: float = DEFAULT_SESSION_LOCK_TIMEOUT_SEC,
    poll_interval_sec: float = DEFAULT_SESSION_LOCK_POLL_SEC,
    stale_seconds: float = DEFAULT_SESSION_LOCK_STALE_SEC,
) -> Iterator[dict[str, Any]]:
    """Acquire an atomic cross-process/thread mutex lock for mutating Resolve bridge calls.

    Uses ``os.O_CREAT | os.O_EXCL | os.O_WRONLY`` for atomic acquisition, writes UTF-8 JSON
    owner metadata (PID, session label, UTC timestamp, unique token), recovers stale locks
    older than ``stale_seconds``, and removes the lock on exit only if still owned.
    """
    target = Path(lock_path) if lock_path is not None else get_session_lock_path(bridge_dir=bridge_dir)
    target.parent.mkdir(parents=True, exist_ok=True)
    target_key = str(target.resolve()) if target.exists() else str(target.absolute())
    held = _get_held_lock_set()

    # Re-entrant within the same thread (e.g. handle_tool_call -> send_bridge_request)
    if target_key in held:
        yield _read_session_lock_metadata(target) or {"lock_path": str(target), "reentrant": True}
        return

    timeout = max(0.0, float(timeout_sec))
    poll = max(0.005, float(poll_interval_sec))
    deadline = time.monotonic() + timeout
    token = uuid.uuid4().hex
    now_ts = time.time()
    payload: dict[str, Any] = {
        "pid": os.getpid(),
        "session_label": str(session_label or ""),
        "token": token,
        "created_ts": now_ts,
        "created_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now_ts)),
        "lock_path": str(target),
    }

    acquired = False
    while not acquired:
        try:
            fd = os.open(str(target), os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        except FileExistsError:
            if _is_session_lock_stale(target, stale_seconds):
                try:
                    target.unlink(missing_ok=True)
                    continue
                except OSError:
                    pass
            if time.monotonic() >= deadline:
                holder = _read_session_lock_metadata(target)
                raise TimeoutError(
                    f"Timed out after {timeout:.2f}s waiting for Resolve session lock "
                    f"({target}); holder_pid={holder.get('pid')} "
                    f"session_label={holder.get('session_label')!r}"
                )
            time.sleep(poll)
            continue
        try:
            data = json.dumps(payload, ensure_ascii=False, indent=2).encode("utf-8")
            os.write(fd, data)
        finally:
            os.close(fd)
        acquired = True

    held.add(target_key)
    try:
        yield payload
    finally:
        held.discard(target_key)
        _remove_owned_session_lock(target, token)


def _safe_lock_stem(name: str) -> str:
    cleaned = "".join(ch if (ch.isalnum() or ch in ("-", "_", ".")) else "_" for ch in str(name or "").strip())
    return cleaned.strip("._") or "timeline"


def get_timeline_lock_path(
    *,
    episode_dir: Path | str | None = None,
    timeline_name: str | None = None,
    bridge_dir: Path | None = None,
) -> Path:
    """Return the canonical lock file path for an episode directory or timeline name."""
    if episode_dir is not None and str(episode_dir).strip():
        return Path(episode_dir) / LOCK_FILENAME
    bdir = Path(bridge_dir) if bridge_dir is not None else get_bridge_dir()
    if timeline_name and str(timeline_name).strip():
        return bdir / "locks" / f"{_safe_lock_stem(timeline_name)}.lock"
    return bdir / LOCK_FILENAME


def _read_lock_file(lock_path: Path) -> dict[str, Any] | None:
    if not lock_path.is_file():
        return None
    try:
        raw = lock_path.read_text(encoding="utf-8").strip()
    except OSError:
        return {"locked": True, "raw": ""}
    if not raw:
        return {"locked": True, "raw": ""}
    try:
        parsed = json.loads(raw)
        if isinstance(parsed, dict):
            if parsed.get("locked") is False:
                return None
            return {"locked": True, **parsed}
    except json.JSONDecodeError:
        pass
    if raw.upper() in ("UNLOCKED", "FALSE", "0"):
        return None
    return {"locked": True, "raw": raw}


def check_timeline_lock(
    *,
    episode_dir: Path | str | None = None,
    timeline_name: str | None = None,
    bridge_dir: Path | None = None,
) -> dict[str, Any]:
    """Check whether a timeline or episode directory is locked via a LOCKED file."""
    candidates: list[Path] = []
    if episode_dir is not None and str(episode_dir).strip():
        ep_p = Path(episode_dir)
        candidates.append(ep_p / LOCK_FILENAME)
        if ep_p.name == "video" and ep_p.parent != ep_p:
            candidates.append(ep_p.parent / LOCK_FILENAME)
    if timeline_name and str(timeline_name).strip():
        candidates.append(
            get_timeline_lock_path(timeline_name=timeline_name, bridge_dir=bridge_dir)
        )
    for cand in candidates:
        info = _read_lock_file(cand)
        if info is not None:
            return {"locked": True, "lock_path": str(cand), "info": info}
    return {"locked": False, "lock_path": None, "info": None}


def lock_timeline(
    *,
    episode_dir: Path | str | None = None,
    timeline_name: str | None = None,
    reason: str = "",
    locked: bool = True,
    bridge_dir: Path | None = None,
) -> dict[str, Any]:
    """Create or remove a Resolve timeline lock file."""
    lock_path = get_timeline_lock_path(
        episode_dir=episode_dir,
        timeline_name=timeline_name,
        bridge_dir=bridge_dir,
    )
    if not locked:
        removed = False
        if lock_path.exists():
            lock_path.unlink(missing_ok=True)
            removed = True
        return {
            "ok": True,
            "locked": False,
            "removed": removed,
            "lock_path": str(lock_path),
        }
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "locked": True,
        "status": "LOCKED",
        "timeline": str(timeline_name or ""),
        "episode_dir": str(Path(episode_dir).resolve()) if episode_dir else "",
        "reason": str(reason or ""),
        "locked_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
    }
    lock_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    return {
        "ok": True,
        "locked": True,
        "lock_path": str(lock_path),
        "info": payload,
    }


def is_shared_asset_name(clip_name: str = "", current_path: str = "") -> tuple[bool, str]:
    """Return ``(True, matched_keyword)`` if clip name or file basename matches a shared asset keyword."""
    targets: list[str] = []
    if clip_name and str(clip_name).strip():
        targets.append(str(clip_name).strip().lower())
    if current_path and str(current_path).strip():
        targets.append(Path(str(current_path).strip()).name.lower())
    for tgt in targets:
        for kw in SHARED_ASSET_KEYWORDS:
            if kw in tgt:
                return True, kw
    return False, ""


def get_bridge_dir() -> Path:
    """Return the local file-IPC directory shared with the Lua bridge."""
    env_dir = os.environ.get("CITELINE_RESOLVE_BRIDGE_DIR", "").strip()
    if env_dir:
        return Path(env_dir)
    if os.name == "nt":
        base = os.environ.get("LOCALAPPDATA") or os.environ.get("TEMP") or "."
        return Path(base) / "citeline" / "resolve_bridge"
    base = os.environ.get("XDG_RUNTIME_DIR") or os.environ.get("TMPDIR") or "/tmp"
    return Path(base) / "citeline" / "resolve_bridge"


def get_default_lua_source_path() -> Path:
    return Path(__file__).resolve().parent / "resolve_bridge" / BRIDGE_SCRIPT_NAME


def get_default_resolve_utility_scripts_dir() -> Path:
    if os.name == "nt":
        appdata = os.environ.get("APPDATA") or str(Path.home() / "AppData" / "Roaming")
        return (
            Path(appdata)
            / "Blackmagic Design"
            / "DaVinci Resolve"
            / "Support"
            / "Fusion"
            / "Scripts"
            / "Utility"
        )
    if sys.platform == "darwin":
        return (
            Path.home()
            / "Library"
            / "Application Support"
            / "Blackmagic Design"
            / "DaVinci Resolve"
            / "Fusion"
            / "Scripts"
            / "Utility"
        )
    return (
        Path.home()
        / ".local"
        / "share"
        / "DaVinciResolve"
        / "Fusion"
        / "Scripts"
        / "Utility"
    )


def install_lua_bridge(target_dir: Path | None = None) -> dict[str, Any]:
    """Copy ``citeline_resolve_bridge.lua`` into Resolve's Utility Scripts dir."""
    src = get_default_lua_source_path()
    if not src.exists():
        raise FileNotFoundError(f"Lua bridge source not found: {src}")
    dst_dir = Path(target_dir) if target_dir is not None else get_default_resolve_utility_scripts_dir()
    dst_dir.mkdir(parents=True, exist_ok=True)
    dst = dst_dir / BRIDGE_SCRIPT_NAME
    shutil.copy2(src, dst)
    return {
        "ok": True,
        "source": str(src),
        "installed_to": str(dst),
        "bridge_dir": str(get_bridge_dir()),
        "activation_steps": (
            "在 DaVinci Resolve 18.6 中点击: 工作区 (Workspace) -> 脚本 (Scripts) "
            "-> Utility -> citeline_resolve_bridge"
        ),
    }


def read_heartbeat(bridge_dir: Path | None = None, max_age_sec: float = HEARTBEAT_MAX_AGE_SEC) -> dict[str, Any]:
    """Inspect heartbeat.json and report whether the Lua bridge is alive."""
    bdir = Path(bridge_dir) if bridge_dir is not None else get_bridge_dir()
    hb_path = bdir / "heartbeat.json"
    if not hb_path.exists():
        return {
            "online": False,
            "bridge_dir": str(bdir),
            "hint": (
                "未检测到运行中的达芬奇桥接脚本。请打开 DaVinci Resolve 18.6，点击 "
                "工作区 (Workspace) -> 脚本 (Scripts) -> Utility -> citeline_resolve_bridge 启动桥接。"
            ),
        }
    try:
        data = json.loads(hb_path.read_text(encoding="utf-8"))
    except Exception as exc:
        return {
            "online": False,
            "bridge_dir": str(bdir),
            "error": f"Failed to parse heartbeat.json: {exc}",
        }
    ts = float(data.get("ts", 0.0) or 0.0)
    age = max(0.0, time.time() - ts)
    if age > max_age_sec:
        return {
            "online": False,
            "bridge_dir": str(bdir),
            "heartbeat_age_sec": round(age, 2),
            "last_project": data.get("project"),
            "last_timeline": data.get("timeline"),
            "hint": (
                "达芬奇桥接心跳已超时，请在 DaVinci Resolve 中重新运行 "
                "工作区 (Workspace) -> 脚本 (Scripts) -> Utility -> citeline_resolve_bridge。"
            ),
        }
    return {
        "online": True,
        "bridge_dir": str(bdir),
        "heartbeat_age_sec": round(age, 2),
        "bridge_version": data.get("bridge_version"),
        "project": data.get("project"),
        "timeline": data.get("timeline"),
    }


def _send_bridge_request_unlocked(
    command: str,
    args: dict[str, Any] | None = None,
    *,
    bridge_dir: Path | None = None,
    timeout_sec: float = 20.0,
    poll_interval_sec: float = 0.1,
) -> dict[str, Any]:
    """Write a JSON request into ``requests/`` and await ``responses/<id>.json``."""
    bdir = Path(bridge_dir) if bridge_dir is not None else get_bridge_dir()
    req_dir = bdir / "requests"
    resp_dir = bdir / "responses"
    req_dir.mkdir(parents=True, exist_ok=True)
    resp_dir.mkdir(parents=True, exist_ok=True)

    req_id = f"{int(time.time() * 1000)}_{uuid.uuid4().hex[:8]}"
    payload = {
        "id": req_id,
        "command": command,
        "args": args or {},
    }
    req_tmp = req_dir / f"{req_id}.tmp"
    req_path = req_dir / f"{req_id}.json"
    resp_path = resp_dir / f"{req_id}.json"

    req_tmp.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    req_tmp.replace(req_path)

    deadline = time.monotonic() + timeout_sec
    while time.monotonic() < deadline:
        if resp_path.exists():
            try:
                raw = resp_path.read_text(encoding="utf-8")
                data = json.loads(raw)
            except Exception as exc:
                return {"ok": False, "error": f"Invalid bridge response JSON: {exc}"}
            finally:
                try:
                    resp_path.unlink(missing_ok=True)
                except OSError:
                    pass
            return data if isinstance(data, dict) else {"ok": False, "error": "Non-object response"}
        time.sleep(poll_interval_sec)

    # Clean up stale unconsumed request
    try:
        req_path.unlink(missing_ok=True)
    except OSError:
        pass
    return {
        "ok": False,
        "error": (
            f"Bridge request timed out after {timeout_sec:.1f}s (command={command}). "
            "请确认 DaVinci Resolve 已打开并运行了 Utility -> citeline_resolve_bridge。"
        ),
    }


def send_bridge_request(
    command: str,
    args: dict[str, Any] | None = None,
    *,
    bridge_dir: Path | None = None,
    timeout_sec: float = 20.0,
    poll_interval_sec: float = 0.1,
) -> dict[str, Any]:
    """Send a bridge IPC request, acquiring the session mutex lock for mutating commands."""
    if command in MUTATING_BRIDGE_COMMANDS:
        try:
            with acquire_resolve_session_lock(
                bridge_dir=bridge_dir,
                session_label=f"cmd:{command}",
                timeout_sec=max(1.0, min(float(timeout_sec), DEFAULT_SESSION_LOCK_TIMEOUT_SEC)),
            ):
                return _send_bridge_request_unlocked(
                    command,
                    args,
                    bridge_dir=bridge_dir,
                    timeout_sec=timeout_sec,
                    poll_interval_sec=poll_interval_sec,
                )
        except TimeoutError as exc:
            return {"ok": False, "error": str(exc), "lock_timeout": True}
    return _send_bridge_request_unlocked(
        command,
        args,
        bridge_dir=bridge_dir,
        timeout_sec=timeout_sec,
        poll_interval_sec=poll_interval_sec,
    )


TOOLS: list[dict[str, Any]] = [
    {
        "name": "resolve_status",
        "description": "Check whether the DaVinci Resolve 18.6 internal Lua bridge is online, plus the active project and timeline.",
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "resolve_list_projects",
        "description": "List DaVinci Resolve projects in the current database folder.",
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "resolve_open_or_create_project",
        "description": "Open an existing DaVinci Resolve project by name, or create it if it does not exist.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "project_name": {"type": "string", "description": "Project name in DaVinci Resolve."},
            },
            "required": ["project_name"],
        },
    },
    {
        "name": "resolve_import_otio",
        "description": "Import an .otio timeline (and optional .srt subtitle file into Media Pool) into the active Resolve project.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "otio_path": {"type": "string", "description": "Path to the .otio timeline file."},
                "timeline_name": {"type": "string", "description": "Optional timeline name override."},
                "srt_path": {"type": "string", "description": "Optional UTF-8 .srt path to import into Media Pool."},
                "episode_dir": {"type": "string", "description": "Optional episode directory used for LOCKED file check."},
                "force_unlock": {"type": "boolean", "default": False, "description": "Override LOCKED timeline lock file."},
                "import_source_clips": {"type": "boolean", "default": True},
            },
            "required": ["otio_path"],
        },
    },
    {
        "name": "resolve_import_citeline_episode",
        "description": "One-shot helper: auto-detect commentary (《引线观察》) or produce (《引线简报》) episode, export FCPXML 1.9 (default) or OTIO (commentary only), open/create the Resolve project, import into 6-Bin structure, and save the project.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "episode_dir": {"type": "string", "description": "Path to the episode directory (e.g. data/commentary/ep03_spring_autumn_break or data/studio_episodes/yinxian9)."},
                "pipeline": {"type": "string", "enum": ["auto", "commentary", "produce"], "default": "auto", "description": "Episode pipeline type (auto-detected from storyboard.json vs manifest.json)."},
                "project_name": {"type": "string", "description": "Optional Resolve project name (defaults to episode folder name)."},
                "timeline_name": {"type": "string", "description": "Optional versioned timeline name (defaults to <ep>_main_16x9_v01)."},
                "format": {"type": "string", "enum": ["fcpxml", "otio"], "default": "fcpxml", "description": "Interchange format (default: fcpxml with pixel-identical subtitles)."},
                "force_export": {"type": "boolean", "default": False, "description": "Re-export even if already present."},
                "force_unlock": {"type": "boolean", "default": False, "description": "Override LOCKED timeline lock file."},
            },
            "required": ["episode_dir"],
        },
    },
    {
        "name": "resolve_lock_timeline",
        "description": "Create or remove a Resolve timeline LOCKED file to guard against accidental overwrite imports or clip replacements.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "episode_dir": {"type": "string", "description": "Optional episode directory where resolve_timeline.lock lives."},
                "timeline_name": {"type": "string", "description": "Optional timeline name for bridge-local lock files."},
                "reason": {"type": "string", "description": "Optional human note explaining why the timeline is locked."},
                "locked": {"type": "boolean", "default": True, "description": "True to lock, False to unlock."},
            },
        },
    },
    {
        "name": "resolve_replace_clip",
        "description": "Hot-reload a timeline item's backing MediaPoolItem via ReplaceClip(new_path) without losing manual transitions, grades, or cuts.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "new_path": {"type": "string", "description": "Absolute path to the new immutable versioned media file."},
                "clip_name": {"type": "string", "description": "Exact TimelineItem name (e.g. sub_0042 or shot_02_web_mee_policy)."},
                "current_path": {"type": "string", "description": "Optional current file path fallback for matching."},
                "track_type": {"type": "string", "enum": ["video", "audio"], "default": "video"},
                "track_index": {"type": "integer", "description": "Optional 1-based track index."},
                "episode_dir": {"type": "string", "description": "Optional episode directory used for LOCKED file check."},
                "timeline_name": {"type": "string", "description": "Optional timeline name used for LOCKED file check."},
                "force_unlock": {"type": "boolean", "default": False, "description": "Override LOCKED timeline lock file."},
                "allow_shared_replace": {"type": "boolean", "default": False, "description": "Allow replacing shared assets (avatar/host/chapter_bar/bg or multi-use clips)."},
            },
            "required": ["new_path"],
        },
    },
    {
        "name": "resolve_get_timeline_info",
        "description": "Inspect the currently active DaVinci Resolve timeline (frame range and per-track clip counts).",
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "resolve_export_current_otio",
        "description": "Export the active Resolve timeline to .otio; if episode_dir is provided, also run import_otio_overrides to update overrides.json.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "out_path": {"type": "string", "description": "Destination .otio file path."},
                "episode_dir": {"type": "string", "description": "Optional episode directory to sync edited cuts back into overrides.json."},
            },
            "required": ["out_path"],
        },
    },
    {
        "name": "resolve_add_markers",
        "description": "Add one or more review markers to the currently active Resolve timeline.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "markers": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {
                            "frame": {"type": "integer"},
                            "sec": {"type": "number"},
                            "color": {"type": "string", "default": "Blue"},
                            "name": {"type": "string"},
                            "note": {"type": "string"},
                            "duration": {"type": "integer", "default": 1},
                        },
                    },
                },
                "fps": {"type": "number", "default": 30},
            },
            "required": ["markers"],
        },
    },
    {
        "name": "resolve_render_mp4",
        "description": "Queue (and optionally start) an H.264 MP4 render of the currently active Resolve timeline.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "target_dir": {"type": "string", "description": "Output directory for the rendered MP4."},
                "custom_name": {"type": "string", "description": "Optional output filename without extension."},
                "start_rendering": {"type": "boolean", "default": True},
            },
            "required": ["target_dir"],
        },
    },
    {
        "name": "resolve_save_project",
        "description": "Save the currently active DaVinci Resolve project.",
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "resolve_stop_bridge",
        "description": "Gracefully stop the running citeline_resolve_bridge.lua loop inside DaVinci Resolve.",
        "inputSchema": {"type": "object", "properties": {}},
    },
]


def handle_tool_call(
    name: str,
    arguments: dict[str, Any] | None,
    *,
    bridge_dir: Path | None = None,
    timeout_sec: float = 20.0,
) -> dict[str, Any]:
    """Execute one MCP tool call and return a JSON-serializable result dict."""
    if name in MUTATING_BRIDGE_TOOLS:
        try:
            with acquire_resolve_session_lock(
                bridge_dir=bridge_dir,
                session_label=f"tool:{name}",
                timeout_sec=max(1.0, min(float(timeout_sec), DEFAULT_SESSION_LOCK_TIMEOUT_SEC)),
            ):
                return _handle_tool_call_unlocked(
                    name,
                    arguments,
                    bridge_dir=bridge_dir,
                    timeout_sec=timeout_sec,
                )
        except TimeoutError as exc:
            return {"ok": False, "error": str(exc), "lock_timeout": True}
    return _handle_tool_call_unlocked(
        name,
        arguments,
        bridge_dir=bridge_dir,
        timeout_sec=timeout_sec,
    )


def _handle_tool_call_unlocked(
    name: str,
    arguments: dict[str, Any] | None,
    *,
    bridge_dir: Path | None = None,
    timeout_sec: float = 20.0,
) -> dict[str, Any]:
    args = arguments or {}

    if name == "resolve_status":
        hb = read_heartbeat(bridge_dir=bridge_dir)
        if not hb.get("online"):
            return {"ok": False, **hb}
        ping = send_bridge_request("status", {}, bridge_dir=bridge_dir, timeout_sec=min(timeout_sec, 5.0))
        return {**hb, **ping}

    if name == "resolve_list_projects":
        return send_bridge_request("list_projects", {}, bridge_dir=bridge_dir, timeout_sec=timeout_sec)

    if name == "resolve_open_or_create_project":
        project_name = str(args.get("project_name", "")).strip()
        if not project_name:
            return {"ok": False, "error": "project_name is required"}
        return send_bridge_request(
            "open_or_create_project",
            {"project_name": project_name},
            bridge_dir=bridge_dir,
            timeout_sec=timeout_sec,
        )

    if name == "resolve_lock_timeline":
        return lock_timeline(
            episode_dir=args.get("episode_dir"),
            timeline_name=args.get("timeline_name"),
            reason=str(args.get("reason") or ""),
            locked=bool(args.get("locked", True)),
            bridge_dir=bridge_dir,
        )

    if name == "resolve_import_otio":
        otio_path = str(args.get("otio_path", "")).strip()
        if not otio_path:
            return {"ok": False, "error": "otio_path is required"}
        resolved_otio = str(Path(otio_path).resolve())
        if not Path(resolved_otio).exists():
            return {"ok": False, "error": f"OTIO file not found: {resolved_otio}"}
        force_unlock = bool(args.get("force_unlock", False))
        otio_p_obj = Path(resolved_otio)
        lock_ep = args.get("episode_dir") or (otio_p_obj.parent.parent if otio_p_obj.parent.name == "otio" else otio_p_obj.parent)
        lock_state = check_timeline_lock(
            episode_dir=lock_ep,
            timeline_name=args.get("timeline_name"),
            bridge_dir=bridge_dir,
        )
        if lock_state["locked"] and not force_unlock:
            return {
                "ok": False,
                "blocked": True,
                "locked": True,
                "lock": lock_state,
                "error": (
                    f"Timeline is LOCKED ({lock_state['lock_path']}). "
                    "Refusing overwrite import; pass force_unlock=True to override."
                ),
            }
        req_args: dict[str, Any] = {
            "otio_path": resolved_otio,
            "import_source_clips": bool(args.get("import_source_clips", True)),
        }
        if args.get("timeline_name"):
            req_args["timeline_name"] = str(args["timeline_name"])
        if args.get("srt_path"):
            req_args["srt_path"] = str(Path(str(args["srt_path"])).resolve())
        return send_bridge_request("import_otio", req_args, bridge_dir=bridge_dir, timeout_sec=timeout_sec)

    if name == "resolve_import_citeline_episode":
        ep_dir_raw = str(args.get("episode_dir", "")).strip()
        if not ep_dir_raw:
            return {"ok": False, "error": "episode_dir is required"}
        ep_dir = Path(ep_dir_raw).resolve()
        if not ep_dir.exists():
            return {"ok": False, "error": f"Episode directory not found: {ep_dir}"}
        fmt = str(args.get("format") or "fcpxml").strip().lower()
        if fmt not in ("fcpxml", "otio"):
            return {"ok": False, "error": f"Unsupported format: {fmt} (expected fcpxml or otio)"}

        pipeline_req = str(args.get("pipeline") or "auto").strip().lower()
        if pipeline_req not in ("auto", "commentary", "produce"):
            return {"ok": False, "error": f"Unsupported pipeline: {pipeline_req} (expected auto, commentary, or produce)"}

        if pipeline_req == "auto":
            if (ep_dir / "storyboard.json").is_file():
                pipeline = "commentary"
            elif (ep_dir / "manifest.json").is_file() or (ep_dir / "video" / "manifest.json").is_file():
                pipeline = "produce"
            else:
                pipeline = "commentary"
        else:
            pipeline = pipeline_req

        force_export = bool(args.get("force_export", False))
        force_unlock = bool(args.get("force_unlock", False))
        ep_stem = ep_dir.parent.name if (pipeline == "produce" and ep_dir.name == "video" and ep_dir.parent.name) else ep_dir.name
        tl_name = str(args.get("timeline_name") or f"{ep_stem}_main_16x9_v01").strip()

        lock_state = check_timeline_lock(
            episode_dir=ep_dir,
            timeline_name=tl_name,
            bridge_dir=bridge_dir,
        )
        if lock_state["locked"] and not force_unlock:
            return {
                "ok": False,
                "blocked": True,
                "locked": True,
                "lock": lock_state,
                "error": (
                    f"Timeline '{tl_name}' is LOCKED ({lock_state['lock_path']}). "
                    "Refusing overwrite import; pass force_unlock=True to override."
                ),
            }

        export_info: dict[str, Any] | None = None
        if pipeline == "produce":
            if fmt != "fcpxml":
                return {"ok": False, "error": "produce episodes currently support format='fcpxml' only"}
            from citeline.produce.fcpxml_bridge import export_produce_fcpxml, resolve_produce_video_dir

            try:
                video_dir = resolve_produce_video_dir(ep_dir)
            except FileNotFoundError as exc:
                return {"ok": False, "error": str(exc)}
            otio_dir = video_dir / "otio"
            timeline_file = otio_dir / f"{ep_stem}.fcpxml"
            srt_path = otio_dir / f"{ep_stem}.srt"
            if force_export or not timeline_file.exists():
                export_info = export_produce_fcpxml(episode_dir=ep_dir, out_dir=otio_dir)
                timeline_file = Path(str(export_info["fcpxml_path"])).resolve()
                srt_path = Path(str(export_info["srt_path"])).resolve()
            import_srt = ""
        else:
            otio_dir = ep_dir / "otio"
            if fmt == "fcpxml":
                timeline_file = otio_dir / f"{ep_dir.name}.fcpxml"
                srt_path = otio_dir / f"{ep_dir.name}.srt"
                if force_export or not timeline_file.exists():
                    from citeline.commentary.fcpxml_bridge import export_commentary_fcpxml

                    export_info = export_commentary_fcpxml(episode_dir=ep_dir, out_dir=otio_dir)
                    timeline_file = Path(str(export_info["fcpxml_path"])).resolve()
                    srt_path = Path(str(export_info["srt_path"])).resolve()
                import_srt = ""
            else:
                timeline_file = otio_dir / f"{ep_dir.name}.otio"
                srt_path = otio_dir / f"{ep_dir.name}.srt"
                if force_export or not timeline_file.exists():
                    from citeline.commentary.otio_bridge import export_commentary_otio

                    export_info = export_commentary_otio(episode_dir=ep_dir, out_dir=otio_dir)
                    timeline_file = Path(str(export_info["otio_path"])).resolve()
                    srt_path = Path(str(export_info["srt_path"])).resolve()
                import_srt = str(srt_path) if srt_path.exists() else ""

        proj_name = str(args.get("project_name") or ep_stem).strip()
        proj_res = send_bridge_request(
            "open_or_create_project",
            {"project_name": proj_name},
            bridge_dir=bridge_dir,
            timeout_sec=timeout_sec,
        )
        if not proj_res.get("ok"):
            return {"ok": False, "step": "open_or_create_project", "detail": proj_res}

        imp_res = send_bridge_request(
            "import_otio",
            {
                "otio_path": str(timeline_file),
                "timeline_name": tl_name,
                "srt_path": import_srt,
                "import_source_clips": True,
                "organize_bins": True,
            },
            bridge_dir=bridge_dir,
            timeout_sec=timeout_sec,
        )
        if not imp_res.get("ok"):
            return {"ok": False, "step": "import_otio", "detail": imp_res, "project": proj_res}

        save_res = send_bridge_request("save_project", {}, bridge_dir=bridge_dir, timeout_sec=timeout_sec)
        return {
            "ok": True,
            "pipeline": pipeline,
            "format": fmt,
            "project": proj_res,
            "import": imp_res,
            "save": save_res,
            "exported": export_info is not None,
            "timeline_file": str(timeline_file),
            "otio_path": str(timeline_file) if fmt == "otio" else None,
            "fcpxml_path": str(timeline_file) if fmt == "fcpxml" else None,
            "srt_path": str(srt_path) if srt_path.exists() else None,
        }

    if name == "resolve_replace_clip":
        new_path_raw = str(args.get("new_path", "")).strip()
        if not new_path_raw:
            return {"ok": False, "error": "new_path is required"}
        new_path = Path(new_path_raw).resolve()
        if not new_path.is_file():
            return {"ok": False, "error": f"Replacement file not found: {new_path}"}
        clip_name = str(args.get("clip_name") or "").strip()
        current_path = str(args.get("current_path") or "").strip()
        if not clip_name and not current_path:
            return {"ok": False, "error": "Either clip_name or current_path is required"}
        force_unlock = bool(args.get("force_unlock", False))
        lock_state = check_timeline_lock(
            episode_dir=args.get("episode_dir"),
            timeline_name=args.get("timeline_name"),
            bridge_dir=bridge_dir,
        )
        if lock_state["locked"] and not force_unlock:
            return {
                "ok": False,
                "blocked": True,
                "locked": True,
                "lock": lock_state,
                "error": (
                    f"Timeline is LOCKED ({lock_state['lock_path']}). "
                    "Refusing replace_clip; pass force_unlock=True to override."
                ),
            }
        allow_shared_replace = bool(args.get("allow_shared_replace", False))
        is_shared, matched_kw = is_shared_asset_name(clip_name, current_path)
        if is_shared and not allow_shared_replace:
            return {
                "ok": False,
                "blocked": True,
                "shared_asset": True,
                "matched_keyword": matched_kw,
                "clip_name": clip_name,
                "error": (
                    f"检测到共享资产关键词 '{matched_kw}'，默认拒绝直接 replace_clip。"
                    "请另存独立素材后替换，或显式传 allow_shared_replace=True。"
                ),
            }
        req_args: dict[str, Any] = {
            "new_path": str(new_path),
            "clip_name": clip_name,
            "current_path": current_path,
            "track_type": str(args.get("track_type") or "video"),
            "allow_shared_replace": allow_shared_replace,
        }
        if args.get("track_index") is not None:
            req_args["track_index"] = int(args["track_index"])
        return send_bridge_request("replace_clip", req_args, bridge_dir=bridge_dir, timeout_sec=timeout_sec)

    if name == "resolve_get_timeline_info":
        return send_bridge_request("get_timeline_info", {}, bridge_dir=bridge_dir, timeout_sec=timeout_sec)

    if name == "resolve_export_current_otio":
        out_path_raw = str(args.get("out_path", "")).strip()
        if not out_path_raw:
            return {"ok": False, "error": "out_path is required"}
        out_path = Path(out_path_raw).resolve()
        out_path.parent.mkdir(parents=True, exist_ok=True)
        exp_res = send_bridge_request(
            "export_current_otio",
            {"out_path": str(out_path)},
            bridge_dir=bridge_dir,
            timeout_sec=timeout_sec,
        )
        if not exp_res.get("ok"):
            return exp_res
        if args.get("episode_dir"):
            from citeline.commentary.otio_bridge import import_otio_overrides

            ep_dir = Path(str(args["episode_dir"])).resolve()
            ov_path = ep_dir / "overrides.json"
            base_ov = ov_path if ov_path.exists() else None
            ov_res = import_otio_overrides(
                otio_path=out_path,
                episode_dir=ep_dir,
                out_overrides_path=ov_path,
                base_overrides_path=base_ov,
            )
            return {"ok": True, "export": exp_res, "overrides": ov_res}
        return exp_res

    if name == "resolve_add_markers":
        markers = args.get("markers") or []
        if not isinstance(markers, list) or not markers:
            return {"ok": False, "error": "markers must be a non-empty list"}
        return send_bridge_request(
            "add_markers",
            {"markers": markers, "fps": float(args.get("fps", 30.0))},
            bridge_dir=bridge_dir,
            timeout_sec=timeout_sec,
        )

    if name == "resolve_render_mp4":
        target_dir_raw = str(args.get("target_dir", "")).strip()
        if not target_dir_raw:
            return {"ok": False, "error": "target_dir is required"}
        target_dir = str(Path(target_dir_raw).resolve())
        Path(target_dir).mkdir(parents=True, exist_ok=True)
        req_args = {
            "target_dir": target_dir,
            "start_rendering": bool(args.get("start_rendering", True)),
        }
        if args.get("custom_name"):
            req_args["custom_name"] = str(args["custom_name"])
        return send_bridge_request(
            "render_mp4",
            req_args,
            bridge_dir=bridge_dir,
            timeout_sec=timeout_sec,
        )

    if name == "resolve_save_project":
        return send_bridge_request("save_project", {}, bridge_dir=bridge_dir, timeout_sec=timeout_sec)

    if name == "resolve_stop_bridge":
        bdir = Path(bridge_dir) if bridge_dir is not None else get_bridge_dir()
        res = send_bridge_request("stop_bridge", {}, bridge_dir=bdir, timeout_sec=min(timeout_sec, 5.0))
        if not res.get("ok"):
            bdir.mkdir(parents=True, exist_ok=True)
            (bdir / "stop.flag").write_text("stop", encoding="utf-8")
            return {"ok": True, "via": "stop_flag"}
        return res

    return {"ok": False, "error": f"Unknown tool: {name}"}


def handle_rpc_message(
    msg: dict[str, Any],
    *,
    bridge_dir: Path | None = None,
    timeout_sec: float = 20.0,
) -> dict[str, Any] | None:
    """Process one JSON-RPC 2.0 message; return response dict or None for notifications."""
    method = msg.get("method")
    msg_id = msg.get("id")
    params = msg.get("params") or {}

    if method == "notifications/initialized":
        return None
    if method == "initialize":
        return {
            "jsonrpc": "2.0",
            "id": msg_id,
            "result": {
                "protocolVersion": MCP_PROTOCOL_VERSION,
                "capabilities": {"tools": {}},
                "serverInfo": {"name": SERVER_NAME, "version": SERVER_VERSION},
            },
        }
    if method == "ping":
        return {"jsonrpc": "2.0", "id": msg_id, "result": {}}
    if method == "tools/list":
        return {"jsonrpc": "2.0", "id": msg_id, "result": {"tools": TOOLS}}
    if method == "tools/call":
        tool_name = str(params.get("name", ""))
        tool_args = params.get("arguments") or {}
        result = handle_tool_call(tool_name, tool_args, bridge_dir=bridge_dir, timeout_sec=timeout_sec)
        is_error = not bool(result.get("ok", True))
        return {
            "jsonrpc": "2.0",
            "id": msg_id,
            "result": {
                "content": [{"type": "text", "text": json.dumps(result, ensure_ascii=False, indent=2)}],
                "isError": is_error,
            },
        }
    if msg_id is None:
        return None
    return {
        "jsonrpc": "2.0",
        "id": msg_id,
        "error": {"code": -32601, "message": f"Method not found: {method}"},
    }


def serve_stdio() -> int:
    """Run MCP JSON-RPC 2.0 server over stdin/stdout (newline-delimited JSON)."""
    stdin = sys.stdin.buffer
    stdout = sys.stdout.buffer
    while True:
        raw_line = stdin.readline()
        if not raw_line:
            break
        line = raw_line.decode("utf-8", errors="replace").strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except json.JSONDecodeError as exc:
            err_resp = {
                "jsonrpc": "2.0",
                "id": None,
                "error": {"code": -32700, "message": f"Parse error: {exc}"},
            }
            stdout.write((json.dumps(err_resp, ensure_ascii=False) + "\n").encode("utf-8"))
            stdout.flush()
            continue
        resp = handle_rpc_message(msg)
        if resp is not None:
            stdout.write((json.dumps(resp, ensure_ascii=False) + "\n").encode("utf-8"))
            stdout.flush()
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Citeline DaVinci Resolve 18.6 Free MCP Server")
    parser.add_argument("--install-bridge", action="store_true", help="Install Lua bridge into Resolve Utility Scripts dir.")
    parser.add_argument("--bridge-status", action="store_true", help="Print bridge heartbeat status as JSON.")
    args = parser.parse_args(argv)

    if args.install_bridge:
        print(json.dumps(install_lua_bridge(), ensure_ascii=False, indent=2))
        return 0
    if args.bridge_status:
        print(json.dumps(read_heartbeat(), ensure_ascii=False, indent=2))
        return 0
    return serve_stdio()


if __name__ == "__main__":
    raise SystemExit(main())
