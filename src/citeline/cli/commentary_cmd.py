"""CLI handler for commentary subcommands."""

from __future__ import annotations

import argparse
import inspect
import json
import logging
import sys
from pathlib import Path

from citeline.config import CitelineConfig

logger = logging.getLogger(__name__)


def _cli_pkg():
    import citeline.cli as _pkg
    return _pkg


def dispatch(args: argparse.Namespace, cfg: CitelineConfig, env_file: Path) -> int | None:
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

        if args.commentary_action == "script-eval":
            from citeline.commentary.script_eval import (
                DEFAULT_MAX_MONOLOGUE_CHARS,
                DEFAULT_PASS_THRESHOLD,
                evaluate_commentary_episode,
            )

            ep_dir = getattr(args, "episode_dir", None)
            script_p = getattr(args, "script", None)
            if ep_dir is None and script_p is None:
                print(json.dumps({"ok": False, "error": "script-eval 需要提供有效的 --episode-dir 或 --script"}, ensure_ascii=False))
                return 2
            facts_p = getattr(args, "facts", None)
            out_p = getattr(args, "out", None) or getattr(args, "report", None)
            pass_threshold = float(getattr(args, "pass_threshold", None) or DEFAULT_PASS_THRESHOLD)
            max_mono = int(getattr(args, "max_monologue_chars", None) or DEFAULT_MAX_MONOLOGUE_CHARS)
            try:
                report = evaluate_commentary_episode(
                    episode_dir=ep_dir,
                    script_path=script_p,
                    facts_path=facts_p,
                    pass_threshold=pass_threshold,
                    max_monologue_chars=max_mono,
                )
            except (ValueError, FileNotFoundError) as exc:
                print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False, indent=2))
                return 2
            payload = json.dumps(report, ensure_ascii=False, indent=2)
            if out_p is not None:
                out_p.parent.mkdir(parents=True, exist_ok=True)
                out_p.write_text(payload, encoding="utf-8")
            print(payload)
            return 0 if report["passed"] else 1

        if args.commentary_action == "audio":
            if args.script is None or not args.script.is_file():
                print(json.dumps({"ok": False, "error": "audio 需要提供有效的 --script 文稿文件"}, ensure_ascii=False))
                return 2
            out_dir = args.out_dir or (args.script.parent / "audio")
            script_eval_summary: dict[str, object] | None = None
            if not getattr(args, "skip_script_eval", False):
                try:
                    from citeline.commentary.script_eval import evaluate_commentary_episode

                    eval_report = evaluate_commentary_episode(
                        episode_dir=getattr(args, "episode_dir", None) or args.script.parent,
                        script_path=args.script,
                        facts_path=getattr(args, "facts", None),
                    )
                    script_eval_summary = {
                        "total_score": eval_report["total_score"],
                        "passed": eval_report["passed"],
                        "blocking_count": len(eval_report["blocking_issues"]),
                        "issue_count": len(eval_report["issues"]),
                    }
                    if not eval_report["passed"] or eval_report["issues"]:
                        print(
                            f"[script-eval] 预检得分 {eval_report['total_score']}/100 "
                            f"(passed={eval_report['passed']}, issues={len(eval_report['issues'])})",
                            file=sys.stderr,
                        )
                        if getattr(args, "strict_script_eval", False) and not eval_report["passed"]:
                            print(json.dumps({"ok": False, "error": "script-eval 前置门禁未通过", "script_eval": eval_report}, ensure_ascii=False, indent=2))
                            return 4
                except Exception as exc:
                    logger.warning("commentary audio script-eval precheck failed: %s", exc)
                    print(f"[script-eval][WARN] 文稿预检异常（未阻断音频生成）：{exc}", file=sys.stderr)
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
                    enable_asr_audit=not getattr(args, "no_asr_audit", False),
                )
            except ApprovalGateError as exc:
                print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False, indent=2))
                return 3
            if script_eval_summary is not None and isinstance(res, dict):
                res = {**res, "script_eval": script_eval_summary}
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
            from citeline.memory.store import DEFAULT_MEMORY_DB

            mem_db = getattr(args, "memory_db", None)
            if mem_db is None and DEFAULT_MEMORY_DB.is_file():
                mem_db = DEFAULT_MEMORY_DB
            res = run_commentary_retro(
                our_list,
                benchmark_path=args.benchmark,
                rubric_path=args.rubric,
                peer_count=args.peer_count,
                apply_update=args.apply,
                report_md_path=args.out,
                memory_db=mem_db,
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
            ep_root = args.cards_dir.parent if args.cards_dir is not None else (args.charts_dir.parent if args.charts_dir is not None else None)
            sb_obj = None
            spec_obj = None
            vo_obj = None
            if ep_root is not None and ep_root.is_dir():
                sb_p = ep_root / "storyboard.json"
                if sb_p.is_file():
                    sb_obj = json.loads(sb_p.read_text(encoding="utf-8"))
                sp_p = ep_root / "cards_spec.yaml"
                if sp_p.is_file():
                    import yaml
                    spec_obj = yaml.safe_load(sp_p.read_text(encoding="utf-8"))
                vo_p = ep_root / str((sb_obj or {}).get("manifest") or (spec_obj or {}).get("manifest") or "audio/vo_manifest.json")
                if vo_p.is_file():
                    vo_obj = json.loads(vo_p.read_text(encoding="utf-8"))
            report = run_visual_gate(
                cards_dir=args.cards_dir,
                charts_dir=args.charts_dir,
                report_path=args.report,
                storyboard=sb_obj,
                episode_dir=ep_root if sb_obj is not None else None,
                cards_spec=spec_obj,
                vo_manifest=vo_obj,
            )
            print(json.dumps(report, ensure_ascii=False, indent=2))
            return 0 if report["fail_count"] == 0 else 1

        if args.commentary_action == "export-fcpxml":
            from citeline.commentary.fcpxml_bridge import export_commentary_fcpxml

            if args.episode_dir is None or not args.episode_dir.is_dir():
                print(json.dumps({"ok": False, "error": "export-fcpxml 需要提供有效的 --episode-dir 目录"}, ensure_ascii=False))
                return 2
            res = export_commentary_fcpxml(
                episode_dir=args.episode_dir,
                out_dir=args.out_dir,
                storyboard_path=args.storyboard,
                manifest_path=args.manifest,
                audio_path=args.audio,
                fps=getattr(args, "fps", None),
                presets_path=getattr(args, "presets", None),
                overrides_path=getattr(args, "overrides", None),
                fcpxml_name=getattr(args, "fcpxml_name", None),
            )
            print(json.dumps(res, ensure_ascii=False, indent=2))
            return 0

        if args.commentary_action == "export-otio":
            from citeline.commentary.otio_bridge import export_commentary_otio

            if args.episode_dir is None or not args.episode_dir.is_dir():
                print(json.dumps({"ok": False, "error": "export-otio 需要提供有效的 --episode-dir 目录"}, ensure_ascii=False))
                return 2
            res = export_commentary_otio(
                episode_dir=args.episode_dir,
                out_dir=args.out_dir,
                storyboard_path=args.storyboard,
                manifest_path=args.manifest,
                audio_path=args.audio,
                bgm_path=getattr(args, "bgm", None),
                fps=getattr(args, "fps", None),
                per_sentence_audio=bool(getattr(args, "per_sentence_audio", False)),
            )
            print(json.dumps(res, ensure_ascii=False, indent=2))
            return 0

        if args.commentary_action == "import-otio":
            from citeline.commentary.otio_bridge import import_otio_overrides

            otio_in = getattr(args, "otio", None) or getattr(args, "input", None)
            if otio_in is None or not Path(otio_in).is_file():
                print(json.dumps({"ok": False, "error": "import-otio 需要提供有效的 --otio 或 --input 文件"}, ensure_ascii=False))
                return 2
            out_ov = args.out or getattr(args, "overrides", None)
            if out_ov is None and args.episode_dir is not None:
                out_ov = args.episode_dir / "overrides.json"
            base_ov = getattr(args, "overrides", None)
            if base_ov is None and out_ov is not None and Path(out_ov).is_file():
                base_ov = Path(out_ov)
            elif base_ov is not None and not Path(base_ov).is_file():
                base_ov = None
            overrides = import_otio_overrides(
                otio_path=Path(otio_in),
                out_overrides_path=out_ov,
                episode_dir=args.episode_dir,
                storyboard_path=args.storyboard,
                manifest_path=args.manifest,
                base_overrides_path=base_ov,
            )
            print(
                json.dumps(
                    {
                        "ok": True,
                        "overrides_path": str(out_ov) if out_ov else None,
                        "shot_count": len(overrides.get("shots") or {}),
                        "highlight_count": len(overrides.get("highlights") or {}),
                        "extra_clip_count": len(overrides.get("extra_clips") or []),
                        "overrides": overrides,
                    },
                    ensure_ascii=False,
                    indent=2,
                )
            )
            return 0

        if args.commentary_action == "render":
            if args.episode_dir is None or not args.episode_dir.is_dir():
                print(json.dumps({"ok": False, "error": "render 需要提供有效的 --episode-dir 目录"}, ensure_ascii=False))
                return 2
            render_kwargs: dict[str, object] = {
                "episode_dir": args.episode_dir,
                "storyboard_path": args.storyboard,
                "manifest_path": args.manifest,
                "audio_path": args.audio,
                "out_video": args.out,
                "profile_path": args.profile,
                "start_sec": args.start_sec,
                "duration_sec": args.duration_sec,
                "skip_approval_check": args.skip_approval_check,
            }
            ov_path = getattr(args, "overrides", None)
            if ov_path is not None:
                sig_params = inspect.signature(render_commentary_episode).parameters
                if "overrides_path" in sig_params:
                    render_kwargs["overrides_path"] = ov_path
                elif "overrides" in sig_params:
                    render_kwargs["overrides"] = ov_path
            try:
                out_p = render_commentary_episode(**render_kwargs)  # type: ignore[arg-type]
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
                except Exception as exc:
                    logger.warning("commentary post-render handoff/publish_pack failed: %s", exc)
                    print(
                        f"[commentary][WARN] 后置交接产物生成失败（publish_pack / 02_video_review.md / 03_engine_retro.md）：{exc}",
                        file=sys.stderr,
                    )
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


    return None
