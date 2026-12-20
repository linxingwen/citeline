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
