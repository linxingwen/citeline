"""CLI handlers for produce, publish-pack, rerender, export-jianying, gzh, and handoff."""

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
    data_dir = getattr(args, "data_dir", None) or cfg.data_dir
    store = ArchiveStore(data_dir)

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
                llm = None
                all_claims = [c for b, _ in briefs_and_stores for c in b.claims]
                prior_map: dict[str, str] = {}
                try:
                    from citeline.memory.history import build_prior_coverage_map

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
        manifest["wpm_audit"] = wpm_audit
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
            if not (args.cover_line1 or "").strip():
                from citeline.produce.cover import resolve_auto_cover_headlines

                hl1, hl2 = resolve_auto_cover_headlines(
                    list(script.chapters),
                    manifest.get("sentences") or [],
                    assets,
                    out_dir / "evidence_cards",
                    fallback_hl1=hl1,
                    fallback_hl2=hl2,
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


    return None
