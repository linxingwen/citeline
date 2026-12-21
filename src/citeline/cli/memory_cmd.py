"""CLI handler for memory subcommands."""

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
from citeline.investigate.investigator import ArchiveRuleRetriever, Investigator
from citeline.investigate.llm import LLMClient, OpenAICompatibleClient, build_llm_client, build_synth_llm_client
from citeline.investigate.renderer import render_brief_markdown
from citeline.investigate.web_retriever import CompositeRetriever, GovWebRetriever
from citeline.schema.models import InvestigationBrief
from citeline.storage.archive import ArchiveStore


def _cli_pkg():
    import citeline.cli as _pkg
    return _pkg


def dispatch(args: argparse.Namespace, cfg: CitelineConfig, env_file: Path) -> int | None:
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


    return None
