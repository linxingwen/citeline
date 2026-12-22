"""CLI handlers for collect, snapshot, shortlist, investigate, doctor, up, episode, and run."""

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
from citeline.investigate.renderer import render_brief_markdown
from citeline.investigate.web_retriever import CompositeRetriever, GovWebRetriever
from citeline.schema.models import InvestigationBrief
from citeline.storage.archive import ArchiveStore


def _cli_pkg():
    import citeline.cli as _pkg
    return _pkg


def dispatch(args: argparse.Namespace, cfg: CitelineConfig, env_file: Path) -> int | None:
    if args.command == "doctor":
        report = _cli_pkg().run_doctor(cfg, env_file=env_file, deep=args.deep)
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0

    if args.command == "up":
        svc_res = _cli_pkg().ensure_collect_services(cfg, auto_start=True)
        llm_res = _cli_pkg().ensure_local_llm(cfg, auto_start=True)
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
        return _cli_pkg().run_episode_command(
            cfg,
            args.spec,
            stage=args.stage,
            snapshots=not args.no_snapshots,
            auto_start=not args.no_auto_start,
            cli_overrides=ep_extra,
        )


    data_dir = getattr(args, "data_dir", None) or cfg.data_dir
    store = ArchiveStore(data_dir)

    if args.command == "collect":
        adapters = _cli_pkg()._build_adapters(args.sources, cfg)
        preflight = _cli_pkg().ensure_collect_services(cfg, adapters=adapters, auto_start=not args.no_auto_start)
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


    if args.command == "probe-sources":
        from citeline.collect.source_probe import probe_sources_config

        if not args.no_auto_start:
            adapters = _cli_pkg()._build_adapters(args.sources, cfg)
            _cli_pkg().ensure_collect_services(cfg, adapters=adapters, auto_start=True)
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
            llm_chk = _cli_pkg().ensure_local_llm(cfg, auto_start=not args.no_auto_start)
            if llm_chk.ready or cfg.llm_fallback_base_url:
                llm = None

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
            adapters = _cli_pkg()._build_adapters(args.sources, cfg)
            preflight = _cli_pkg().ensure_collect_services(cfg, adapters=adapters, auto_start=not args.no_auto_start)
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
        if getattr(args, "export_editor_pool", None) is not None:
            from citeline.investigate.editor_pool import build_editor_pool, render_editor_pool_markdown

            pool_days = args.max_age_days if args.max_age_days is not None else 21
            pool_limit = max(5, int(getattr(args, "editor_pool_limit", 40) or 40))
            entries = build_editor_pool(
                store.list_all(),
                max_age_days=pool_days,
                limit=pool_limit,
            )
            pool_path: Path = args.export_editor_pool
            pool_path.parent.mkdir(parents=True, exist_ok=True)
            pool_path.write_text(
                render_editor_pool_markdown(entries, max_age_days=pool_days),
                encoding="utf-8",
            )
            out_pool: dict[str, object] = {
                "ok": True,
                "editor_pool_md": str(pool_path),
                "count": len(entries),
                "max_age_days": pool_days,
                "top_titles": [e.title for e in entries[:10]],
            }
            if preflight is not None:
                out_pool["collect_preflight"] = {
                    "ready": preflight.ready,
                    "started": preflight.started,
                    "still_down": preflight.still_down,
                }
            if collect_stats is not None:
                out_pool["collect_stats"] = {
                    "total_sources": collect_stats.total_sources,
                    "ok_sources": collect_stats.ok_sources,
                    "failed_sources": collect_stats.failed_sources,
                    "saved": collect_stats.saved,
                }
            print(json.dumps(out_pool, ensure_ascii=False, indent=2))
            return 0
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
                    from citeline.memory.history import ChannelHistoryIndex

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
            llm_chk = _cli_pkg().ensure_local_llm(cfg, auto_start=not args.no_auto_start)
            if llm_chk.ready or cfg.llm_fallback_base_url:
                llm = None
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
                _cli_pkg().ensure_local_llm(cfg, auto_start=not args.no_auto_start)
            synth_llm = None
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
        llm_check = _cli_pkg().ensure_local_llm(cfg, auto_start=not args.no_auto_start)
        if not llm_check.ready and not cfg.llm_fallback_base_url:
            print(
                json.dumps(
                    {"error": f"LLM endpoint unreachable: {llm_check.endpoint}", "hint": llm_check.hint},
                    ensure_ascii=False,
                )
            )
            return 1
        llm = None
        return _cli_pkg().run_investigate_command(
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


    if args.command == "run":
        if not (cfg.llm_base_url and cfg.llm_api_key and cfg.llm_model):
            print(
                json.dumps(
                    {"error": "Missing CITELINE_LLM_BASE_URL, CITELINE_LLM_API_KEY, or CITELINE_LLM_MODEL"},
                    ensure_ascii=False,
                )
            )
            return 1
        adapters = _cli_pkg()._build_adapters(args.sources, cfg) if args.sources is not None else []
        if adapters:
            svc_check = _cli_pkg().ensure_collect_services(cfg, adapters=adapters, auto_start=not args.no_auto_start)
            for hint in svc_check.hints:
                print(f"[citeline] {hint}", file=sys.stderr)
        llm_check = _cli_pkg().ensure_local_llm(cfg, auto_start=not args.no_auto_start)
        if not llm_check.ready and not cfg.llm_fallback_base_url:
            print(
                json.dumps(
                    {"error": f"LLM endpoint unreachable: {llm_check.endpoint}", "hint": llm_check.hint},
                    ensure_ascii=False,
                )
            )
            return 1
        llm = None
        briefs_dir = args.briefs_dir or (data_dir / "briefs")
        kw_tuple: tuple[str, ...] | None = None
        if args.keywords is not None:
            pools = load_keyword_pools(args.keywords)
            flat = [kw for words in pools.values() for kw in words]
            if flat:
                kw_tuple = tuple(dict.fromkeys(flat))
        return _cli_pkg().run_pipeline_command(
            store=store,
            llm=llm,
            adapters=adapters,
            keywords=kw_tuple,
            briefs_dir=briefs_dir,
            top_k=args.top_k,
            max_items=args.max_items,
            web_supplement=args.web_supplement,
        )


    return None
