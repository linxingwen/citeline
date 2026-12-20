from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

from citeline.investigate.continuity import ChannelHistoryIndex, is_temp_episode_dir
from citeline.produce.handoff import build_continuity_notes_section, write_script_handoff


def _write_script_ep(
    ep_root: Path,
    ep_id: str,
    chapters: list[dict[str, str]],
    lines: list[dict[str, str]],
    *,
    episode_meta: dict | None = None,
) -> Path:
    ep_dir = ep_root / ep_id
    vdir = ep_dir / "video"
    vdir.mkdir(parents=True, exist_ok=True)
    if episode_meta is not None:
        (ep_dir / "episode.json").write_text(json.dumps(episode_meta, ensure_ascii=False), encoding="utf-8")
    (vdir / "script.json").write_text(
        json.dumps({"topic_id": ep_id, "title": f"{ep_id}标题", "chapters": chapters, "lines": lines}, ensure_ascii=False),
        encoding="utf-8",
    )
    return ep_dir


def test_continuity_index_fallback_excludes_temp_and_labels_publish_status(tmp_path: Path) -> None:
    ep_root = tmp_path / "studio_episodes"

    # 1. No episode.json / meta.json -> indexed from video/script.json, labeled local archive
    _write_script_ep(
        ep_root,
        "yinxian5",
        [{"chapter_id": "ep_t3", "label": "病猪案", "title": "哈尔滨濒死病猪宰销事件发酵，917.4吨猪胴体跨省外销"}],
        [
            {"chapter_id": "ep_t3", "display_text": "接下来关注一起引发追问的食品安全事件。"},
            {"chapter_id": "ep_t3", "display_text": "12月11日，澎湃新闻发布三个月暗访报道，曝光哈尔滨病猪宰销链条。"},
        ],
    )

    # 2. Has episode.json with non-empty bvid -> labeled [已发布]
    _write_script_ep(
        ep_root,
        "yinxian2",
        [{"chapter_id": "ep_t4", "label": "国网泄题", "title": "国家电网纪委回应招聘笔试被指涉嫌泄题"}],
        [{"chapter_id": "ep_t4", "display_text": "国家电网回应将核查招聘笔试泄题传闻。"}],
        episode_meta={"title": "引线简报第2期", "created_at": "2026-12-09T02:00:00+00:00", "bvid": "BV1TEST00001"},
    )

    # 3. Temp/regression/test dirs must be excluded
    for temp_name in ("yinxian5_reg_b1", "ep_tmp_debug", "yinxian_test_01"):
        _write_script_ep(
            ep_root,
            temp_name,
            [{"chapter_id": "ep_t1", "label": "噪音", "title": "哈尔滨濒死病猪宰销事件发酵，917.4吨猪胴体跨省外销"}],
            [{"chapter_id": "ep_t1", "display_text": "临时回归副本不应被召回。"}],
        )
        assert is_temp_episode_dir(temp_name)

    # 4. Self-exclusion
    idx = ChannelHistoryIndex.from_episodes_root(ep_root, exclude_episode_id="yinxian7")
    ep_ids = {e.episode_id for e in idx.entries}
    assert ep_ids == {"yinxian5", "yinxian2"}

    # 5. Match pork case (no episode.json, bridge line skipped in key_line)
    pork_matches = idx.match_topic_candidates("国务院食安办等四部门约谈哈尔滨市政府：供应900余吨猪胴体")
    assert len(pork_matches) == 1
    assert pork_matches[0].episode_id == "yinxian5"
    assert pork_matches[0].published_status == "[本地存档·待核实是否已发]"
    assert "澎湃新闻" in pork_matches[0].key_line

    # 6. Match State Grid via >=4-char entity LCS (published status badge)
    grid_matches = idx.match_topic_candidates("国家电网通报校招撞题重考，武汉警方立案调查")
    assert len(grid_matches) == 1
    assert grid_matches[0].episode_id == "yinxian2"
    assert grid_matches[0].published_status == "[已发布]"
    assert "国家电网" in grid_matches[0].shared_terms


def test_script_handoff_places_continuity_notes_below_divider_and_keeps_header_budget(tmp_path: Path) -> None:
    ep_root = tmp_path / "studio_episodes"
    _write_script_ep(
        ep_root,
        "yinxian5",
        [{"chapter_id": "ep_t3", "label": "病猪案", "title": "哈尔滨濒死病猪宰销事件发酵，917.4吨猪胴体跨省外销"}],
        [{"chapter_id": "ep_t3", "display_text": "12月11日，澎湃新闻发布暗访报道。"}],
    )
    cur_handoff = ep_root / "yinxian7" / "handoff"
    cur_handoff.mkdir(parents=True, exist_ok=True)
    rp = tmp_path / "review_pack.md"
    rp.write_text("# 审稿正文\n\n测试内容。", encoding="utf-8")

    sc = SimpleNamespace(
        topic_id="yinxian7",
        title="引线简报第7期",
        chapters=[{"chapter_id": "ep_t1", "label": "哈尔滨病猪案约谈", "title": "国务院食安办等四部门约谈哈尔滨市政府：供应900余吨猪胴体"}],
        lines=[SimpleNamespace(chapter_id="ep_t1", text="测试句。", spoken_text="测试句。")],
    )
    out_p, _ = write_script_handoff(
        handoff_dir=cur_handoff,
        episode_id="yinxian7",
        script=sc,
        review_pack_path=rp,
        eval_report=SimpleNamespace(total_score=88.0, blocking_issues=[]),
        date_str="2026-12-20",
    )
    txt = out_p.read_text(encoding="utf-8")
    header, body = txt.split("\n---\n", 1)
    assert len(header) <= 600
    assert "## 往期关联纸条" not in header
    assert "## 往期关联纸条" in body
    assert "`yinxian5` [本地存档·待核实是否已发]" in body

    # Unrelated episode shows clean empty message
    empty_notes = build_continuity_notes_section(
        SimpleNamespace(title="完全无关期", chapters=[{"chapter_id": "ep_t1", "label": "体育", "title": "南极企鹅年度迁徙观测报告"}]),
        episodes_root=ep_root,
        exclude_episode_id="yinxian8",
    )
    assert "本期暂无高相关往期记录" in empty_notes
