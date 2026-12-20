"""Lightweight preflight & auto-start helpers for local Docker collect services and Ollama."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Optional
from urllib.parse import urlparse

import httpx

_SERVICE_CONTAINERS: dict[str, str] = {
    "dailyhot": "citeline-dailyhot",
    "rsshub": "citeline-rsshub",
    "wewe_rss": "citeline-wewe-rss",
}


def _is_loopback_url(url: str) -> bool:
    host = (urlparse(url).hostname or "").lower()
    return host in ("localhost", "127.0.0.1", "::1")


def _default_probe(url: str, *, timeout_s: float = 1.5) -> bool:
    try:
        with httpx.Client(timeout=timeout_s, trust_env=not _is_loopback_url(url)) as client:
            resp = client.get(url)
            return resp.status_code < 500
    except Exception:
        return False


def _default_popen_detached(cmd: list[str]) -> Any:
    kwargs: dict[str, Any] = {
        "stdout": subprocess.DEVNULL,
        "stderr": subprocess.DEVNULL,
    }
    if os.name == "nt":
        flags = getattr(subprocess, "DETACHED_PROCESS", 0x00000008) | getattr(
            subprocess, "CREATE_NEW_PROCESS_GROUP", 0x00000200
        )
        kwargs["creationflags"] = flags
    else:
        kwargs["start_new_session"] = True
    return subprocess.Popen(cmd, **kwargs)


@dataclass
class ServicePreflightResult:
    """Outcome of probing & optionally auto-starting local Docker collect services."""

    ready: list[str] = field(default_factory=list)
    started: list[str] = field(default_factory=list)
    still_down: list[str] = field(default_factory=list)
    hints: list[str] = field(default_factory=list)

    @property
    def all_ready(self) -> bool:
        return len(self.still_down) == 0


@dataclass
class LLMPreflightResult:
    """Outcome of probing & optionally auto-starting local Ollama server."""

    ready: bool
    started: bool = False
    endpoint: str = ""
    hint: str = ""


def _needed_services(cfg: Any, adapters: Optional[list[Any]]) -> dict[str, str]:
    all_local = {
        "dailyhot": cfg.dailyhot_url,
        "rsshub": cfg.rsshub_url,
        "wewe_rss": cfg.wewerss_url,
    }
    if not adapters:
        return {k: v for k, v in all_local.items() if _is_loopback_url(v)}

    needed: dict[str, str] = {}
    for ad in adapters:
        cls_name = type(ad).__name__.lower()
        base_url = str(getattr(ad, "base_url", "") or "")
        if "dailyhot" in cls_name:
            url = base_url or cfg.dailyhot_url
            if _is_loopback_url(url):
                needed["dailyhot"] = url
        elif "rsshub" in cls_name:
            url = base_url or cfg.rsshub_url
            if _is_loopback_url(url):
                needed["rsshub"] = url
        elif "wewe" in cls_name:
            url = base_url or cfg.wewerss_url
            if _is_loopback_url(url):
                needed["wewe_rss"] = url
    return needed


def _find_docker_desktop_exe() -> Optional[str]:
    """Locate Docker Desktop executable on Windows/macOS (overridable via CITELINE_DOCKER_DESKTOP_EXE)."""
    env_exe = os.getenv("CITELINE_DOCKER_DESKTOP_EXE", "").strip()
    if env_exe:
        return env_exe if Path(env_exe).exists() else None
    if os.name == "nt":
        candidates = [
            Path(os.getenv("ProgramFiles", r"C:\Program Files")) / "Docker" / "Docker" / "Docker Desktop.exe",
            Path(r"C:\Program Files\Docker\Docker\Docker Desktop.exe"),
            Path(os.getenv("LOCALAPPDATA", "")) / "Docker" / "Docker Desktop.exe",
        ]
        for cand in candidates:
            if cand.is_file():
                return str(cand)
    elif sys.platform == "darwin":
        if Path("/Applications/Docker.app").exists():
            return "/Applications/Docker.app"
    return None


def _is_docker_daemon_down_error(err_msg: str) -> bool:
    low = (err_msg or "").lower()
    markers = (
        "dockerdesktoplinuxengine",
        "npipe://",
        "failed to connect to the docker",
        "cannot connect to the docker daemon",
        "error during connect",
        "the system cannot find the file specified",
        "daemon is not running",
        "is the docker daemon running",
    )
    return any(m in low for m in markers)


def _ensure_docker_daemon_ready(
    docker_bin: str,
    *,
    run_fn: Callable[..., Any],
    popen_fn: Callable[[list[str]], Any],
    docker_desktop_exe: Optional[str] = None,
    wait_timeout_s: float = 60.0,
) -> bool:
    """Launch Docker Desktop when the local daemon is stopped and wait until `docker info` succeeds."""
    exe = _find_docker_desktop_exe() if docker_desktop_exe is None else docker_desktop_exe
    if not exe:
        return False
    cmd = ["open", "-a", exe] if (sys.platform == "darwin" and exe.endswith(".app")) else [exe]
    try:
        popen_fn(cmd)
    except Exception:
        return False

    print("[citeline] 检测到 Docker Engine 未运行，正在自动拉起 Docker Desktop...", file=sys.stderr)
    deadline = time.monotonic() + max(2.0, wait_timeout_s)
    while time.monotonic() < deadline:
        try:
            chk = run_fn(
                [docker_bin, "info"],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=8,
            )
            if getattr(chk, "returncode", 1) == 0:
                print("[citeline] Docker Desktop 已就绪。", file=sys.stderr)
                return True
        except Exception:
            pass
        time.sleep(2.0)
    return False


def ensure_collect_services(
    cfg: Any,
    *,
    adapters: Optional[list[Any]] = None,
    auto_start: bool = True,
    wait_timeout_s: float = 25.0,
    daemon_wait_timeout_s: float = 90.0,
    probe_fn: Callable[[str], bool] = _default_probe,
    run_fn: Callable[..., Any] = subprocess.run,
    popen_fn: Callable[[list[str]], Any] = _default_popen_detached,
    which_fn: Callable[[str], Optional[str]] = shutil.which,
    docker_desktop_exe: Optional[str] = None,
) -> ServicePreflightResult:
    """Probe needed local collect services and auto-start Docker Desktop & stopped containers if needed."""
    needed = _needed_services(cfg, adapters)
    res = ServicePreflightResult()
    down: dict[str, str] = {}

    for name, url in needed.items():
        probe_url = url.rstrip("/") + "/"
        if probe_fn(probe_url):
            res.ready.append(name)
        else:
            down[name] = probe_url

    if not down:
        return res

    if not auto_start:
        res.still_down = sorted(down.keys())
        containers = " ".join(_SERVICE_CONTAINERS[k] for k in res.still_down if k in _SERVICE_CONTAINERS)
        res.hints.append(f"本地采集服务未运行，请先执行: docker start {containers}")
        return res

    docker_bin = which_fn("docker")
    if not docker_bin:
        res.still_down = sorted(down.keys())
        res.hints.append("未找到 docker 命令，请先安装或启动 Docker Desktop。")
        return res

    containers = [_SERVICE_CONTAINERS[k] for k in down if k in _SERVICE_CONTAINERS]
    try:
        proc = run_fn(
            [docker_bin, "start", *containers],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=20,
        )
    except Exception as exc:  # noqa: BLE001
        res.still_down = sorted(down.keys())
        res.hints.append(f"调用 docker start 失败 ({exc})，请确认 Docker Desktop 已启动。")
        return res

    if getattr(proc, "returncode", 1) != 0:
        err_msg = (getattr(proc, "stderr", "") or getattr(proc, "stdout", "") or "").strip()
        if _is_docker_daemon_down_error(err_msg) and _ensure_docker_daemon_ready(
            docker_bin,
            run_fn=run_fn,
            popen_fn=popen_fn,
            docker_desktop_exe=docker_desktop_exe,
            wait_timeout_s=daemon_wait_timeout_s,
        ):
            try:
                proc = run_fn(
                    [docker_bin, "start", *containers],
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    timeout=20,
                )
            except Exception as exc:  # noqa: BLE001
                res.still_down = sorted(down.keys())
                res.hints.append(f"Docker Desktop 启动后调用 docker start 仍失败 ({exc})。")
                return res

    if getattr(proc, "returncode", 1) != 0:
        err_msg = (getattr(proc, "stderr", "") or getattr(proc, "stdout", "") or "").strip()
        res.still_down = sorted(down.keys())
        compose_hint = (
            "docker compose -f docker-compose.example.yml up -d"
            if Path("docker-compose.example.yml").is_file()
            else f"docker start {' '.join(containers)}"
        )
        res.hints.append(
            f"Docker 拉起容器失败（请确认 Docker Desktop 已启动或容器已创建）：{err_msg[:140]}；一键恢复：{compose_hint}"
        )
        return res

    deadline = time.monotonic() + max(1.0, wait_timeout_s)
    remaining = dict(down)
    while remaining and time.monotonic() < deadline:
        for name in list(remaining.keys()):
            if probe_fn(remaining[name]):
                res.ready.append(name)
                res.started.append(name)
                remaining.pop(name)
        if remaining:
            time.sleep(0.5)

    res.still_down = sorted(remaining.keys())
    if res.started:
        print(f"[citeline] 已自动拉起本地采集容器: {', '.join(res.started)}", file=sys.stderr)
    if res.still_down:
        res.hints.append(
            f"以下采集服务启动后仍未就绪: {', '.join(res.still_down)}，请检查 `docker logs`。"
        )
    return res


def _ollama_tags_url(base_url: str) -> str:
    parsed = urlparse(base_url)
    scheme = parsed.scheme or "http"
    netloc = parsed.netloc or "localhost:11434"
    return f"{scheme}://{netloc}/api/tags"


def _is_ollama_local_url(base_url: str) -> bool:
    parsed = urlparse(base_url)
    return _is_loopback_url(base_url) and (parsed.port == 11434)


def ensure_local_llm(
    cfg: Any,
    *,
    auto_start: bool = True,
    wait_timeout_s: float = 15.0,
    probe_fn: Callable[[str], bool] = _default_probe,
    popen_fn: Callable[[list[str]], Any] = _default_popen_detached,
    which_fn: Callable[[str], Optional[str]] = shutil.which,
) -> LLMPreflightResult:
    """Probe local OpenAI-compatible LLM (e.g. Atomic Engine /v1/models or Ollama /api/tags).

    Only auto-starts `ollama serve` when explicitly configured on Ollama port 11434 so non-Ollama
    local engines (such as Atomic Engine on 127.0.0.1:8080) never suffer VRAM contention.
    """
    base_url = str(getattr(cfg, "llm_base_url", "") or "").strip()
    if not base_url:
        return LLMPreflightResult(ready=False, endpoint="", hint="未配置 CITELINE_LLM_BASE_URL。")

    if not _is_loopback_url(base_url):
        return LLMPreflightResult(ready=True, endpoint=base_url)

    # Generic local OpenAI-compatible engine (e.g. Atomic Engine on :8080/v1): probe /models and NEVER spawn Ollama
    if not _is_ollama_local_url(base_url):
        models_url = base_url.rstrip("/") + "/models"
        if probe_fn(models_url):
            return LLMPreflightResult(ready=True, endpoint=base_url)
        start_hint = str(getattr(cfg, "llm_start_hint", "") or "").strip()
        hint_msg = (
            f"本地 OpenAI 兼容模型服务未启动 ({models_url})，请先运行启动脚本：{start_hint}"
            if start_hint
            else f"本地 OpenAI 兼容模型服务未启动 ({models_url})，请先启动本地推理引擎。"
        )
        return LLMPreflightResult(ready=False, endpoint=base_url, hint=hint_msg)

    tags_url = _ollama_tags_url(base_url)
    if probe_fn(tags_url):
        return LLMPreflightResult(ready=True, endpoint=base_url)

    if not auto_start:
        return LLMPreflightResult(
            ready=False,
            endpoint=base_url,
            hint="本地 Ollama 未启动，请先在终端执行 `ollama serve` 或打开 Ollama 应用。",
        )

    ollama_bin = which_fn("ollama")
    if not ollama_bin:
        return LLMPreflightResult(
            ready=False,
            endpoint=base_url,
            hint="未找到 ollama 命令，请先安装或从开始菜单启动 Ollama。",
        )

    try:
        popen_fn([ollama_bin, "serve"])
    except Exception as exc:  # noqa: BLE001
        return LLMPreflightResult(
            ready=False,
            endpoint=base_url,
            hint=f"自动拉起 Ollama 失败 ({exc})，请手动执行 `ollama serve`。",
        )

    deadline = time.monotonic() + max(1.0, wait_timeout_s)
    while time.monotonic() < deadline:
        if probe_fn(tags_url):
            print(f"[citeline] 已自动拉起本地 Ollama ({base_url})", file=sys.stderr)
            return LLMPreflightResult(ready=True, started=True, endpoint=base_url)
        time.sleep(0.5)

    return LLMPreflightResult(
        ready=False,
        endpoint=base_url,
        hint="已尝试启动 `ollama serve` 但超时未响应，请检查本机 Ollama 应用状态。",
    )


def probe_ytdlp(
    *,
    which_fn: Callable[[str], Optional[str]] = shutil.which,
    find_spec_fn: Optional[Callable[[str], Any]] = None,
) -> dict[str, Any]:
    """Optional dependency probe for yt-dlp (CLI executable or project venv Python module)."""
    import importlib.util

    finder = find_spec_fn or importlib.util.find_spec
    exe = which_fn("yt-dlp")
    if exe:
        return {"available": True, "mode": "cli", "path": exe, "hint": ""}
    if finder("yt_dlp") is not None:
        return {"available": True, "mode": "module", "path": sys.executable, "hint": ""}
    return {
        "available": False,
        "mode": None,
        "path": None,
        "hint": "可选视频采集依赖未安装（不影响图文流程）；如需启用 yt-dlp 字幕/音轨采集，请在项目虚拟环境中运行 `pip install yt-dlp`。",
    }


def probe_agent_reach(
    *,
    which_fn: Callable[[str], Optional[str]] = shutil.which,
    find_spec_fn: Optional[Callable[[str], Any]] = None,
) -> dict[str, Any]:
    """Optional dependency probe for agent-reach==1.6.1 (CLI or project venv module)."""
    import importlib.util

    finder = find_spec_fn or importlib.util.find_spec
    exe = which_fn("agent-reach")
    if exe:
        return {"available": True, "mode": "cli", "path": exe, "hint": ""}
    if finder("agent_reach") is not None:
        return {"available": True, "mode": "module", "path": sys.executable, "hint": ""}
    return {
        "available": False,
        "mode": None,
        "path": None,
        "hint": "可选跨平台按需读取依赖未安装（不影响常规流程）；如需启用，请在项目虚拟环境中运行 `pip install agent-reach==1.6.1`（或 `pip install -e .[reach]`）。",
    }
