"""FastAPI backend for Citeline Studio (local all-in-one production workbench)."""

from __future__ import annotations

import html as _html
import json
import os
import re as _re
import shlex
import shutil
import sys
import threading
import time
import webbrowser
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import httpx
from fastapi import FastAPI, File, HTTPException, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from citeline.config import CitelineConfig
from citeline.investigate.llm import list_openai_models
from citeline.runtime_deps import probe_agent_reach, probe_ytdlp
from citeline.schema.models import ActorLevel, UnifiedItem
from citeline.storage.archive import ArchiveStore
from citeline.studio.jobs import JobBusyError, JobManager
from citeline.studio.workspaces import (
    TRACK_SPECS,
    EpisodeWorkspaceManager,
    audit_episode_quality,
    discover_local_profiles,
    ensure_safe_subpath,
    inspect_vo_lines,
    parse_shortlist_markdown,
    validate_filename,
)

_STATIC_DIR = Path(__file__).with_name("static")
_PNG_MAGIC = b"\x89PNG\r\n\x1a\n"


class CreateEpisodeRequest(BaseModel):
    episode_id: str = Field(..., min_length=2, max_length=48)
    title: str = Field(default="")
    track: str = Field(default="reference")
    sources_yaml: str | None = None
    data_dir: str | None = None


class UpdateEpisodeRequest(BaseModel):
    title: str | None = None
    track: str | None = None
    profile: str | None = None
    sources_yaml: str | None = None
    data_dir: str | None = None
    selected_topics: list[dict[str, Any]] | None = None
    extensions: dict[str, Any] | None = None


class ShortlistRequest(BaseModel):
    collect: bool = True
    llm_judge: bool = False
    synthesize: bool = False
    top_k: int = 18
    model: str = ""
    extra_args: str = ""


class ConfirmTopicsRequest(BaseModel):
    topics: list[dict[str, Any]] = Field(default_factory=list)
    note: str = Field(default="")


class SynthExportRequest(BaseModel):
    reuse_existing: bool = True
    model: str = ""


class SynthImportRequest(BaseModel):
    proposals_json: str = Field(..., min_length=2)


class TopicInput(BaseModel):
    title: str = Field(..., min_length=1)
    keyword: str = ""
    urls: list[str] = Field(default_factory=list)


class InvestigateRequest(BaseModel):
    topics: list[TopicInput] = Field(..., min_length=1)
    topic_indices: list[int] | None = None
    web_supplement: bool = False
    max_items: int = 5
    model: str = ""
    extra_args: str = ""


class ReachIngestRequest(BaseModel):
    url: str = Field(..., min_length=8)
    topic_index: int | None = None
    create_new_topic: bool = False
    auto_reinvestigate: bool = True
    model: str = ""
    max_items: int = 5


class ProduceRequest(BaseModel):
    stage: str = Field(default="review")  # script | review | all
    cover: bool = True
    prefer_snapshot: bool = False
    polish_llm: bool = True
    allow_archive_topic: bool = False
    allow_ugc_sources: bool = False
    max_claims: int | None = None
    profile: str = ""
    use_host_avatar: bool = True
    voice: str = ""
    cover_line1: str = ""
    cover_line2: str = ""
    model: str = ""
    extra_args: str = ""


class ScriptSaveRequest(BaseModel):
    text: str


class RerenderRequest(BaseModel):
    fps: int = 30


def _probe_http_ok(url: str, timeout: float = 1.2) -> bool:
    if not url:
        return False
    parsed = urlparse(url)
    is_local = (parsed.hostname or "").lower() in ("localhost", "127.0.0.1", "::1")
    try:
        with httpx.Client(trust_env=not is_local, timeout=timeout) as client:
            resp = client.get(url)
            return resp.status_code < 500
    except Exception:
        return False


def _monitor_url_from_base(base_url: str) -> str:
    clean = (base_url or "").strip().rstrip("/")
    if clean.endswith("/v1"):
        return clean[:-3] + "/"
    return clean + "/" if clean else ""


def _resolve_smart_model(tier: str, available_models: list[str]) -> str:
    """Pick the best matching local model ID by tier ('fast' | 'balanced' | 'precision') without hardcoding exact names."""
    if not available_models:
        return ""
    patterns = {
        "fast": ("iq2", "q2", "mini", "flash"),
        "balanced": ("iq3", "q3", "iq2"),
        "precision": ("q4", "iq4", "q5", "iq3"),
    }.get(tier, ("iq3",))
    for pat in patterns:
        for mid in available_models:
            if pat in mid.lower():
                return mid
    return available_models[0]


def _build_llm_env(model: str, cfg: CitelineConfig, *, smart_tier: str = "balanced") -> dict[str, str]:
    clean_model = (model or "").strip()
    # Cloud endpoint route: "cloud:<model_id>" (uses local .env cloud credentials, never exposed to browser)
    if clean_model.startswith("cloud:"):
        cloud_mid = clean_model.split(":", 1)[1].strip()
        if not cfg.cloud_llm_base_url or not cfg.cloud_llm_api_key or not cloud_mid:
            raise ValueError("云端 LLM 尚未在本地 .env 配置完整")
        return {
            "CITELINE_LLM_BASE_URL": cfg.cloud_llm_base_url,
            "CITELINE_LLM_API_KEY": cfg.cloud_llm_api_key,
            "CITELINE_LLM_MODEL": cloud_mid,
            "CITELINE_LLM_TIMEOUT_SEC": "120",
            "CITELINE_LLM_REASONING_EFFORT": "",
        }

    env: dict[str, str] = {
        "CITELINE_LLM_TIMEOUT_SEC": str(max(240, int(cfg.llm_timeout_sec))),
    }
    if clean_model == "smart":
        try:
            avail = list_openai_models(cfg.llm_base_url, api_key=cfg.llm_api_key, timeout_sec=1.8)
            clean_model = _resolve_smart_model(smart_tier, avail)
        except Exception:
            clean_model = ""
    if clean_model:
        env["CITELINE_LLM_MODEL"] = clean_model
        # Leave reasoning_effort unset so Atomic Engine V2 per-model JSON defaults apply (iq2=none, iq3=low, q4=high)
        env["CITELINE_LLM_REASONING_EFFORT"] = ""
    return env


def _parse_extra_args(raw: str) -> list[str]:
    text = (raw or "").strip()
    if not text:
        return []
    return shlex.split(text)


_MIN_INGEST_CHARS = 80


def _extract_html_title(raw_bytes: bytes, *, content_type: str | None = None) -> str:
    encoding = "utf-8"
    if content_type and "charset=" in content_type.lower():
        encoding = content_type.lower().split("charset=", 1)[1].split(";")[0].strip()
    else:
        head = raw_bytes[:1024].decode("ascii", errors="ignore").lower()
        if "gbk" in head or "gb2312" in head or "gb18030" in head:
            encoding = "gb18030"
    try:
        html_text = raw_bytes.decode(encoding)
    except Exception:
        html_text = raw_bytes.decode("utf-8", errors="replace")

    for pat in (r"<title[^>]*>(.*?)</title>", r"<h1[^>]*>(.*?)</h1>"):
        m = _re.search(pat, html_text, flags=_re.S | _re.I)
        if m:
            cleaned = _html.unescape(_re.sub(r"<[^>]+>", " ", m.group(1)))
            cleaned = _re.sub(r"\s+", " ", cleaned).strip()
            if cleaned:
                return cleaned[:160]
    return ""


def _fetch_url_for_ingest(url: str) -> UnifiedItem:
    """Synchronously fetch a single external URL into a UnifiedItem (AgentReach first, HTTP fallback)."""
    from citeline.collect.agent_reach_adapter import AgentReachAdapter, resolve_agent_reach_command
    from citeline.investigate.web_retriever import extract_clean_text, infer_actor_level

    reach_err: str = ""
    if resolve_agent_reach_command() is not None:
        try:
            items = AgentReachAdapter(timeout_s=25.0).read_url(url)
            if items:
                best = max(items, key=lambda it: len((it.raw_text or "").strip()))
                if len((best.raw_text or "").strip()) >= _MIN_INGEST_CHARS:
                    return best
                reach_err = f"AgentReach 返回正文仅 {len((best.raw_text or '').strip())} 字"
        except Exception as exc:
            reach_err = str(exc)

    headers = {
        "User-Agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
        ),
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
    }
    try:
        with httpx.Client(follow_redirects=True, timeout=15.0, headers=headers) as client:
            resp = client.get(url)
            resp.raise_for_status()
            ct = resp.headers.get("content-type")
            raw_bytes = resp.content
    except Exception as exc:
        suffix = f"（AgentReach: {reach_err}）" if reach_err else ""
        raise RuntimeError(f"直连抓取失败：{exc}{suffix}") from exc

    body = extract_clean_text(raw_bytes, content_type=ct).strip()
    title = _extract_html_title(raw_bytes, content_type=ct)
    channel, actor_level = infer_actor_level(url)
    host = (urlparse(url).hostname or "").lower()
    if host.startswith("www."):
        host = host[4:]
    now = datetime.now(timezone.utc)
    return UnifiedItem.create(
        channel=channel,
        actor_level=actor_level,
        source_name=host or "web",
        published_at=now,
        collected_at=now,
        url=url,
        title=title or None,
        raw_text=body,
    )


def _build_investigate_command(
    *,
    episode_id: str,
    topic_idx_zero_based: int,
    title: str,
    keyword: str,
    urls: list[str],
    mode: str,
    max_items: int,
    archive_dir: Path,
    briefs_dir: Path,
    web_supplement: bool = False,
    extra_args: list[str] | None = None,
) -> list[str]:
    idx = topic_idx_zero_based + 1
    topic_id = f"{episode_id}-{idx:02d}"
    brief_out = briefs_dir / f"t{idx:02d}_brief.json"
    md_out = briefs_dir / f"t{idx:02d}_brief.md"
    cmd = [
        sys.executable,
        "-m",
        "citeline",
        "investigate",
        "--topic-id",
        topic_id,
        "--title",
        title.strip(),
        "--mode",
        mode,
        "--max-items",
        str(max(1, min(15, max_items))),
        "--data-dir",
        str(archive_dir),
        "--brief-out",
        str(brief_out),
        "--markdown-out",
        str(md_out),
    ]
    if keyword.strip():
        cmd.extend(["--keyword", keyword.strip()])
    for u in (urls or [])[:6]:
        if u and u.strip():
            cmd.extend(["--source-url", u.strip()])
    if web_supplement:
        cmd.append("--web-supplement")
    if extra_args:
        cmd.extend(extra_args)
    return cmd


def _apply_vo_overrides(script: Any, vo_path: Path) -> Any:
    """Overlay saved vo_lines.txt edits onto an in-memory VideoScript copy for live re-evaluation."""
    if not vo_path.is_file():
        return script
    entries: list[tuple[str, str]] = []
    for raw in vo_path.read_text(encoding="utf-8", errors="replace").splitlines():
        s = raw.strip()
        if not s or s.startswith("#"):
            continue
        if "||" in s:
            disp, spk = s.split("||", 1)
            entries.append((disp.strip(), spk.strip()))
        else:
            entries.append((s, s))
    if not entries:
        return script

    grouped: dict[int, list[Any]] = {}
    for ln in script.lines:
        if ln.tts_group is not None:
            grouped.setdefault(int(ln.tts_group), []).append(ln)
    if not grouped or len(grouped) != len(entries):
        return script

    updated = script.model_copy(deep=True)
    new_lines = []
    for g_idx in sorted(grouped.keys()):
        grp_lines = [ln for ln in updated.lines if ln.tts_group == g_idx]
        disp, spk = entries[g_idx]
        orig_disp = "，".join(x.display_text.rstrip("，。；！？") for x in grp_lines) + "。"
        if disp == orig_disp:
            new_lines.extend(grp_lines)
        elif len(grp_lines) == 1:
            grp_lines[0].display_text = disp
            grp_lines[0].spoken_text = spk
            new_lines.append(grp_lines[0])
        else:
            lead = grp_lines[0].model_copy(deep=True)
            lead.display_text = disp
            lead.spoken_text = spk
            new_lines.append(lead)
    updated.lines = new_lines
    return updated


def _compute_script_eval(
    paths: dict[str, Path],
    briefs_meta: list[dict[str, Any]] | None = None,
) -> dict[str, Any] | None:
    """Safely evaluate video/script.json against briefs/*.json; returns None on missing or partial files."""
    try:
        script_path = paths["video_dir"] / "script.json"
        if not script_path.is_file():
            return None

        brief_paths: list[Path] = []
        if briefs_meta:
            for item in briefs_meta:
                p = Path(str(item.get("path") or ""))
                if p.is_file():
                    brief_paths.append(p)
        else:
            briefs_dir = paths["briefs_dir"]
            if briefs_dir.is_dir():
                brief_paths = sorted(
                    p
                    for p in briefs_dir.glob("*.json")
                    if p.name not in ("episode.json", "manifest.json", "script.json", "timeline.json")
                    and not p.name.endswith(".approved.json")
                )
        if not brief_paths:
            return None

        from citeline.produce.script_eval import evaluate_episode_script
        from citeline.produce.scriptwriter import VideoScript
        from citeline.schema.models import InvestigationBrief

        script = VideoScript.model_validate_json(script_path.read_text(encoding="utf-8"))
        vo_path = paths["video_dir"] / "vo_lines.txt"
        try:
            script = _apply_vo_overrides(script, vo_path)
        except Exception:
            pass

        briefs: list[InvestigationBrief] = []
        for bp in brief_paths:
            try:
                briefs.append(InvestigationBrief.model_validate_json(bp.read_text(encoding="utf-8")))
            except Exception:
                continue
        if not briefs:
            return None

        report = evaluate_episode_script(script, briefs)
        return report.model_dump()
    except Exception:
        return None


def create_studio_app(
    cfg: CitelineConfig | None = None,
    *,
    repo_root: Path | None = None,
    data_root: Path | None = None,
) -> FastAPI:
    """Create the FastAPI application for Citeline Studio."""
    config = cfg or CitelineConfig.from_env()
    root = Path(repo_root or Path.cwd()).resolve()
    d_root = Path(data_root) if data_root else (config.data_dir if config.data_dir.is_absolute() else root / config.data_dir)
    d_root = d_root.resolve()

    jobs = JobManager(jobs_dir=d_root / "_studio_jobs", cwd=root)
    workspaces = EpisodeWorkspaceManager(repo_root=root, data_root=d_root)

    app = FastAPI(
        title="Citeline Studio",
        description="Local all-in-one production workbench for Citeline",
        version="0.1.0",
    )
    app.state.cfg = config
    app.state.repo_root = root
    app.state.jobs = jobs
    app.state.workspaces = workspaces

    if _STATIC_DIR.is_dir():
        app.mount("/static", StaticFiles(directory=str(_STATIC_DIR)), name="static")

    @app.get("/", response_class=HTMLResponse)
    def index() -> HTMLResponse:
        html_path = _STATIC_DIR / "index.html"
        if not html_path.is_file():
            raise HTTPException(status_code=500, detail="Studio frontend assets not found")
        return HTMLResponse(html_path.read_text(encoding="utf-8"))

    _shortlist_stage1_cache: dict[tuple[str, str, float, int], tuple[list[dict[str, Any]], int]] = {}
    _tool_probe_cache: dict[str, dict[str, Any]] = {}
    _service_probe_cache: dict[str, Any] = {"ts": 0.0, "dailyhot": False, "rsshub": False}

    @app.get("/api/status")
    def get_status() -> dict[str, Any]:
        show_local_llm = os.getenv("CITELINE_STUDIO_SHOW_LOCAL_LLM", "").strip().lower() in ("1", "true", "yes")
        models: list[str] = []
        llm_ready = False
        llm_error = ""
        if show_local_llm and config.llm_base_url:
            try:
                models = list_openai_models(
                    config.llm_base_url,
                    api_key=config.llm_api_key,
                    timeout_sec=0.8,
                )
                llm_ready = True
            except Exception as exc:
                llm_error = str(exc)

        now_mono = time.monotonic()
        if (now_mono - float(_service_probe_cache["ts"])) > 20.0:
            _service_probe_cache["dailyhot"] = _probe_http_ok(config.dailyhot_url, timeout=0.35)
            _service_probe_cache["rsshub"] = _probe_http_ok(config.rsshub_url, timeout=0.35)
            _service_probe_cache["ts"] = now_mono
        dailyhot_ok = bool(_service_probe_cache["dailyhot"])
        rsshub_ok = bool(_service_probe_cache["rsshub"])
        active = jobs.get_active_job()
        if "ytdlp" not in _tool_probe_cache:
            _tool_probe_cache["ytdlp"] = probe_ytdlp()
        if "reach" not in _tool_probe_cache:
            _tool_probe_cache["reach"] = probe_agent_reach()
        ytdlp = _tool_probe_cache["ytdlp"]
        reach = _tool_probe_cache["reach"]
        profiles_dir = config.profiles_dir if config.profiles_dir.is_absolute() else (root / config.profiles_dir)
        local_brand = discover_local_profiles(profiles_dir)

        return {
            "llm": {
                "ready": llm_ready,
                "base_url": config.llm_base_url,
                "monitor_url": _monitor_url_from_base(config.llm_base_url),
                "configured_model": config.llm_model,
                "models": models,
                "start_hint": config.llm_start_hint,
                "error": llm_error,
            },
            "cloud_llm": {
                "configured": bool(config.cloud_llm_base_url and config.cloud_llm_api_key and config.cloud_llm_models),
                "label": config.cloud_llm_label,
                "models": list(config.cloud_llm_models),
            },
            "show_local_llm": show_local_llm,
            "branding": local_brand,
            "services": {
                "dailyhot": {"url": config.dailyhot_url, "ready": dailyhot_ok},
                "rsshub": {"url": config.rsshub_url, "ready": rsshub_ok},
            },
            "tools": {
                "ffmpeg": bool(shutil.which("ffmpeg")),
                "ytdlp": ytdlp.get("available", False),
                "agent_reach": reach.get("available", False),
            },
            "active_job": active.to_dict() if active else None,
            "track_specs": _studio_track_specs(),
            "reference_pick_prompt": _WEB_AI_REFERENCE_PICK_PROMPT,
        }

    @app.post("/api/services/up")
    def start_services() -> dict[str, Any]:
        try:
            rec = jobs.start_job(
                kind="up",
                title="拉起本地采集容器与环境检测",
                commands=[[sys.executable, "-m", "citeline", "up"]],
            )
            return rec.to_dict()
        except JobBusyError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc

    @app.get("/api/jobs")
    def list_jobs(limit: int = 30) -> dict[str, Any]:
        active = jobs.get_active_job()
        return {
            "active_job": active.to_dict() if active else None,
            "jobs": jobs.list_jobs(limit=limit),
        }

    @app.get("/api/jobs/{job_id}")
    def get_job(job_id: str) -> dict[str, Any]:
        rec = jobs.get_job(job_id)
        if rec is None:
            raise HTTPException(status_code=404, detail="Job not found")
        return {**rec.to_dict(), "log_tail": jobs.read_log_lines(job_id, tail=200)}

    @app.post("/api/jobs/{job_id}/cancel")
    def cancel_job(job_id: str) -> dict[str, Any]:
        ok = jobs.cancel_job(job_id)
        if not ok:
            raise HTTPException(status_code=404, detail="Job not active or not found")
        return {"cancelled": True, "job_id": job_id}

    @app.get("/api/jobs/{job_id}/error-bundle")
    def get_error_bundle(job_id: str) -> dict[str, Any]:
        bundle = jobs.build_error_bundle(job_id)
        if not bundle:
            raise HTTPException(status_code=404, detail="Job not found")
        return {"job_id": job_id, "bundle": bundle}

    @app.get("/api/jobs/{job_id}/stream")
    def stream_job(job_id: str) -> StreamingResponse:
        rec = jobs.get_job(job_id)
        if rec is None:
            raise HTTPException(status_code=404, detail="Job not found")

        def event_gen():
            for line in jobs.stream_lines(job_id):
                if line == "":
                    yield ": keepalive\n\n"
                else:
                    payload = json.dumps({"line": line}, ensure_ascii=False)
                    yield f"data: {payload}\n\n"
            final = jobs.get_job(job_id)
            done_payload = json.dumps(final.to_dict() if final else {"job_id": job_id, "status": "unknown"}, ensure_ascii=False)
            yield f"event: done\ndata: {done_payload}\n\n"

        return StreamingResponse(
            event_gen(),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    @app.get("/api/episodes")
    def list_episodes() -> dict[str, Any]:
        return {"episodes": workspaces.list_episodes(), "track_specs": _studio_track_specs()}

    @app.post("/api/episodes")
    def create_episode(req: CreateEpisodeRequest) -> dict[str, Any]:
        try:
            return workspaces.create_episode(
                episode_id=req.episode_id,
                title=req.title,
                track=req.track,
                sources_yaml=req.sources_yaml,
                data_dir=req.data_dir,
            )
        except FileExistsError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.get("/api/episodes/{episode_id}")
    def get_episode(episode_id: str) -> dict[str, Any]:
        try:
            detail = workspaces.get_episode_detail(episode_id)
            paths = workspaces.get_paths(episode_id)
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        profiles_dir = config.profiles_dir if config.profiles_dir.is_absolute() else (root / config.profiles_dir)
        local_brand = discover_local_profiles(profiles_dir)
        detail["branding"] = local_brand
        track_key = str((detail.get("meta") or {}).get("track") or "reference")
        detail["track_spec"] = _studio_track_specs().get(track_key, detail.get("track_spec") or {})
        detail["quality_warnings"] = audit_episode_quality(
            detail, has_host_avatar=bool(local_brand.get("host_avatar"))
        )
        detail["script_eval"] = _compute_script_eval(paths, detail.get("briefs"))
        return detail

    @app.patch("/api/episodes/{episode_id}")
    def patch_episode(episode_id: str, req: UpdateEpisodeRequest) -> dict[str, Any]:
        try:
            return workspaces.update_meta(episode_id, req.model_dump(exclude_none=True))
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.get("/api/episodes/{episode_id}/selected-topics")
    def get_selected_topics(episode_id: str) -> dict[str, Any]:
        try:
            detail = workspaces.get_episode_detail(episode_id)
            paths = workspaces.get_paths(episode_id)
        except (FileNotFoundError, ValueError) as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        out_path = paths["ep_dir"] / "selected_topics.json"
        if not out_path.is_file():
            meta_topics = (detail.get("meta") or {}).get("selected_topics") or []
            return {
                "exists": False,
                "path": str(out_path),
                "count": len(meta_topics),
                "topics": meta_topics,
                "note": "",
                "confirmed_at": "",
                "handoff_command": "",
            }
        try:
            payload = json.loads(out_path.read_text(encoding="utf-8"))
        except Exception as exc:
            raise HTTPException(status_code=500, detail=f"读取 selected_topics.json 失败：{exc}") from exc
        topics = payload.get("topics") or []
        return {
            "exists": True,
            "path": str(out_path),
            "count": len(topics),
            "topics": topics,
            "note": str(payload.get("note") or ""),
            "confirmed_at": str(payload.get("confirmed_at") or ""),
            "handoff_command": str(payload.get("handoff_command") or f"{episode_id} 选好了，共 {len(topics)} 条"),
        }

    @app.post("/api/episodes/{episode_id}/confirm-topics")
    def confirm_selected_topics(episode_id: str, req: ConfirmTopicsRequest) -> dict[str, Any]:
        if episode_id in {"yinxian7", "ep01_consumption_tax"}:
            raise HTTPException(status_code=403, detail=f"{episode_id} 为只读验效样本，禁止写入。")
        try:
            detail = workspaces.get_episode_detail(episode_id)
            paths = workspaces.get_paths(episode_id)
        except (FileNotFoundError, ValueError) as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

        cleaned: list[dict[str, Any]] = []
        for idx, item in enumerate(req.topics, start=1):
            if not isinstance(item, dict):
                continue
            title = str(item.get("title") or "").strip()
            if not title:
                continue
            entry = {
                "order": idx,
                "title": title,
                "keyword": str(item.get("keyword") or "").strip(),
                "urls": [str(u).strip() for u in (item.get("urls") or []) if str(u).strip()],
                "sources": [str(s).strip() for s in (item.get("sources") or []) if str(s).strip()],
                "topic_bucket": str(item.get("topic_bucket") or "").strip(),
                "score": item.get("score"),
                "note": str(item.get("note") or "").strip(),
                "summary": str(item.get("summary") or "").strip(),
                "compliance_warning": str(item.get("compliance_warning") or "").strip(),
                "history_match": item.get("history_match"),
            }
            cleaned.append(entry)

        if not cleaned:
            raise HTTPException(status_code=400, detail="请至少勾选 1 条选题后再保存。")

        from datetime import datetime, timezone

        confirmed_at = datetime.now(timezone.utc).isoformat()
        meta = detail.get("meta") or {}
        handoff_command = f"{episode_id} 选好了，共 {len(cleaned)} 条"
        payload = {
            "episode_id": episode_id,
            "title": str(meta.get("title") or episode_id),
            "track": str(meta.get("track") or "reference"),
            "archive_dir": str(paths["archive_dir"]),
            "confirmed_at": confirmed_at,
            "count": len(cleaned),
            "note": req.note.strip(),
            "handoff_command": handoff_command,
            "topics": cleaned,
        }
        out_path = paths["ep_dir"] / "selected_topics.json"
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

        workspaces.update_meta(episode_id, {"selected_topics": cleaned})
        return {
            "saved": True,
            "path": str(out_path),
            "count": len(cleaned),
            "confirmed_at": confirmed_at,
            "handoff_command": handoff_command,
            "episode_id": episode_id,
        }

    @app.get("/api/episodes/{episode_id}/shortlist")
    def get_shortlist(episode_id: str) -> dict[str, Any]:
        try:
            detail = workspaces.get_episode_detail(episode_id)
            paths = workspaces.get_paths(episode_id)
        except (FileNotFoundError, ValueError) as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        sp = detail.get("shortlist_path") or ""
        meta = detail.get("meta") or {}
        track = meta.get("track") or "reference"

        hist_idx = None
        try:
            from citeline.investigate.continuity import ChannelHistoryIndex

            hist_idx = ChannelHistoryIndex.from_episodes_root(
                workspaces.studio_root,
                exclude_episode_id=episode_id,
                produced_only=True,
            )
        except Exception:
            hist_idx = None

        exists = bool(sp and Path(sp).is_file())
        md = Path(sp).read_text(encoding="utf-8", errors="replace") if exists else ""
        parsed = parse_shortlist_markdown(md) if exists else {"proposals": [], "candidates": []}
        try:
            from citeline.investigate.funnel import detect_platform_compliance_warnings

            for cand in parsed["candidates"]:
                title = cand.get("title", "")
                m = hist_idx.match_topic(title) if hist_idx else None
                cand["history_match"] = m.to_dict() if m else None
                if not cand.get("compliance_warning"):
                    cw = detect_platform_compliance_warnings(title, cand.get("summary", ""))
                    cand["compliance_warning"] = "；".join(cw) if cw else ""
            parsed["candidates"].sort(
                key=lambda c: 1 if (c.get("history_match") and c["history_match"].get("relation") == "duplicate_recent") else 0
            )
        except Exception:
            pass

        # Tier 2: Stage-1 clustered events not already in Tier 1 (zero LLM cost)
        stage1_extra: list[dict[str, Any]] = []
        raw_recent_count = 0
        archive_dir = Path(paths["archive_dir"])
        if archive_dir.is_dir():
            try:
                from datetime import timedelta

                from citeline.investigate.funnel import build_event_shortlist
                from citeline.storage.archive import ArchiveStore
                from citeline.studio.workspaces import _guess_keyword

                arch = ArchiveStore(archive_dir)
                all_items = arch.list_all()
                if all_items:
                    anchor_ts = max(it.published_at for it in all_items)
                    days_cut = 45 if track == "deep_dive" else 3
                    cutoff = anchor_ts - timedelta(days=days_cut)
                    recent_items = [it for it in all_items if it.published_at >= cutoff]
                    raw_recent_count = len(recent_items)

                    shortlist_mtime = Path(sp).stat().st_mtime if exists else 0.0
                    cache_key = (str(archive_dir), str(track), shortlist_mtime, len(all_items))
                    cached = _shortlist_stage1_cache.get(cache_key)
                    if cached is not None:
                        stage1_extra, raw_recent_count = cached
                    else:
                        tier1_titles = {str(c.get("title") or "").strip() for c in parsed["candidates"]}
                        # Cap live UI clustering preview so 1000+ archived items never stall page load
                        preview_items = sorted(recent_items, key=lambda x: x.published_at, reverse=True)[:300]
                        s1_cands = build_event_shortlist(
                            preview_items,
                            store=arch,
                            track=track,  # type: ignore[arg-type]
                            top_k=80,
                            history_index=hist_idx,
                        )
                        for sc in s1_cands:
                            if sc.title.strip() in tier1_titles:
                                continue
                            stage1_extra.append(
                                {
                                    "id": sc.event_id,
                                    "title": sc.title,
                                    "score": sc.score,
                                    "keyword": _guess_keyword(sc.title),
                                    "format": "深度专题" if sc.recommended_format == "deep_dive" else "简报快讯",
                                    "topic_bucket": sc.topic_bucket or "",
                                    "source_status": (
                                        f"{'含免费权威源' if sc.has_free_authoritative else '需补一手免费源'}"
                                        f"（{sc.item_count} 条 / {len(sc.distinct_sources)} 源）"
                                    ),
                                    "sources": sc.distinct_sources[:6],
                                    "editor_angle": sc.editor_angle or "",
                                    "editor_note": sc.editor_note or "",
                                    "compliance_warning": "；".join(sc.compliance_warnings) if sc.compliance_warnings else "",
                                    "silence_gap": "；".join(sc.silence_gaps) if sc.silence_gaps else "",
                                    "links": [
                                        {
                                            "source": lk.get("source_name", ""),
                                            "date": lk.get("published_at", ""),
                                            "title": lk.get("title", ""),
                                            "url": lk.get("url", ""),
                                        }
                                        for lk in sc.sample_links[:3]
                                    ],
                                    "summary": ((sc.items[0].raw_text or "")[:220] if sc.items else ""),
                                    "history_match": sc.history_match,
                                }
                            )
                        _shortlist_stage1_cache.clear()
                        _shortlist_stage1_cache[cache_key] = (stage1_extra, raw_recent_count)
            except Exception:
                pass

        return {
            "exists": exists,
            "path": sp if exists else "",
            "markdown": md,
            "proposals": parsed["proposals"],
            "candidates": parsed["candidates"],
            "stage1_candidates": stage1_extra,
            "raw_recent_count": raw_recent_count,
            "reference_pick_prompt": _WEB_AI_REFERENCE_PICK_PROMPT,
        }

    @app.get("/api/episodes/{episode_id}/raw-items")
    def get_raw_items(
        episode_id: str,
        days: int = 3,
        q: str = "",
        source: str = "",
        limit: int = 60,
        offset: int = 0,
    ) -> dict[str, Any]:
        try:
            detail = workspaces.get_episode_detail(episode_id)
            paths = workspaces.get_paths(episode_id)
        except (FileNotFoundError, ValueError) as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

        archive_dir = Path(paths["archive_dir"])
        if not archive_dir.is_dir():
            return {"total": 0, "items": [], "available_sources": [], "has_more": False}

        import re as _re
        from datetime import timedelta

        from citeline.investigate.continuity import ChannelHistoryIndex
        from citeline.investigate.funnel import _headline_for_item, detect_platform_compliance_warnings
        from citeline.storage.archive import ArchiveStore
        from citeline.studio.workspaces import _guess_keyword

        arch = ArchiveStore(archive_dir)
        all_items = arch.list_all()
        if not all_items:
            return {"total": 0, "items": [], "available_sources": [], "has_more": False}

        anchor_ts = max(it.published_at for it in all_items)
        eff_days = max(1, min(60, days))
        cutoff = anchor_ts - timedelta(days=eff_days)

        # Deduplicate by URL and filter by time window
        dedup: dict[str, Any] = {}
        for it in all_items:
            if it.published_at < cutoff:
                continue
            key = (it.url or "").split("#", 1)[0].strip().rstrip("/").lower() or it.item_id
            prev = dedup.get(key)
            if prev is None or (len(it.raw_text or ""), it.published_at) > (len(prev.raw_text or ""), prev.published_at):
                dedup[key] = it

        recent = sorted(dedup.values(), key=lambda x: x.published_at, reverse=True)
        clean_src = lambda s: _re.sub(r"^(RSSHub-|DailyHot-)", "", s or "").strip()
        avail_sources = sorted({clean_src(it.source_name) for it in recent if clean_src(it.source_name)})

        q_norm = q.strip().lower()
        src_norm = source.strip()
        filtered = []
        for it in recent:
            cs = clean_src(it.source_name)
            if src_norm and cs != src_norm:
                continue
            if q_norm:
                hay = f"{it.title or ''} {it.raw_text or ''} {cs}".lower()
                if q_norm not in hay:
                    continue
            filtered.append(it)

        total = len(filtered)
        eff_limit = max(1, min(200, limit))
        eff_offset = max(0, offset)
        page = filtered[eff_offset : eff_offset + eff_limit]

        try:
            hist_idx = ChannelHistoryIndex.from_episodes_root(
                workspaces.studio_root,
                exclude_episode_id=episode_id,
                produced_only=True,
            )
        except Exception:
            hist_idx = None

        cards: list[dict[str, Any]] = []
        for it in page:
            title = _headline_for_item(it)
            cs = clean_src(it.source_name)
            pub_date = it.published_at.strftime("%Y-%m-%d")
            body_clean = (it.raw_text or "").replace("\n", " ").strip()
            cw = detect_platform_compliance_warnings(title, body_clean)
            hm = hist_idx.match_topic(title) if hist_idx else None
            cards.append(
                {
                    "id": it.item_id[:10],
                    "title": title,
                    "score": None,
                    "keyword": _guess_keyword(title),
                    "format": "原始入库",
                    "topic_bucket": pub_date,
                    "source_status": f"{len(body_clean)} 字",
                    "sources": [cs] if cs else [],
                    "editor_angle": "",
                    "editor_note": "",
                    "compliance_warning": "；".join(cw) if cw else "",
                    "silence_gap": "",
                    "links": [
                        {
                            "source": cs or it.source_name,
                            "date": pub_date,
                            "title": title,
                            "url": it.url,
                        }
                    ],
                    "summary": body_clean[:200],
                    "history_match": hm.to_dict() if hm else None,
                }
            )

        return {
            "total": total,
            "items": cards,
            "available_sources": avail_sources,
            "has_more": (eff_offset + len(page)) < total,
        }

    @app.post("/api/episodes/{episode_id}/shortlist")
    def run_shortlist(episode_id: str, req: ShortlistRequest) -> dict[str, Any]:
        try:
            detail = workspaces.get_episode_detail(episode_id)
            paths = workspaces.get_paths(episode_id)
        except (FileNotFoundError, ValueError) as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

        meta = detail["meta"]
        track = meta.get("track") or "reference"
        cmd = [
            sys.executable,
            "-m",
            "citeline",
            "shortlist",
            "--data-dir",
            str(paths["archive_dir"]),
            "--track",
            track,
            "--top-k",
            str(max(1, min(30, req.top_k))),
            "--history-root",
            str(workspaces.studio_root),
            "--exclude-episode",
            episode_id,
        ]
        if req.collect and meta.get("sources_yaml"):
            cmd.extend(["--sources", str(meta["sources_yaml"])])
        if req.llm_judge:
            cmd.append("--llm-judge")
        if req.synthesize and track == "deep_dive":
            cmd.append("--synthesize")
        cmd.extend(_parse_extra_args(req.extra_args))

        smart_tier = "precision" if (req.synthesize and track == "deep_dive") else "fast"
        try:
            rec = jobs.start_job(
                kind="shortlist",
                title=f"选品雷达（{TRACK_SPECS.get(track, {}).get('label', track)}）",
                commands=[cmd],
                episode_id=episode_id,
                env_overrides=_build_llm_env(req.model, config, smart_tier=smart_tier),
            )
            return rec.to_dict()
        except JobBusyError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc

    @app.post("/api/episodes/{episode_id}/synth-export")
    def export_synth_pack(episode_id: str, req: SynthExportRequest) -> dict[str, Any]:
        try:
            paths = workspaces.get_paths(episode_id)
        except (FileNotFoundError, ValueError) as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

        pack_path = paths["archive_dir"] / "synth_pack.json"
        if req.reuse_existing and pack_path.is_file():
            raw = pack_path.read_text(encoding="utf-8", errors="replace")
            return {
                "ready": True,
                "path": str(pack_path),
                "pack_json": raw,
                "prompt": _WEB_AI_SYNTH_PROMPT,
            }

        cmd = [
            sys.executable,
            "-m",
            "citeline",
            "shortlist",
            "--data-dir",
            str(paths["archive_dir"]),
            "--track",
            "deep_dive",
            "--llm-judge",
            "--export-synth-pack",
            str(pack_path),
        ]
        try:
            rec = jobs.start_job(
                kind="synth_export",
                title="导出 Stage 3 候选包（供网页版 AI）",
                commands=[cmd],
                episode_id=episode_id,
                env_overrides=_build_llm_env(req.model, config),
            )
            return {"ready": False, "job": rec.to_dict(), "path": str(pack_path), "prompt": _WEB_AI_SYNTH_PROMPT}
        except JobBusyError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc

    @app.post("/api/episodes/{episode_id}/synth-import")
    def import_synth_proposals(episode_id: str, req: SynthImportRequest) -> dict[str, Any]:
        try:
            paths = workspaces.get_paths(episode_id)
        except (FileNotFoundError, ValueError) as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

        raw_text = req.proposals_json.strip()
        if raw_text.startswith("```"):
            lines = raw_text.splitlines()
            if lines and lines[0].startswith("```"):
                lines = lines[1:]
            if lines and lines[-1].strip().startswith("```"):
                lines = lines[:-1]
            raw_text = "\n".join(lines).strip()
        try:
            parsed = json.loads(raw_text)
        except json.JSONDecodeError as exc:
            raise HTTPException(status_code=400, detail=f"JSON 解析失败：{exc}") from exc

        if isinstance(parsed, list):
            payload = {"proposals": parsed}
        elif isinstance(parsed, dict) and isinstance(parsed.get("proposals"), list):
            payload = parsed
        else:
            raise HTTPException(status_code=400, detail="提案 JSON 必须是数组或包含 proposals 列表的对象")

        paths["archive_dir"].mkdir(parents=True, exist_ok=True)
        prop_path = paths["archive_dir"] / "proposals.json"
        prop_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")

        cmd = [
            sys.executable,
            "-m",
            "citeline",
            "shortlist",
            "--data-dir",
            str(paths["archive_dir"]),
            "--track",
            "deep_dive",
            "--import-proposals",
            str(prop_path),
        ]
        try:
            rec = jobs.start_job(
                kind="synth_import",
                title="回灌网页版 AI 深度提案",
                commands=[cmd],
                episode_id=episode_id,
            )
            return rec.to_dict()
        except JobBusyError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc

    @app.post("/api/episodes/{episode_id}/investigate")
    def run_investigate(episode_id: str, req: InvestigateRequest) -> dict[str, Any]:
        try:
            detail = workspaces.get_episode_detail(episode_id)
            paths = workspaces.get_paths(episode_id)
        except (FileNotFoundError, ValueError) as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

        meta = detail["meta"]
        # Persist user-edited titles/keywords/pinned URLs so UI refresh keeps them
        workspaces.update_meta(
            episode_id,
            {
                "selected_topics": [
                    {
                        "title": t.title.strip(),
                        "keyword": t.keyword.strip(),
                        "urls": [u.strip() for u in (t.urls or []) if u and u.strip()],
                    }
                    for t in req.topics
                ]
            },
        )
        mode = "deep_dive" if meta.get("track") == "deep_dive" else "reference"
        briefs_dir = paths["briefs_dir"]
        briefs_dir.mkdir(parents=True, exist_ok=True)

        if req.topic_indices is not None:
            seen_idx: set[int] = set()
            indices_to_run: list[int] = []
            for raw_i in req.topic_indices:
                if 0 <= raw_i < len(req.topics) and raw_i not in seen_idx:
                    seen_idx.add(raw_i)
                    indices_to_run.append(raw_i)
            if not indices_to_run:
                raise HTTPException(status_code=400, detail="未指定有效的待核查选题序号")
        else:
            indices_to_run = list(range(len(req.topics)))

        commands: list[list[str]] = []
        extra = _parse_extra_args(req.extra_args)
        for i in indices_to_run:
            topic = req.topics[i]
            commands.append(
                _build_investigate_command(
                    episode_id=episode_id,
                    topic_idx_zero_based=i,
                    title=topic.title,
                    keyword=topic.keyword,
                    urls=topic.urls or [],
                    mode=mode,
                    max_items=req.max_items,
                    archive_dir=paths["archive_dir"],
                    briefs_dir=briefs_dir,
                    web_supplement=req.web_supplement,
                    extra_args=extra,
                )
            )

        smart_tier = "precision" if mode == "deep_dive" else "fast"
        try:
            env_ovr = _build_llm_env(req.model, config, smart_tier=smart_tier)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        is_cloud = (req.model or "").startswith("cloud:") or (
            not (req.model or "").strip() and bool(config.cloud_llm_api_key and config.cloud_llm_base_url)
        )
        inv_workers = 3 if (is_cloud and len(commands) > 1) else 1
        job_title = (
            f"单条重核（第 {indices_to_run[0] + 1} 条，{mode}）"
            if (req.topic_indices is not None and len(indices_to_run) == 1)
            else f"事实核查（共 {len(commands)} 条，{mode}）"
        )
        try:
            rec = jobs.start_job(
                kind="investigate",
                title=job_title,
                commands=commands,
                episode_id=episode_id,
                env_overrides=env_ovr,
                max_workers=inv_workers,
            )
            return rec.to_dict()
        except JobBusyError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc

    @app.get("/api/episodes/{episode_id}/archive-search")
    def search_episode_archive(
        episode_id: str,
        q: str = "",
        non_official_only: bool = True,
        limit: int = 12,
    ) -> dict[str, Any]:
        """Fast (<0.5s, zero-cost) secondary lookup in local ArchiveStore for non-official/media perspectives."""
        try:
            paths = workspaces.get_paths(episode_id)
        except (FileNotFoundError, ValueError) as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

        query = (q or "").strip()
        if not query:
            return {"query": "", "total": 0, "items": []}

        terms = [t.strip().lower() for t in query.split() if len(t.strip()) >= 2] or [query.lower()]
        archive_dir = paths["archive_dir"]
        if not archive_dir.is_dir():
            return {"query": query, "total": 0, "items": []}

        store = ArchiveStore(archive_dir)
        scored: list[tuple[int, float, dict[str, Any]]] = []
        official_levels = {ActorLevel.CENTRAL_GOV, ActorLevel.LOCAL_GOV}
        for it in store.list_all():
            if non_official_only and it.actor_level in official_levels:
                continue
            hay = f"{it.title or ''}\n{it.raw_text[:1200]}".lower()
            hits = sum(1 for t in terms if t in hay)
            if hits == 0:
                continue
            title_hits = sum(1 for t in terms if t in (it.title or "").lower())
            rank = hits * 3 + title_hits * 2
            snippet = (it.raw_text or "").replace("\n", " ").strip()[:180]
            scored.append(
                (
                    rank,
                    it.published_at.timestamp(),
                    {
                        "item_id": it.item_id,
                        "title": it.title or snippet[:36],
                        "source_name": it.source_name,
                        "channel": it.channel.value,
                        "actor_level": it.actor_level.value,
                        "published_at": it.published_at.isoformat(timespec="seconds"),
                        "url": it.url,
                        "snippet": snippet,
                    },
                )
            )
        scored.sort(key=lambda x: (x[0], x[1]), reverse=True)
        items_out = [row[2] for row in scored[: max(1, min(30, limit))]]
        return {"query": query, "total": len(scored), "items": items_out}

    @app.post("/api/episodes/{episode_id}/reach-ingest")
    def reach_ingest(episode_id: str, req: ReachIngestRequest) -> dict[str, Any]:
        try:
            detail = workspaces.get_episode_detail(episode_id)
            paths = workspaces.get_paths(episode_id)
        except (FileNotFoundError, ValueError) as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

        url = req.url.strip()
        if not (url.startswith("http://") or url.startswith("https://")):
            raise HTTPException(status_code=400, detail="请输入以 http:// 或 https:// 开头的完整链接")

        meta = detail["meta"]
        selected_topics: list[dict[str, Any]] = [
            {
                "title": str(t.get("title") or "").strip(),
                "keyword": str(t.get("keyword") or "").strip(),
                "urls": [str(u).strip() for u in (t.get("urls") or []) if u and str(u).strip()],
            }
            for t in (meta.get("selected_topics") or [])
            if isinstance(t, dict)
        ]
        if req.topic_index is not None and not (0 <= req.topic_index < len(selected_topics)):
            raise HTTPException(status_code=400, detail=f"无效的选题序号：{req.topic_index}")

        try:
            item = _fetch_url_for_ingest(url)
        except Exception as exc:
            raise HTTPException(status_code=422, detail=f"外部链接抓取失败：{exc}") from exc

        clean_body = (item.raw_text or "").strip()
        char_count = len(clean_body)
        if char_count < _MIN_INGEST_CHARS:
            raise HTTPException(
                status_code=422,
                detail=f"抓取到的正文过短（仅 {char_count} 字，至少需 {_MIN_INGEST_CHARS} 字），可能遇到反爬、登录墙或付费墙，未入库。",
            )

        paths["archive_dir"].mkdir(parents=True, exist_ok=True)
        store = ArchiveStore(paths["archive_dir"])
        store.save(item)

        target_idx: int | None = None
        if req.topic_index is not None:
            target_idx = req.topic_index
            existing_urls = list(selected_topics[target_idx].get("urls") or [])
            if url not in existing_urls:
                existing_urls.append(url)
                selected_topics[target_idx]["urls"] = existing_urls
            workspaces.update_meta(episode_id, {"selected_topics": selected_topics})
        elif req.create_new_topic:
            from citeline.studio.workspaces import _guess_keyword

            inferred_title = (item.title or "").strip() or clean_body[:40]
            selected_topics.append(
                {
                    "title": inferred_title,
                    "keyword": _guess_keyword(inferred_title),
                    "urls": [url],
                }
            )
            target_idx = len(selected_topics) - 1
            workspaces.update_meta(episode_id, {"selected_topics": selected_topics})

        job_dict: dict[str, Any] | None = None
        if req.auto_reinvestigate and target_idx is not None:
            mode = "deep_dive" if meta.get("track") == "deep_dive" else "reference"
            briefs_dir = paths["briefs_dir"]
            briefs_dir.mkdir(parents=True, exist_ok=True)
            t_obj = selected_topics[target_idx]
            cmd = _build_investigate_command(
                episode_id=episode_id,
                topic_idx_zero_based=target_idx,
                title=t_obj["title"],
                keyword=t_obj.get("keyword", ""),
                urls=t_obj.get("urls", []),
                mode=mode,
                max_items=req.max_items,
                archive_dir=paths["archive_dir"],
                briefs_dir=briefs_dir,
            )
            smart_tier = "precision" if mode == "deep_dive" else "fast"
            try:
                env_ovr = _build_llm_env(req.model, config, smart_tier=smart_tier)
            except ValueError as exc:
                raise HTTPException(status_code=400, detail=str(exc)) from exc
            try:
                rec = jobs.start_job(
                    kind="investigate",
                    title=f"补证并重核第 {target_idx + 1} 条：{t_obj['title'][:18]}",
                    commands=[cmd],
                    episode_id=episode_id,
                    env_overrides=env_ovr,
                    max_workers=1,
                )
                job_dict = rec.to_dict()
            except JobBusyError as exc:
                raise HTTPException(status_code=409, detail=str(exc)) from exc

        return {
            "item": {
                "item_id": item.item_id,
                "title": item.title or "",
                "source_name": item.source_name,
                "url": item.url,
                "char_count": char_count,
                "published_at": item.published_at.isoformat(timespec="seconds"),
            },
            "topic_index": target_idx,
            "selected_topics": selected_topics,
            "job": job_dict,
        }

    @app.get("/api/episodes/{episode_id}/briefs/{filename}")
    def read_brief_raw(episode_id: str, filename: str) -> JSONResponse:
        try:
            safe_name = validate_filename(filename)
            paths = workspaces.get_paths(episode_id)
            target = ensure_safe_subpath(paths["briefs_dir"], safe_name)
        except (FileNotFoundError, ValueError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        if not target.is_file():
            raise HTTPException(status_code=404, detail="Brief file not found")
        return JSONResponse(json.loads(target.read_text(encoding="utf-8")))

    @app.post("/api/episodes/{episode_id}/produce")
    def run_produce(episode_id: str, req: ProduceRequest) -> dict[str, Any]:
        if req.stage not in ("script", "review", "all"):
            raise HTTPException(status_code=400, detail="stage must be script, review, or all")
        try:
            detail = workspaces.get_episode_detail(episode_id)
            paths = workspaces.get_paths(episode_id)
        except (FileNotFoundError, ValueError) as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

        briefs = detail["briefs"]
        if not briefs:
            raise HTTPException(status_code=400, detail="当前期次还没有核查简报（brief.json），请先完成第 2 步核查")

        meta = detail["meta"]
        profiles_dir = config.profiles_dir if config.profiles_dir.is_absolute() else (root / config.profiles_dir)
        local_brand = discover_local_profiles(profiles_dir)
        profile = (req.profile or "").strip() or str(meta.get("profile") or "")
        if not profile or profile == "reference":
            # Prefer discovered custom reference profile (e.g. profiles/yinxian_brief.yaml) when user hasn't forced built-in
            if not req.profile:
                custom_ref = next(
                    (p["path"] for p in local_brand["profiles"] if p["track"] == "reference" and p["path"] != "reference"),
                    "",
                )
                profile = custom_ref or "reference"
        if not profile:
            profile = "deep_dive" if meta.get("track") == "deep_dive" else "reference"

        cmd = [
            sys.executable,
            "-m",
            "citeline",
            "produce",
            "--profile",
            str(profile),
            "--stage",
            req.stage,
            "--data-dir",
            str(paths["archive_dir"]),
            "--out-dir",
            str(paths["video_dir"]),
        ]
        for b in briefs:
            cmd.extend(["--brief", str(b["path"])])
        if req.use_host_avatar and local_brand.get("host_avatar"):
            cmd.extend(["--host-avatar", str(local_brand["host_avatar"])])
        if req.voice.strip():
            cmd.extend(["--voice", req.voice.strip()])
        if req.stage == "all" and req.cover:
            cmd.append("--cover")
            if req.cover_line1.strip():
                cmd.extend(["--cover-line1", req.cover_line1.strip()])
            if req.cover_line2.strip():
                cmd.extend(["--cover-line2", req.cover_line2.strip()])
        if req.prefer_snapshot:
            cmd.append("--prefer-snapshot")
        if req.polish_llm:
            cmd.append("--polish-llm")
        if req.stage in ("review", "all"):
            cmd.append("--reuse-script")
        if req.allow_archive_topic:
            cmd.append("--allow-archive-topic")
        if req.allow_ugc_sources:
            cmd.append("--allow-ugc-sources")
        if req.max_claims is not None and req.max_claims > 0:
            cmd.extend(["--max-claims", str(req.max_claims)])
        cmd.extend(_parse_extra_args(req.extra_args))

        stage_labels = {"script": "闸门 1：生成编导润色口播稿", "review": "闸门 2：抓取证据卡与审片板", "all": "闸门 3：全量配音渲染与封面"}
        env_ovr = None
        if req.polish_llm:
            try:
                env_ovr = _build_llm_env(req.model, config, smart_tier="fast")
            except ValueError:
                env_ovr = None
        try:
            rec = jobs.start_job(
                kind=f"produce_{req.stage}",
                title=stage_labels[req.stage],
                commands=[cmd],
                episode_id=episode_id,
                env_overrides=env_ovr,
            )
            return rec.to_dict()
        except JobBusyError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc

    @app.get("/api/episodes/{episode_id}/script")
    def get_script(episode_id: str) -> dict[str, Any]:
        try:
            paths = workspaces.get_paths(episode_id)
        except (FileNotFoundError, ValueError) as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        return inspect_vo_lines(paths["video_dir"] / "vo_lines.txt")

    @app.get("/api/episodes/{episode_id}/polish-bundle")
    def get_polish_bundle(episode_id: str) -> dict[str, Any]:
        """Build a one-copy self-contained prompt bundle (issues + verified brief facts + vo_lines.txt) for Web AI."""
        try:
            detail = workspaces.get_episode_detail(episode_id)
            paths = workspaces.get_paths(episode_id)
        except (FileNotFoundError, ValueError) as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

        vo_path = paths["video_dir"] / "vo_lines.txt"
        vo_text = vo_path.read_text(encoding="utf-8") if vo_path.is_file() else ""
        vo_info = inspect_vo_lines(vo_path)
        ev = _compute_script_eval(paths, detail.get("briefs")) or {}

        # 1. Collect evaluator issues + overlong line warnings
        issues: list[str] = []
        long_cnt = int(vo_info.get("long_line_count") or 0)
        if long_cnt > 0:
            over_idx = [
                f"第{ln.get('line_no', ln.get('index', '?'))}行({ln.get('chars', 0)}字): {str(ln.get('display') or ln.get('text') or '')[:24]}"
                for ln in (vo_info.get("lines") or [])
                if ln.get("too_long") or ln.get("overlong") or int(ln.get("chars") or 0) > 56
            ]
            issues.append(f"超长句 {long_cnt} 行 (>56字)：" + "；".join(over_idx[:6]))
        for iss in (ev.get("top_issues") or ev.get("issues") or []):
            if isinstance(iss, str) and iss.strip():
                issues.append(iss.strip())

        # 2. Collect compact verified claims from briefs/t0X_brief.json so Web AI never hallucinates
        brief_lines: list[str] = []
        briefs_dir = paths["briefs_dir"]
        if briefs_dir.is_dir():
            for idx, bp in enumerate(sorted(briefs_dir.glob("*_brief.json")), start=1):
                try:
                    bd = json.loads(bp.read_text(encoding="utf-8"))
                except Exception:
                    continue
                b_title = str(bd.get("title") or bp.stem).strip()
                brief_lines.append(f"### 选题 {idx}（# chapter: ep_t{idx}）：{b_title}")
                for cl in (bd.get("claims") or [])[:14]:
                    cid = cl.get("claim_id", "")
                    dl = cl.get("depth_level", "")
                    et = str(cl.get("event_time") or "")[:10]
                    stmt = str(cl.get("statement") or "").strip()
                    if stmt:
                        tag = f"[{cid}|{dl}{'|' + et if et else ''}]"
                        brief_lines.append(f"- {tag} {stmt}")
                brief_lines.append("")

        issues_block = "\n".join(f"- {x}" for x in issues) if issues else "- 暂无明显缺陷，仅做自然口语微调即可。"
        facts_block = "\n".join(brief_lines).strip() if brief_lines else "（未检测到 brief.json，严禁新增任何未在原稿出现的事实或数字。）"

        bundle = (
            "【最高优先级闭卷铁律】\n"
            "严禁联网检索、严禁凭记忆补充下方「已核验事实清单」之外的任何外部新闻、旧案、数字、机构或引语；"
            "所有细节与历史对照必须100%出自下方已核验事实清单。\n\n"
            "你是《参考信息》风格的专业新闻播音编导。请根据下方【待优化问题】与【一手已核验事实清单】，"
            "对我提供的【当前 vo_lines.txt】做一次性精准修改，输出可直接整段粘贴回 vo_lines.txt 的最终版本。\n\n"
            "【必须遵守的硬性规则】\n"
            "1. **零幻觉与闭卷底线**：需要补充高反差数据、背景细节或结尾回应/影响落点时，**只能**从下方【一手已核验事实清单】中取材；严禁联网搜索，清单里没有的内容严禁自行脑补编造！若清单中某题确实无官方回应，保留冷静客观收束即可。\n"
            "2. **严格保留文件格式**：必须原样保留所有 `# topic:`、`# title:`、`# chapter:` 开头行；每句正文必须保持 `屏幕字幕文本 || 配音朗读文本` 双轨格式（用 ` || ` 分隔）。\n"
            "3. **字幕与播音规范**：\n"
            "   - 每行 `||` 左侧不超过 56 字，禁止词中/数字中截断；\n"
            "   - 仅在 `||` 右侧做播音读法转换（四位年份转汉字如 `2026年`→`二零二六年`，百分比转 `百分之72.6`，量词后紧接数字加逗号防吞字如 `362只，7日`）；`||` 左侧保持阿拉伯数字与标准 `%`。\n"
            "4. **纯文本直出**：只输出一个完整的代码块（包含完整修改后的 `vo_lines.txt`），不要在正文中间插解释，方便我一键复制粘贴回去。\n\n"
            f"【本次待优化问题（当前评分 {ev.get('total_score', '?')}/100）】\n"
            f"{issues_block}\n\n"
            "【一手已核验事实清单（唯一允许取材来源）】\n"
            f"{facts_block}\n\n"
            "【当前 vo_lines.txt 原文】\n"
            "```text\n"
            f"{vo_text.strip()}\n"
            "```\n"
        )
        return {
            "bundle": bundle,
            "chars": len(bundle),
            "issues_count": len(issues),
            "briefs_count": len(list(briefs_dir.glob("*_brief.json"))) if briefs_dir.is_dir() else 0,
        }

    @app.put("/api/episodes/{episode_id}/script")
    def save_script(episode_id: str, req: ScriptSaveRequest) -> dict[str, Any]:
        try:
            paths = workspaces.get_paths(episode_id)
        except (FileNotFoundError, ValueError) as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        vo_path = paths["video_dir"] / "vo_lines.txt"
        vo_path.parent.mkdir(parents=True, exist_ok=True)
        vo_path.write_text(req.text, encoding="utf-8")
        result = inspect_vo_lines(vo_path)
        result["script_eval"] = _compute_script_eval(paths)
        return result

    @app.post("/api/episodes/{episode_id}/cards/{filename}")
    async def upload_card(episode_id: str, filename: str, file: UploadFile = File(...)) -> dict[str, Any]:
        try:
            safe_name = validate_filename(filename)
            if not safe_name.lower().endswith(".png"):
                raise ValueError("仅支持上传 .png 格式的证据卡图片")
            paths = workspaces.get_paths(episode_id)
            cards_dir = paths["video_dir"] / "evidence_cards"
            cards_dir.mkdir(parents=True, exist_ok=True)
            target = ensure_safe_subpath(cards_dir, safe_name)
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

        data = await file.read()
        if not data.startswith(_PNG_MAGIC):
            raise HTTPException(status_code=400, detail="文件内容不是有效的 PNG 图片")
        target.write_bytes(data)
        return {
            "replaced": True,
            "filename": safe_name,
            "size_kb": round(len(data) / 1024, 1),
            "mtime": int(target.stat().st_mtime),
        }

    @app.post("/api/episodes/{episode_id}/rerender")
    def run_rerender(episode_id: str, req: RerenderRequest) -> dict[str, Any]:
        try:
            paths = workspaces.get_paths(episode_id)
        except (FileNotFoundError, ValueError) as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

        if not (paths["video_dir"] / "manifest.json").is_file():
            raise HTTPException(
                status_code=400,
                detail="尚未完成首次全量渲染（缺少 manifest.json），请先点击左侧「闸门 3：全量配音渲染 + 封面」",
            )

        cmd = [
            sys.executable,
            "-m",
            "citeline",
            "rerender",
            "--out-dir",
            str(paths["video_dir"]),
            "--fps",
            str(max(15, min(60, req.fps))),
        ]
        try:
            rec = jobs.start_job(
                kind="rerender",
                title="跳过 TTS 热重渲视频",
                commands=[cmd],
                episode_id=episode_id,
            )
            return rec.to_dict()
        except JobBusyError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc

    @app.get("/api/episodes/{episode_id}/media/{relpath:path}")
    def serve_media(episode_id: str, relpath: str) -> FileResponse:
        try:
            paths = workspaces.get_paths(episode_id)
            target = ensure_safe_subpath(paths["ep_dir"], relpath)
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        if not target.is_file():
            raise HTTPException(status_code=404, detail="Media file not found")
        return FileResponse(target)

    @app.post("/api/episodes/{episode_id}/open-folder")
    def open_output_folder(episode_id: str) -> dict[str, Any]:
        try:
            paths = workspaces.get_paths(episode_id)
        except (FileNotFoundError, ValueError) as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        folder = paths["video_dir"]
        folder.mkdir(parents=True, exist_ok=True)
        if os.name == "nt":
            os.startfile(str(folder))  # type: ignore[attr-defined]
        return {"opened": True, "path": str(folder)}

    @app.post("/api/episodes/{episode_id}/export-jianying")
    def api_export_jianying(episode_id: str, align_whisper: bool = False) -> dict[str, Any]:
        """Export current episode's video artifacts into a fully decoupled multi-track JianYing Pro draft."""
        try:
            paths = workspaces.get_paths(episode_id)
        except (FileNotFoundError, ValueError) as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        video_dir = paths["video_dir"]
        if not (video_dir / "manifest.json").is_file():
            raise HTTPException(status_code=400, detail="当前期次尚未生成 manifest.json，请先完成闸门 3 配音渲染")
        from citeline.produce.jianying_export import export_jianying_draft

        align_stats = None
        if align_whisper:
            from citeline.produce.subtitle_align import align_manifest_subtitles_with_whisper

            m_path = video_dir / "manifest.json"
            manifest_obj = json.loads(m_path.read_text(encoding="utf-8"))
            vo_cand = next(
                (video_dir / n for n in ("voiceover_raw.wav", "vo.wav", "voiceover_mixed.wav", "vo_mixed.wav") if (video_dir / n).is_file()),
                None,
            )
            if vo_cand is not None:
                manifest_obj, align_stats = align_manifest_subtitles_with_whisper(manifest_obj, vo_cand)
                if align_stats.get("aligned"):
                    m_path.write_text(json.dumps(manifest_obj, ensure_ascii=False, indent=2), encoding="utf-8")
        try:
            res = export_jianying_draft(video_dir, draft_name=f"citeline_{episode_id}")
        except Exception as exc:
            raise HTTPException(status_code=400, detail=f"导出剪映草稿失败：{exc}") from exc
        if align_stats is not None:
            res["whisper_align"] = align_stats
        return res

    return app


def _studio_track_specs() -> dict[str, dict[str, Any]]:
    """Return studio track metadata with 5–7 story reference capacity defaults."""
    specs = {k: dict(v) for k, v in TRACK_SPECS.items()}
    if "reference" in specs:
        specs["reference"].update(
            {
                "tagline": "5–7 条跨题材新闻拼盘（默认推荐 6 条） · 7–10 分钟 · 客观快节奏",
                "default_topic_count": 6,
                "min_topic_count": 5,
                "max_topic_count": 7,
            }
        )
    return specs


_WEB_AI_REFERENCE_PICK_PROMPT = """这是本期《引线简报》（对标《参考信息》风格，5–7 条跨题材新闻拼盘，默认推荐 6 条）生成的 shortlist.md。
请帮我从中挑出 **5–7 条（默认推荐 6 条）** 最值得做成一期 7–10 分钟快节奏新闻拼盘的组合：
1. 优先选有明确制度/规则变化、宏观数据反差、跨国科技博弈或公共公平争议的新闻，剔除例行会议与日常央行逆回购；
2. 5–7 条之间尽量覆盖多元《参考信息》题材桶，避免同质扎堆：
   - 国际与跨国科技 / 民生政策 / 宏观产业 / 制度张力 / 司法问责 / 社会切面；
3. 严禁合并成深度大议题，保持 5–7 条独立短评拼盘结构；
4. 输出：5–7 条编号（默认 6 条）+ 建议口播标题 + 所属题材桶 + 一句话入选理由 + 每条核查建议关键词。"""


_WEB_AI_SYNTH_PROMPT = """这是 Citeline 导出的深度轨候选包 synth_pack.json。
请你作为《睡前消息》风格的深度主编，把其中存在内在因果、制度矛盾或产业关联的 2–5 条新闻串联起来，提出 3 组跨新闻深度议题。
请严格输出 JSON 数组，每项包含：
- proposal_id: 提案编号，如 "P1" / "P2" / "P3"
- title: 犀利、有议题感的深度标题
- thesis: 可证伪的核心论点（1–2 句）
- source_event_ids: 仅使用包内真实存在的 event_id 数组
- score: 0–10 的综合推荐分
- why_deep_dive: 为什么值得做 10–15 分钟深度解读
- three_angles: 3 个结构性追问方向（历史/对比/财政与激励）
- topic_bucket: 题材分类（如 "商业与制度剖析" / "宏观财政与民生" / "产业与科技博弈"）
严禁编造包外事件或未出现的数字。"""


def run_studio_server(
    cfg: CitelineConfig,
    *,
    host: str = "127.0.0.1",
    port: int = 8766,
    open_browser: bool = True,
) -> int:
    """Start the local Uvicorn server for Citeline Studio."""
    try:
        import uvicorn
    except ImportError:
        print(
            "[citeline] Studio 依赖未安装，请在项目专属 Python 环境中安装：pip install -e \".[studio]\"",
            file=sys.stderr,
        )
        return 1

    app = create_studio_app(cfg)
    url = f"http://{host}:{port}/"
    print(f"[citeline] Citeline Studio 已启动：{url}", flush=True)
    if open_browser:
        def _open() -> None:
            time.sleep(0.8)
            webbrowser.open(url)

        threading.Thread(target=_open, daemon=True).start()

    uvicorn.run(app, host=host, port=port, log_level="warning")
    return 0
