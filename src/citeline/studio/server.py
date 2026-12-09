"""FastAPI backend for Citeline Studio (local all-in-one production workbench)."""

from __future__ import annotations

import json
import os
import shlex
import shutil
import sys
import threading
import time
import webbrowser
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
from citeline.schema.models import ActorLevel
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
    llm_judge: bool = True
    synthesize: bool = False
    top_k: int = 8
    model: str = ""
    extra_args: str = ""


class SynthExportRequest(BaseModel):
    reuse_existing: bool = True
    model: str = ""


class SynthImportRequest(BaseModel):
    proposals_json: str = Field(..., min_length=2)


class TopicInput(BaseModel):
    title: str = Field(..., min_length=1)
    keyword: str = ""


class InvestigateRequest(BaseModel):
    topics: list[TopicInput] = Field(..., min_length=1)
    web_supplement: bool = False
    max_items: int = 5
    model: str = ""
    extra_args: str = ""


class ReachIngestRequest(BaseModel):
    url: str = Field(..., min_length=8)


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

    @app.get("/api/status")
    def get_status() -> dict[str, Any]:
        models: list[str] = []
        llm_ready = False
        llm_error = ""
        if config.llm_base_url:
            try:
                models = list_openai_models(
                    config.llm_base_url,
                    api_key=config.llm_api_key,
                    timeout_sec=1.8,
                )
                llm_ready = True
            except Exception as exc:
                llm_error = str(exc)

        dailyhot_ok = _probe_http_ok(config.dailyhot_url)
        rsshub_ok = _probe_http_ok(config.rsshub_url)
        active = jobs.get_active_job()
        ytdlp = probe_ytdlp()
        reach = probe_agent_reach()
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
            "track_specs": TRACK_SPECS,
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
        return {"episodes": workspaces.list_episodes(), "track_specs": TRACK_SPECS}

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

    @app.get("/api/episodes/{episode_id}/shortlist")
    def get_shortlist(episode_id: str) -> dict[str, Any]:
        try:
            detail = workspaces.get_episode_detail(episode_id)
        except (FileNotFoundError, ValueError) as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        sp = detail.get("shortlist_path") or ""
        if not sp or not Path(sp).is_file():
            return {"exists": False, "path": "", "markdown": "", "proposals": [], "candidates": []}
        md = Path(sp).read_text(encoding="utf-8", errors="replace")
        parsed = parse_shortlist_markdown(md)
        return {
            "exists": True,
            "path": sp,
            "markdown": md,
            "proposals": parsed["proposals"],
            "candidates": parsed["candidates"],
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
        # Persist user-edited titles/keywords so UI refresh keeps them
        workspaces.update_meta(
            episode_id,
            {"selected_topics": [{"title": t.title.strip(), "keyword": t.keyword.strip()} for t in req.topics]},
        )
        mode = "deep_dive" if meta.get("track") == "deep_dive" else "reference"
        briefs_dir = paths["briefs_dir"]
        briefs_dir.mkdir(parents=True, exist_ok=True)

        commands: list[list[str]] = []
        extra = _parse_extra_args(req.extra_args)
        for idx, topic in enumerate(req.topics, start=1):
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
                topic.title.strip(),
                "--mode",
                mode,
                "--max-items",
                str(max(1, min(15, req.max_items))),
                "--data-dir",
                str(paths["archive_dir"]),
                "--brief-out",
                str(brief_out),
                "--markdown-out",
                str(md_out),
            ]
            if topic.keyword.strip():
                cmd.extend(["--keyword", topic.keyword.strip()])
            if req.web_supplement:
                cmd.append("--web-supplement")
            cmd.extend(extra)
            commands.append(cmd)

        smart_tier = "precision" if mode == "deep_dive" else "fast"
        try:
            env_ovr = _build_llm_env(req.model, config, smart_tier=smart_tier)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        try:
            rec = jobs.start_job(
                kind="investigate",
                title=f"事实核查（共 {len(commands)} 条，{mode}）",
                commands=commands,
                episode_id=episode_id,
                env_overrides=env_ovr,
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
            paths = workspaces.get_paths(episode_id)
        except (FileNotFoundError, ValueError) as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

        url = req.url.strip()
        if not (url.startswith("http://") or url.startswith("https://")):
            raise HTTPException(status_code=400, detail="请输入以 http:// 或 https:// 开头的完整链接")

        cmd = [
            sys.executable,
            "-m",
            "citeline",
            "reach",
            "read",
            url,
            "--save",
            "--data-dir",
            str(paths["archive_dir"]),
        ]
        try:
            rec = jobs.start_job(
                kind="reach_ingest",
                title="外部补证链接入库",
                commands=[cmd],
                episode_id=episode_id,
            )
            return rec.to_dict()
        except JobBusyError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc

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

    return app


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
