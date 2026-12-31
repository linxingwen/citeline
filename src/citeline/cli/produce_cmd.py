"""CLI handlers for produce, publish-pack, rerender, export-fcpxml, and handoff."""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path
from typing import Any

from citeline.config import CitelineConfig
from citeline.schema.models import InvestigationBrief
from citeline.storage.archive import ArchiveStore


def _cli_pkg():
    import citeline.cli as _pkg
    return _pkg


def export_fcpxml_cmd(
    episode_dir: Path,
    *,
    out_dir: Path | None = None,
    manifest_path: Path | None = None,
    audio_path: Path | None = None,
    fps: int = 30,
    fcpxml_name: str | None = None,
    srt_name: str | None = None,
    include_progress_bar: bool = True,
    include_broadcast_subtitles: bool = True,
    reuse_cached_media: bool = True,
) -> dict[str, Any]:
    """Programmatic/CLI entry to export FCPXML 1.9 + UTF-8 SRT for a 《引线简报》 episode."""
    from citeline.produce.fcpxml_bridge import export_produce_fcpxml

    return export_produce_fcpxml(
        episode_dir=episode_dir,
        out_dir=out_dir,
        manifest_path=manifest_path,
        audio_path=audio_path,
        fps=fps,
        fcpxml_name=fcpxml_name,
        srt_name=srt_name,
        include_progress_bar=include_progress_bar,
        include_broadcast_subtitles=include_broadcast_subtitles,
        reuse_cached_media=reuse_cached_media,
    )


def dispatch(args: argparse.Namespace, cfg: CitelineConfig, env_file: Path) -> int | None:
    data_dir = getattr(args, "data_dir", None) or cfg.data_dir
    store = ArchiveStore(data_dir)

    if args.command == "export-fcpxml" or (
        args.command == "produce" and getattr(args, "produce_action", None) == "export-fcpxml"
    ):
        ep_dir = getattr(args, "episode_dir", None) or getattr(args, "out_dir", None)
        if ep_dir is None:
            print(json.dumps({"error": "episode_dir_required", "message": "请指定 --episode-dir 或 --out-dir"}, ensure_ascii=False))
            return 2
        res = export_fcpxml_cmd(
            Path(ep_dir),
            out_dir=getattr(args, "fcpxml_out_dir", None) or (getattr(args, "out_dir", None) if getattr(args, "episode_dir", None) else None),
            manifest_path=getattr(args, "manifest", None),
            audio_path=getattr(args, "audio", None),
            fps=int(getattr(args, "fps", 30) or 30),
            fcpxml_name=getattr(args, "fcpxml_name", None),
            srt_name=getattr(args, "srt_name", None),
            include_progress_bar=not bool(getattr(args, "no_progress_bar", False)),
            include_broadcast_subtitles=not bool(getattr(args, "no_broadcast_subtitles", False)),
            reuse_cached_media=not bool(getattr(args, "no_cache", False)),
        )
        print(json.dumps(res, ensure_ascii=False, indent=2))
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
                prev_val = str((manifest_obj.get("images") or {}).get(key) or "")
                if prev_val.startswith("data:image/"):
                    b64 = base64.b64encode(png.read_bytes()).decode("ascii")
                    manifest_obj["images"][key] = f"data:image/png;base64,{b64}"
                else:
                    manifest_obj["images"][key] = f"evidence_cards/{key}.png"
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
        from citeline.produce.tts_pipeline import build_vo_group_chapter_ids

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
            if args.stage in ("audio", "all"):
                try:
                    rec = json.loads(approval_path.read_text(encoding="utf-8"))
                    rec["self_approved_inline"] = True
                    approval_path.write_text(json.dumps(rec, ensure_ascii=False, indent=2), encoding="utf-8")
                except Exception as exc:
                    print(f"[produce][WARN] 标记 self_approved_inline 失败：{exc}", file=sys.stderr, flush=True)
                print(
                    f"[produce][WARN] 同命令自签放行（self_approved_inline=True）："
                    f"--stage {args.stage} 与 --approve-script 合并执行，建议先独立完成 --stage script 审稿后再放行。",
                    file=sys.stderr,
                    flush=True,
                )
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
                print(
                    f"[produce] (audio) 正在调用 {profile.tts_engine} GPU 合成配音（含单句增量缓存与语速重试）...",
                    file=sys.stderr,
                    flush=True,
                )
                synthesize_voiceover(
                    vo_lines_path,
                    vo_wav,
                    timeline_path,
                    tts_engine=profile.tts_engine,
                    tts_python=args.tts_python,
                    tts_script=args.tts_script,
                    voice=args.voice or profile.tts_voice,
                    tts_ref_wav=profile.tts_ref_wav,
                    tts_ref_text=getattr(profile, "tts_ref_text", None),
                    tts_blend_ref_wav=getattr(profile, "tts_blend_ref_wav", None),
                    tts_blend_ref_text=getattr(profile, "tts_blend_ref_text", None),
                    tts_blend_weight=float(getattr(profile, "tts_blend_weight", 0.0) or 0.0),
                    tts_temperature=float(getattr(profile, "tts_temperature", 0.45) or 0.45),
                    tts_subtalker_temperature=float(getattr(profile, "tts_subtalker_temperature", 0.40) or 0.40),
                    tts_x_vector_only=bool(getattr(profile, "tts_x_vector_only", False)),
                    tts_top_p=getattr(profile, "tts_top_p", None),
                    speed=profile.tts_speed,
                    duration_factor=profile.tts_duration_factor,
                    pause_ms=profile.tts_pause_ms,
                    chapter_pause_ms=getattr(profile, "tts_chapter_pause_ms", 580),
                    chapter_ids=build_vo_group_chapter_ids(script),
                    pronunciation_dict_path=profile.pronunciation_dict_path,
                    enable_asr_audit=not getattr(args, "no_align_whisper", False),
                    asr_model_size=getattr(args, "whisper_model", "base") or "base",
                    asr_engine=profile.asr_engine,
                )
                print("[produce] (audio) 配音与时间轴合成完成。", file=sys.stderr, flush=True)
            else:
                bad_tts = _validate_skip_tts_artifacts(vo_lines_path, vo_wav, timeline_path)
                if bad_tts is not None:
                    print(json.dumps(bad_tts, ensure_ascii=False))
                    return 2
            wpm_audit = audit_audio_wpm(vo_lines_path, timeline_path, profile=profile)
            from citeline.audio.tts_backend import make_tts_cache_key, resolve_tts_backend_config
            from citeline.produce.scriptwriter import _parse_vo_lines
            from citeline.shared.audio_utils import compile_tts_spoken_text, load_tts_pronunciation_map

            backend_cfg_audio = resolve_tts_backend_config(
                engine=profile.tts_engine,
                tts_python=args.tts_python,
                tts_script=args.tts_script,
                voice=args.voice or profile.tts_voice,
                tts_ref_wav=profile.tts_ref_wav,
                tts_ref_text=getattr(profile, "tts_ref_text", None),
                tts_blend_ref_wav=getattr(profile, "tts_blend_ref_wav", None),
                tts_blend_ref_text=getattr(profile, "tts_blend_ref_text", None),
                tts_blend_weight=float(getattr(profile, "tts_blend_weight", 0.0) or 0.0),
                temperature=float(getattr(profile, "tts_temperature", 0.45) or 0.45),
                subtalker_temperature=float(getattr(profile, "tts_subtalker_temperature", 0.40) or 0.40),
                tts_x_vector_only=bool(getattr(profile, "tts_x_vector_only", False)),
                tts_top_p=getattr(profile, "tts_top_p", None),
                speed=profile.tts_speed,
                duration_factor=profile.tts_duration_factor,
                pause_ms=profile.tts_pause_ms,
            )
            pron_map_audio = (
                load_tts_pronunciation_map(profile.pronunciation_dict_path)
                if backend_cfg_audio.engine == "qwen3_tts"
                else None
            )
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
                    eff_spk = compile_tts_spoken_text(
                        raw_spk,
                        engine=backend_cfg_audio.engine,
                        pronunciation_dict_path=profile.pronunciation_dict_path,
                        pronunciation_map=pron_map_audio,
                    )
                    key = make_tts_cache_key(
                        engine=backend_cfg_audio.engine,
                        voice_or_ref=backend_cfg_audio.voice_or_ref,
                        speed=profile.tts_speed,
                        spoken_text=eff_spk,
                        duration_factor=backend_cfg_audio.duration_factor,
                        blend_ref_wav=backend_cfg_audio.blend_ref_wav,
                        blend_weight=backend_cfg_audio.blend_weight,
                        temperature=backend_cfg_audio.temperature,
                        subtalker_temperature=backend_cfg_audio.subtalker_temperature,
                        ref_text=backend_cfg_audio.ref_text,
                        blend_ref_text=backend_cfg_audio.blend_ref_text,
                        x_vector_only=backend_cfg_audio.x_vector_only,
                        top_p=backend_cfg_audio.top_p,
                    )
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
            review_reel_wav: Optional[str] = None
            review_reel_json: Optional[str] = None
            review_reel_dur = 0.0
            try:
                import soundfile as sf
                from citeline.shared.review_reel import build_pronunciation_review_reel

                audit_p = out_dir / "audio_audit.json"
                audit_data = json.loads(audit_p.read_text(encoding="utf-8")) if audit_p.is_file() else {}
                tl_data = json.loads(timeline_path.read_text(encoding="utf-8")) if timeline_path.is_file() else {}
                sents_tl = tl_data.get("sentences", [])
                wav_map_r: dict[str, dict[str, Any]] = {}
                items_r: list[dict[str, Any]] = []
                hr_items_r: list[dict[str, Any]] = []
                sr_r = 24000
                for hr in high_risk_wavs:
                    wp_s = hr.get("wav_path") or ""
                    wp_r = Path(wp_s) if wp_s else None
                    if wp_r is not None and wp_r.is_file():
                        data_r, sr_r = sf.read(str(wp_r), dtype="float32")
                        if data_r.ndim > 1:
                            data_r = data_r.mean(axis=1)
                        k_r = wp_r.stem
                        wav_map_r[k_r] = {"wave": data_r, "sr": sr_r}
                        gid_r = int(hr.get("group", -1))
                        seg_r = sents_tl[gid_r] if 0 <= gid_r < len(sents_tl) else {}
                        a_r = float(seg_r.get("start", seg_r.get("a", 0.0)))
                        b_r = float(seg_r.get("end", seg_r.get("b", a_r + len(data_r) / max(1, sr_r))))
                        txt_r = str(seg_r.get("text") or "")
                        items_r.append({"key": k_r, "id": k_r, "i": gid_r, "a": a_r, "b": b_r, "text": txt_r, "display": txt_r})
                        hr_items_r.append({"key": k_r, "i": gid_r, "matched_terms": [hr.get("finding", "")]})
                for an in audit_data.get("asr_anomalies", []) or []:
                    wp_raw = str(an.get("wav_path") or "").strip()
                    if not wp_raw:
                        continue
                    wp_a = Path(wp_raw)
                    if wp_a.is_file():
                        k_a = str(an.get("key") or wp_a.stem)
                        if k_a not in wav_map_r:
                            data_a, sr_r = sf.read(str(wp_a), dtype="float32")
                            if data_a.ndim > 1:
                                data_a = data_a.mean(axis=1)
                            wav_map_r[k_a] = {"wave": data_a, "sr": sr_r}
                            txt_a = str(an.get("text") or "")
                            items_r.append({"key": k_a, "id": k_a, "i": an.get("i"), "a": an.get("a", 0.0), "b": an.get("b", 0.0), "text": txt_a, "display": txt_a})
                if wav_map_r:
                    reel_res = build_pronunciation_review_reel(
                        out_dir=out_dir,
                        items=items_r,
                        wav_map=wav_map_r,
                        sr=sr_r,
                        high_risk_items=hr_items_r,
                        asr_anomalies=audit_data.get("asr_anomalies", []),
                        audio_audit_items=audit_data.get("items", []),
                    )
                    review_reel_wav = reel_res.get("reel_wav")
                    review_reel_json = reel_res.get("reel_json")
                    review_reel_dur = float(reel_res.get("duration_sec") or 0.0)
            except Exception as _reel_exc:
                print(f"[produce][WARN] pronunciation_review_reel 生成跳过: {_reel_exc}", file=sys.stderr, flush=True)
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
                        "review_reel_wav": review_reel_wav,
                        "review_reel_json": review_reel_json,
                        "review_reel_duration_sec": review_reel_dur,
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
            print(f"[produce] (2/5) 正在调用 {profile.tts_engine} GPU 合成配音（含单句增量缓存）...", file=sys.stderr, flush=True)
            synthesize_voiceover(
                vo_lines_path,
                vo_wav,
                timeline_path,
                tts_engine=profile.tts_engine,
                tts_python=args.tts_python,
                tts_script=args.tts_script,
                voice=args.voice or profile.tts_voice,
                tts_ref_wav=profile.tts_ref_wav,
                tts_ref_text=getattr(profile, "tts_ref_text", None),
                tts_blend_ref_wav=getattr(profile, "tts_blend_ref_wav", None),
                tts_blend_ref_text=getattr(profile, "tts_blend_ref_text", None),
                tts_blend_weight=float(getattr(profile, "tts_blend_weight", 0.0) or 0.0),
                tts_temperature=float(getattr(profile, "tts_temperature", 0.45) or 0.45),
                tts_subtalker_temperature=float(getattr(profile, "tts_subtalker_temperature", 0.40) or 0.40),
                tts_x_vector_only=bool(getattr(profile, "tts_x_vector_only", False)),
                tts_top_p=getattr(profile, "tts_top_p", None),
                speed=profile.tts_speed,
                duration_factor=profile.tts_duration_factor,
                pause_ms=profile.tts_pause_ms,
                chapter_pause_ms=getattr(profile, "tts_chapter_pause_ms", 580),
                chapter_ids=build_vo_group_chapter_ids(script),
                pronunciation_dict_path=profile.pronunciation_dict_path,
                enable_asr_audit=not getattr(args, "no_align_whisper", False),
                asr_model_size=getattr(args, "whisper_model", "base") or "base",
                asr_engine=profile.asr_engine,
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
            embed_base64=False,
            base_dir=out_dir,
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

        use_remotion_cards = bool(getattr(args, "enable_remotion_cards", False)) or bool(
            getattr(profile, "enable_remotion_data_cards", False)
        )
        if use_remotion_cards:
            try:
                from citeline.produce.remotion_cards import render_remotion_cards_for_manifest

                remotion_audit = render_remotion_cards_for_manifest(
                    [b for b, _ in briefs_and_stores],
                    manifest,
                    assets,
                    out_dir=out_dir / "evidence_cards",
                    profile=profile,
                    fps=args.fps,
                    force=args.force_recapture,
                    enabled_override=True,
                )
                print(
                    f"[produce] Remotion 数据动效：rendered={len(remotion_audit['rendered'])} | "
                    f"fallback_png={len(remotion_audit['fallback'])} | skipped={len(remotion_audit['skipped'])}",
                    file=sys.stderr,
                    flush=True,
                )
            except Exception as exc:  # noqa: BLE001
                print(f"[produce][INFO] Remotion 数据动效跳过（{exc}），全部无缝回退静态 PNG。", file=sys.stderr, flush=True)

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
            expected_cover_16 = out_dir / f"cover_{out_mp4.stem}.png"
            expected_cover_43 = out_dir / f"cover_{out_mp4.stem}_4x3.png"
            has_explicit_cover_args = bool(
                (args.cover_line1 or "").strip()
                or (args.cover_line2 or "").strip()
                or args.cover_bg
            )
            if (
                expected_cover_16.is_file()
                and not getattr(args, "force_cover", False)
                and not has_explicit_cover_args
            ):
                print(
                    f"[produce][WARN] 检测到已有定稿封面 ({expected_cover_16.name})，已跳过覆写"
                    "（如需重绘请加 --force-cover 或显式指定 --cover-line1）。",
                    file=sys.stderr,
                    flush=True,
                )
                cover_path = expected_cover_16
                cover_4x3_path = expected_cover_43 if expected_cover_43.is_file() else None
            else:
                ch0_label = (script.chapters[0].label or "").strip() if script.chapters else ""
                ch1_label = (script.chapters[1].label or "").strip() if len(script.chapters) > 1 else ""
                hl1 = (args.cover_line1 or "").strip() or ch0_label or make_clean_short_label(briefs_and_stores[0][0], max_len=8)
                hl2 = (args.cover_line2 or "").strip() or ch1_label or (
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
                    expected_cover_16,
                    hl1,
                    hl2,
                    bg_image_path=first_bg,
                    host_sticker_path=eff_host_avatar,
                    badge_text=badge_text,
                    glow_rgb=profile.palette.accent_glow_rgb,
                )

        # Best-effort backfill of missing evidence snapshots for cited items (never blocks production)
        import os as _os

        if not _os.environ.get("CITELINE_SKIP_SNAPSHOT_BACKFILL"):
            try:
                from citeline.storage.snapshots import SnapshotStore

                cited_ids = {
                    (ln.evidence_item_id or "").strip()
                    for ln in script.lines
                    if (ln.evidence_item_id or "").strip()
                }
                if cited_ids:
                    for _, st in briefs_and_stores:
                        sst = SnapshotStore(st.root_dir)
                        missing_items = []
                        for iid in sorted(cited_ids):
                            it = st.get(iid)
                            if it is not None and (it.url or "").startswith("http") and sst.get_snapshot(iid) is None:
                                missing_items.append(it)
                        if missing_items:
                            sst.capture_batch(missing_items, timeout_ms=5000)
            except Exception as snap_exc:
                print(
                    f"[produce][INFO] 快照自动补抓跳过: {snap_exc}",
                    file=sys.stderr,
                    flush=True,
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
