from __future__ import annotations

import json
import subprocess
from pathlib import Path
from types import SimpleNamespace

from citeline.produce.handoff import (
    DEFAULT_TEMPLATE_DIR,
    ensure_decisions_file,
    init_engine_retro,
    resolve_handoff_dir,
    write_code_audit_handoff,
    write_script_handoff,
    write_video_handoff,
)


def _fake_script(title: str, lines: list[tuple[str, str, str]]):
    return SimpleNamespace(
        topic_id="yinxian_test",
        title=title,
        lines=[
            SimpleNamespace(chapter_id=ch, text=txt, spoken_text=spk)
            for ch, txt, spk in lines
        ],
    )


def _fake_eval(score: float = 91.2, blocking: list[str] | None = None):
    return SimpleNamespace(
        total_score=score,
        blocking_issues=blocking or [],
        high_risk_pronunciations=["[g=0] 易错多音词: 胴体"],
    )


def test_resolve_handoff_dir_and_templates_exist(tmp_path: Path) -> None:
    video_dir = tmp_path / "ep8" / "video"
    assert resolve_handoff_dir(video_dir) == tmp_path / "ep8" / "handoff"
    for name in (
        "decisions.md",
        "01_script_review.md",
        "02_video_review.md",
        "03_engine_retro.md",
        "04_code_audit.md",
    ):
        assert (DEFAULT_TEMPLATE_DIR / name).is_file()


def test_script_handoff_round_tracking_diff_and_header_budget(tmp_path: Path) -> None:
    handoff_dir = tmp_path / "handoff"
    review_pack = tmp_path / "review_pack.md"
    review_pack.write_text("# 审稿正文\n\n测试段落。", encoding="utf-8")

    s1 = _fake_script("测试期", [("ep_t1", "第一句内容。", "第一句内容。"), ("ep_t1", "第二句。", "第二句。")])
    out1, r1 = write_script_handoff(
        handoff_dir=handoff_dir,
        episode_id="ep8",
        script=s1,
        review_pack_path=review_pack,
        eval_report=_fake_eval(),
        date_str="2026-12-20",
    )
    assert r1 == 1
    txt1 = out1.read_text(encoding="utf-8")
    header = txt1.split("\n---\n", 1)[0]
    # Pragmatic upper bound check (does not break on small copy tweaks)
    assert len(header) <= 600
    assert "第 `1` 轮" in txt1
    assert "首轮初稿生成" in txt1

    # Re-running with identical content must keep round at 1
    _, r1_again = write_script_handoff(
        handoff_dir=handoff_dir,
        episode_id="ep8",
        script=s1,
        review_pack_path=review_pack,
        eval_report=_fake_eval(),
        date_str="2026-12-20",
    )
    assert r1_again == 1

    # Add a lock row to decisions.md and verify it propagates and is never overwritten
    decisions = ensure_decisions_file(handoff_dir, "ep8")
    decisions.write_text(
        decisions.read_text(encoding="utf-8")
        + "| D-01 | 稿件 | t5 不写未退还区间 | 原文未证实 | 拿到官方细则 |\n",
        encoding="utf-8",
    )

    s2 = _fake_script(
        "测试期",
        [
            ("ep_t1", "第一句修改后。", "第一句修改后。"),
            ("ep_t1", "第二句。", "第二句。"),
            ("ep_t2", "新增第三句。", "新增第三句。"),
        ],
    )
    out2, r2 = write_script_handoff(
        handoff_dir=handoff_dir,
        episode_id="ep8",
        script=s2,
        review_pack_path=review_pack,
        eval_report=_fake_eval(92.5),
        date_str="2026-12-20",
    )
    assert r2 == 2
    txt2 = out2.read_text(encoding="utf-8")
    assert "第 `2` 轮" in txt2
    assert "[修改 #0 · ep_t1] 第一句修改后。" in txt2
    assert "[新增 #2 · ep_t2] 新增第三句。" in txt2
    assert "D-01" in txt2
    assert "t5 不写未退还区间" in txt2
    assert "D-01" in decisions.read_text(encoding="utf-8")


def test_video_handoff_merges_audio_audit_and_locks_with_timestamps(tmp_path: Path) -> None:
    video_dir = tmp_path / "ep8" / "video"
    video_dir.mkdir(parents=True)
    handoff_dir = tmp_path / "ep8" / "handoff"
    decisions = ensure_decisions_file(handoff_dir, "ep8")
    decisions.write_text(
        decisions.read_text(encoding="utf-8")
        + "| D-02 | 音频 | 复用现有 tts_cache | 28句已抽听通过 | 仅误读时单句重配 |\n",
        encoding="utf-8",
    )

    (video_dir / "timeline.json").write_text(
        json.dumps(
            {
                "duration": 125.0,
                "sentences": [
                    {"i": 0, "a": 12.2, "b": 16.0, "text": "涉事企业供应猪胴体900吨。"},
                    {"i": 1, "a": 75.4, "b": 80.1, "text": "账面差额约280亿美元。"},
                ],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    (video_dir / "audio_audit.json").write_text(
        json.dumps(
            {
                "flagged_count": 1,
                "items": [
                    {
                        "key": "abc123",
                        "text": "账面差额约280亿美元。",
                        "cps": 4.2,
                        "dropout": {"flagged": True, "reason": "mid_word_gap_0.25s"},
                        "asr": {"flagged": True, "reason": "zhang mian -> zang mian"},
                        "cached": False,
                    }
                ],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    manifest = {
        "duration": 125.0,
        "loudness_audit": {"integrated_lufs": -16.0},
        "visual_audit": {
            "passed": True,
            "overflow_warnings": [],
            "missing_highlight_warnings": [],
            "orphan_line_warnings": [],
            "empty_card_warnings": [],
        },
        "sentences": [
            {"a": 12.2, "b": 16.0, "text": "涉事企业供应猪胴体900吨。", "tts_group": 0},
            {"a": 75.4, "b": 80.1, "text": "账面差额约280亿美元。", "tts_group": 1},
        ],
    }

    out = write_video_handoff(
        handoff_dir=handoff_dir,
        video_dir=video_dir,
        episode_id="ep8",
        manifest=manifest,
        mp4_path=video_dir / "ep8.mp4",
        cover_path=video_dir / "cover_ep8.png",
        cover_4x3_path=video_dir / "cover_ep8_4x3.png",
        high_risk_wavs=[
            {
                "group": 0,
                "finding": "[g=0] 易错多音词: 胴体",
                "wav_path": str(video_dir / "tts_cache" / "deadbeef.wav"),
            }
        ],
    )
    txt = out.read_text(encoding="utf-8")
    assert "ep8.mp4" in txt
    assert "cover_ep8.png / cover_ep8_4x3.png" in txt
    assert "D-02" in txt
    assert "`00:12`" in txt
    assert "`deadbeef.wav`" in txt
    assert "`01:15`" in txt
    assert "RMS 断拍" in txt
    assert "mid_word_gap_0.25s" in txt
    assert "拼音 ASR 提示" in txt
    assert "`abc123.wav`" in txt


def test_engine_retro_never_overwrites_existing_edits(tmp_path: Path) -> None:
    handoff_dir = tmp_path / "handoff"
    retro = init_engine_retro(handoff_dir=handoff_dir, episode_id="ep8")
    assert retro.is_file()
    sentinel = "\n\n- 我手写的复盘结论：保留当前节奏。\n"
    retro.write_text(retro.read_text(encoding="utf-8") + sentinel, encoding="utf-8")

    retro_again = init_engine_retro(handoff_dir=handoff_dir, episode_id="ep8")
    assert retro_again == retro
    assert sentinel in retro_again.read_text(encoding="utf-8")


def test_code_audit_handoff_populates_git_metadata_and_todos(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    def _git(*args: str) -> None:
        subprocess.run(["git", *args], cwd=str(repo), check=True, capture_output=True)

    _git("init", "-b", "main")
    _git("config", "user.email", "test@example.com")
    _git("config", "user.name", "Test")
    (repo / "pyproject.toml").write_text("[project]\nname='demo'\n", encoding="utf-8")
    (repo / "tests").mkdir()
    (repo / "tests" / "test_old.py").write_text("assert True\n", encoding="utf-8")
    _git("add", ".")
    _git("commit", "-m", "init")

    _git("checkout", "-b", "feat/demo")
    (repo / "pyproject.toml").write_text("[project]\nname='demo'\nversion='0.2'\n", encoding="utf-8")
    (repo / "tests" / "test_new.py").write_text("assert 1 == 1\n", encoding="utf-8")
    _git("add", ".")
    _git("commit", "-m", "feat: bump version and add test")

    (repo / "untracked.txt").write_text("wip", encoding="utf-8")

    out_path = tmp_path / "04_code_audit.md"
    write_code_audit_handoff(
        out_path=out_path,
        base_ref="main",
        head_ref="HEAD",
        repo_root=repo,
    )
    txt = out_path.read_text(encoding="utf-8")
    assert "feat: bump version and add test" in txt
    assert "pyproject.toml" in txt
    assert "是（请核查依赖变更）" in txt
    assert "untracked.txt" in txt
    assert "tests/test_new.py" in txt
    assert "TODO" in txt
    assert "未触碰（安全）" in txt


def test_cli_stage_script_and_all_emit_handoff_sheets(tmp_path: Path, monkeypatch, capsys) -> None:
    import citeline.cli as cli_mod
    import citeline.produce.audio_sfx as sfx_mod
    import citeline.produce.evidence_shot as es_mod
    import citeline.produce.publish_pack as pp_mod
    import citeline.produce.renderer as rend_mod
    import citeline.produce.review_board as rb_mod
    import citeline.produce.scriptwriter as sw_mod
    from citeline.produce.scriptwriter import ScriptLine, VideoScript
    from tests.test_produce_pipeline import _make_sample_brief_and_store

    brief, _store = _make_sample_brief_and_store(tmp_path / "arch")
    brief_path = tmp_path / "brief.json"
    brief_path.write_text(brief.model_dump_json(indent=2), encoding="utf-8")
    out_dir = tmp_path / "ep_cli" / "video"
    out_dir.mkdir(parents=True, exist_ok=True)
    handoff_dir = out_dir.parent / "handoff"

    item_id = brief.claims[0].citations[0].item_id
    ssot_script = VideoScript(
        topic_id="ep_cli",
        title="CLI交接单测试",
        chapters=[{"chapter_id": "ep_t1", "label": "一·招录争议", "title": brief.title}],
        lines=[
            ScriptLine(
                line_id=0,
                chapter_id="ep_t1",
                claim_id="C1",
                tts_group=0,
                display_text="21名师范生完成招聘流程后到岗。",
                spoken_text="21名师范生完成招聘流程后到岗。",
                evidence_item_id=item_id,
                source_name="澎湃新闻",
            ),
        ],
    )
    (out_dir / "script.json").write_text(ssot_script.model_dump_json(indent=2), encoding="utf-8")

    # 1. --stage script must generate 01_script_review.md and decisions.md
    rc_script = cli_mod.main([
        "produce",
        "--brief", str(brief_path),
        "--data-dir", str(tmp_path / "arch"),
        "--out-dir", str(out_dir),
        "--reuse-script",
        "--stage", "script",
    ])
    assert rc_script == 0
    script_payload = json.loads(capsys.readouterr().out.strip().splitlines()[-1])
    s_handoff = handoff_dir / "01_script_review.md"
    decisions = handoff_dir / "decisions.md"
    assert s_handoff.is_file()
    assert decisions.is_file()
    assert script_payload["script_handoff"] == str(s_handoff)
    assert script_payload["script_round"] == 1
    assert script_payload["decisions"] == str(decisions)

    # Hand-edit decisions.md and verify echo into BOTH 01 and 02
    decisions.write_text(
        decisions.read_text(encoding="utf-8")
        + "| D-09 | 稿件 | 保留原招聘人数口径 | 以通报原文为准 | 收到新通报 |\n",
        encoding="utf-8",
    )

    # Re-run --stage script (no script changes -> round stays 1, decisions echoed)
    rc_script2 = cli_mod.main([
        "produce",
        "--brief", str(brief_path),
        "--data-dir", str(tmp_path / "arch"),
        "--out-dir", str(out_dir),
        "--reuse-script",
        "--stage", "script",
    ])
    assert rc_script2 == 0
    script_payload2 = json.loads(capsys.readouterr().out.strip().splitlines()[-1])
    assert script_payload2["script_round"] == 1
    assert "D-09" in s_handoff.read_text(encoding="utf-8")

    # 2. --stage all with NO audio_audit.json must still emit 02_video_review.md & 03_engine_retro.md
    def _fake_cards(briefs_and_stores, evidence_dir, **kwargs):
        evidence_dir.mkdir(parents=True, exist_ok=True)
        return {}

    def _fake_board(script, assets, out_html, **kwargs):
        out_html.write_text("<html></html>", encoding="utf-8")
        return out_html, {"flagged_lines": 0}

    def _fake_tts(vo_path, out_wav, out_tl, **kwargs):
        out_wav.write_bytes(b"RIFFfake")
        out_tl.write_text(
            json.dumps(
                {"duration": 4.0, "sentences": [{"i": 0, "a": 0.0, "b": 4.0, "text": "21名师范生完成招聘流程后到岗。"}]},
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        return out_wav, out_tl

    def _fake_manifest(script, timeline, assets, **kwargs):
        return {
            "duration": 4.0,
            "sentences": [{"a": 0.0, "b": 4.0, "text": "21名师范生完成招聘流程后到岗。", "tts_group": 0}],
            "chapters": [],
            "images": {},
        }

    def _fake_audit(manifest, **kwargs):
        return {
            "passed": True,
            "critical_passed": True,
            "cross_chapter_violations": [],
            "stuck_card_warnings": [],
            "dirty_text_warnings": [],
            "overflow_warnings": [],
            "missing_highlight_warnings": [],
            "orphan_line_warnings": [],
            "empty_card_warnings": [],
        }

    def _fake_mix(vo_wav, out_mixed, manifest, **kwargs):
        out_mixed.write_bytes(b"RIFFmixed")
        return out_mixed

    def _fake_render(manifest, out_mp4, audio, **kwargs):
        out_mp4.write_bytes(b"mp4fake")
        return out_mp4

    def _fake_pack(**kwargs):
        pdir = kwargs["out_dir"] / "publish_pack"
        pdir.mkdir(parents=True, exist_ok=True)
        return SimpleNamespace(publish_dir=str(pdir), description_path=str(pdir / "bilibili_description.txt"))

    monkeypatch.setattr(es_mod, "capture_episode_evidence_cards", _fake_cards)
    monkeypatch.setattr(rb_mod, "generate_review_board_html", _fake_board)
    monkeypatch.setattr(sw_mod, "synthesize_voiceover", _fake_tts)
    monkeypatch.setattr(rend_mod, "build_render_manifest", _fake_manifest)
    monkeypatch.setattr(rend_mod, "stabilize_manifest_dwell_times", lambda m, **kw: m)
    monkeypatch.setattr(rend_mod, "audit_rendered_manifest", _fake_audit)
    monkeypatch.setattr(sfx_mod, "mix_broadcast_sfx", _fake_mix)
    monkeypatch.setattr(sfx_mod, "measure_ebur128_loudness", lambda *a, **kw: {"integrated_lufs": -16.0, "lra_lu": 2.0, "true_peak_dbfs": -1.5, "target_lufs": -16.0, "within_1lu": True})
    monkeypatch.setattr(rend_mod, "render_video", _fake_render)
    monkeypatch.setattr(pp_mod, "generate_publish_pack", _fake_pack)

    assert not (out_dir / "audio_audit.json").exists()
    rc_all = cli_mod.main([
        "produce",
        "--brief", str(brief_path),
        "--data-dir", str(tmp_path / "arch"),
        "--out-dir", str(out_dir),
        "--reuse-script",
        "--approve-script",
        "--skip-live-shot",
        "--no-align-whisper",
        "--stage", "all",
    ])
    assert rc_all == 0
    all_payload = json.loads(capsys.readouterr().out.strip().splitlines()[-1])
    v_handoff = handoff_dir / "02_video_review.md"
    retro = handoff_dir / "03_engine_retro.md"
    assert v_handoff.is_file()
    assert retro.is_file()
    assert all_payload["video_handoff"] == str(v_handoff)
    assert all_payload["engine_retro"] == str(retro)
    v_txt = v_handoff.read_text(encoding="utf-8")
    assert "D-09" in v_txt
    assert "保留原招聘人数口径" in v_txt

    # Re-run --stage all and confirm manual notes in 03_engine_retro.md survive
    sentinel = "\n- 手工复盘备注：本轮未触碰引擎。\n"
    retro.write_text(retro.read_text(encoding="utf-8") + sentinel, encoding="utf-8")
    rc_all2 = cli_mod.main([
        "produce",
        "--brief", str(brief_path),
        "--data-dir", str(tmp_path / "arch"),
        "--out-dir", str(out_dir),
        "--reuse-script",
        "--approve-script",
        "--skip-live-shot",
        "--no-align-whisper",
        "--stage", "all",
    ])
    assert rc_all2 == 0
    capsys.readouterr()
    assert sentinel in retro.read_text(encoding="utf-8")


def test_load_locked_items_summary_supports_table_and_checkbox_lists(tmp_path: Path) -> None:
    from citeline.produce.handoff import load_locked_items_summary

    dec_table = tmp_path / "dec_table.md"
    dec_table.write_text(
        "| ID | 阶段 | 已锁定内容 | 为什么锁 | 解禁条件 |\n"
        "| --- | --- | --- | --- | --- |\n"
        "| D-01 | 稿件 | 保留原口径 | 一手公告 | 新版发布 |\n",
        encoding="utf-8",
    )
    out_t = load_locked_items_summary(dec_table)
    assert "`D-01`（稿件）保留原口径 — 一手公告" in out_t

    dec_list = tmp_path / "dec_list.md"
    dec_list.write_text(
        "# 锁定决策\n\n"
        "- [x] **口径锁定**：917.4 吨仅为总发货量。\n"
        "- [ ] （示例：待按本期实际补充）\n"
        "- 另一条锁定说明。\n",
        encoding="utf-8",
    )
    out_l = load_locked_items_summary(dec_list)
    assert "917.4 吨仅为总发货量" in out_l
    assert "另一条锁定说明" in out_l
    assert "示例" not in out_l

