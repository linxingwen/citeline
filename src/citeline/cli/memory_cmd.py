"""CLI handler for memory subcommands."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from citeline.config import CitelineConfig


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
            st = mstore.stats()
            print(json.dumps(st, ensure_ascii=False, indent=2))
            if st.get("missing_bvid_episodes_count", 0) > 0 and st.get("missing_bvid_reminder"):
                print(f"\n{st['missing_bvid_reminder']}", file=sys.stderr)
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
        if args.memory_action == "set-status":
            raw_status = str(getattr(args, "status", "") or "").strip().lower()
            if not raw_status:
                print(json.dumps({"ok": False, "error": "set-status 需要提供 --status (published/abandoned/draft/planned)"}, ensure_ascii=False))
                return 2
            try:
                norm_status = mstore.normalize_episode_status(raw_status)
            except ValueError as exc:
                print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False))
                return 2
            if getattr(args, "episode_id", None):
                ok = mstore.set_episode_status(args.episode_id, norm_status)
                print(json.dumps({"ok": ok, "episode_id": args.episode_id, "status": norm_status}, ensure_ascii=False))
                return 0 if ok else 1
            if getattr(args, "episode_num", None) is not None:
                updated_rows = mstore.set_episode_status_by_show_num(args.show, args.episode_num, norm_status)
                print(
                    json.dumps(
                        {
                            "ok": updated_rows > 0,
                            "show_type": mstore.normalize_show_type(args.show),
                            "episode_num": args.episode_num,
                            "updated_items": updated_rows,
                            "status": norm_status,
                        },
                        ensure_ascii=False,
                    )
                )
                return 0 if updated_rows > 0 else 1
            print(json.dumps({"ok": False, "error": "set-status 需要提供 --episode-id，或同时提供 --show 与 --episode-num"}, ensure_ascii=False))
            return 2
        if args.memory_action == "record-perf":
            ep_key = str(getattr(args, "episode_id", "") or "").strip()
            bvid_val = str(getattr(args, "bvid", "") or "").strip()
            if not ep_key and not bvid_val:
                print(json.dumps({"ok": False, "error": "record-perf 需要提供 --episode-id 或 --bvid"}, ensure_ascii=False))
                return 2
            rec = mstore.record_episode_performance(
                episode_key=ep_key,
                bvid=bvid_val,
                platform=str(getattr(args, "platform", "bilibili") or "bilibili"),
                snapshot_date=getattr(args, "snapshot_date", None),
                views=int(getattr(args, "views", 0) or 0),
                likes=int(getattr(args, "likes", 0) or 0),
                coins=int(getattr(args, "coins", 0) or 0),
                favorites=int(getattr(args, "favorites", 0) or 0),
                danmaku=int(getattr(args, "danmaku", 0) or 0),
                replies=int(getattr(args, "replies", 0) or 0),
                shares=int(getattr(args, "shares", 0) or 0),
                ctr=getattr(args, "ctr", None),
                retention=getattr(args, "retention", None),
                avg_watch_sec=getattr(args, "avg_watch_sec", None),
                note=str(getattr(args, "note", "") or ""),
            )
            print(json.dumps({"ok": True, "performance": rec}, ensure_ascii=False, indent=2))
            return 0
        if args.memory_action == "sync-analytics":
            analytics_file = getattr(args, "analytics_file", None)
            if analytics_file is None or not Path(analytics_file).is_file():
                print(json.dumps({"ok": False, "error": "sync-analytics 需要提供有效的 --analytics-file JSON 路径"}, ensure_ascii=False))
                return 2
            sync_res = mstore.sync_bilibili_analytics(
                Path(analytics_file),
                snapshot_date=getattr(args, "snapshot_date", None),
                include_unmatched=bool(getattr(args, "include_unmatched", False)),
            )
            print(json.dumps(sync_res, ensure_ascii=False, indent=2))
            return 0


    return None
