"""Lightweight CLI entrypoint for Citeline."""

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
from citeline.runtime_deps import ensure_collect_services, ensure_local_llm
from citeline.investigate.factgate import FactGate
from citeline.investigate.funnel import RuleBasedTopicScorer, detect_resonance, prefilter_items
from citeline.investigate.investigator import ArchiveRuleRetriever, Investigator
from citeline.investigate.llm import LLMClient, OpenAICompatibleClient, build_llm_client, build_synth_llm_client
from citeline.investigate.renderer import render_brief_markdown
from citeline.investigate.web_retriever import CompositeRetriever, GovWebRetriever
from citeline.schema.models import InvestigationBrief
from citeline.storage.archive import ArchiveStore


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


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="citeline", description="Citeline evidence-first workflow CLI")
    sub = parser.add_subparsers(dest="command", required=True)

    p_collect = sub.add_parser("collect", help="Run enabled 01_collect adapters")
    p_collect.add_argument("--sources", type=Path, required=True, help="Path to sources YAML")
    p_collect.add_argument("--data-dir", type=Path, default=None, help="Override data directory")
    p_collect.add_argument("--strict", action="store_true", help="Exit non-zero if any source adapter fails")
    p_collect.add_argument("--no-snapshots", action="store_true", help="Skip saving anti-deletion local webpage snapshots")
    p_collect.add_argument("--no-playwright-snapshots", action="store_true", help="Save raw HTML snapshots via httpx instead of MHTML via Playwright")
    p_collect.add_argument("--no-auto-start", action="store_true", help="Do not auto-start stopped local Docker collect containers")

    p_snap = sub.add_parser("snapshot", help="Archive local anti-deletion MHTML/HTML webpage snapshots for stored items")
    p_snap.add_argument("--data-dir", type=Path, default=None, help="Archive data directory")
    p_snap.add_argument("--brief", type=Path, action="append", default=None, help="Optional brief JSON(s) to snapshot only cited items")
    p_snap.add_argument("--force", action="store_true", help="Recapture snapshots even if already archived")
    p_snap.add_argument("--no-playwright", action="store_true", help="Fallback to raw HTML via httpx instead of Playwright MHTML")

    p_funnel = sub.add_parser("funnel", help="Run 02_investigate topic selection funnel")
    p_funnel.add_argument("--data-dir", type=Path, default=None, help="Archive data directory")
    p_funnel.add_argument("--keywords", type=Path, default=None, help="Optional keywords YAML")

    p_probe = sub.add_parser("probe-sources", help="Probe configured 01_collect source routes for reachability and item count")
    p_probe.add_argument("--sources", type=Path, required=True, help="Path to sources YAML")
    p_probe.add_argument("--include-disabled", action="store_true", help="Also probe disabled entries")
    p_probe.add_argument("--no-auto-start", action="store_true", help="Do not auto-start stopped local Docker containers")

    p_reach = sub.add_parser("reach", help="On-demand read-only platform lookup via optional agent-reach==1.6.1")
    p_reach.add_argument("reach_mode", choices=("read", "search"), help="On-demand action: 'read' a URL or 'search' a platform")
    p_reach.add_argument("target", help="URL (for read) or channel name like bilibili/youtube/xueqiu/reddit/v2ex (for search)")
    p_reach.add_argument("query", nargs="?", default="", help="Search query when reach_mode is 'search'")
    p_reach.add_argument("--limit", type=int, default=5, help="Max items for search (default: 5)")
    p_reach.add_argument("--backend", default=None, help="Optional backend override (e.g. public-web)")
    p_reach.add_argument("--data-dir", type=Path, default=None, help="Archive data directory (used when --save is set)")
    p_reach.add_argument("--save", action="store_true", help="Save fetched items into ArchiveStore")

    p_short = sub.add_parser("shortlist", help="Build ranked event-level topic shortlist (and Markdown sheet) from archived items")
    p_short.add_argument("--data-dir", type=Path, default=None, help="Archive data directory")
    p_short.add_argument("--sources", type=Path, default=None, help="Optional sources YAML to collect before building shortlist")
    p_short.add_argument("--track", choices=("reference", "deep_dive"), default="reference", help="Editorial track: 'reference' (briefs) or 'deep_dive' (weekend deep-dive)")
    p_short.add_argument("--top-k", type=int, default=None, help="Maximum candidate topics to output (default: 18 for reference, 8 for deep_dive)")
    p_short.add_argument("--pack-size", type=int, default=None, help="Target episode pack size (for reference: default 6, clamped to 5..7)")
    p_short.add_argument("--window-hours", type=int, default=None, help="Event clustering time window in hours (default: 72 for reference, 168 for deep_dive)")
    p_short.add_argument("--max-age-days", type=int, default=None, help="Freshness cutoff in days (default: 3 for reference, 45 for deep_dive)")
    p_short.add_argument("--history-root", type=Path, default=None, help="Optional studio_episodes directory for anti-duplicate demotion (auto-detects data/studio_episodes)")
    p_short.add_argument("--exclude-episode", default=None, help="Optional current episode_id to exclude from history anti-duplicate matching")
    p_short.add_argument("--out-md", type=Path, default=None, help="Optional output Markdown path (default: <data_dir>/shortlist.md or shortlist_deep_dive.md)")
    p_short.add_argument("--memory-db", type=Path, default=None, help="Optional SQLite channel memory DB path (default: data/memory/channel_memory.db)")
    p_short.add_argument("--llm-judge", action="store_true", help="Run Stage 2 local Ollama editorial judge on Stage 1 Top 20")
    p_short.add_argument("--synthesize", action="store_true", help="Run Stage 3 cross-story deep-dive proposal synthesis (uses CITELINE_SYNTH_LLM_* if configured, else primary LLM)")
    p_short.add_argument("--export-synth-pack", type=Path, default=None, help="Export compact Stage-3 candidate JSON pack for external strong models (e.g. subq-savant-1.4)")
    p_short.add_argument("--import-proposals", type=Path, default=None, help="Import externally synthesized Stage-3 proposals JSON and render into shortlist Markdown")
    p_short.add_argument("--benchmark", type=Path, default=Path("data/benchmark/golden_topics.json"), help="Optional golden benchmark JSON for Stage 2/3 style reference")
    p_short.add_argument("--no-auto-start", action="store_true", help="Do not auto-start stopped local Docker containers or Ollama")

    p_sync_bm = sub.add_parser("sync-benchmark", help="Sync golden Reference-Info & Bedtime News topics from GitHub archive")
    p_sync_bm.add_argument("--show", choices=("all", "reference", "main"), default="all", help="Which show benchmark to sync: 'all' (default), 'reference', or 'main'")
    p_sync_bm.add_argument("--ref-count", type=int, default=None, help="Number of latest Reference-Info episodes to sync (default: 40 for all, 50 for --show reference)")
    p_sync_bm.add_argument("--reference-episodes", type=int, default=None, help="Alias for --ref-count when syncing Reference-Info episodes")
    p_sync_bm.add_argument("--main-count", type=int, default=20, help="Number of latest Bedtime News episodes to sync (default: 20)")
    p_sync_bm.add_argument("--out", type=Path, default=None, help="Output benchmark JSON path (defaults to data/benchmark/reference_golden_topics.json for --show reference, else data/benchmark/golden_topics.json)")
    p_sync_bm.add_argument("--proxy", default=None, help="Optional HTTP proxy URL (e.g. http://127.0.0.1:7896)")

    p_eval = sub.add_parser("eval-shortlist", help="Evaluate shortlist ranking precision and noise leakage against golden benchmark")
    p_eval.add_argument("--benchmark", type=Path, default=Path("data/benchmark/golden_topics.json"), help="Path to synced golden_topics.json")
    p_eval.add_argument("--data-dir", type=Path, default=None, help="Archive directory supplying real negative/noise items")
    p_eval.add_argument("--track", choices=("reference", "deep_dive", "both"), default="both", help="Track(s) to evaluate against Reference-Info / Bedtime News golden sets")
    p_eval.add_argument("--top-k", type=int, default=10, help="Top-K cutoff for evaluation (default: 10)")
    p_eval.add_argument("--samples", type=int, default=12, help="Number of positives and negatives to mix (default: 12)")
    p_eval.add_argument("--llm-judge", action="store_true", help="Evaluate with Stage 2 local Ollama editorial judge")
    p_eval.add_argument("--no-auto-start", action="store_true", help="Do not auto-start local Ollama")

    p_verify = sub.add_parser("verify", help="Verify an InvestigationBrief JSON via FactGate")
    p_verify.add_argument("--brief", type=Path, required=True, help="Path to InvestigationBrief JSON")
    p_verify.add_argument("--data-dir", type=Path, default=None, help="Archive data directory")
    p_verify.add_argument("--markdown-out", type=Path, default=None, help="Optional output Markdown path")

    p_inv = sub.add_parser("investigate", help="Synthesize L1-L3 brief from archive and enforce FactGate")
    p_inv.add_argument("--topic-id", required=True, help="Unique topic identifier")
    p_inv.add_argument("--title", required=True, help="Human-readable investigation title")
    p_inv.add_argument("--keyword", default=None, help="Optional keyword filter on archived raw_text")
    p_inv.add_argument("--source-url", action="append", default=[], help="Exact archived source URL(s) to pin as primary evidence (repeatable)")
    p_inv.add_argument("--max-items", type=int, default=5, help="Maximum archived items passed to LLM (default: 5)")
    p_inv.add_argument("--mode", choices=("reference", "deep_dive"), default="reference", help="Investigation mode: 'reference' or 'deep_dive' (3-question inquiry + data cards)")
    p_inv.add_argument("--web-supplement", action="store_true", help="Enable proactive public .gov.cn web retrieval for L2/L3 gaps")
    p_inv.add_argument("--data-dir", type=Path, default=None, help="Archive data directory")
    p_inv.add_argument("--brief-out", type=Path, default=None, help="Optional output brief JSON path")
    p_inv.add_argument("--markdown-out", type=Path, default=None, help="Optional output Markdown path")
    p_inv.add_argument("--no-auto-start", action="store_true", help="Do not auto-start local Ollama when unreachable")

    p_doc = sub.add_parser("doctor", help="Check .env, LLM config, local services, and production toolchain")
    p_doc.add_argument("--env-file", type=Path, default=Path(".env"), help="Path to .env file")
    p_doc.add_argument("--deep", action="store_true", help="Also launch Edge via Playwright and probe LLM endpoints with a tiny JSON call")

    sub.add_parser("up", help="Preflight and auto-start local Docker collect containers and local Ollama")

    p_ep = sub.add_parser("episode", help="One-command episode: snapshot -> produce -> publish pack from an episode YAML")
    p_ep.add_argument("--spec", type=Path, required=True, help="Episode YAML (profile, briefs, out_dir, options)")
    p_ep.add_argument("--stage", choices=("script", "review", "audio", "all"), default="all", help="Execution gate passed to produce")
    p_ep.add_argument("--no-snapshots", action="store_true", help="Skip the pre-produce webpage snapshot step")
    p_ep.add_argument("--no-auto-start", action="store_true", help="Do not auto-start local Ollama when polish_llm is enabled")
    p_ep.add_argument("--reuse-script", action="store_true", help="Reuse existing script.json (SSOT) in out_dir")
    p_ep.add_argument("--import-vo", action="store_true", help="With --reuse-script, sync manual edits from vo_lines.txt")
    p_ep.add_argument("--approve-script", action="store_true", help="Record approval.json v2 for current script.json")
    p_ep.add_argument("--skip-approval-check", action="store_true", help="Bypass approval.json check (tests/CI only)")
    p_ep.add_argument("--skip-tts", action="store_true", help="Reuse existing vo.wav/timeline.json")
    p_ep.add_argument("--skip-live-shot", action="store_true", help="Force editorial_html cards without live webpage fetch")
    p_ep.add_argument("--no-align-whisper", action="store_true", help="Skip post-TTS subtitle alignment")
    p_ep.add_argument("--whisper-model", default=None, help="Override Whisper alignment model size")

    p_studio = sub.add_parser("studio", help="Launch Citeline Studio all-in-one local web workbench")
    p_studio.add_argument("--host", default="127.0.0.1", help="Bind host (default: 127.0.0.1)")
    p_studio.add_argument("--port", type=int, default=8766, help="Local HTTP port (default: 8766)")
    p_studio.add_argument("--no-open", action="store_true", help="Do not auto-open browser")

    p_run = sub.add_parser("run", help="Run daily pipeline: optional collect -> funnel -> top-K investigate")
    p_run.add_argument("--sources", type=Path, default=None, help="Optional sources YAML to collect before funnel")
    p_run.add_argument("--keywords", type=Path, default=None, help="Optional keywords YAML for funnel")
    p_run.add_argument("--data-dir", type=Path, default=None, help="Archive data directory")
    p_run.add_argument("--briefs-dir", type=Path, default=None, help="Output directory for generated briefs")
    p_run.add_argument("--top-k", type=int, default=2, help="Number of top funnel clusters to investigate (default: 2)")
    p_run.add_argument("--max-items", type=int, default=5, help="Maximum archived items per topic (default: 5)")
    p_run.add_argument("--web-supplement", action="store_true", help="Enable proactive public .gov.cn web retrieval")
    p_run.add_argument("--no-auto-start", action="store_true", help="Do not auto-start stopped local Docker services or Ollama")

    p_prod = sub.add_parser("produce", help="Run 03_produce: script -> TTS -> evidence cards -> MP4")
    p_prod.add_argument("--brief", type=Path, action="append", required=True, help="Verified InvestigationBrief JSON (repeatable for multi-topic episodes)")
    p_prod.add_argument("--data-dir", type=Path, default=None, help="Default archive data directory")
    p_prod.add_argument("--brief-data-dir", type=Path, action="append", default=None, help="Optional per-brief archive data directory (matching --brief order)")
    p_prod.add_argument("--out-dir", type=Path, default=None, help="Output directory for video artifacts")
    p_prod.add_argument("--out-mp4", type=Path, default=None, help="Optional final MP4 output path")
    p_prod.add_argument("--episode-title", default=None, help="Optional title override for multi-topic episodes")
    p_prod.add_argument("--profile", default="reference", help="Show profile name ('reference', 'deep_dive') or custom YAML/JSON path")
    p_prod.add_argument("--cover", action="store_true", help="Also generate 16:9 + 4:3 broadcast cover PNGs")
    p_prod.add_argument("--cover-line1", default=None, help="Optional manual override for cover headline line 1")
    p_prod.add_argument("--cover-line2", default=None, help="Optional manual override for cover headline line 2")
    p_prod.add_argument("--cover-badge", default=None, help="Optional tilted issue badge text (e.g. 引线简报第5期)")
    p_prod.add_argument("--cover-bg", type=Path, default=None, help="Optional custom background image for the cover inner frame")
    p_prod.add_argument("--host-avatar", type=Path, default=None, help="Optional host avatar/sticker PNG for badge and cover")
    p_prod.add_argument("--tts-python", default=None, help="Override TTS python executable")
    p_prod.add_argument("--tts-script", default=None, help="Override TTS script path")
    p_prod.add_argument("--voice", default=None, help="TTS voice name (default: female_news_low / male_young_low)")
    p_prod.add_argument("--fps", type=int, default=30, help="Output video FPS (default: 30)")
    p_prod.add_argument("--max-claims", type=int, default=None, help="Override max claims per topic (default: from ShowProfile feature/brief caps)")
    p_prod.add_argument("--polish-llm", action="store_true", help="Polish spoken narration with configured LLM (zero-hallucination guarded)")
    p_prod.add_argument("--reuse-script", action="store_true", help="Reuse existing script.json (SSOT) instead of regenerating via LLM")
    p_prod.add_argument("--import-vo", action="store_true", help="Explicitly reverse-sync manual vo_lines.txt edits back into script.json")
    p_prod.add_argument("--max-news-age-days", type=int, default=90, help="Reject stale non-news briefs older than N days (default: 90)")
    p_prod.add_argument("--allow-archive-topic", action="store_true", help="Bypass recency/news-worthiness gate for historical retrospectives")
    p_prod.add_argument("--skip-tts", action="store_true", help="Reuse existing vo.wav and timeline.json in out-dir")
    p_prod.add_argument("--skip-live-shot", action="store_true", help="Render evidence cards without fetching live URLs")
    p_prod.add_argument(
        "--stage",
        choices=("script", "review", "audio", "all"),
        default="all",
        help="Execution gate: 'script' (text + eval + review_pack), 'review' (shots + review_board), 'audio' (TTS vo.wav audit only), or 'all' (full render)",
    )
    p_prod.add_argument("--allow-ugc-sources", action="store_true", help="Allow unverified personal UGC/repost sources")
    p_prod.add_argument("--force-recapture", action="store_true", help="Ignore cached evidence card PNGs and recapture live pages")
    p_prod.add_argument("--prefer-snapshot", action="store_true", help="Prefer local archived MHTML/HTML snapshots over live URLs when cropping cards")
    p_prod.add_argument("--no-align-whisper", action="store_true", help="Disable automatic Faster-Whisper subtitle timestamp alignment")
    p_prod.add_argument("--whisper-model", default="base", help="Faster-Whisper model size for subtitle alignment (default: base)")
    p_prod.add_argument("--approve-script", action="store_true", help="Write SHA-256 script approval record (approval.json) for current script.json")
    p_prod.add_argument("--skip-approval-check", action="store_true", help="Bypass script approval gate for preview/testing runs")

    p_pub = sub.add_parser("publish-pack", help="Export Bilibili description (timestamps + per-story URLs) and source audit pack")
    p_pub.add_argument("--out-dir", type=Path, required=True, help="Episode output directory containing script.json and manifest.json")
    p_pub.add_argument("--brief", type=Path, action="append", required=True, help="Brief JSON(s) in episode order")
    p_pub.add_argument("--data-dir", type=Path, default=None, help="Default archive data directory")
    p_pub.add_argument("--brief-data-dir", type=Path, action="append", default=None, help="Optional per-brief archive data directory")

    p_rerender = sub.add_parser("rerender", help="Hot-rerender MP4 after card edits (auto-refreshes manifest base64 images, skips TTS)")
    p_rerender.add_argument("--out-dir", type=Path, required=True, help="Episode output directory containing manifest.json and evidence_cards/")
    p_rerender.add_argument("--out-mp4", type=Path, default=None, help="Optional output MP4 path (defaults to existing *.mp4 or <topic_id>.mp4)")
    p_rerender.add_argument("--fps", type=int, default=30, help="Output video FPS (default: 30)")

    p_jy = sub.add_parser(
        "export-jianying",
        help="Export a rendered video directory into a decoupled multi-track JianYing Pro draft",
    )
    p_jy.add_argument("--out-dir", type=Path, required=True, help="Video output directory containing manifest.json & WAV")
    p_jy.add_argument("--draft-name", default=None, help="Target JianYing draft folder name")
    p_jy.add_argument("--drafts-dir", type=Path, default=None, help="JianYing drafts root directory (or CITELINE_JIANYING_DRAFTS_DIR)")
    p_jy.add_argument("--host-avatar", type=Path, default=None, help="Optional host avatar image path")
    p_jy.add_argument("--align-whisper", action="store_true", help="Refine subtitle timestamps via local Faster-Whisper before export")
    p_jy.add_argument("--whisper-model", default="base", help="Faster-Whisper model size (default: base)")

    p_er = sub.add_parser(
        "eval-recall",
        help="Audit Reference-Info (参考信息) story recall against local archive, shortlist & dead sources",
    )
    p_er.add_argument("--episodes", type=int, default=3, help="Number of latest Reference-Info episodes to audit (default: 3)")
    p_er.add_argument("--data-dir", type=Path, default=None, help="Archive data directory (default: data/brief_live)")
    p_er.add_argument("--sources", type=Path, default=None, help="Optional sources YAML to detect zero-output dead routes")
    p_er.add_argument("--benchmark", type=Path, default=Path("data/benchmark/reference_golden_topics.json"), help="Optional offline benchmark fallback JSON")
    p_er.add_argument("--top-k", type=int, default=18, help="Shortlist Top-K cutoff for recall evaluation (default: 18)")
    p_er.add_argument("--max-age-days", type=int, default=7, help="Recency window in days for shortlist recall (default: 7)")
    p_er.add_argument("--offline", action="store_true", help="Use local benchmark JSON only without fetching GitHub")

    p_ops = sub.add_parser(
        "ops",
        help="Bilibili creator operations: QR login, session check, analytics pull, guarded draft/publish",
    )
    p_ops.add_argument("ops_action", choices=("login", "check", "analytics", "publish"), help="Operations action")
    p_ops.add_argument("--platform", choices=("bilibili",), default="bilibili", help="Target creator platform (default: bilibili)")
    p_ops.add_argument("--data-dir", type=Path, default=None, help="Base data directory (state stored in <data-dir>/ops_state)")
    p_ops.add_argument("--out-dir", type=Path, default=None, help="Video output directory for publish action")
    p_ops.add_argument("--episode-id", default=None, help="Unique episode ID for anti-double-publish lock")
    p_ops.add_argument("--title", default=None, help="Bilibili video title (<= 80 chars)")
    p_ops.add_argument("--tags", default="", help="Comma-separated Bilibili tags (max 10)")
    p_ops.add_argument("--mode", choices=("draft", "publish"), default="draft", help="Upload mode (default: draft)")
    p_ops.add_argument("--dry-run", action="store_true", help="Run preflight & idempotency checks without opening browser")
    p_ops.add_argument("--force", action="store_true", help="Bypass anti-double-publish lock")
    p_ops.add_argument("--allow-high-risk", action="store_true", help="Override high-risk compliance warning")
    p_ops.add_argument("--timeout", type=int, default=180, help="QR login wait timeout in seconds (default: 180)")

    p_handoff = sub.add_parser(
        "handoff",
        help="Generate structured dual-loop handoff sheets (04_code_audit.md for outer-loop review)",
    )
    p_handoff.add_argument("handoff_action", choices=("audit",), help="Handoff sheet action")
    p_handoff.add_argument("--base", default="main", help="Base git ref for diff/log (default: main)")
    p_handoff.add_argument("--head", default="HEAD", help="Head git ref for diff/log (default: HEAD)")
    p_handoff.add_argument("--out", type=Path, required=True, help="Output markdown path for 04_code_audit.md")

    p_mem = sub.add_parser(
        "memory",
        help="Bi-temporal cross-episode memory & prediction ledger: ingest, recall, ledger, resolve, set-bvid, stats",
    )
    p_mem.add_argument(
        "memory_action",
        choices=("ingest", "recall", "ledger", "resolve", "set-bvid", "stats"),
        help="Memory system action",
    )
    p_mem.add_argument("--db", type=Path, default=None, help="Path to SQLite memory DB (default: data/memory/channel_memory.db)")
    p_mem.add_argument("--episode-dir", type=Path, default=None, help="Episode directory to ingest")
    p_mem.add_argument("--show", choices=("guancha", "jianbao", "brief"), default="guancha", help="Show type for ingest / set-bvid")
    p_mem.add_argument("--episode-id", default=None, help="Episode ID (for ingest / set-bvid / exclude)")
    p_mem.add_argument("--episode-num", type=int, default=None, help="Issue number (for ingest)")
    p_mem.add_argument("--bvid", default="", help="Bilibili BV ID (for ingest / set-bvid)")
    p_mem.add_argument("--query", default="", help="New topic or news text to recall related prior episodes")
    p_mem.add_argument("--top-k", type=int, default=3, help="Max related episodes to recall (default: 3)")
    p_mem.add_argument("--out", type=Path, default=None, help="Optional Markdown output path (for recall / ledger)")
    p_mem.add_argument("--status", choices=("open", "verified", "falsified", "superseded", "all"), default="open", help="Claim status filter or target status")
    p_mem.add_argument("--claim-id", type=int, default=None, help="Claim ID to resolve")
    p_mem.add_argument("--by-episode", default="", help="Episode ID that verified/falsified a prior claim")
    p_mem.add_argument("--note", default="", help="Resolution note (for resolve)")

    p_comm = sub.add_parser(
        "commentary",
        help="Long-form commentary (《引线观察》) tools: approve, audio, cover, resolve-urls, retro, publish-pack, fix-subtitles, visual-gate, render",
    )
    p_comm.add_argument(
        "commentary_action",
        choices=("approve", "audio", "cover", "resolve-urls", "retro", "publish-pack", "fix-subtitles", "visual-gate", "render", "handoff", "build-assets"),
        help="Commentary pipeline action",
    )
    p_comm.add_argument("--handoff-stage", choices=("script", "video"), default="script", help="Handoff sheet stage (for handoff)")
    p_comm.add_argument("--handoff-dir", type=Path, default=None, help="Optional output dir for commentary handoff sheets")
    p_comm.add_argument("--spec", type=Path, default=None, help="Declarative cards_spec.yaml/json path (for build-assets)")
    p_comm.add_argument("--force", action="store_true", help="Force re-capturing existing official_redline cards (for build-assets)")
    p_comm.add_argument("--only", type=str, default=None, help="Rebuild only a single card_id (for build-assets)")
    p_comm.add_argument("--approval-stage", choices=("script", "review"), default="script", help="Approval gate stage (for approve)")
    p_comm.add_argument("--note", type=str, default="", help="Human approval note (for approve)")
    p_comm.add_argument("--skip-approval-check", action="store_true", help="Bypass approval.json gate (for automated tests / previews)")
    p_comm.add_argument("--facts", type=Path, default=None, help="Path to verified_facts.json (for publish-pack)")
    p_comm.add_argument("--blurb", type=str, default="", help="Optional summary blurb for Bilibili description (for publish-pack)")
    p_comm.add_argument("--bootstrap", action="store_true", help="Bootstrap living commentary_rubric.json from synced 《睡前消息》 archive (for retro)")
    p_comm.add_argument("--benchmark", type=Path, default=Path("data/benchmark/golden_topics.json"), help="Path to golden_topics.json (for retro)")
    p_comm.add_argument("--rubric", type=Path, default=Path("data/benchmark/commentary_rubric.json"), help="Path to living commentary_rubric.json (for retro)")
    p_comm.add_argument("--our-topics", type=Path, default=None, help="JSON file of our candidate/episode topics (for retro)")
    p_comm.add_argument("--peer-count", type=int, default=10, help="Number of latest peer episodes to compare against (for retro)")
    p_comm.add_argument("--apply", action="store_true", help="Apply bounded weight updates to commentary_rubric.json (for retro)")
    p_comm.add_argument("--input", type=Path, default=None, help="Input JSON/TXT file containing URLs (for resolve-urls)")
    p_comm.add_argument("--url", action="append", default=None, help="Redirect URL to resolve (repeatable, for resolve-urls)")
    p_comm.add_argument("--proxy", type=str, default=None, help="Optional HTTP/HTTPS proxy URL (e.g. http://127.0.0.1:7897) for resolve-urls")
    p_comm.add_argument("--all-urls", action="store_true", help="Resolve all HTTP URLs in JSON, not only grounding redirect wrappers")
    p_comm.add_argument("--script", type=Path, default=None, help="Dual-host Markdown script path (for audio)")
    p_comm.add_argument("--out-dir", type=Path, default=None, help="Output directory (for audio)")
    p_comm.add_argument("--profile", type=Path, default=None, help="Commentary YAML profile path (default: profiles/yinxian_guancha.yaml)")
    p_comm.add_argument("--pron-dict", type=Path, default=None, help="Optional episode pronunciation dictionary JSON/YAML (for audio)")
    p_comm.add_argument("--omnivoice-python", type=str, default=None, help="OmniVoice Python executable (or env CITELINE_OMNIVOICE_PYTHON)")
    p_comm.add_argument("--omnivoice-tts", type=str, default=None, help="OmniVoice tts.py path (or env CITELINE_OMNIVOICE_TTS)")
    p_comm.add_argument("--topic", type=str, default="", help="Episode topic title (for audio / cover Banana prompt)")
    p_comm.add_argument("--no-whisper", action="store_true", help="Skip Faster-Whisper / forced alignment (for audio)")
    p_comm.add_argument("--align-backend", choices=("auto", "qwen3", "whisper"), default="auto", help="Subtitle alignment backend (for audio)")
    p_comm.add_argument("--external-audio", type=Path, default=None, help="Human-recorded WAV/MP3 path to skip TTS and relay directly to alignment (for audio)")
    p_comm.add_argument("--headline", type=str, default="", help="Primary poster headline (for cover)")
    p_comm.add_argument("--sub-headline", type=str, default="", help="Secondary poster headline (for cover)")
    p_comm.add_argument("--badge", type=str, default="", help="Top-left issue badge text (for cover, default: 引线观察)")
    p_comm.add_argument("--bg-image", type=Path, default=None, help="Web Nano Banana generated background PNG/JPG (for cover)")
    p_comm.add_argument("--host-sticker", type=Path, default=None, help="Primary host sticker PNG (for cover)")
    p_comm.add_argument("--cohost-sticker", type=Path, default=None, help="Optional co-host sticker PNG (for cover)")
    p_comm.add_argument("--out-4x3", type=Path, default=None, help="Optional explicit 4:3 cover output path (for cover)")
    p_comm.add_argument("--visual-metaphor", type=str, default="", help="Scene description for exporting web Nano Banana background prompt")
    p_comm.add_argument("--export-banana-prompt", action="store_true", help="Print ready-to-paste web Nano Banana cover background prompt and exit")
    p_comm.add_argument("--manifest", type=Path, default=None, help="Path to vo_manifest JSON (for fix-subtitles / render)")
    p_comm.add_argument("--out", type=Path, default=None, help="Output file path (JSON for fix-subtitles, MP4 for render)")
    p_comm.add_argument("--max-len", type=int, default=29, help="Max single-line semantic length (default: 29)")
    p_comm.add_argument("--cards-dir", type=Path, default=None, help="Directory of standard 1920x1080 editorial cards (for visual-gate)")
    p_comm.add_argument("--charts-dir", type=Path, default=None, help="Directory of native 1560x796 dense charts (for visual-gate)")
    p_comm.add_argument("--report", type=Path, default=None, help="Optional JSON report output path (for visual-gate)")
    p_comm.add_argument("--episode-dir", type=Path, default=None, help="Episode working directory (for render)")
    p_comm.add_argument("--storyboard", type=Path, default=None, help="Storyboard JSON path (default: <episode-dir>/storyboard.json)")
    p_comm.add_argument("--audio", type=Path, default=None, help="Override master WAV path (for render)")
    p_comm.add_argument("--start-sec", type=float, default=0.0, help="Clip start timestamp in seconds (for preview render)")
    p_comm.add_argument("--duration-sec", type=float, default=None, help="Clip duration in seconds (omit for full episode)")

    p_gzh = sub.add_parser(
        "gzh",
        help="WeChat Official Account (公众号) workflow: pack (export cloud-agent source pack), render (Markdown -> WeChat inline HTML + charts), draft (push to MP draft box)",
    )
    p_gzh.add_argument("gzh_action", choices=("pack", "render", "draft"), help="WeChat Official Account action")
    p_gzh.add_argument("--data-dir", type=Path, default=Path("data/brief_live"), help="Archive directory (for pack)")
    p_gzh.add_argument("--brief", type=Path, action="append", default=None, help="Optional brief JSON(s) to pack cited items (for pack)")
    p_gzh.add_argument("--limit", type=int, default=15, help="Max archived articles to export (for pack)")
    p_gzh.add_argument("--min-chars", type=int, default=180, help="Min article body chars (for pack)")
    p_gzh.add_argument("--out", type=Path, default=None, help="Output Markdown pack file path (for pack)")
    p_gzh.add_argument("--date", type=str, default=None, help="Optional date label YYYY-MM-DD (for pack)")
    p_gzh.add_argument("--md", type=Path, default=None, help="Cloud-agent Markdown article path (for render)")
    p_gzh.add_argument("--out-dir", type=Path, default=None, help="Output directory for WeChat HTML & charts (for render / draft)")
    p_gzh.add_argument("--column", choices=("brief", "guancha"), default="brief", help="Column style preset (for render)")
    p_gzh.add_argument("--no-playwright", action="store_true", help="Use Pillow fallback instead of Edge for chart PNGs (for render)")
    p_gzh.add_argument("--thumb", type=Path, default=None, help="Cover image path for WeChat Draft Box API (for draft)")
    p_gzh.add_argument("--dry-run", action="store_true", help="Validate draft payload without calling WeChat API (for draft)")

    args = parser.parse_args(argv)
    env_file = getattr(args, "env_file", Path(".env"))
    cfg = CitelineConfig.from_env(env_file=env_file)

    if args.command == "doctor":
        report = run_doctor(cfg, env_file=env_file, deep=args.deep)
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0

    if args.command == "up":
        svc_res = ensure_collect_services(cfg, auto_start=True)
        llm_res = ensure_local_llm(cfg, auto_start=True)
        payload = {
            "services": {
                "ready": svc_res.ready,
                "started": svc_res.started,
                "still_down": svc_res.still_down,
                "hints": svc_res.hints,
            },
            "llm": {
                "ready": llm_res.ready,
                "started": llm_res.started,
                "endpoint": llm_res.endpoint,
                "hint": llm_res.hint,
            },
        }
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return 0 if (svc_res.all_ready and llm_res.ready) else 1

    if args.command == "episode":
        ep_extra: dict[str, Any] = {
            "reuse_script": bool(getattr(args, "reuse_script", False)),
            "import_vo": bool(getattr(args, "import_vo", False)),
            "approve_script": bool(getattr(args, "approve_script", False)),
            "skip_approval_check": bool(getattr(args, "skip_approval_check", False)),
            "skip_tts": bool(getattr(args, "skip_tts", False)),
            "skip_live_shot": bool(getattr(args, "skip_live_shot", False)),
            "no_align_whisper": bool(getattr(args, "no_align_whisper", False)),
            "whisper_model": getattr(args, "whisper_model", None),
        }
        return run_episode_command(
            cfg,
            args.spec,
            stage=args.stage,
            snapshots=not args.no_snapshots,
            auto_start=not args.no_auto_start,
            cli_overrides=ep_extra,
        )

    if args.command == "studio":
        from citeline.studio.server import run_studio_server

        return run_studio_server(
            cfg,
            host=args.host,
            port=args.port,
            open_browser=not args.no_open,
        )

    data_dir = getattr(args, "data_dir", None) or cfg.data_dir
    store = ArchiveStore(data_dir)

    if args.command == "collect":
        adapters = _build_adapters(args.sources, cfg)
        preflight = ensure_collect_services(cfg, adapters=adapters, auto_start=not args.no_auto_start)
        for hint in preflight.hints:
            print(f"[citeline] {hint}", file=sys.stderr)
        stats = CollectRunner(
            store,
            save_snapshots=not args.no_snapshots,
            snapshot_use_playwright=not args.no_playwright_snapshots,
        ).run(adapters)
        print(
            json.dumps(
                {
                    "fetched": stats.fetched,
                    "saved": stats.saved,
                    "skipped": stats.skipped_duplicates,
                    "snapshots_saved": stats.snapshots_saved,
                    "snapshot_errors": stats.snapshot_errors,
                    "preflight_started": preflight.started,
                    "preflight_hints": preflight.hints,
                    "errors": stats.errors,
                },
                ensure_ascii=False,
            )
        )
        if args.strict and stats.errors:
            return 1
        if stats.errors and stats.fetched == 0:
            return 1
        return 0

    if args.command == "snapshot":
        from citeline.storage.snapshots import SnapshotStore

        snap_store = SnapshotStore(store.root_dir)
        if args.brief:
            wanted_ids: list[str] = []
            for bp in args.brief:
                b = InvestigationBrief.model_validate_json(bp.read_text(encoding="utf-8"))
                for c in b.claims:
                    for cit in c.citations:
                        if cit.item_id not in wanted_ids:
                            wanted_ids.append(cit.item_id)
            items = [it for iid in wanted_ids if (it := store.get(iid)) is not None]
        else:
            items = store.list_all()
        res = snap_store.capture_batch(
            items,
            use_playwright=not args.no_playwright,
            force=args.force,
        )
        print(json.dumps({"data_dir": str(store.root_dir), "items": len(items), **res}, ensure_ascii=False))
        return 0

    if args.command == "publish-pack":
        from citeline.produce.publish_pack import generate_publish_pack
        from citeline.produce.scriptwriter import VideoScript

        out_dir = args.out_dir
        script_obj = VideoScript.model_validate_json((out_dir / "script.json").read_text(encoding="utf-8"))
        manifest_obj = json.loads((out_dir / "manifest.json").read_text(encoding="utf-8"))
        b_dirs = args.brief_data_dir or []
        pairs: list[tuple[InvestigationBrief, ArchiveStore]] = []
        for idx, bp in enumerate(args.brief):
            b = InvestigationBrief.model_validate_json(bp.read_text(encoding="utf-8"))
            st = ArchiveStore(b_dirs[idx]) if idx < len(b_dirs) else store
            pairs.append((b, st))
        mp4s = sorted(out_dir.glob("*.mp4"))
        covers = sorted(out_dir.glob("cover_*.png"))
        pack = generate_publish_pack(
            script=script_obj,
            manifest=manifest_obj,
            briefs_and_stores=pairs,
            out_dir=out_dir,
            mp4_path=mp4s[0] if mp4s else None,
            cover_path=covers[0] if covers else None,
        )
        print(json.dumps(pack.model_dump(exclude={"sources"}), ensure_ascii=False, indent=2))
        return 0

    if args.command == "rerender":
        import base64
        from citeline.produce.evidence_shot import is_png_transparent_floating
        from citeline.produce.renderer import audit_rendered_manifest, render_video
        from citeline.produce.scriptwriter import VideoScript

        out_dir = args.out_dir
        m_path = out_dir / "manifest.json"
        manifest_obj = json.loads(m_path.read_text(encoding="utf-8"))
        cards_dir = out_dir / "evidence_cards"
        refreshed = 0
        transparent_keys: list[str] = []
        for key in list((manifest_obj.get("images") or {}).keys()):
            if key == "__host_avatar__":
                continue
            png = cards_dir / f"{key}.png"
            if png.is_file():
                b64 = base64.b64encode(png.read_bytes()).decode("ascii")
                manifest_obj["images"][key] = f"data:image/png;base64,{b64}"
                refreshed += 1
                if is_png_transparent_floating(png):
                    transparent_keys.append(key)
        manifest_obj["transparent_cards"] = sorted(set(transparent_keys))
        script_path = out_dir / "script.json"
        script_obj = (
            VideoScript.model_validate_json(script_path.read_text(encoding="utf-8"))
            if script_path.is_file()
            else None
        )
        visual_audit = audit_rendered_manifest(
            manifest_obj,
            script=script_obj,
            card_texts=manifest_obj.get("card_texts"),
            card_dom_audits=manifest_obj.get("card_dom_audits"),
            raise_on_critical=True,
        )
        manifest_obj["visual_audit"] = visual_audit
        print(
            f"[rerender] 视觉防呆审计：passed={visual_audit['passed']} | "
            f"跨章串卡={len(visual_audit['cross_chapter_violations'])} | "
            f"连续死卡={len(visual_audit['stuck_card_warnings'])} | "
            f"脏文本={len(visual_audit['dirty_text_warnings'])}",
            file=sys.stderr,
            flush=True,
        )
        m_path.write_text(json.dumps(manifest_obj, ensure_ascii=False, indent=2), encoding="utf-8")

        vo_raw = out_dir / "vo.wav"
        vo_mixed = out_dir / "vo_mixed.wav"
        if vo_raw.is_file() and (not vo_mixed.is_file() or vo_raw.stat().st_mtime > vo_mixed.stat().st_mtime + 0.5):
            from citeline.produce.audio_sfx import mix_broadcast_sfx

            print("[rerender][WARN] 检测到 vo_mixed.wav 缺失或早于 vo.wav，正在重新混音...", file=sys.stderr, flush=True)
            audio_wav = mix_broadcast_sfx(vo_raw, vo_mixed, manifest_obj)
        elif vo_mixed.is_file():
            audio_wav = vo_mixed
        else:
            audio_wav = vo_raw
        from citeline.produce.audio_sfx import measure_ebur128_loudness

        loudness_audit = measure_ebur128_loudness(audio_wav)
        if loudness_audit is not None:
            manifest_obj["loudness_audit"] = loudness_audit
            m_path.write_text(json.dumps(manifest_obj, ensure_ascii=False, indent=2), encoding="utf-8")
        target_mp4 = args.out_mp4 or (out_dir / f"{manifest_obj.get('topic_id', 'episode')}.mp4")
        render_video(
            manifest_obj,
            target_mp4,
            audio_wav,
            fps=args.fps,
            preview_dir=out_dir / "previews",
            player_html_path=out_dir / "player.html",
        )
        print(
            json.dumps(
                {
                    "mp4": str(target_mp4),
                    "refreshed_images": refreshed,
                    "audio": str(audio_wav),
                    "visual_audit": visual_audit,
                    "loudness_audit": loudness_audit,
                },
                ensure_ascii=False,
            )
        )
        return 0

    if args.command == "export-jianying":
        from citeline.produce.jianying_export import export_jianying_draft

        out_dir = args.out_dir
        align_stats: dict[str, Any] | None = None
        if args.align_whisper:
            from citeline.produce.subtitle_align import align_manifest_subtitles_with_whisper

            m_path = out_dir / "manifest.json"
            manifest_obj = json.loads(m_path.read_text(encoding="utf-8"))
            vo_cand = next(
                (out_dir / n for n in ("voiceover_raw.wav", "vo.wav", "voiceover_mixed.wav", "vo_mixed.wav") if (out_dir / n).is_file()),
                None,
            )
            if vo_cand is not None:
                manifest_obj, align_stats = align_manifest_subtitles_with_whisper(
                    manifest_obj,
                    vo_cand,
                    model_size=args.whisper_model,
                )
                if align_stats.get("aligned"):
                    m_path.write_text(json.dumps(manifest_obj, ensure_ascii=False, indent=2), encoding="utf-8")

        res = export_jianying_draft(
            out_dir,
            draft_name=args.draft_name,
            drafts_dir=args.drafts_dir,
            host_avatar_path=args.host_avatar,
        )
        if align_stats is not None:
            res["whisper_align"] = align_stats
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0

    if args.command == "probe-sources":
        from citeline.collect.source_probe import probe_sources_config

        if not args.no_auto_start:
            adapters = _build_adapters(args.sources, cfg)
            ensure_collect_services(cfg, adapters=adapters, auto_start=True)
        results = probe_sources_config(args.sources, cfg, include_disabled=args.include_disabled)
        ok_n = sum(1 for r in results if r.ok)
        print(
            json.dumps(
                {
                    "total": len(results),
                    "ok": ok_n,
                    "failed": len(results) - ok_n,
                    "results": [r.to_dict() for r in results],
                },
                ensure_ascii=False,
                indent=2,
            )
        )
        return 0

    if args.command == "reach":
        from citeline.collect.agent_reach_adapter import AgentReachAdapter, AgentReachError

        adapter = AgentReachAdapter(backend=args.backend, limit=args.limit)
        try:
            if args.reach_mode == "read":
                items = adapter.read_url(args.target, backend=args.backend)
            else:
                items = adapter.search(args.target, args.query, limit=args.limit, backend=args.backend)
        except AgentReachError as exc:
            print(
                json.dumps(
                    {
                        "ok": False,
                        "code": exc.code,
                        "must_stop": exc.must_stop,
                        "error": str(exc),
                        "hint": exc.hint,
                    },
                    ensure_ascii=False,
                    indent=2,
                )
            )
            return 2

        saved_n = 0
        if args.save:
            for it in items:
                if store.save(it):
                    saved_n += 1
        print(
            json.dumps(
                {
                    "ok": True,
                    "count": len(items),
                    "saved": saved_n,
                    "items": [
                        {
                            "item_id": it.item_id,
                            "source_name": it.source_name,
                            "title": it.title,
                            "url": it.url,
                            "published_at": it.published_at.isoformat(),
                            "snippet": it.raw_text[:200],
                        }
                        for it in items
                    ],
                },
                ensure_ascii=False,
                indent=2,
            )
        )
        return 0

    if args.command == "sync-benchmark":
        from citeline.investigate.benchmark import sync_benchmark_topics

        show = args.show
        if show == "reference":
            out_path = args.out or Path("data/benchmark/reference_golden_topics.json")
            eff_ref = (
                args.reference_episodes
                if args.reference_episodes is not None
                else (args.ref_count if args.ref_count is not None else 50)
            )
            eff_main = 0
        elif show == "main":
            out_path = args.out or Path("data/benchmark/golden_topics.json")
            eff_ref = 0
            eff_main = args.main_count
        else:
            out_path = args.out or Path("data/benchmark/golden_topics.json")
            eff_ref = (
                args.reference_episodes
                if args.reference_episodes is not None
                else (args.ref_count if args.ref_count is not None else 40)
            )
            eff_main = args.main_count

        ds = sync_benchmark_topics(
            out_path,
            reference_count=eff_ref,
            main_count=eff_main,
            proxy=args.proxy,
        )
        print(
            json.dumps(
                {
                    "out": str(out_path),
                    "show": show,
                    "reference_episodes": ds.reference_episodes,
                    "main_episodes": ds.main_episodes,
                    "total_topics": len(ds.topics),
                },
                ensure_ascii=False,
                indent=2,
            )
        )
        return 0

    if args.command == "eval-recall":
        from citeline.investigate.funnel import build_event_shortlist
        from citeline.investigate.recall_eval import (
            evaluate_reference_recall,
            fetch_latest_reference_stories,
        )

        stories = fetch_latest_reference_stories(
            episodes=args.episodes,
            benchmark_path=args.benchmark,
            offline_only=args.offline,
        )
        all_items = store.list_all()
        candidates = build_event_shortlist(
            all_items,
            store=store,
            track="reference",
            max_age_days=args.max_age_days,
            top_k=args.top_k,
        )
        report = evaluate_reference_recall(
            stories,
            all_items,
            candidates,
            sources_yaml=args.sources,
        )
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0

    if args.command == "eval-shortlist":
        from citeline.investigate.benchmark import BenchmarkDataset, evaluate_shortlist_against_benchmark
        from citeline.investigate.editorial_judge import rerank_shortlist_with_llm
        from citeline.investigate.funnel import build_event_shortlist

        ds = BenchmarkDataset.model_validate_json(args.benchmark.read_text(encoding="utf-8"))
        # Pick real routine/community/low-signal negative samples from archive
        all_items = store.list_all()
        neg_pool = [
            it
            for it in all_items
            if it.actor_level.value == "individual"
            or any(k in it.raw_text[:200] for k in ("研讨会", "座谈会", "视频会议", "学习", "论坛", "吃什么"))
        ]
        if len(neg_pool) < args.samples:
            neg_pool = all_items[-args.samples :]

        llm = None
        if args.llm_judge and cfg.llm_base_url and cfg.llm_api_key and cfg.llm_model:
            llm_chk = ensure_local_llm(cfg, auto_start=not args.no_auto_start)
            if llm_chk.ready or cfg.llm_fallback_base_url:
                llm = build_llm_client(cfg)

        def _eval_one_track(track_name: str, show_filter: str) -> dict[str, Any]:
            def _rank(mixed_items, k):
                stage1 = build_event_shortlist(
                    mixed_items,
                    track=track_name,  # type: ignore[arg-type]
                    window_hours=168 if track_name == "deep_dive" else 72,
                    max_age_days=45 if track_name == "deep_dive" else 30,
                    top_k=max(24, k * 2),
                )
                if llm is not None:
                    return rerank_shortlist_with_llm(
                        stage1,
                        llm,
                        track=track_name,  # type: ignore[arg-type]
                        top_k=k,
                    )
                return stage1[:k]

            return evaluate_shortlist_against_benchmark(
                ds,
                neg_pool,
                rank_fn=_rank,
                show_filter=show_filter,  # type: ignore[arg-type]
                sample_positives=args.samples,
                sample_negatives=args.samples,
                top_k=args.top_k,
            )

        mode_tag = "llm_judge" if llm else "rules_only"
        if args.track == "both":
            out_payload = {
                "mode": mode_tag,
                "track": "both",
                "reference_eval": _eval_one_track("reference", "reference"),
                "deep_dive_eval": _eval_one_track("deep_dive", "main"),
            }
        elif args.track == "deep_dive":
            out_payload = {
                "mode": mode_tag,
                "track": "deep_dive",
                **_eval_one_track("deep_dive", "main"),
            }
        else:
            out_payload = {
                "mode": mode_tag,
                "track": "reference",
                **_eval_one_track("reference", "reference"),
            }
        print(json.dumps(out_payload, ensure_ascii=False, indent=2))
        return 0

    if args.command == "shortlist":
        from citeline.investigate.editorial_judge import (
            SynthesizedProposal,
            pick_diverse_episode_pack,
            rerank_shortlist_with_llm,
            synthesize_deep_dive_proposals,
        )
        from citeline.investigate.funnel import build_event_shortlist, render_shortlist_markdown

        preflight = None
        collect_stats = None
        if args.sources is not None:
            adapters = _build_adapters(args.sources, cfg)
            preflight = ensure_collect_services(cfg, adapters=adapters, auto_start=not args.no_auto_start)
            if preflight.still_down:
                print(
                    f"[shortlist][WARN] 本地采集服务未就绪: {', '.join(preflight.still_down)}",
                    file=sys.stderr,
                )
                for hint in preflight.hints:
                    print(f"[shortlist][WARN] {hint}", file=sys.stderr)
            collect_stats = CollectRunner(store, save_snapshots=False).run(adapters)
            if collect_stats.errors:
                print(
                    f"[shortlist][WARN] 采集失败 {len(collect_stats.errors)}/{collect_stats.total_sources} 个信源",
                    file=sys.stderr,
                )
                for err_line in collect_stats.errors[:10]:
                    print(f"[shortlist][WARN] {err_line}", file=sys.stderr)

        track = args.track
        eff_top_k = args.top_k if args.top_k is not None else (18 if track == "reference" else 8)
        if track == "reference":
            eff_top_k = max(18, eff_top_k) if args.top_k is None else max(1, eff_top_k)
        stage1_floor = 28 if track == "deep_dive" else 20
        stage1_k = max(stage1_floor, eff_top_k * 2) if (args.llm_judge or args.synthesize) else max(18 if track == "reference" else 1, eff_top_k)
        mem_store = None
        from citeline.memory.store import ChannelMemoryStore, DEFAULT_MEMORY_DB

        eff_mem_db = args.memory_db if args.memory_db is not None else DEFAULT_MEMORY_DB
        if eff_mem_db is not None and Path(eff_mem_db).is_file():
            try:
                mem_store = ChannelMemoryStore(Path(eff_mem_db))
            except Exception:
                mem_store = None

        hist_idx = None
        if mem_store is None:
            hist_root = args.history_root
            if hist_root is None:
                default_hist = Path("data/studio_episodes")
                if default_hist.is_dir():
                    hist_root = default_hist
            if hist_root is not None and hist_root.is_dir():
                try:
                    from citeline.investigate.continuity import ChannelHistoryIndex

                    hist_idx = ChannelHistoryIndex.from_episodes_root(
                        hist_root,
                        exclude_episode_id=args.exclude_episode,
                        produced_only=True,
                    )
                except Exception:
                    hist_idx = None
        candidates = build_event_shortlist(
            store.list_all(),
            store=store,
            track=track,
            window_hours=args.window_hours,
            max_age_days=args.max_age_days,
            top_k=stage1_k,
            history_index=hist_idx,
            memory_store=mem_store,
        )
        if args.llm_judge and cfg.llm_base_url and cfg.llm_api_key and cfg.llm_model:
            llm_chk = ensure_local_llm(cfg, auto_start=not args.no_auto_start)
            if llm_chk.ready or cfg.llm_fallback_base_url:
                llm = build_llm_client(cfg)
                ref_golden: list[str] = []
                if track == "reference":
                    ref_bm_path = Path("data/benchmark/reference_golden_topics.json")
                    if not ref_bm_path.is_file() and args.benchmark and args.benchmark.is_file():
                        ref_bm_path = args.benchmark
                    if ref_bm_path.is_file():
                        try:
                            from citeline.investigate import benchmark as _bm_mod

                            loader = getattr(_bm_mod, "load_reference_golden_examples", None)
                            if callable(loader):
                                ref_golden = list(loader(ref_bm_path, max_examples=8))
                            else:
                                bm = _bm_mod.BenchmarkDataset.model_validate_json(ref_bm_path.read_text(encoding="utf-8"))
                                ref_golden = [t.summary for t in bm.topics if t.show_type == "reference"][:8]
                        except Exception:
                            ref_golden = []
                candidates = rerank_shortlist_with_llm(
                    candidates,
                    llm,
                    track=track,
                    top_k=eff_top_k,
                    golden_examples=ref_golden or None,
                )
            else:
                candidates = candidates[:eff_top_k]
        elif len(candidates) > eff_top_k:
            candidates = candidates[:eff_top_k]

        synthesized: list[SynthesizedProposal] = []
        if args.export_synth_pack is not None:
            args.export_synth_pack.parent.mkdir(parents=True, exist_ok=True)
            export_payload = {
                "track": track,
                "candidates": [
                    {
                        "event_id": c.event_id,
                        "title": c.title,
                        "sources": c.distinct_sources[:4],
                        "topic_bucket": c.topic_bucket,
                        "score": c.score,
                        "snippet": (c.items[0].raw_text[:240] if c.items else ""),
                    }
                    for c in candidates[:25]
                ],
            }
            args.export_synth_pack.write_text(json.dumps(export_payload, ensure_ascii=False, indent=2), encoding="utf-8")

        if args.import_proposals is not None and args.import_proposals.is_file():
            raw_imp = json.loads(args.import_proposals.read_text(encoding="utf-8"))
            rows_imp = raw_imp.get("proposals") if isinstance(raw_imp, dict) else raw_imp
            if isinstance(rows_imp, list):
                valid_eids = {c.event_id for c in candidates}
                short_map = {f"E{idx}": c.event_id for idx, c in enumerate(candidates[:25], start=1)}
                for idx, row in enumerate(rows_imp, start=1):
                    if isinstance(row, dict):
                        norm = dict(row)
                        norm.setdefault("proposal_id", f"P{idx}")
                        if "source_event_ids" not in norm and "event_refs" in norm:
                            norm["source_event_ids"] = norm.pop("event_refs")
                        if "why_deep_dive" not in norm and "why_deep" in norm:
                            norm["why_deep_dive"] = norm.pop("why_deep")
                        if "three_angles" not in norm and "inquiry_angles" in norm:
                            norm["three_angles"] = norm.pop("inquiry_angles")
                        raw_refs = norm.get("source_event_ids") or []
                        mapped_refs = [short_map.get(str(r).strip(), str(r).strip()) for r in raw_refs]
                        norm["source_event_ids"] = [e for e in mapped_refs if e in valid_eids]
                        p = SynthesizedProposal.model_validate(norm)
                        synthesized.append(p)
        elif args.synthesize:
            if cfg.llm_base_url and not cfg.synth_llm_base_url:
                ensure_local_llm(cfg, auto_start=not args.no_auto_start)
            synth_llm = build_synth_llm_client(cfg)
            if synth_llm is not None:
                golden_refs: list[str] = []
                if args.benchmark and args.benchmark.is_file():
                    try:
                        from citeline.investigate.benchmark import BenchmarkDataset

                        bm = BenchmarkDataset.model_validate_json(args.benchmark.read_text(encoding="utf-8"))
                        golden_refs = [t.summary for t in bm.topics if t.show_type == "main"][:8]
                    except Exception:
                        golden_refs = []
                synthesized = synthesize_deep_dive_proposals(
                    candidates,
                    synth_llm,
                    golden_examples=golden_refs or None,
                    max_proposals=3,
                )

        if track == "reference":
            pack_target = 6 if args.pack_size is None else max(5, min(7, args.pack_size))
            rec_pack = pick_diverse_episode_pack(
                candidates,
                target_count=pack_target,
                min_count=5,
                max_count=7,
                track=track,
            )
        else:
            rec_pack = pick_diverse_episode_pack(
                candidates,
                count=args.pack_size,
                track=track,
            )
        default_md = "shortlist_deep_dive.md" if track == "deep_dive" else "shortlist.md"
        md_path = args.out_md or (store.root_dir / default_md)
        md_path.parent.mkdir(parents=True, exist_ok=True)
        md_path.write_text(
            render_shortlist_markdown(
                candidates,
                recommended_pack=rec_pack,
                track=track,
                synthesized_proposals=synthesized or None,
            ),
            encoding="utf-8",
        )
        payload: dict[str, object] = {
            "shortlist_md": str(md_path),
            "track": track,
            "mode": "llm_judge" if args.llm_judge else "rules_only",
            "count": len(candidates),
            "synthesized_proposals": [p.model_dump() for p in synthesized],
            "recommended_pack": [p.title for p in rec_pack],
            "candidates": [c.to_summary_dict() for c in candidates],
        }
        if preflight is not None:
            payload["collect_preflight"] = {
                "ready": preflight.ready,
                "started": preflight.started,
                "still_down": preflight.still_down,
                "hints": preflight.hints,
            }
        if collect_stats is not None:
            payload["collect_stats"] = {
                "total_sources": collect_stats.total_sources,
                "ok_sources": collect_stats.ok_sources,
                "failed_sources": len(collect_stats.errors),
                "fetched": collect_stats.fetched,
                "saved": collect_stats.saved,
                "skipped_duplicates": collect_stats.skipped_duplicates,
                "errors": collect_stats.errors,
            }
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return 0

    if args.command == "funnel":
        items = prefilter_items(store.list_all())
        kw_tuple: tuple[str, ...] | None = None
        if args.keywords is not None:
            pools = load_keyword_pools(args.keywords)
            flat = [kw for words in pools.values() for kw in words]
            if flat:
                kw_tuple = tuple(dict.fromkeys(flat))
        clusters = detect_resonance(items, keywords=kw_tuple) if kw_tuple else detect_resonance(items)
        scorer = RuleBasedTopicScorer()
        summary = [
            {
                "keyword": c.keyword,
                "score": scorer.score(c),
                "items": len(c.items),
                "channels": sorted(ch.value for ch in c.distinct_channels),
            }
            for c in clusters
        ]
        print(json.dumps(summary, ensure_ascii=False))
        return 0

    if args.command == "verify":
        brief = InvestigationBrief.model_validate_json(args.brief.read_text(encoding="utf-8"))
        gate_result = FactGate(store).verify_brief(brief)
        if args.markdown_out is not None and gate_result.passed:
            md = render_brief_markdown(brief, store, gate_result)
            args.markdown_out.write_text(md, encoding="utf-8")
        print(
            json.dumps(
                {
                    "passed": gate_result.passed,
                    "verified_claims": gate_result.verified_claims,
                    "violations": [{"claim_id": v.claim_id, "reason": v.reason} for v in gate_result.violations],
                },
                ensure_ascii=False,
            )
        )
        return 0 if gate_result.passed else 2

    if args.command == "investigate":
        if not (cfg.llm_base_url and cfg.llm_api_key and cfg.llm_model):
            print(
                json.dumps(
                    {"error": "Missing CITELINE_LLM_BASE_URL, CITELINE_LLM_API_KEY, or CITELINE_LLM_MODEL"},
                    ensure_ascii=False,
                )
            )
            return 1
        llm_check = ensure_local_llm(cfg, auto_start=not args.no_auto_start)
        if not llm_check.ready and not cfg.llm_fallback_base_url:
            print(
                json.dumps(
                    {"error": f"LLM endpoint unreachable: {llm_check.endpoint}", "hint": llm_check.hint},
                    ensure_ascii=False,
                )
            )
            return 1
        llm = build_llm_client(cfg)
        return run_investigate_command(
            store=store,
            llm=llm,
            topic_id=args.topic_id,
            title=args.title,
            keyword=args.keyword,
            source_urls=list(args.source_url or []),
            max_items=args.max_items,
            mode=args.mode,
            web_supplement=args.web_supplement,
            brief_out=args.brief_out,
            markdown_out=args.markdown_out,
        )

    if args.command == "commentary":
        from citeline.commentary.approval_gate import ApprovalGateError, record_approval
        from citeline.commentary.audio import load_commentary_profile, produce_commentary_audio
        from citeline.commentary.cover import build_banana_bg_prompt, generate_commentary_covers
        from citeline.commentary.renderer import render_commentary_episode
        from citeline.commentary.subtitles import rebuild_single_line_manifest
        from citeline.commentary.visual_gate import run_visual_gate

        if args.commentary_action == "approve":
            ep_dir = args.episode_dir or (args.script.parent if args.script else None)
            if ep_dir is None or not ep_dir.is_dir():
                print(json.dumps({"ok": False, "error": "approve 需要提供有效的 --episode-dir 或 --script"}, ensure_ascii=False))
                return 2
            payload = record_approval(
                ep_dir,
                stage=args.approval_stage,
                script_path=args.script,
                note=args.note,
            )
            print(json.dumps({"ok": True, **payload}, ensure_ascii=False, indent=2))
            return 0

        if args.commentary_action == "audio":
            if args.script is None or not args.script.is_file():
                print(json.dumps({"ok": False, "error": "audio 需要提供有效的 --script 文稿文件"}, ensure_ascii=False))
                return 2
            out_dir = args.out_dir or (args.script.parent / "audio")
            try:
                res = produce_commentary_audio(
                    script_md=args.script,
                    out_dir=out_dir,
                    profile_path=args.profile,
                    pron_dict_path=args.pron_dict,
                    omnivoice_python=args.omnivoice_python,
                    omnivoice_tts=args.omnivoice_tts,
                    topic=args.topic,
                    run_whisper=not args.no_whisper,
                    align_backend=args.align_backend,
                    external_audio_path=args.external_audio,
                    skip_approval_check=args.skip_approval_check,
                )
            except ApprovalGateError as exc:
                print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False, indent=2))
                return 3
            print(json.dumps(res, ensure_ascii=False, indent=2))
            return 0

        if args.commentary_action == "cover":
            if args.export_banana_prompt:
                prompt = build_banana_bg_prompt(
                    topic=args.topic or args.headline or "新闻深度观察选题",
                    visual_metaphor=args.visual_metaphor or "editorial documentary scene matching the episode topic",
                )
                print(json.dumps({"ok": True, "banana_prompt": prompt}, ensure_ascii=False, indent=2))
                return 0
            if not args.headline.strip() or args.out is None:
                print(json.dumps({"ok": False, "error": "cover 需要提供 --headline 与 --out（或使用 --export-banana-prompt）"}, ensure_ascii=False))
                return 2
            prof = load_commentary_profile(args.profile)
            cov_cfg = prof.get("cover") or {}
            duo_p = Path(cov_cfg["duo_sticker_path"]) if cov_cfg.get("duo_sticker_path") else None
            host_p = args.host_sticker or (Path(cov_cfg["host_sticker_path"]) if cov_cfg.get("host_sticker_path") else None)
            cohost_p = args.cohost_sticker or (Path(cov_cfg["cohost_sticker_path"]) if cov_cfg.get("cohost_sticker_path") else None)
            if duo_p is not None and not duo_p.is_file():
                duo_p = None
            if args.host_sticker or args.cohost_sticker:
                duo_p = None
            if host_p is not None and not host_p.is_file():
                host_p = None
            if cohost_p is not None and not cohost_p.is_file():
                cohost_p = None
            p16, p4 = generate_commentary_covers(
                out_png_16x9=args.out,
                primary_headline=args.headline,
                secondary_headline=args.sub_headline,
                out_png_4x3=args.out_4x3,
                bg_image_path=args.bg_image,
                duo_sticker_path=duo_p,
                host_sticker_path=host_p,
                cohost_sticker_path=cohost_p,
                badge_text=args.badge or str(cov_cfg.get("badge_prefix", "引线观察")),
                glow_rgb=str(cov_cfg.get("glow_rgb", "168, 85, 247")),
            )
            print(json.dumps({"ok": True, "cover_16x9": str(p16), "cover_4x3": str(p4)}, ensure_ascii=False, indent=2))
            return 0

        if args.commentary_action == "resolve-urls":
            from citeline.research.url_resolver import resolve_urls_batch, resolve_urls_in_json

            if args.input is not None and args.input.is_file():
                if args.input.suffix.lower() == ".json":
                    res = resolve_urls_in_json(
                        args.input,
                        out_path=args.out,
                        proxy=args.proxy,
                        only_wrappers=not args.all_urls,
                    )
                else:
                    raw_lines = [
                        ln.strip()
                        for ln in args.input.read_text(encoding="utf-8").splitlines()
                        if ln.strip().startswith(("http://", "https://"))
                    ]
                    res = {"ok": True, "results": resolve_urls_batch(raw_lines, proxy=args.proxy)}
                print(json.dumps(res, ensure_ascii=False, indent=2))
                return 0
            if args.url:
                res = {"ok": True, "results": resolve_urls_batch(args.url, proxy=args.proxy)}
                print(json.dumps(res, ensure_ascii=False, indent=2))
                return 0
            print(json.dumps({"ok": False, "error": "resolve-urls 需要提供 --input 文件或至少一个 --url"}, ensure_ascii=False))
            return 2

        if args.commentary_action == "retro":
            from citeline.commentary.retro import (
                bootstrap_rubric_from_archive,
                load_our_topics_from_json,
                run_commentary_retro,
            )

            if args.bootstrap:
                rubric = bootstrap_rubric_from_archive(
                    benchmark_path=args.benchmark,
                    rubric_path=args.rubric,
                )
                print(
                    json.dumps(
                        {
                            "ok": True,
                            "rubric_path": str(args.rubric),
                            "version": rubric["version"],
                            "episodes_analyzed": rubric["source_episodes_analyzed"],
                            "episode_range": rubric["episode_range"],
                            "bucket_shares_empirical": rubric["bucket_shares_empirical"],
                            "bucket_weights": rubric["bucket_weights"],
                            "signal_profile": rubric["signal_profile"],
                        },
                        ensure_ascii=False,
                        indent=2,
                    )
                )
                return 0
            if args.our_topics is None or not args.our_topics.is_file():
                print(json.dumps({"ok": False, "error": "retro 需要 --bootstrap 或提供有效的 --our-topics JSON 文件"}, ensure_ascii=False))
                return 2
            our_list = load_our_topics_from_json(args.our_topics)
            res = run_commentary_retro(
                our_list,
                benchmark_path=args.benchmark,
                rubric_path=args.rubric,
                peer_count=args.peer_count,
                apply_update=args.apply,
                report_md_path=args.out,
            )
            print(json.dumps(res, ensure_ascii=False, indent=2))
            return 0

        if args.commentary_action == "publish-pack":
            from citeline.commentary.publish_pack import build_commentary_publish_pack

            if args.episode_dir is None or not args.episode_dir.is_dir():
                print(json.dumps({"ok": False, "error": "publish-pack 需要提供有效的 --episode-dir 目录"}, ensure_ascii=False))
                return 2
            pack = build_commentary_publish_pack(
                episode_dir=args.episode_dir,
                storyboard_path=args.storyboard,
                manifest_path=args.manifest,
                facts_path=args.facts,
                out_dir=args.out_dir,
                summary_blurb=args.blurb,
            )
            print(json.dumps(pack, ensure_ascii=False, indent=2))
            return 0

        if args.commentary_action == "fix-subtitles":
            if args.manifest is None or not args.manifest.is_file():
                print(json.dumps({"ok": False, "error": "fix-subtitles 需要提供有效的 --manifest 文件"}, ensure_ascii=False))
                return 2
            res = rebuild_single_line_manifest(args.manifest, args.out, max_len=args.max_len)
            print(json.dumps(res, ensure_ascii=False, indent=2))
            return 0

        if args.commentary_action == "visual-gate":
            report = run_visual_gate(cards_dir=args.cards_dir, charts_dir=args.charts_dir, report_path=args.report)
            print(json.dumps(report, ensure_ascii=False, indent=2))
            return 0 if report["fail_count"] == 0 else 1

        if args.commentary_action == "render":
            if args.episode_dir is None or not args.episode_dir.is_dir():
                print(json.dumps({"ok": False, "error": "render 需要提供有效的 --episode-dir 目录"}, ensure_ascii=False))
                return 2
            try:
                out_p = render_commentary_episode(
                    episode_dir=args.episode_dir,
                    storyboard_path=args.storyboard,
                    manifest_path=args.manifest,
                    audio_path=args.audio,
                    out_video=args.out,
                    profile_path=args.profile,
                    start_sec=args.start_sec,
                    duration_sec=args.duration_sec,
                    skip_approval_check=args.skip_approval_check,
                )
            except ApprovalGateError as exc:
                print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False, indent=2))
                return 3
            print(json.dumps({"ok": True, "output_video": str(out_p)}, ensure_ascii=False, indent=2))
            if args.duration_sec is None:
                try:
                    from citeline.commentary.handoff import init_commentary_engine_retro, write_commentary_video_handoff
                    from citeline.commentary.publish_pack import build_commentary_publish_pack

                    build_commentary_publish_pack(
                        episode_dir=args.episode_dir,
                        storyboard_path=args.storyboard,
                        manifest_path=args.manifest,
                        out_dir=args.episode_dir / "publish_pack",
                    )

                    write_commentary_video_handoff(episode_dir=args.episode_dir)
                    init_commentary_engine_retro(handoff_dir=args.episode_dir / "handoff", episode_id=args.episode_dir.name)
                except Exception:
                    pass
            return 0

        if args.commentary_action == "handoff":
            from citeline.commentary.handoff import (
                init_commentary_engine_retro,
                write_commentary_script_handoff,
                write_commentary_video_handoff,
            )

            ep_dir = args.episode_dir or (args.out_dir if args.out_dir is not None else None)
            if ep_dir is None or not ep_dir.is_dir():
                print(json.dumps({"ok": False, "error": "handoff 需要提供有效的 --episode-dir 目录"}, ensure_ascii=False))
                return 2
            hdir = args.handoff_dir or (ep_dir / "handoff")
            if args.handoff_stage == "script":
                out_p, round_num = write_commentary_script_handoff(
                    episode_dir=ep_dir,
                    handoff_dir=hdir,
                    script_path=args.script,
                )
                print(json.dumps({"ok": True, "stage": "script", "handoff": str(out_p), "round": round_num}, ensure_ascii=False, indent=2))
                return 0
            out_v = write_commentary_video_handoff(episode_dir=ep_dir, handoff_dir=hdir)
            out_r = init_commentary_engine_retro(handoff_dir=hdir, episode_id=ep_dir.name)
            print(json.dumps({"ok": True, "stage": "video", "video_handoff": str(out_v), "engine_retro": str(out_r)}, ensure_ascii=False, indent=2))
            return 0

        if args.commentary_action == "build-assets":
            from citeline.commentary.spec_builder import (
                build_cards_from_spec,
                compile_storyboard_from_script,
                load_cards_spec,
            )

            ep_dir = args.episode_dir
            if ep_dir is None or not ep_dir.is_dir():
                print(json.dumps({"ok": False, "error": "build-assets 需要提供有效的 --episode-dir 目录"}, ensure_ascii=False))
                return 2
            spec_p = args.spec or (ep_dir / "cards_spec.yaml")
            if not spec_p.is_file():
                spec_p = ep_dir / "cards_spec.json"
            if not spec_p.is_file():
                print(json.dumps({"ok": False, "error": f"未找到 cards_spec 文件: {spec_p}"}, ensure_ascii=False))
                return 2
            out_dir = args.out_dir or ep_dir
            spec = load_cards_spec(spec_p)
            sb_warnings: list[str] = []
            sb_out: Optional[Path] = None
            script_p = args.script
            if script_p is None:
                for cand in ("script_final_deai.md", "script_final.md", "script.md"):
                    if (ep_dir / cand).is_file():
                        script_p = ep_dir / cand
                        break
            if script_p is not None and script_p.is_file():
                sb_out = args.storyboard or (out_dir / "storyboard.json")
                _, sb_warnings = compile_storyboard_from_script(
                    script_p,
                    spec,
                    out_storyboard=sb_out,
                )
            card_res = build_cards_from_spec(
                spec,
                out_dir=out_dir,
                source_root=ep_dir,
                force=bool(getattr(args, "force", False)),
                only_id=getattr(args, "only", None),
                run_gate=True,
            )
            payload = {
                "ok": card_res["ok"],
                "storyboard": str(sb_out) if sb_out else None,
                "storyboard_warnings": sb_warnings,
                **card_res,
            }
            print(json.dumps(payload, ensure_ascii=False, indent=2))
            return 0 if payload["ok"] else 1

    if args.command == "gzh":
        from citeline.ops.wechat_mp import push_wechat_draft
        from citeline.produce.wechat_gzh import export_gzh_source_pack, render_gzh_article

        if args.gzh_action == "pack":
            out_file = args.out or (Path("data/gzh_episodes") / f"gzh_source_pack_{args.date or 'latest'}.md")
            res = export_gzh_source_pack(
                data_dir=args.data_dir,
                out_path=out_file,
                limit=args.limit,
                min_chars=args.min_chars,
                brief_paths=args.brief,
                date_label=args.date,
            )
            print(json.dumps(res, ensure_ascii=False, indent=2))
            return 0
        if args.gzh_action == "render":
            if args.md is None or not args.md.exists():
                print(json.dumps({"ok": False, "error": "render 需要提供有效的 --md 文章路径"}, ensure_ascii=False))
                return 2
            out_dir = args.out_dir or args.md.parent / f"{args.md.stem}_wechat"
            res = render_gzh_article(
                md_path=args.md,
                out_dir=out_dir,
                column=args.column,
                use_playwright=not args.no_playwright,
            )
            print(
                json.dumps(
                    {
                        "ok": True,
                        "title": res.title,
                        "digest": res.digest,
                        "column": res.column,
                        "body_html": str(res.body_html_path),
                        "preview_html": str(res.preview_html_path),
                        "meta": str(res.meta_path),
                        "charts": [str(p) for p in res.chart_paths],
                    },
                    ensure_ascii=False,
                    indent=2,
                )
            )
            return 0
        if args.gzh_action == "draft":
            if args.out_dir is None:
                print(json.dumps({"ok": False, "error": "draft 需要提供 --out-dir（render 输出目录）"}, ensure_ascii=False))
                return 2
            res = push_wechat_draft(
                out_dir=args.out_dir,
                thumb_path=args.thumb,
                dry_run=args.dry_run,
            )
            print(json.dumps(res, ensure_ascii=False, indent=2))
            return 0

    if args.command == "handoff":
        from citeline.produce.handoff import write_code_audit_handoff

        if args.handoff_action == "audit":
            out_p = write_code_audit_handoff(
                out_path=args.out,
                base_ref=args.base,
                head_ref=args.head,
            )
            print(json.dumps({"ok": True, "action": "audit", "out": str(out_p)}, ensure_ascii=False, indent=2))
            return 0
        return 2

    if args.command == "ops":
        from citeline.ops.bilibili import (
            bilibili_check_session,
            bilibili_login,
            bilibili_publish_video,
            bilibili_pull_analytics,
        )

        ops_base = args.data_dir or Path("data")
        if args.ops_action == "login":
            res = bilibili_login(data_dir=ops_base, timeout_sec=args.timeout)
        elif args.ops_action == "check":
            res = bilibili_check_session(data_dir=ops_base)
        elif args.ops_action == "analytics":
            res = bilibili_pull_analytics(data_dir=ops_base)
        else:
            out_dir = args.out_dir
            if out_dir is None or not out_dir.is_dir():
                print(json.dumps({"ok": False, "error": "publish 需要提供有效的 --out-dir 视频目录"}, ensure_ascii=False))
                return 2
            mp4s = sorted(out_dir.glob("*.mp4"), key=lambda p: p.stat().st_mtime, reverse=True)
            if not mp4s:
                print(json.dumps({"ok": False, "error": f"目录中未找到 .mp4 成片: {out_dir}"}, ensure_ascii=False))
                return 2
            cover_16x9 = out_dir / "cover_16x9.png"
            covers = [cover_16x9] if cover_16x9.is_file() else sorted(out_dir.glob("cover_*.png"), key=lambda p: p.stat().st_mtime, reverse=True)
            desc_candidates = [
                out_dir / "publish_pack" / "bilibili_description.txt",
                out_dir / "bilibili_description.txt",
            ]
            desc_file = next((p for p in desc_candidates if p.is_file()), None)
            desc_text = desc_file.read_text(encoding="utf-8") if desc_file is not None else ""
            if len(desc_text) > 1950:
                lines_kept: list[str] = []
                total = 0
                footer = "\n（完整一手信源清单见置顶评论）"
                for ln in desc_text.splitlines():
                    if total + len(ln) + 1 + len(footer) > 1950:
                        break
                    lines_kept.append(ln)
                    total += len(ln) + 1
                desc_text = "\n".join(lines_kept).rstrip() + footer
            ep_id = args.episode_id or out_dir.parent.name
            title_val = (args.title or mp4s[0].stem).strip()
            tag_list = [t.strip() for t in (args.tags or "").split(",") if t.strip()]
            res = bilibili_publish_video(
                episode_id=ep_id,
                video_path=mp4s[0],
                title=title_val,
                description=desc_text,
                cover_path=covers[0] if covers else None,
                tags=tag_list,
                mode=args.mode,
                dry_run=args.dry_run,
                force=args.force,
                allow_high_risk=args.allow_high_risk,
                data_dir=ops_base,
            )
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0 if res.get("ok") else 1

    if args.command == "memory":
        from citeline.memory import (
            ChannelMemoryStore,
            export_prediction_ledger,
            ingest_brief_episode,
            ingest_commentary_episode,
            recall_related_memory,
            render_callback_brief,
        )

        mstore = ChannelMemoryStore(args.db)
        if args.memory_action == "stats":
            print(json.dumps(mstore.stats(), ensure_ascii=False, indent=2))
            return 0
        if args.memory_action == "ingest":
            if args.episode_dir is None or not args.episode_dir.is_dir():
                print(json.dumps({"ok": False, "error": "ingest 需要提供有效的 --episode-dir 目录"}, ensure_ascii=False))
                return 2
            if args.show in ("brief", "jianbao"):
                res = ingest_brief_episode(
                    mstore,
                    args.episode_dir,
                    episode_num=args.episode_num,
                    bvid=args.bvid,
                )
            else:
                res = ingest_commentary_episode(
                    mstore,
                    args.episode_dir,
                    episode_id=args.episode_id,
                    episode_num=args.episode_num,
                    bvid=args.bvid,
                )
            print(json.dumps(res, ensure_ascii=False, indent=2))
            return 0
        if args.memory_action == "recall":
            if not args.query.strip():
                print(json.dumps({"ok": False, "error": "recall 需要提供 --query"}, ensure_ascii=False))
                return 2
            matches = recall_related_memory(
                mstore,
                args.query,
                exclude_episode_id=args.episode_id or "",
                top_k=args.top_k,
            )
            brief_md = render_callback_brief(args.query, matches)
            if args.out is not None:
                args.out.parent.mkdir(parents=True, exist_ok=True)
                args.out.write_text(brief_md, encoding="utf-8")
            print(
                json.dumps(
                    {
                        "ok": True,
                        "query": args.query,
                        "match_count": len(matches),
                        "out": str(args.out) if args.out else None,
                        "matches": matches,
                        "callback_brief_preview": brief_md[:1200],
                    },
                    ensure_ascii=False,
                    indent=2,
                )
            )
            return 0
        if args.memory_action == "ledger":
            md_text = export_prediction_ledger(mstore, status=args.status)
            if args.out is not None:
                args.out.parent.mkdir(parents=True, exist_ok=True)
                args.out.write_text(md_text, encoding="utf-8")
                print(json.dumps({"ok": True, "status": args.status, "out": str(args.out)}, ensure_ascii=False, indent=2))
            else:
                print(md_text)
            return 0
        if args.memory_action == "resolve":
            if args.claim_id is None or args.status == "all":
                print(json.dumps({"ok": False, "error": "resolve 需要 --claim-id 与有效 --status (verified/falsified/superseded/open)"}, ensure_ascii=False))
                return 2
            updated = mstore.resolve_claim(
                args.claim_id,
                status=args.status,
                resolved_by_episode_id=args.by_episode,
                resolution_note=args.note,
            )
            if updated is None:
                print(json.dumps({"ok": False, "error": f"未找到 claim_id={args.claim_id}"}, ensure_ascii=False))
                return 1
            print(json.dumps({"ok": True, "claim": updated}, ensure_ascii=False, indent=2))
            return 0
        if args.memory_action == "set-bvid":
            if not args.bvid.strip():
                print(json.dumps({"ok": False, "error": "set-bvid 需要提供 --bvid"}, ensure_ascii=False))
                return 2
            if args.episode_id:
                ok = mstore.set_episode_bvid(args.episode_id, args.bvid)
                print(json.dumps({"ok": ok, "episode_id": args.episode_id, "bvid": args.bvid}, ensure_ascii=False))
                return 0 if ok else 1
            if args.episode_num is not None:
                updated_rows = mstore.set_episode_bvid_by_show_num(args.show, args.episode_num, args.bvid)
                print(
                    json.dumps(
                        {
                            "ok": updated_rows > 0,
                            "show_type": mstore.normalize_show_type(args.show),
                            "episode_num": args.episode_num,
                            "updated_items": updated_rows,
                            "bvid": args.bvid,
                        },
                        ensure_ascii=False,
                    )
                )
                return 0 if updated_rows > 0 else 1
            print(json.dumps({"ok": False, "error": "set-bvid 需要提供 --episode-id，或同时提供 --show 与 --episode-num"}, ensure_ascii=False))
            return 2

    if args.command == "run":
        if not (cfg.llm_base_url and cfg.llm_api_key and cfg.llm_model):
            print(
                json.dumps(
                    {"error": "Missing CITELINE_LLM_BASE_URL, CITELINE_LLM_API_KEY, or CITELINE_LLM_MODEL"},
                    ensure_ascii=False,
                )
            )
            return 1
        adapters = _build_adapters(args.sources, cfg) if args.sources is not None else []
        if adapters:
            svc_check = ensure_collect_services(cfg, adapters=adapters, auto_start=not args.no_auto_start)
            for hint in svc_check.hints:
                print(f"[citeline] {hint}", file=sys.stderr)
        llm_check = ensure_local_llm(cfg, auto_start=not args.no_auto_start)
        if not llm_check.ready and not cfg.llm_fallback_base_url:
            print(
                json.dumps(
                    {"error": f"LLM endpoint unreachable: {llm_check.endpoint}", "hint": llm_check.hint},
                    ensure_ascii=False,
                )
            )
            return 1
        llm = build_llm_client(cfg)
        briefs_dir = args.briefs_dir or (data_dir / "briefs")
        kw_tuple: tuple[str, ...] | None = None
        if args.keywords is not None:
            pools = load_keyword_pools(args.keywords)
            flat = [kw for words in pools.values() for kw in words]
            if flat:
                kw_tuple = tuple(dict.fromkeys(flat))
        return run_pipeline_command(
            store=store,
            llm=llm,
            adapters=adapters,
            keywords=kw_tuple,
            briefs_dir=briefs_dir,
            top_k=args.top_k,
            max_items=args.max_items,
            web_supplement=args.web_supplement,
        )

    if args.command == "produce":
        from citeline.investigate.factgate import validate_news_worthiness
        from citeline.produce.cover import generate_episode_covers, select_cover_background
        from citeline.produce.evidence_shot import capture_episode_evidence_cards
        from citeline.produce.profiles import load_show_profile
        from citeline.produce.renderer import build_render_manifest, render_video
        from citeline.produce.review_board import generate_review_board_html
        from citeline.produce.scriptwriter import (
            audit_audio_wpm,
            build_episode_script,
            build_video_script,
            make_clean_short_label,
            polish_script_with_llm,
            synthesize_voiceover,
            write_vo_lines,
        )

        profile = load_show_profile(args.profile)
        brief_paths: list[Path] = args.brief
        extra_dirs: list[Path] = args.brief_data_dir or []
        briefs_and_stores: list[tuple[InvestigationBrief, ArchiveStore]] = []
        for idx, bp in enumerate(brief_paths):
            b_obj = InvestigationBrief.model_validate_json(bp.read_text(encoding="utf-8"))
            b_store = ArchiveStore(extra_dirs[idx]) if idx < len(extra_dirs) else store
            if not args.allow_archive_topic:
                ok_news, news_reasons = validate_news_worthiness(
                    b_obj,
                    b_store,
                    max_age_days=args.max_news_age_days,
                )
                if not ok_news:
                    print(
                        json.dumps(
                            {"error": "Non-news or stale brief rejected by structural gate", "reasons": news_reasons},
                            ensure_ascii=False,
                        )
                    )
                    return 2
            briefs_and_stores.append((b_obj, b_store))

        out_dir = args.out_dir or (data_dir / "video")
        out_dir.mkdir(parents=True, exist_ok=True)
        script_json_path = out_dir / "script.json"
        existing_vo_path = out_dir / "vo_lines.txt"
        reused_existing = False
        if getattr(args, "reuse_script", False):
            if not script_json_path.is_file():
                print(
                    json.dumps(
                        {
                            "error": "reuse_script_not_found",
                            "path": str(script_json_path),
                            "message": "已指定 --reuse-script，但未找到已有 script.json，已拒绝静默重生成。",
                        },
                        ensure_ascii=False,
                    )
                )
                return 2
            try:
                from citeline.produce.scriptwriter import VideoScript, sync_script_from_vo_lines

                script = VideoScript.model_validate_json(script_json_path.read_text(encoding="utf-8"))
                if getattr(args, "import_vo", False) and existing_vo_path.is_file():
                    script = sync_script_from_vo_lines(
                        script,
                        existing_vo_path,
                        briefs_and_stores=briefs_and_stores,
                        allow_ugc_sources=args.allow_ugc_sources,
                        pronunciation_dict_path=profile.pronunciation_dict_path,
                    )
                    print("[produce] 已按 --import-vo 将 vo_lines.txt 反向同步至 script.json。", file=sys.stderr, flush=True)
                reused_existing = True
                print("[produce] 复用已有编导口播稿 script.json（SSOT，跳过重复 LLM 编导）。", file=sys.stderr, flush=True)
            except Exception as exc:
                print(
                    json.dumps(
                        {
                            "error": "reuse_script_invalid",
                            "path": str(script_json_path),
                            "detail": str(exc),
                            "message": "读取或同步已有 script.json 失败，已终止以防覆盖手改文稿。",
                        },
                        ensure_ascii=False,
                    )
                )
                return 2

        if not reused_existing:
            if len(briefs_and_stores) == 1:
                primary_brief, primary_store = briefs_and_stores[0]
                script = build_video_script(
                    primary_brief,
                    primary_store,
                    max_claims=args.max_claims,
                    profile=profile,
                    allow_ugc_sources=args.allow_ugc_sources,
                )
            else:
                script = build_episode_script(
                    briefs_and_stores,
                    episode_title=args.episode_title,
                    max_claims_per_topic=args.max_claims,
                    profile=profile,
                    allow_ugc_sources=args.allow_ugc_sources,
                )

            if args.polish_llm and cfg.llm_base_url and cfg.llm_api_key and cfg.llm_model:
                llm = build_llm_client(cfg)
                all_claims = [c for b, _ in briefs_and_stores for c in b.claims]
                prior_map: dict[str, str] = {}
                try:
                    from citeline.investigate.continuity import build_prior_coverage_map

                    episodes_root = out_dir.parent.parent if out_dir.parent.parent.name == "studio_episodes" else (data_dir.parent / "studio_episodes")
                    cur_ep = out_dir.parent.name if out_dir.parent.parent.name == "studio_episodes" else ""
                    prior_map = build_prior_coverage_map(
                        [b for b, _ in briefs_and_stores],
                        episodes_root=episodes_root,
                        exclude_episode_id=cur_ep,
                    )
                except Exception:
                    prior_map = {}
                script = polish_script_with_llm(
                    script,
                    all_claims,
                    llm,
                    briefs=[b for b, _ in briefs_and_stores],
                    stores=[s for _, s in briefs_and_stores],
                    profile=profile,
                    allow_ugc_sources=args.allow_ugc_sources,
                    prior_coverage_map=prior_map or None,
                )

        out_mp4 = args.out_mp4 or (out_dir / f"{script.topic_id}.mp4")
        if reused_existing and getattr(args, "import_vo", False) and existing_vo_path.is_file():
            vo_lines_path = existing_vo_path
        else:
            vo_lines_path = write_vo_lines(script, existing_vo_path, profile=profile)
        script_json_path.write_text(script.model_dump_json(indent=2), encoding="utf-8")

        from citeline.produce.script_eval import evaluate_episode_script
        from citeline.produce.scriptwriter import (
            check_script_approval,
            write_review_pack,
            write_script_approval,
        )

        prod_mem_store = None
        try:
            from citeline.memory.store import ChannelMemoryStore, DEFAULT_MEMORY_DB

            if DEFAULT_MEMORY_DB.is_file():
                prod_mem_store = ChannelMemoryStore(DEFAULT_MEMORY_DB)
        except Exception:
            prod_mem_store = None

        eval_report = evaluate_episode_script(
            script,
            [b for b, _ in briefs_and_stores],
            stores=[s for _, s in briefs_and_stores],
            profile=profile,
            memory_store=prod_mem_store,
            exclude_parent_key=out_dir.parent.name,
        )
        review_pack_path = write_review_pack(
            script,
            briefs_and_stores,
            out_dir / "review_pack.md",
            eval_report=eval_report,
        )
        from citeline.produce.handoff import (
            init_engine_retro,
            resolve_handoff_dir,
            write_script_handoff,
            write_video_handoff,
        )

        handoff_dir = resolve_handoff_dir(out_dir)
        script_handoff_path, script_round_num = write_script_handoff(
            handoff_dir=handoff_dir,
            episode_id=script.topic_id,
            script=script,
            review_pack_path=review_pack_path,
            eval_report=eval_report,
        )
        if getattr(args, "approve_script", False):
            approval_path = write_script_approval(out_dir, script)
            print(f"[produce] 已写入文稿审批放行记录：{approval_path}", file=sys.stderr, flush=True)

        if args.stage == "script":
            full_issues = list(getattr(eval_report, "all_issues", None) or eval_report.top_issues or [])
            excl = set(eval_report.blocking_issues) | set(eval_report.compliance_warnings) | set(eval_report.news_photo_warnings)
            all_non_blocking = [x for x in full_issues if x not in excl]
            print(
                json.dumps(
                    {
                        "stage": "script",
                        "topic_id": script.topic_id,
                        "profile": profile.profile_id,
                        "script": str(out_dir / "script.json"),
                        "vo_lines": str(vo_lines_path),
                        "review_pack": str(review_pack_path),
                        "script_handoff": str(script_handoff_path),
                        "script_round": script_round_num,
                        "decisions": str(handoff_dir / "decisions.md"),
                        "approved": bool(getattr(args, "approve_script", False)),
                        "lines": len(script.lines),
                        "eval_score": eval_report.total_score,
                        "eval_grade": eval_report.grade,
                        "blocking_issues": eval_report.blocking_issues,
                        "compliance_warnings": eval_report.compliance_warnings,
                        "news_photo_warnings": eval_report.news_photo_warnings,
                        "high_risk_pronunciations": eval_report.high_risk_pronunciations,
                        "all_issues_count": len(all_non_blocking),
                        "warnings": all_non_blocking,
                        "topic_scores": [
                            {
                                "topic_id": t.topic_id,
                                "title": t.title,
                                "score": t.score,
                                "issue_count": len(t.issues),
                            }
                            for t in eval_report.topics
                        ],
                    },
                    ensure_ascii=False,
                )
            )
            return 0

        if args.stage in ("audio", "all"):
            if not getattr(args, "skip_approval_check", False):
                ok_appr, appr_msg = check_script_approval(out_dir, script)
                if not ok_appr:
                    print(
                        json.dumps(
                            {
                                "error": "script_approval_required",
                                "message": appr_msg,
                                "review_pack": str(review_pack_path),
                                "hint": "请先对照 review_pack.md 审阅全文，确认通过后加 --approve-script 放行（或测试时传 --skip-approval-check）。",
                            },
                            ensure_ascii=False,
                        )
                    )
                    return 2
            if eval_report.blocking_issues:
                print(
                    json.dumps(
                        {
                            "error": "script_blocking_issues",
                            "message": f"文稿存在 {len(eval_report.blocking_issues)} 项硬性结构错误，已阻断配音/渲染。",
                            "blocking_issues": eval_report.blocking_issues,
                            "review_pack": str(review_pack_path),
                            "hint": "请先修复 script.json 中的上述阻断项（中置句号/顿号行尾劈行/信源层级错配/同组混绑多信源/直引未命中/news_photo失联），再重新执行。",
                        },
                        ensure_ascii=False,
                    )
                )
                return 2

        def _validate_skip_tts_artifacts(vp: Path, wav_p: Path, tl_p: Path) -> Optional[dict[str, Any]]:
            if not wav_p.is_file():
                return {
                    "error": "skip_tts_timeline_mismatch",
                    "message": f"已指定 --skip-tts，但音频文件不存在：{wav_p}",
                }
            if not tl_p.is_file():
                return {
                    "error": "skip_tts_timeline_mismatch",
                    "message": f"已指定 --skip-tts，但时间轴文件不存在：{tl_p}",
                }
            try:
                tl_obj = json.loads(tl_p.read_text(encoding="utf-8"))
            except Exception as exc:
                return {
                    "error": "skip_tts_timeline_mismatch",
                    "message": f"时间轴文件解析失败：{tl_p}",
                    "detail": str(exc),
                }
            tl_sents = tl_obj.get("sentences") or []
            tl_count = len(tl_sents)
            vo_raw_lines = [
                ln.strip()
                for ln in vp.read_text(encoding="utf-8").splitlines()
                if ln.strip() and not ln.strip().startswith("#")
            ]
            vo_count = len(vo_raw_lines)
            if tl_count != vo_count:
                return {
                    "error": "skip_tts_timeline_mismatch",
                    "message": f"vo_lines.txt 非空句数（{vo_count}）与 timeline.json 句数（{tl_count}）不一致，已阻止复用过期配音。",
                    "vo_lines_count": vo_count,
                    "timeline_sentences_count": tl_count,
                }
            # Content fingerprint check: prevent reusing stale audio when text/numbers changed at same line count
            import re as _re

            _strip_p = lambda t: _re.sub(r"[\s，。、；：！？“”‘’\"'《》（）()—–\-「」『』]", "", t or "")

            def _line_matches_tl(vo_ln: str, tl_txt: str) -> bool:
                if " || " in vo_ln:
                    d_part, s_part = vo_ln.split(" || ", 1)
                else:
                    d_part, s_part = vo_ln, vo_ln
                tl_c = _strip_p(tl_txt)
                d_c = _strip_p(d_part)
                s_c = _strip_p(s_part)
                if not tl_c:
                    return True
                if tl_c == d_c or tl_c == s_c:
                    return True
                tl_nums = _re.findall(r"\d+(?:\.\d+)?", tl_txt or "")
                d_nums = _re.findall(r"\d+(?:\.\d+)?", d_part)
                s_nums = _re.findall(r"\d+(?:\.\d+)?", s_part)
                if tl_nums and tl_nums != d_nums and tl_nums != s_nums:
                    return False
                tl_bi = {tl_c[k : k + 2] for k in range(max(0, len(tl_c) - 1))}
                for cand in (d_c, s_c):
                    c_bi = {cand[k : k + 2] for k in range(max(0, len(cand) - 1))}
                    if tl_bi and c_bi:
                        jacc = len(tl_bi & c_bi) / max(1, len(tl_bi | c_bi))
                        if jacc >= 0.85:
                            return True
                return False

            mismatch_indices = [
                idx
                for idx, (v_ln, tl_s) in enumerate(zip(vo_raw_lines, tl_sents))
                if not _line_matches_tl(v_ln, str(tl_s.get("text") or ""))
            ]
            if mismatch_indices:
                return {
                    "error": "skip_tts_timeline_mismatch",
                    "message": f"vo_lines.txt 与 timeline.json 同句数但文本内容指纹不一致（共 {len(mismatch_indices)} 句变更），已阻止静默复用过期配音。",
                    "vo_lines_count": vo_count,
                    "timeline_sentences_count": tl_count,
                    "mismatch_indices": mismatch_indices[:10],
                }
            return None

        if args.stage == "audio":
            vo_wav = out_dir / "vo.wav"
            timeline_path = out_dir / "timeline.json"
            if not args.skip_tts:
                print("[produce] (audio) 正在调用 OmniVoice GPU 合成配音（含单句增量缓存与语速重试）...", file=sys.stderr, flush=True)
                synthesize_voiceover(
                    vo_lines_path,
                    vo_wav,
                    timeline_path,
                    tts_python=args.tts_python,
                    tts_script=args.tts_script,
                    voice=args.voice or profile.tts_voice,
                    speed=profile.tts_speed,
                    pause_ms=profile.tts_pause_ms,
                    pronunciation_dict_path=profile.pronunciation_dict_path,
                    enable_asr_audit=not getattr(args, "no_align_whisper", False),
                    asr_model_size=getattr(args, "whisper_model", "base") or "base",
                )
                print("[produce] (audio) 配音与时间轴合成完成。", file=sys.stderr, flush=True)
            else:
                bad_tts = _validate_skip_tts_artifacts(vo_lines_path, vo_wav, timeline_path)
                if bad_tts is not None:
                    print(json.dumps(bad_tts, ensure_ascii=False))
                    return 2
            wpm_audit = audit_audio_wpm(vo_lines_path, timeline_path, profile=profile)
            from citeline.produce.scriptwriter import (
                _parse_vo_lines,
                _tts_utterance_key,
                apply_tts_pronunciation_map,
                load_tts_pronunciation_map,
            )

            eff_voice = args.voice or profile.tts_voice
            pron_map_audio = load_tts_pronunciation_map(profile.pronunciation_dict_path)
            vo_parsed = _parse_vo_lines(vo_lines_path)
            cache_root = vo_wav.parent / "tts_cache"
            high_risk_wavs: list[dict[str, Any]] = []
            for finding in eval_report.high_risk_pronunciations:
                m_g = re.match(r"^\[g=(\d+)\]", finding)
                gid = int(m_g.group(1)) if m_g else -1
                wav_p_str = ""
                exists = False
                if 0 <= gid < len(vo_parsed):
                    _, raw_spk = vo_parsed[gid]
                    eff_spk = apply_tts_pronunciation_map(raw_spk, pronunciation_map=pron_map_audio)
                    key = _tts_utterance_key(eff_voice, profile.tts_speed, eff_spk)
                    cand_wav = cache_root / f"{key}.wav"
                    wav_p_str = str(cand_wav)
                    exists = cand_wav.is_file()
                high_risk_wavs.append(
                    {
                        "group": gid,
                        "finding": finding,
                        "wav_path": wav_p_str,
                        "exists": exists,
                    }
                )
            print(
                json.dumps(
                    {
                        "stage": "audio",
                        "topic_id": script.topic_id,
                        "profile": profile.profile_id,
                        "vo_wav": str(vo_wav),
                        "timeline": str(timeline_path),
                        "eval_score": eval_report.total_score,
                        "wpm_audit": wpm_audit,
                        "high_risk_pronunciation_wavs": high_risk_wavs,
                    },
                    ensure_ascii=False,
                )
            )
            return 0

        print(f"[produce] (1/5) 抓取证据卡与生成审片板 ({len(briefs_and_stores)} 条选题)...", file=sys.stderr, flush=True)
        eff_card_mode = (
            "editorial_html"
            if args.skip_live_shot
            else getattr(profile, "card_render_mode", "editorial_html")
        )
        assets = capture_episode_evidence_cards(
            briefs_and_stores,
            out_dir / "evidence_cards",
            prefer_live_webpage=(not args.skip_live_shot and eff_card_mode == "live_web"),
            prefer_snapshot=args.prefer_snapshot,
            force_recapture=args.force_recapture,
            profile=profile,
            script=script,
            card_render_mode=eff_card_mode,
            fetch_news_photos=(not args.skip_live_shot),
        )
        print(f"[produce] (1/5) 证据卡就绪：共 {len(assets)} 项，正在生成审片板...", file=sys.stderr, flush=True)
        review_board_path, review_summary = generate_review_board_html(
            script,
            assets,
            out_dir / "review_board.html",
        )
        if args.stage == "review":
            print(
                json.dumps(
                    {
                        "stage": "review",
                        "topic_id": script.topic_id,
                        "profile": profile.profile_id,
                        "evidence_cards": len(assets),
                        **review_summary,
                    },
                    ensure_ascii=False,
                )
            )
            return 0

        vo_wav = out_dir / "vo.wav"
        timeline_path = out_dir / "timeline.json"
        if not args.skip_tts:
            print("[produce] (2/5) 正在调用 OmniVoice GPU 合成配音（含单句增量缓存）...", file=sys.stderr, flush=True)
            synthesize_voiceover(
                vo_lines_path,
                vo_wav,
                timeline_path,
                tts_python=args.tts_python,
                tts_script=args.tts_script,
                voice=args.voice or profile.tts_voice,
                speed=profile.tts_speed,
                pause_ms=profile.tts_pause_ms,
                pronunciation_dict_path=profile.pronunciation_dict_path,
                enable_asr_audit=not getattr(args, "no_align_whisper", False),
                asr_model_size=getattr(args, "whisper_model", "base") or "base",
            )
            print("[produce] (2/5) 配音与时间轴合成完成。", file=sys.stderr, flush=True)
        else:
            bad_tts = _validate_skip_tts_artifacts(vo_lines_path, vo_wav, timeline_path)
            if bad_tts is not None:
                print(json.dumps(bad_tts, ensure_ascii=False))
                return 2
        timeline = json.loads(timeline_path.read_text(encoding="utf-8"))
        wpm_audit = audit_audio_wpm(vo_lines_path, timeline_path, profile=profile)

        eff_host_avatar = args.host_avatar
        if eff_host_avatar is None and getattr(profile, "host_avatar_path", None):
            cand_av = Path(str(profile.host_avatar_path))
            if cand_av.is_file():
                eff_host_avatar = cand_av

        print(f"[produce] (3/5) 构建渲染清单与混音广播音效（实测语速 {wpm_audit.get('wpm', '?')} 字/分）...", file=sys.stderr, flush=True)
        manifest = build_render_manifest(
            script,
            timeline,
            assets,
            profile=profile,
            host_avatar_path=eff_host_avatar,
            skip_dwell_stabilize=True,
        )
        if not getattr(args, "no_align_whisper", False):
            try:
                from citeline.produce.subtitle_align import align_manifest_subtitles

                manifest, align_stats = align_manifest_subtitles(
                    manifest,
                    vo_wav,
                    model_size=getattr(args, "whisper_model", "base") or "base",
                )
                if align_stats.get("aligned"):
                    print(
                        f"[produce] 字幕精对齐完成（{align_stats.get('backend', 'auto')}）：{align_stats.get('adjusted_groups', 0)} 组 / "
                        f"{align_stats.get('words_detected', 0)} 词（{align_stats.get('device', 'cpu')}）。",
                        file=sys.stderr,
                        flush=True,
                    )
                align_prosody = list(align_stats.get("prosody_splits") or [])
                if align_prosody:
                    audit_json_path = out_dir / "audio_audit.json"
                    try:
                        existing_audit = (
                            json.loads(audit_json_path.read_text(encoding="utf-8"))
                            if audit_json_path.is_file()
                            else {"flagged_count": 0, "items": []}
                        )
                        existing_audit["prosody_splits"] = align_prosody
                        audit_json_path.write_text(
                            json.dumps(existing_audit, ensure_ascii=False, indent=2),
                            encoding="utf-8",
                        )
                    except Exception:
                        pass
            except Exception as exc:
                print(f"[produce] Faster-Whisper 字幕精对齐跳过（{exc}），沿用字重比例切分。", file=sys.stderr, flush=True)

        from citeline.produce.renderer import audit_rendered_manifest, stabilize_manifest_dwell_times

        # Stabilize shot dwell times AFTER subtitle alignment so final cut boundaries reflect real speech
        manifest = stabilize_manifest_dwell_times(
            manifest,
            available_assets=set(assets.keys()),
        )

        manifest["card_texts"] = {
            k: (a.rendered_text or a.quote or "")
            for k, a in assets.items()
            if (a.rendered_text or a.quote)
        }
        manifest["card_dom_audits"] = {
            k: a.dom_audit
            for k, a in assets.items()
            if getattr(a, "dom_audit", None)
        }
        visual_audit = audit_rendered_manifest(
            manifest,
            script=script,
            assets=assets,
            card_texts=manifest["card_texts"],
            card_dom_audits=manifest["card_dom_audits"],
            raise_on_critical=True,
        )
        manifest["visual_audit"] = visual_audit
        print(
            f"[produce] (3/5) 视觉防呆门禁：passed={visual_audit['passed']} | "
            f"跨章串卡={len(visual_audit['cross_chapter_violations'])} | "
            f"连续死卡={len(visual_audit['stuck_card_warnings'])} | "
            f"脏文本={len(visual_audit['dirty_text_warnings'])}",
            file=sys.stderr,
            flush=True,
        )
        if not visual_audit["passed"]:
            print(f"[produce][WARN] 视觉防呆告警明细：{json.dumps(visual_audit, ensure_ascii=False)}", file=sys.stderr, flush=True)
        (out_dir / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")

        from citeline.produce.audio_sfx import measure_ebur128_loudness, mix_broadcast_sfx

        final_audio = mix_broadcast_sfx(
            vo_wav,
            out_dir / "vo_mixed.wav",
            manifest,
            enable_intro_chime=profile.enable_intro_chime,
            enable_page_turn=profile.enable_page_turn_sfx,
            enable_loudnorm=profile.enable_audio_loudnorm,
            target_lufs=profile.target_lufs,
        )
        loudness_audit = measure_ebur128_loudness(final_audio, target_lufs=profile.target_lufs)
        if loudness_audit is not None:
            manifest["loudness_audit"] = loudness_audit
            (out_dir / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")

        print(f"[produce] (4/5) 正在渲染 1080p{args.fps} 成片：{out_mp4.name} ...", file=sys.stderr, flush=True)
        render_video(
            manifest,
            out_mp4,
            final_audio,
            fps=args.fps,
            preview_dir=out_dir / "previews",
            player_html_path=out_dir / "player.html",
        )
        print("[produce] (4/5) 视频渲染完成，正在生成封面与 B 站发布包...", file=sys.stderr, flush=True)

        cover_path = None
        cover_4x3_path = None
        cover_bg_warning = None
        if args.cover:
            hl1 = (args.cover_line1 or "").strip() or make_clean_short_label(briefs_and_stores[0][0], max_len=8)
            hl2 = (args.cover_line2 or "").strip() or (
                make_clean_short_label(briefs_and_stores[1][0], max_len=8) if len(briefs_and_stores) > 1 else ""
            )
            first_bg, cover_bg_warning = select_cover_background(
                hl1,
                chapters=list(script.chapters),
                sentences=manifest.get("sentences") or [],
                assets=assets,
                evidence_dir=out_dir / "evidence_cards",
                explicit_bg=args.cover_bg if args.cover_bg and args.cover_bg.is_file() else None,
            )
            if cover_bg_warning:
                print(f"[produce][WARN] {cover_bg_warning}", file=sys.stderr, flush=True)
            badge_text = (args.cover_badge or "").strip() or profile.show_name or "引线简报"
            cover_path, cover_4x3_path = generate_episode_covers(
                out_dir / f"cover_{out_mp4.stem}.png",
                hl1,
                hl2,
                bg_image_path=first_bg,
                host_sticker_path=eff_host_avatar,
                badge_text=badge_text,
                glow_rgb=profile.palette.accent_glow_rgb,
            )

        from citeline.produce.publish_pack import generate_publish_pack

        pack = generate_publish_pack(
            script=script,
            manifest=manifest,
            briefs_and_stores=briefs_and_stores,
            out_dir=out_dir,
            mp4_path=out_mp4,
            cover_path=cover_path,
            cover_4x3_path=cover_4x3_path,
            cover_warning=cover_bg_warning,
        )
        video_handoff_path = write_video_handoff(
            handoff_dir=handoff_dir,
            video_dir=out_dir,
            episode_id=script.topic_id,
            manifest=manifest,
            mp4_path=out_mp4,
            cover_path=cover_path,
            cover_4x3_path=cover_4x3_path,
            high_risk_findings=eval_report.high_risk_pronunciations,
            auto_ingest_memory=(
                out_dir.parent.parent.name == "studio_episodes"
                and (out_dir.parent / "briefs").is_dir()
            ),
        )
        engine_retro_path = init_engine_retro(
            handoff_dir=handoff_dir,
            episode_id=script.topic_id,
        )

        print(
            json.dumps(
                {
                    "topic_id": script.topic_id,
                    "profile": profile.profile_id,
                    "mp4": str(out_mp4),
                    "cover": str(cover_path) if cover_path else None,
                    "cover_4x3": str(cover_4x3_path) if cover_4x3_path else None,
                    "review_board": str(review_board_path),
                    "video_handoff": str(video_handoff_path),
                    "engine_retro": str(engine_retro_path),
                    "publish_pack": pack.publish_dir,
                    "description": pack.description_path,
                    "flagged_lines": review_summary["flagged_lines"],
                    "duration": manifest["duration"],
                    "sentences": len(manifest["sentences"]),
                    "evidence_cards": len(assets),
                    "wpm_audit": wpm_audit,
                    "loudness_audit": loudness_audit,
                    "visual_audit": visual_audit,
                },
                ensure_ascii=False,
            )
        )
        return 0

    return 1


def _probe_toolchain(*, deep: bool = False) -> dict[str, Any]:
    """Probe ffmpeg/NVENC, TTS env vars, and (optionally) Edge via Playwright for production readiness."""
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

    tts_py = os.getenv("CITELINE_TTS_PYTHON", "")
    tts_script = os.getenv("CITELINE_TTS_SCRIPT", "")
    tools["tts"] = {
        "python_configured": bool(tts_py),
        "python_exists": bool(tts_py) and Path(tts_py).is_file(),
        "script_configured": bool(tts_script),
        "script_exists": bool(tts_script) and Path(tts_script).is_file(),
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
                OpenAICompatibleClient(
                    base_url=base_url,
                    api_key=api_key,
                    model=model,
                    timeout_sec=cfg.llm_timeout_sec,
                    reasoning_effort=cfg.llm_reasoning_effort if label == "primary" else "",
                ).complete_json(
                    system_prompt='Reply with JSON {"ok": true}.',
                    user_prompt="ping",
                )
                entry["reachable"] = True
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
        ensure_local_llm(cfg, auto_start=auto_start)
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
    return main(argv)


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


if __name__ == "__main__":
    sys.exit(main())
