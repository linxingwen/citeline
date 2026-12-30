"""Regression tests for AI collaboration hardening fixes."""
from __future__ import annotations

import argparse
import json
import logging
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from citeline.commentary.approval_gate import ApprovalGateError
from citeline.commentary.renderer import render_commentary_episode
from citeline.config import CitelineConfig
from citeline.memory.store import ChannelMemoryStore, resolve_default_memory_db
from citeline.produce.handoff import write_code_audit_handoff
from citeline.produce.scriptwriter import ScriptLine, VideoScript

REPO_ROOT = Path(__file__).resolve().parents[1]


def test_retired_gzh_docs_and_cli_docstring_cleaned() -> None:
    gzh_doc = (REPO_ROOT / "docs" / "gzh_cloud_agent_prompt.md").read_text(encoding="utf-8")
    assert "历史归档" in gzh_doc
    assert "已退场" in gzh_doc
    assert "[已退场]" in gzh_doc

    first_line = (REPO_ROOT / "src" / "citeline" / "cli" / "produce_cmd.py").read_text(encoding="utf-8").splitlines()[0]
    assert "gzh" not in first_line.lower()


def test_web_ai_context_aligned_with_current_pipeline() -> None:
    text = (REPO_ROOT / "docs" / "WEB_AI_CONTEXT.md").read_text(encoding="utf-8")
    assert "OmniVoice" not in text
    assert "Ollama" not in text
    assert "不生成额外章节粘贴表、粉丝动态或置顶评论草稿" not in text
    assert "Qwen3-TTS" in text
    assert "7 区块发布包" in text
    assert "置顶评论" in text
    assert "动态" in text
    assert "8–12 分钟" in text
    assert "18–25 分钟" in text
    assert "25–30 分钟" in text


def test_code_audit_template_has_no_todo_placeholders() -> None:
    tpl = (REPO_ROOT / "config" / "handoff_templates" / "04_code_audit.md").read_text(encoding="utf-8")
    assert "TODO" not in tpl
    assert "{frozen_check}" in tpl
    assert "yinxian8/" in tpl
    assert "yinxian9/" in tpl
    assert "harbin_sick_pig/" in tpl


@pytest.mark.parametrize(
    "sample_path",
    [
        "data/studio_episodes/yinxian7/video/script.json",
        "data/studio_episodes/yinxian8/video/script.json",
        "data/studio_episodes/yinxian9/video/script.json",
        "data/commentary/ep01_consumption_tax/script.md",
        "data/commentary/harbin_sick_pig/script.md",
    ],
)
def test_code_audit_handoff_protects_all_five_samples(tmp_path: Path, sample_path: str) -> None:
    def _fake_git(args: list[str], cwd: Path) -> str:
        if args[:2] == ["diff", "--stat"]:
            return f" {sample_path} | 1 +"
        if args[:2] == ["log", "--oneline"]:
            return "abc1234 touch sample"
        if args[:2] == ["status", "-s"]:
            return ""
        if args[:2] == ["diff", "--name-status"]:
            return f"M\t{sample_path}"
        return ""

    out_p = tmp_path / "04_code_audit.md"
    with patch("citeline.produce.handoff._run_git", side_effect=_fake_git):
        write_code_audit_handoff(out_path=out_p, repo_root=tmp_path)
    content = out_p.read_text(encoding="utf-8")
    assert "告警：检测到触碰" in content
    assert sample_path in content


def test_commentary_renderer_slice_requires_approval_by_default(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    ep_dir = tmp_path / "ep_slice"
    ep_dir.mkdir()
    (ep_dir / "script.md").write_text("# test\n\n沈清：测试。\n", encoding="utf-8")
    (ep_dir / "storyboard.json").write_text(json.dumps({"shots": []}), encoding="utf-8")

    # Default: duration_sec set, allow_unapproved_preview=False -> MUST raise ApprovalGateError
    with pytest.raises(ApprovalGateError):
        render_commentary_episode(episode_dir=ep_dir, duration_sec=0.5)

    # Full render: even with allow_unapproved_preview=True -> MUST still raise ApprovalGateError
    with pytest.raises(ApprovalGateError):
        render_commentary_episode(episode_dir=ep_dir, duration_sec=None, allow_unapproved_preview=True)

    # Explicit preview slice: bypasses approval check with warning, then proceeds to load storyboard
    with caplog.at_level(logging.WARNING, logger="citeline.commentary.renderer"):
        with pytest.raises(FileNotFoundError):
            render_commentary_episode(
                episode_dir=ep_dir,
                duration_sec=0.5,
                allow_unapproved_preview=True,
            )
    assert any("allow_unapproved_preview=True" in rec.message for rec in caplog.records)


def test_commentary_cli_does_not_swallow_script_eval_or_post_render_errors(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    caplog: pytest.LogCaptureFixture,
) -> None:
    from citeline.cli import commentary_cmd

    ep_dir = tmp_path / "ep_cli"
    ep_dir.mkdir()
    script_p = ep_dir / "script.md"
    script_p.write_text("# test\n", encoding="utf-8")
    out_mp4 = ep_dir / "out.mp4"
    out_mp4.write_bytes(b"fake")

    cfg = CitelineConfig()

    # 1. audio action: script_eval raises -> logged + stderr warning, not silently swallowed
    monkeypatch.setattr(
        "citeline.commentary.script_eval.evaluate_commentary_episode",
        lambda **kw: (_ for _ in ()).throw(RuntimeError("boom-eval")),
    )
    monkeypatch.setattr(
        "citeline.commentary.audio.produce_commentary_audio",
        lambda **kw: {"ok": True},
    )
    audio_args = argparse.Namespace(
        command="commentary",
        commentary_action="audio",
        script=script_p,
        out_dir=ep_dir / "audio",
        episode_dir=ep_dir,
        facts=None,
        skip_script_eval=False,
        strict_script_eval=False,
        profile=None,
        pron_dict=None,
        omnivoice_python=None,
        omnivoice_tts=None,
        topic=None,
        no_whisper=True,
        align_backend=None,
        external_audio=None,
        skip_approval_check=True,
        no_asr_audit=True,
    )
    with caplog.at_level(logging.WARNING, logger="citeline.cli.commentary_cmd"):
        rc = commentary_cmd.dispatch(audio_args, cfg, tmp_path / ".env")
    assert rc == 0
    captured = capsys.readouterr()
    assert "boom-eval" in captured.err
    assert any("boom-eval" in rec.message for rec in caplog.records)

    # 2. render action: publish_pack raises -> logged + stderr warning, not silently swallowed
    monkeypatch.setattr(
        "citeline.commentary.renderer.render_commentary_episode",
        lambda **kw: out_mp4,
    )
    monkeypatch.setattr(
        "citeline.commentary.publish_pack.build_commentary_publish_pack",
        lambda **kw: (_ for _ in ()).throw(RuntimeError("boom-pack")),
    )
    render_args = argparse.Namespace(
        command="commentary",
        commentary_action="render",
        episode_dir=ep_dir,
        storyboard=None,
        manifest=None,
        audio=None,
        out=out_mp4,
        profile=None,
        start_sec=0.0,
        duration_sec=None,
        skip_approval_check=True,
        overrides=None,
    )
    with caplog.at_level(logging.WARNING, logger="citeline.cli.commentary_cmd"):
        rc2 = commentary_cmd.dispatch(render_args, cfg, tmp_path / ".env")
    assert rc2 == 0
    captured2 = capsys.readouterr()
    assert "boom-pack" in captured2.err
    assert any("boom-pack" in rec.message for rec in caplog.records)


def test_produce_inline_self_approval_tags_json_and_warns(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from citeline.cli import produce_cmd
    from citeline.produce import scriptwriter as sw_mod
    from citeline.produce import handoff as ho_mod

    out_dir = tmp_path / "video"
    out_dir.mkdir()
    brief_p = tmp_path / "brief.json"
    brief_p.write_text(
        json.dumps(
            {
                "topic_id": "ep_inline",
                "title": "测试选题",
                "claims": [
                    {
                        "claim_id": "C1",
                        "statement": "测试事实陈述。",
                        "depth_level": "L1_timeline",
                        "citations": [
                            {
                                "item_id": "0123456789abcdef",
                                "char_start": 0,
                                "char_end": 7,
                                "quote": "测试事实陈述。",
                            }
                        ],
                    }
                ],
                "stance_shifts": [],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    sc = VideoScript(
        topic_id="ep_inline",
        title="测试期",
        chapters=[{"chapter_id": "c1", "label": "一", "title": "测试"}],
        lines=[
            ScriptLine(
                line_id=0,
                chapter_id="c1",
                display_text="测试口播句。",
                spoken_text="测试口播句。",
                claim_ids=[],
            )
        ],
    )
    (out_dir / "script.json").write_text(sc.model_dump_json(indent=2), encoding="utf-8")

    monkeypatch.setattr(
        "citeline.produce.scriptwriter.build_episode_script",
        lambda *a, **kw: sc,
    )
    monkeypatch.setattr(
        "citeline.produce.scriptwriter.write_vo_lines",
        lambda *a, **kw: (
            (out_dir / "vo_lines.txt").write_text("测试口播句。 || 测试口播句。\n", encoding="utf-8")
            and (out_dir / "vo_lines.txt")
        ),
    )
    monkeypatch.setattr(
        "citeline.produce.scriptwriter.synthesize_voiceover",
        lambda vo, wav, tl, **kw: (
            wav.write_bytes(b"RIFFfake") or None,
            tl.write_text('{"duration": 1.0, "sentences": []}', encoding="utf-8") or None,
        ) and (wav, tl),
    )
    monkeypatch.setattr(
        "citeline.produce.scriptwriter.audit_audio_wpm",
        lambda *a, **kw: {"passed": True, "wpm": 250.0},
    )
    monkeypatch.setattr(
        "citeline.produce.script_eval.evaluate_episode_script",
        lambda *a, **kw: SimpleNamespace(
            total_score=95,
            grade="A",
            blocking_issues=[],
            compliance_warnings=[],
            news_photo_warnings=[],
            high_risk_pronunciations=[],
            all_issues=[],
            top_issues=[],
            topics=[],
        ),
    )
    monkeypatch.setattr(
        "citeline.produce.scriptwriter.write_review_pack",
        lambda *a, **kw: out_dir / "review_pack.md",
    )
    monkeypatch.setattr(
        ho_mod,
        "write_script_handoff",
        lambda **kw: (out_dir / "01_script_review.md", 1),
    )

    args = argparse.Namespace(
        command="produce",
        data_dir=tmp_path / "arch",
        profile="reference",
        brief=[brief_p],
        brief_data_dir=[],
        allow_archive_topic=True,
        max_news_age_days=90,
        out_dir=out_dir,
        out_mp4=None,
        reuse_script=True,
        approve_script=True,
        skip_approval_check=False,
        stage="audio",
        polish_llm=False,
        no_align_whisper=True,
        whisper_model="small",
        skip_tts=False,
        skip_live_shot=True,
        allow_ugc_sources=False,
        strict_eval=False,
        no_auto_eval=True,
        cover=False,
        fps=30,
        tts_python=None,
        tts_script=None,
        voice=None,
        voice_preset=None,
        speed=None,
        title=None,
    )
    rc = produce_cmd.dispatch(args, CitelineConfig(data_dir=tmp_path / "arch"), tmp_path / ".env")
    assert rc == 0
    rec = json.loads((out_dir / "approval.json").read_text(encoding="utf-8"))
    assert rec["self_approved_inline"] is True
    err = capsys.readouterr().err
    assert "self_approved_inline=True" in err


def test_memory_store_env_and_worktree_resolution(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # 1. Explicit env override takes precedence
    env_db = tmp_path / "custom_env.db"
    monkeypatch.setenv("CITELINE_MEMORY_DB", str(env_db))
    assert resolve_default_memory_db(cwd=tmp_path) == env_db

    monkeypatch.delenv("CITELINE_MEMORY_DB", raising=False)

    # 2. Local db wins if present
    local_dir = tmp_path / "local_repo"
    local_db = local_dir / "data" / "memory" / "channel_memory.db"
    local_db.parent.mkdir(parents=True)
    local_db.write_bytes(b"")
    assert resolve_default_memory_db(cwd=local_dir) == local_db

    # 3. Git worktree falls back to main repo db when local db is absent
    main_repo = tmp_path / "main_repo"
    main_git = main_repo / ".git"
    main_db = main_repo / "data" / "memory" / "channel_memory.db"
    main_git.mkdir(parents=True)
    main_db.parent.mkdir(parents=True)
    main_db.write_bytes(b"")
    wt_dir = tmp_path / "wt_dir"
    wt_dir.mkdir()

    def _fake_run(cmd, **kw):
        assert cmd == ["git", "rev-parse", "--git-common-dir"]
        return SimpleNamespace(returncode=0, stdout=str(main_git) + "\n", stderr="")

    with patch("citeline.memory.store.subprocess.run", side_effect=_fake_run):
        resolved = resolve_default_memory_db(cwd=wt_dir)
    assert resolved == main_db

    # 4. Explicit db_path bypasses env & worktree resolution
    monkeypatch.setenv("CITELINE_MEMORY_DB", str(env_db))
    explicit_db = tmp_path / "explicit.db"
    st = ChannelMemoryStore(explicit_db)
    assert st.db_path == explicit_db
    assert explicit_db.is_file()
