"""Modular CLI subpackage for Citeline (preserves 100% compatibility with ``citeline.cli:main``)."""

from __future__ import annotations

import argparse
from pathlib import Path

from citeline.cli import (
    collect_cmd,
    commentary_cmd,
    memory_cmd,
    ops_cmd,
    produce_cmd,
    studio_cmd,
)
from citeline.cli.common import (
    _build_adapters,
    _probe_llm_endpoints,
    _probe_toolchain,
    run_doctor,
    run_episode_command,
    run_investigate_command,
    run_pipeline_command,
)
from citeline.config import CitelineConfig
from citeline.runtime_deps import ensure_collect_services, ensure_local_llm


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
    p_short.add_argument("--export-editor-pool", type=Path, default=None, help="Fast O(N) export of high-signal veto-filtered candidates Markdown for 《引线观察》 editorial selection")
    p_short.add_argument("--editor-pool-limit", type=int, default=40, help="Max candidates in --export-editor-pool Markdown (default: 40)")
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
    p_prod.add_argument("--force-cover", action="store_true", help="Overwrite existing cover PNGs even if custom covers already exist")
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
    p_prod.add_argument(
        "--enable-remotion-cards",
        action="store_true",
        help="Optionally render 1-2 climax numeric visual_cards via motion_studio Remotion (auto-fallback to static PNG)",
    )

    p_pub = sub.add_parser("publish-pack", help="Export Bilibili description (timestamps + per-story URLs) and source audit pack")
    p_pub.add_argument("--out-dir", type=Path, required=True, help="Episode output directory containing script.json and manifest.json")
    p_pub.add_argument("--brief", type=Path, action="append", required=True, help="Brief JSON(s) in episode order")
    p_pub.add_argument("--data-dir", type=Path, default=None, help="Default archive data directory")
    p_pub.add_argument("--brief-data-dir", type=Path, action="append", default=None, help="Optional per-brief archive data directory")

    p_rerender = sub.add_parser("rerender", help="Hot-rerender MP4 after card edits (auto-refreshes manifest base64 images, skips TTS)")
    p_rerender.add_argument("--out-dir", type=Path, required=True, help="Episode output directory containing manifest.json and evidence_cards/")
    p_rerender.add_argument("--out-mp4", type=Path, default=None, help="Optional output MP4 path (defaults to existing *.mp4 or <topic_id>.mp4)")
    p_rerender.add_argument("--fps", type=int, default=30, help="Output video FPS (default: 30)")

    p_xfc = sub.add_parser("export-fcpxml", help="Export DaVinci Resolve 18.6 FCPXML 1.9 + pixel-identical subtitles + UTF-8 SRT for a 《引线简报》 episode")
    p_xfc.add_argument("--episode-dir", type=Path, required=True, help="Episode directory or video output directory containing manifest.json")
    p_xfc.add_argument("--out-dir", type=Path, default=None, help="Optional output directory for .fcpxml and Resolve assets")
    p_xfc.add_argument("--manifest", type=Path, default=None, help="Optional explicit manifest.json path")
    p_xfc.add_argument("--audio", type=Path, default=None, help="Optional explicit VO WAV path")
    p_xfc.add_argument("--fps", type=int, default=30, help="Timeline FPS (default: 30)")
    p_xfc.add_argument("--fcpxml-name", default=None, help="Optional output .fcpxml filename")
    p_xfc.add_argument("--srt-name", default=None, help="Optional output .srt filename")
    p_xfc.add_argument("--no-progress-bar", action="store_true", help="Omit smooth V4_PROGRESS overlay track")
    p_xfc.add_argument("--no-broadcast-subtitles", action="store_true", help="Omit pixel-identical V3_SUBTITLES PNG track")
    p_xfc.add_argument("--no-cache", action="store_true", help="Disable cached derived media reuse")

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
    p_ops.add_argument("--bvid", default=None, help="Optional single-video bvid for analytics detail pull")
    p_ops.add_argument("--title", default=None, help="Bilibili video title (<= 80 chars)")
    p_ops.add_argument("--tags", default="", help="Comma-separated Bilibili tags (max 10)")
    p_ops.add_argument("--cover", type=Path, default=None, help="Explicit 16:9 cover PNG/JPG path")
    p_ops.add_argument("--cover-4x3", type=Path, default=None, help="Explicit 4:3 cover PNG/JPG path")
    p_ops.add_argument("--category", default="知识", help="Bilibili partition/category name (default: 知识)")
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
        help="Bi-temporal cross-episode memory & prediction ledger: ingest, recall, ledger, resolve, set-bvid, set-status, stats",
    )
    p_mem.add_argument(
        "memory_action",
        choices=("ingest", "recall", "ledger", "resolve", "set-bvid", "set-status", "stats"),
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
    p_mem.add_argument("--status", choices=("open", "verified", "falsified", "superseded", "all", "published", "abandoned", "draft", "planned"), default="open", help="Claim/episode status filter or target status")
    p_mem.add_argument("--claim-id", type=int, default=None, help="Claim ID to resolve")
    p_mem.add_argument("--by-episode", default="", help="Episode ID that verified/falsified a prior claim")
    p_mem.add_argument("--note", default="", help="Resolution note (for resolve)")

    p_comm = sub.add_parser(
        "commentary",
        help="Long-form commentary (《引线观察》) tools: approve, script-eval, audio, cover, resolve-urls, retro, publish-pack, fix-subtitles, visual-gate, render, export-otio, export-fcpxml, import-otio",
    )
    p_comm.add_argument(
        "commentary_action",
        choices=("approve", "script-eval", "audio", "cover", "resolve-urls", "retro", "publish-pack", "fix-subtitles", "visual-gate", "render", "handoff", "build-assets", "export-otio", "export-fcpxml", "import-otio"),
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
    p_comm.add_argument("--align-backend", choices=("auto", "qwen3", "whisper"), default=None, help="Subtitle alignment backend (for audio; defaults to YAML audio.align_backend)")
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
    p_comm.add_argument("--overrides", type=Path, default=None, help="Optional overrides.json path (for render / import-otio)")
    p_comm.add_argument("--otio", type=Path, default=None, help="Input .otio timeline path (for import-otio)")
    p_comm.add_argument("--bgm", type=Path, default=None, help="Optional BGM audio path for A2 track (for export-otio)")
    p_comm.add_argument("--fps", type=int, default=None, help="Timeline FPS override (default: 30, for export-otio)")
    p_comm.add_argument("--per-sentence-audio", action="store_true", help="Emit per-sentence A1 clips when individual WAVs exist (for export-otio)")
    p_comm.add_argument("--presets", type=Path, default=None, help="Optional custom resolve_motion_presets.yaml path (for export-fcpxml)")
    p_comm.add_argument("--fcpxml-name", default=None, help="Optional output .fcpxml filename (for export-fcpxml)")
    p_comm.add_argument("--pass-threshold", type=float, default=None, help="Pass score threshold for commentary script-eval (default: 75.0)")
    p_comm.add_argument("--max-monologue-chars", type=int, default=None, help="Soft monologue length cap for commentary script-eval")
    p_comm.add_argument("--skip-script-eval", action="store_true", help="Skip pre-TTS script-eval check during commentary audio")
    p_comm.add_argument("--strict-script-eval", action="store_true", help="Fail commentary audio when pre-TTS script-eval does not pass")

    args = parser.parse_args(argv)
    env_file = getattr(args, "env_file", Path(".env"))
    cfg = CitelineConfig.from_env(env_file=env_file)

    for handler in (
        collect_cmd.dispatch,
        studio_cmd.dispatch,
        produce_cmd.dispatch,
        commentary_cmd.dispatch,
        ops_cmd.dispatch,
        memory_cmd.dispatch,
    ):
        rc = handler(args, cfg, env_file)
        if rc is not None:
            return rc
    return 1


__all__ = [
    "_build_adapters",
    "_probe_llm_endpoints",
    "_probe_toolchain",
    "ensure_collect_services",
    "ensure_local_llm",
    "main",
    "run_doctor",
    "run_episode_command",
    "run_investigate_command",
    "run_pipeline_command",
]
