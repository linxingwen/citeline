"""Shared CLI orchestration helpers (doctor, episode, investigate, pipeline, adapters)."""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path
from typing import Any

import httpx

from citeline.collect.http_adapters import (
    DailyHotApiAdapter,
    DirectListAdapter,
    RssHubAdapter,
    WeweRssAdapter,
)
from citeline.collect.runner import CollectRunner
from citeline.config import CitelineConfig, load_keyword_pools, load_sources_config
from citeline.investigate.factgate import FactGate
from citeline.investigate.funnel import RuleBasedTopicScorer, detect_resonance, prefilter_items
from citeline.investigate.investigator import ArchiveRuleRetriever, Investigator, LLMClient
from citeline.investigate.renderer import render_brief_markdown
from citeline.investigate.web_retriever import CompositeRetriever, GovWebRetriever
from citeline.schema.models import InvestigationBrief
from citeline.storage.archive import ArchiveStore


def _cli_pkg():
    import citeline.cli as _pkg
    return _pkg


def _build_adapters(config_path: Path, cfg: CitelineConfig) -> list:
    sources = load_sources_config(config_path)
    adapters = []
    for src in sources:
        if not src.enabled:
            continue
        if src.adapter == "dailyhot":
            adapters.append(
                DailyHotApiAdapter(
                    name=src.name,
                    base_url=src.base_url or cfg.dailyhot_url,
                    endpoint=src.endpoint,
                    channel=src.channel,
                    actor_level=src.actor_level,
                    location_hint=src.location_hint,
                )
            )
        elif src.adapter == "wewe_rss":
            adapters.append(
                WeweRssAdapter(
                    name=src.name,
                    base_url=src.base_url or cfg.wewerss_url,
                    endpoint=src.endpoint,
                    actor_level=src.actor_level,
                    location_hint=src.location_hint,
                )
            )
        elif src.adapter in ("rsshub", "rss"):
            adapters.append(
                RssHubAdapter(
                    name=src.name,
                    base_url=src.base_url or cfg.rsshub_url,
                    endpoint=src.endpoint,
                    channel=src.channel,
                    actor_level=src.actor_level,
                    location_hint=src.location_hint,
                )
            )
        elif src.adapter == "html_list":
            adapters.append(
                DirectListAdapter(
                    name=src.name,
                    base_url=src.base_url or "",
                    endpoint=src.endpoint,
                    channel=src.channel,
                    actor_level=src.actor_level,
                    location_hint=src.location_hint,
                )
            )
    return adapters




def _probe_gpu_audio_stack() -> dict[str, Any]:
    """Probe active Qwen3-TTS / Qwen3-ASR / ForcedAligner GPU runtime and local weights."""
    import os
    import subprocess

    from citeline.audio.qwen3_worker import resolve_local_hf_snapshot

    gpu_py = (os.getenv("CITELINE_GPU_PYTHON") or "").strip()
    model_cache = (os.getenv("CITELINE_MODEL_CACHE") or "").strip()
    qwen_tts_pkg = (os.getenv("CITELINE_QWEN_TTS_PKG") or "").strip()

    gpu_exists = bool(gpu_py) and Path(gpu_py).is_file()
    info: dict[str, Any] = {
        "gpu_python_configured": bool(gpu_py),
        "gpu_python_exists": gpu_exists,
        "gpu_python": gpu_py or None,
        "model_cache_configured": bool(model_cache),
        "model_cache_exists": bool(model_cache) and Path(model_cache).is_dir(),
        "qwen_tts_pkg_configured": bool(qwen_tts_pkg),
        "qwen_tts_pkg_exists": bool(qwen_tts_pkg) and Path(qwen_tts_pkg).is_dir(),
        "cuda_available": False,
        "cuda_device": None,
        "qwen_tts": False,
        "qwen_asr": False,
        "weights": {},
    }

    if gpu_exists:
        probe_code = (
            "import importlib.util, json, os, sys; "
            "pkg = os.getenv('CITELINE_QWEN_TTS_PKG', '').strip(); "
            "sys.path.insert(0, pkg) if pkg and os.path.isdir(pkg) and pkg not in sys.path else None; "
            "res = {'cuda_available': False, 'cuda_device': None, "
            "'qwen_tts': importlib.util.find_spec('qwen_tts') is not None, "
            "'qwen_asr': importlib.util.find_spec('qwen_asr') is not None}; "
            "\ntry:\n"
            " import torch\n"
            " res['cuda_available'] = bool(torch.cuda.is_available())\n"
            " res['cuda_device'] = torch.cuda.get_device_name(0) if res['cuda_available'] else None\n"
            "except Exception as exc:\n"
            " res['torch_error'] = str(exc)[:160]\n"
            "print(json.dumps(res, ensure_ascii=False))"
        )
        try:
            proc = subprocess.run(
                [gpu_py, "-c", probe_code],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=20,
            )
            if proc.returncode == 0 and proc.stdout.strip():
                parsed = json.loads(proc.stdout.strip().splitlines()[-1])
                info["cuda_available"] = bool(parsed.get("cuda_available"))
                info["cuda_device"] = parsed.get("cuda_device")
                info["qwen_tts"] = bool(parsed.get("qwen_tts"))
                info["qwen_asr"] = bool(parsed.get("qwen_asr"))
                if parsed.get("torch_error"):
                    info["torch_error"] = parsed["torch_error"]
            else:
                info["probe_error"] = (proc.stderr or proc.stdout or f"exit {proc.returncode}")[:200]
        except Exception as exc:  # noqa: BLE001
            info["probe_error"] = str(exc)[:200]

    for key, repo_id in (
        ("qwen3_tts_1_7b", "Qwen/Qwen3-TTS-12Hz-1.7B-Base"),
        ("qwen3_asr_0_6b", "Qwen/Qwen3-ASR-0.6B"),
        ("qwen3_forced_aligner_0_6b", "Qwen/Qwen3-ForcedAligner-0.6B"),
    ):
        snap = resolve_local_hf_snapshot(repo_id)
        info["weights"][key] = {
            "repo_id": repo_id,
            "found": bool(snap),
            "path": snap,
        }

    info["ready"] = bool(
        info["gpu_python_exists"]
        and info["cuda_available"]
        and info["qwen_tts"]
        and info["qwen_asr"]
        and all(w.get("found") for w in info["weights"].values())
    )
    return info


def _probe_toolchain(*, deep: bool = False) -> dict[str, Any]:
    """Probe ffmpeg/NVENC, active Qwen3 GPU audio stack, and (optionally) Edge via Playwright."""
    import os
    import shutil
    import subprocess

    tools: dict[str, Any] = {}
    ffmpeg = shutil.which("ffmpeg")
    ffmpeg_info: dict[str, Any] = {"found": bool(ffmpeg), "path": ffmpeg, "h264_nvenc": False, "libx264": False}
    if ffmpeg:
        try:
            out = subprocess.run(
                [ffmpeg, "-hide_banner", "-encoders"],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=10,
            ).stdout
            ffmpeg_info["h264_nvenc"] = "h264_nvenc" in out
            ffmpeg_info["libx264"] = "libx264" in out
        except Exception as exc:  # noqa: BLE001
            ffmpeg_info["error"] = str(exc)
    tools["ffmpeg"] = ffmpeg_info

    gpu_audio = _probe_gpu_audio_stack()
    tools["gpu_audio"] = gpu_audio

    tts_py = os.getenv("CITELINE_TTS_PYTHON", "")
    tts_script = os.getenv("CITELINE_TTS_SCRIPT", "")
    tools["tts"] = {
        "active_engine": "qwen3_tts",
        "gpu_python_configured": gpu_audio["gpu_python_configured"],
        "gpu_python_exists": gpu_audio["gpu_python_exists"],
        "cuda_available": gpu_audio["cuda_available"],
        "qwen_tts": gpu_audio["qwen_tts"],
        "qwen_asr": gpu_audio["qwen_asr"],
        "weights_ready": all(w.get("found") for w in gpu_audio["weights"].values()),
        "legacy_omnivoice_configured": bool(tts_py) and bool(tts_script),
    }

    try:
        import playwright  # noqa: F401

        pw_info: dict[str, Any] = {"installed": True}
    except ImportError:
        pw_info = {"installed": False}
    if deep and pw_info.get("installed"):
        try:
            from playwright.sync_api import sync_playwright

            with sync_playwright() as pw:
                browser = pw.chromium.launch(channel="msedge", headless=True)
                pw_info["msedge_launch"] = True
                browser.close()
        except Exception as exc:  # noqa: BLE001
            pw_info["msedge_launch"] = False
            pw_info["error"] = str(exc)[:200]
    tools["playwright"] = pw_info

    from citeline.runtime_deps import probe_agent_reach, probe_ytdlp

    tools["yt_dlp"] = probe_ytdlp()
    tools["agent_reach"] = probe_agent_reach()
    return tools


def _probe_llm_endpoints(cfg: CitelineConfig, *, deep: bool = False) -> dict[str, Any]:
    endpoints: list[tuple[str, str, str, str]] = []
    if cfg.llm_base_url and cfg.llm_api_key and cfg.llm_model:
        endpoints.append(("primary", cfg.llm_base_url, cfg.llm_api_key, cfg.llm_model))
    if cfg.llm_fallback_base_url and cfg.llm_fallback_api_key and cfg.llm_fallback_model:
        endpoints.append(("fallback", cfg.llm_fallback_base_url, cfg.llm_fallback_api_key, cfg.llm_fallback_model))
    report: dict[str, Any] = {}
    for label, base_url, api_key, model in endpoints:
        entry: dict[str, Any] = {"base_url": base_url, "model": model}
        if deep:
            try:
                headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
                resp = httpx.get(f"{base_url.rstrip('/')}/models", headers=headers, timeout=min(5.0, cfg.llm_timeout_sec))
                entry["reachable"] = resp.status_code < 400
                if not entry["reachable"]:
                    entry["error"] = f"HTTP {resp.status_code}"
            except Exception as exc:  # noqa: BLE001
                entry["reachable"] = False
                entry["error"] = str(exc)[:200]
        report[label] = entry
    return report


def run_doctor(
    cfg: CitelineConfig,
    *,
    env_file: Path = Path(".env"),
    client: httpx.Client | None = None,
    deep: bool = False,
) -> dict[str, Any]:
    """Probe local service endpoints and report readiness without touching archive data."""
    services = {
        "dailyhot": cfg.dailyhot_url,
        "wewe_rss": cfg.wewerss_url,
        "rsshub": cfg.rsshub_url,
        "bilinote": cfg.bilinote_url,
    }
    service_status: dict[str, dict[str, Any]] = {}
    from urllib.parse import urlparse

    for name, url in services.items():
        try:
            if client is not None:
                resp = client.get(url.rstrip("/") + "/")
            else:
                host = (urlparse(url).hostname or "").lower()
                is_local = host in ("localhost", "127.0.0.1", "::1")
                with httpx.Client(timeout=2.0, trust_env=not is_local) as local_http:
                    resp = local_http.get(url.rstrip("/") + "/")
            service_status[name] = {"url": url, "reachable": True, "status_code": resp.status_code}
        except Exception as exc:  # noqa: BLE001
            service_status[name] = {"url": url, "reachable": False, "error": str(exc)}

    return {
        "env_file_exists": env_file.is_file(),
        "llm_configured": bool(cfg.llm_base_url and cfg.llm_api_key and cfg.llm_model),
        "llm_model": cfg.llm_model or None,
        "llm_fallback_configured": bool(
            cfg.llm_fallback_base_url and cfg.llm_fallback_api_key and cfg.llm_fallback_model
        ),
        "llm_endpoints": _probe_llm_endpoints(cfg, deep=deep),
        "services": service_status,
        "toolchain": _probe_toolchain(deep=deep),
    }


def run_episode_command(
    cfg: CitelineConfig,
    spec_path: Path,
    *,
    stage: str = "all",
    snapshots: bool = True,
    auto_start: bool = True,
    cli_overrides: Optional[dict[str, Any]] = None,
) -> int:
    """Orchestrate snapshot -> produce (incl. publish pack) for one episode described by a YAML spec."""
    import yaml

    spec = yaml.safe_load(spec_path.read_text(encoding="utf-8")) or {}
    brief_entries = spec.get("briefs") or []
    if not brief_entries:
        print(json.dumps({"error": "episode spec requires a non-empty 'briefs' list"}, ensure_ascii=False))
        return 1
    if spec.get("polish_llm"):
        _cli_pkg().ensure_local_llm(cfg, auto_start=auto_start)
    base = spec_path.parent

    def _p(value: Any) -> Path:
        pth = Path(str(value))
        return pth if pth.is_absolute() else (Path.cwd() / pth)

    briefs: list[tuple[Path, Path]] = []
    for entry in brief_entries:
        if isinstance(entry, str):
            entry = {"brief": entry}
        bpath = _p(entry["brief"])
        ddir = _p(entry.get("data_dir") or spec.get("data_dir") or cfg.data_dir)
        briefs.append((bpath, ddir))

    out_dir = _p(spec.get("out_dir") or (base / "video"))

    if snapshots and spec.get("snapshots", True):
        from citeline.storage.snapshots import SnapshotStore

        snap_total = {"saved": 0, "skipped": 0, "failed": 0, "paywalled": 0}
        for bpath, ddir in briefs:
            brief = InvestigationBrief.model_validate_json(bpath.read_text(encoding="utf-8"))
            st = ArchiveStore(ddir)
            cited: list[str] = []
            for c in brief.claims:
                for cit in c.citations:
                    if cit.item_id not in cited:
                        cited.append(cit.item_id)
            items = [it for iid in cited if (it := st.get(iid)) is not None]
            res = SnapshotStore(st.root_dir).capture_batch(items)
            for k in snap_total:
                snap_total[k] += int(res.get(k, 0))
        print(json.dumps({"stage": "snapshot", **snap_total}, ensure_ascii=False))

    argv: list[str] = ["produce", "--stage", stage, "--out-dir", str(out_dir)]
    for bpath, ddir in briefs:
        argv += ["--brief", str(bpath), "--brief-data-dir", str(ddir)]
    argv += ["--profile", str(spec.get("profile", "reference"))]
    for key, flag in (
        ("episode_title", "--episode-title"),
        ("host_avatar", "--host-avatar"),
        ("tts_python", "--tts-python"),
        ("tts_script", "--tts-script"),
        ("voice", "--voice"),
        ("fps", "--fps"),
        ("max_claims", "--max-claims"),
        ("out_mp4", "--out-mp4"),
        ("whisper_model", "--whisper-model"),
    ):
        val = (cli_overrides or {}).get(key) or spec.get(key)
        if val not in (None, ""):
            argv += [flag, str(val)]
    for key, flag in (
        ("cover", "--cover"),
        ("force_cover", "--force-cover"),
        ("polish_llm", "--polish-llm"),
        ("prefer_snapshot", "--prefer-snapshot"),
        ("force_recapture", "--force-recapture"),
        ("reuse_script", "--reuse-script"),
        ("import_vo", "--import-vo"),
        ("approve_script", "--approve-script"),
        ("skip_approval_check", "--skip-approval-check"),
        ("skip_tts", "--skip-tts"),
        ("skip_live_shot", "--skip-live-shot"),
        ("no_align_whisper", "--no-align-whisper"),
        ("allow_archive_topic", "--allow-archive-topic"),
        ("allow_ugc_sources", "--allow-ugc-sources"),
    ):
        if (cli_overrides or {}).get(key) or spec.get(key):
            argv.append(flag)
    return _cli_pkg().main(argv)


def run_investigate_command(
    *,
    store: ArchiveStore,
    llm: LLMClient,
    topic_id: str,
    title: str,
    keyword: str | None = None,
    source_urls: list[str] | None = None,
    max_items: int = 5,
    mode: str = "reference",
    web_supplement: bool = False,
    brief_out: Path | None = None,
    markdown_out: Path | None = None,
) -> int:
    """Execute 02_investigate pipeline and print structured JSON outcome."""
    all_items = prefilter_items(store.list_all())

    def _norm_url(u: str) -> str:
        return (u or "").split("#", 1)[0].strip().rstrip("/").lower()

    pinned_urls = {_norm_url(u) for u in (source_urls or []) if _norm_url(u)}
    pinned: list[Any] = []
    pinned_ids: set[str] = set()
    if pinned_urls:
        for it in all_items:
            if _norm_url(it.url) in pinned_urls:
                pinned.append(it)
                pinned_ids.add(it.item_id)

    kw_matches: list[Any] = []
    if keyword:
        def _title_bigrams(txt: str) -> set[str]:
            clean = re.sub(r"[^\u4e00-\u9fffA-Za-z0-9]+", "", txt or "")
            return {clean[i : i + 2] for i in range(len(clean) - 1)} if len(clean) >= 2 else set()

        topic_bg = _title_bigrams(title)
        for it in all_items:
            if it.item_id in pinned_ids:
                continue
            if not (keyword in (it.title or "") or keyword in it.raw_text):
                continue
            # When explicit source URLs are pinned, guard against broad keyword drift pulling unrelated stories
            if pinned and topic_bg:
                cand_bg = _title_bigrams(it.title or "")
                overlap = len(topic_bg & cand_bg) / max(1, min(len(topic_bg), len(cand_bg))) if cand_bg else 0.0
                if overlap < 0.22:
                    continue
            kw_matches.append(it)

    if pinned:
        # Pinned card URLs always come first (zero drift, never 0-hit), topped up by keyword matches
        items = pinned + kw_matches
    elif keyword:
        items = kw_matches
    else:
        items = all_items
    retriever = (
        CompositeRetriever([ArchiveRuleRetriever(store), GovWebRetriever()])
        if web_supplement
        else ArchiveRuleRetriever(store)
    )
    outcome = Investigator(store=store, llm=llm, max_retries=1).investigate(
        topic_id=topic_id,
        title=title,
        items=items,
        max_items=max_items,
        retriever=retriever,
        detect_shifts=(mode == "deep_dive"),
        supplemental_hints=[keyword] if keyword else None,
        mode=mode,  # type: ignore[arg-type]
    )
    if outcome.passed and outcome.brief is not None:
        if brief_out is not None:
            brief_out.write_text(outcome.brief.model_dump_json(indent=2), encoding="utf-8")
        if markdown_out is not None:
            markdown_out.write_text(
                render_brief_markdown(outcome.brief, store, outcome.gate_result),
                encoding="utf-8",
            )
    payload = {
        "passed": outcome.passed,
        "attempts": outcome.attempts,
        "error": outcome.error,
        "verified_claims": outcome.gate_result.verified_claims if outcome.gate_result else 0,
        "violations": [
            {"claim_id": v.claim_id, "reason": v.reason}
            for v in (outcome.gate_result.violations if outcome.gate_result else [])
        ],
    }
    print(json.dumps(payload, ensure_ascii=False))
    return 0 if outcome.passed else 2


def run_pipeline_command(
    *,
    store: ArchiveStore,
    llm: LLMClient,
    adapters: list | None = None,
    keywords: tuple[str, ...] | None = None,
    briefs_dir: Path,
    top_k: int = 2,
    max_items: int = 5,
    web_supplement: bool = False,
) -> int:
    """Orchestrate collect (optional) -> funnel -> top-K investigate -> briefs_dir."""
    collect_summary = None
    if adapters:
        stats = CollectRunner(store).run(adapters)
        collect_summary = {
            "fetched": stats.fetched,
            "saved": stats.saved,
            "skipped": stats.skipped_duplicates,
            "errors": stats.errors,
        }

    items = prefilter_items(store.list_all())
    clusters = detect_resonance(items, keywords=keywords) if keywords else detect_resonance(items)
    scorer = RuleBasedTopicScorer()
    clusters.sort(key=lambda c: scorer.score(c), reverse=True)

    briefs_dir.mkdir(parents=True, exist_ok=True)
    retriever = (
        CompositeRetriever([ArchiveRuleRetriever(store), GovWebRetriever()])
        if web_supplement
        else ArchiveRuleRetriever(store)
    )
    investigator = Investigator(store=store, llm=llm, max_retries=1)

    generated: list[dict[str, Any]] = []
    for idx, cluster in enumerate(clusters[: max(top_k, 0)], start=1):
        topic_id = f"topic-{idx:02d}"
        title = f"{cluster.keyword}专题核查"
        outcome = investigator.investigate(
            topic_id=topic_id,
            title=title,
            items=cluster.items,
            max_items=max_items,
            retriever=retriever,
            detect_shifts=True,
            supplemental_hints=[cluster.keyword],
        )
        brief_file = briefs_dir / f"{topic_id}.brief.json"
        md_file = briefs_dir / f"{topic_id}.review.md"
        if outcome.passed and outcome.brief is not None:
            brief_file.write_text(outcome.brief.model_dump_json(indent=2), encoding="utf-8")
            md_file.write_text(
                render_brief_markdown(outcome.brief, store, outcome.gate_result),
                encoding="utf-8",
            )
        generated.append(
            {
                "keyword": cluster.keyword,
                "score": scorer.score(cluster),
                "passed": outcome.passed,
                "brief": str(brief_file) if outcome.passed else None,
                "verified_claims": outcome.gate_result.verified_claims if outcome.gate_result else 0,
            }
        )

    print(
        json.dumps(
            {
                "collect": collect_summary,
                "clusters_found": len(clusters),
                "generated": generated,
            },
            ensure_ascii=False,
        )
    )
    return 0
