"""Regression tests for P0/P1/P2 ops & editorial fixes."""

from __future__ import annotations

import logging
import sqlite3
import tomllib
from pathlib import Path

import pytest

from citeline.commentary.cover import build_commentary_cover_html, generate_commentary_covers
from citeline.commentary.publish_pack import _DESC_TRUNCATE_SUFFIX, _truncate_description_lines
from citeline.commentary.script_eval import (
    COMMENTARY_CHARS_PER_MIN,
    evaluate_commentary_script,
)
from citeline.memory.store import ChannelMemoryStore
from citeline.ops.bilibili import _match_bvid_from_archives
from citeline.ops.guard import PublishGuard
from citeline.shared.publish_utils import render_publish_ready_md


def test_publish_guard_blocks_done_and_published_but_allows_draft_saved(tmp_path: Path) -> None:
    guard = PublishGuard(tmp_path / "publish_state.json")

    guard.mark("ep_draft", "bilibili", status="draft_saved", mode="draft", title="草稿")
    assert guard.is_published("ep_draft", "bilibili") is False
    guard.assert_can_publish("ep_draft", "bilibili")

    guard.mark("ep_done", "bilibili", status="done", mode="publish", title="完成")
    assert guard.is_published("ep_done", "bilibili") is True
    with pytest.raises(RuntimeError, match="防重发拦截"):
        guard.assert_can_publish("ep_done", "bilibili")

    guard.mark("ep_pub", "bilibili", status="published", mode="publish", title="已投")
    assert guard.is_published("ep_pub", "bilibili") is True
    with pytest.raises(RuntimeError, match="防重发拦截"):
        guard.assert_can_publish("ep_pub", "bilibili")
    guard.assert_can_publish("ep_pub", "bilibili", force=True)


def test_commentary_script_eval_speech_rate_and_dynamic_monologue_cap() -> None:
    assert COMMENTARY_CHARS_PER_MIN == pytest.approx(335.0, abs=1e-6)

    # Build an 85:15 long-form script (~9,000 chars, 18 turns -> 9 host turns avg ~850 chars, peak ~1080 chars)
    xiaoxia_unit = "这个机制听起来合理，但基层执行到底卡在哪儿？"
    shenqing_sent = "财政没有单列预算，基层就得自己凑钱填窟窿。账算明白，答案自然浮出水面。"
    parts = ["# 长文测试\n", "<!-- CHAPTER: 01 主深题 -->\n"]
    for i in range(9):
        parts.append(f"**小夏**：{xiaoxia_unit * 4}\n")
        # Alternate turn lengths so one turn hits ~1080 chars (> legacy 950 soft cap) while staying under dynamic cap
        reps = 30 if i == 4 else 23
        parts.append(f"**沈清**：{shenqing_sent * reps}\n")
    report = evaluate_commentary_script("\n".join(parts))
    bal = report["dimensions"]["speaker_balance"]
    assert bal["details"]["total_chars"] >= 7500
    assert bal["details"]["max_monologue_chars"] > 950
    assert bal["details"]["long_turns"] == []
    assert bal["passed"] is True

    # Ensure truly bloated monologue (> dynamic severe cap) is still blocked
    parts_bloated = list(parts)
    parts_bloated.append(f"**沈清**：{shenqing_sent * 60}\n")
    rep_bad = evaluate_commentary_script("\n".join(parts_bloated))
    assert any(lt["severity"] == "error" for lt in rep_bad["dimensions"]["speaker_balance"]["details"]["long_turns"])
    assert rep_bad["dimensions"]["speaker_balance"]["passed"] is False


def test_truncate_description_lines_never_splits_url() -> None:
    url = "https://www.gov.cn/zhengce/content/2026-12/30/content_9999999_very_long_url_example.htm"
    lines = ["【引线观察】测试简介", ""]
    for i in range(30):
        lines.append(f"[{i+1}] 公开一手政策通报标题编号{i+1} {url}")

    truncated = _truncate_description_lines(lines, max_chars=1950)
    assert len(truncated) <= 1950
    assert truncated.endswith(_DESC_TRUNCATE_SUFFIX)
    assert "置顶评论" in truncated
    # Every kept reference line must contain the complete URL intact
    for line in truncated.splitlines():
        if line.startswith("["):
            assert line.endswith(url)


def test_cover_require_bg_image_blocks_missing_and_invalid(tmp_path: Path, caplog) -> None:
    # Default backward-compatible behavior still warns without raising
    with caplog.at_level(logging.WARNING, logger="citeline.commentary.cover"):
        html_doc = build_commentary_cover_html("主标题", "副标题", bg_image_path=None)
        assert 'data-bg-status="missing"' in html_doc
    assert "missing_bg_image" in caplog.text

    with pytest.raises(ValueError, match="require_bg_image=True"):
        build_commentary_cover_html("主标题", "副标题", bg_image_path=None, require_bg_image=True)

    missing_path = tmp_path / "nope.png"
    with pytest.raises(ValueError, match="require_bg_image=True"):
        generate_commentary_covers(
            tmp_path / "out.png",
            "主标题",
            "副标题",
            bg_image_path=missing_path,
            use_playwright=False,
            require_bg_image=True,
        )

    valid_bg = tmp_path / "bg.png"
    valid_bg.write_bytes(b"\x89PNG\r\n\x1a\nvalid")
    p16, p43 = generate_commentary_covers(
        tmp_path / "ok.png",
        "主标题",
        "副标题",
        bg_image_path=valid_bg,
        use_playwright=False,
        require_bg_image=True,
    )
    assert p16.is_file() and p43.is_file()


def test_match_bvid_prefers_exact_normalized_title() -> None:
    api_res = {
        "data": {
            "arc_audits": [
                {"Archive": {"title": "引线简报：国网招考重考，第一条旧视频", "bvid": "BV1OLD"}},
                {"Archive": {"title": "引线简报：国网招考重考， 第二条新视频", "bvid": "BV1NEW"}},
            ]
        }
    }
    assert _match_bvid_from_archives(api_res, "引线简报：国网招考重考，第二条新视频") == "BV1NEW"
    assert _match_bvid_from_archives(api_res, "完全不存在的标题") == ""


def test_memory_store_enables_wal_and_busy_timeout(tmp_path: Path) -> None:
    db_path = tmp_path / "mem.db"
    store = ChannelMemoryStore(db_path)
    with store._connect() as conn:
        mode = conn.execute("PRAGMA journal_mode").fetchone()[0]
        busy = conn.execute("PRAGMA busy_timeout").fetchone()[0]
    assert str(mode).lower() == "wal"
    assert int(busy) == 10000
    assert isinstance(conn, sqlite3.Connection)


def test_pyproject_declares_soundfile_and_optional_deps() -> None:
    pyproject_path = Path(__file__).resolve().parents[1] / "pyproject.toml"
    data = tomllib.loads(pyproject_path.read_text(encoding="utf-8"))
    deps = data["project"]["dependencies"]
    opt_deps = data["project"]["optional-dependencies"]
    assert any(d.lower().startswith("soundfile") for d in deps)
    all_opt = [d.lower() for group in opt_deps.values() for d in group]
    assert any(d.startswith("faster-whisper") for d in all_opt)
    assert any(d.startswith("akshare") for d in all_opt)


def test_render_publish_ready_md_default_duration_is_10_min() -> None:
    md = render_publish_ready_md(
        show_type="brief",
        show_name="引线简报",
        topic_id="yinxian99",
        title_options=[{"style": "标准", "chars": 10, "title": "测试标题十个字"}],
        recommended_zone="资讯",
        recommended_tags=["引线简报"],
        description_text="测试简介",
        chapters=[{"label": "第一条"}],
        duration_sec=0.0,
    )
    assert "10 分钟快速读完" in md
