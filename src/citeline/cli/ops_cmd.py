"""CLI handler for ops subcommands."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from citeline.config import CitelineConfig


def _cli_pkg():
    import citeline.cli as _pkg
    return _pkg


def _discover_episode_covers(
    out_dir: Path,
    explicit_16x9: Path | None = None,
    explicit_4x3: Path | None = None,
) -> tuple[Path | None, Path | None]:
    """Resolve 16:9 and 4:3 covers distinctly so a newer `*_4x3.png` is never mistaken for 16:9."""
    cover_16x9: Path | None = None
    if explicit_16x9 is not None:
        cover_16x9 = explicit_16x9
    elif (out_dir / "cover_16x9.png").is_file():
        cover_16x9 = out_dir / "cover_16x9.png"
    else:
        cands_16x9 = [
            p
            for p in out_dir.glob("cover_*.png")
            if p.is_file() and not p.stem.lower().endswith("_4x3")
        ]
        if cands_16x9:
            cands_16x9.sort(key=lambda p: p.stat().st_mtime, reverse=True)
            cover_16x9 = cands_16x9[0]

    cover_4x3: Path | None = None
    if explicit_4x3 is not None:
        cover_4x3 = explicit_4x3
    elif cover_16x9 is not None and (cover_16x9.parent / f"{cover_16x9.stem}_4x3.png").is_file():
        cover_4x3 = cover_16x9.parent / f"{cover_16x9.stem}_4x3.png"
    elif explicit_16x9 is None and (out_dir / "cover_4x3.png").is_file():
        cover_4x3 = out_dir / "cover_4x3.png"
    elif explicit_16x9 is None:
        cands_4x3 = [p for p in out_dir.glob("cover_*_4x3.png") if p.is_file()]
        if cands_4x3:
            cands_4x3.sort(key=lambda p: p.stat().st_mtime, reverse=True)
            cover_4x3 = cands_4x3[0]

    return cover_16x9, cover_4x3


def dispatch(args: argparse.Namespace, cfg: CitelineConfig, env_file: Path) -> int | None:
    if args.command == "ops":
        from citeline.ops.bilibili import (
            bilibili_check_session,
            bilibili_login,
            bilibili_publish_video,
            bilibili_pull_analytics,
            bilibili_pull_video_detail,
            record_published_bvid_to_memory,
        )

        ops_base = args.data_dir or Path("data")
        if args.ops_action == "login":
            res = bilibili_login(data_dir=ops_base, timeout_sec=args.timeout)
        elif args.ops_action == "check":
            res = bilibili_check_session(data_dir=ops_base)
        elif args.ops_action == "analytics":
            target_bvid = str(getattr(args, "bvid", "") or "").strip()
            if target_bvid:
                res = bilibili_pull_video_detail(target_bvid, data_dir=ops_base)
            else:
                res = bilibili_pull_analytics(data_dir=ops_base)
            if res.get("status") == "ok" and isinstance(res.get("archives"), list):
                mem_db = getattr(args, "memory_db", None) or (ops_base / "memory" / "channel_memory.db")
                if Path(mem_db).is_file():
                    try:
                        from citeline.memory import ChannelMemoryStore

                        mstore = ChannelMemoryStore(Path(mem_db))
                        sync_res = mstore.sync_bilibili_analytics(res)
                        st = mstore.stats()
                        res["memory_sync"] = sync_res
                        res["missing_bvid_episodes_count"] = st["missing_bvid_episodes_count"]
                        if st["missing_bvid_fix_commands"]:
                            res["missing_bvid_fix_commands"] = st["missing_bvid_fix_commands"]
                    except Exception as exc:
                        res["memory_sync"] = {"ok": False, "error": str(exc)}
            if res.get("status") == "ok" and "ok" not in res:
                res["ok"] = True
        else:
            out_dir = args.out_dir
            if out_dir is None or not out_dir.is_dir():
                print(json.dumps({"ok": False, "error": "publish 需要提供有效的 --out-dir 视频目录"}, ensure_ascii=False))
                return 2
            mp4s = sorted(out_dir.glob("*.mp4"), key=lambda p: p.stat().st_mtime, reverse=True)
            if not mp4s:
                print(json.dumps({"ok": False, "error": f"目录中未找到 .mp4 成片: {out_dir}"}, ensure_ascii=False))
                return 2
            cover_path, cover_4x3_path = _discover_episode_covers(
                out_dir,
                explicit_16x9=getattr(args, "cover", None),
                explicit_4x3=getattr(args, "cover_4x3", None),
            )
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
                cover_path=cover_path,
                cover_4x3_path=cover_4x3_path,
                tags=tag_list,
                category=getattr(args, "category", "知识") or "知识",
                mode=args.mode,
                dry_run=args.dry_run,
                force=args.force,
                allow_high_risk=args.allow_high_risk,
                data_dir=ops_base,
            )
            real_bvid = str(res.get("bvid") or "").strip()
            if res.get("ok") and real_bvid and not args.dry_run:
                try:
                    res["memory_writeback"] = record_published_bvid_to_memory(
                        ep_id,
                        real_bvid,
                        memory_db=getattr(args, "memory_db", None),
                        data_dir=ops_base,
                    )
                except Exception as exc:  # noqa: BLE001
                    res["memory_writeback"] = {"ok": False, "error": str(exc)}
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0 if res.get("ok") else 1


    return None
