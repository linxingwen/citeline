"""Unit tests for cross-episode visual profile storage, extraction, and recall cooling advice."""
from __future__ import annotations

import json
import sqlite3
from pathlib import Path

from citeline.memory import (
    ChannelMemoryStore,
    ingest_commentary_episode,
    recall_related_memory,
    render_callback_brief,
)
from citeline.memory.ingest import extract_visual_profile


def _make_ep_dir(
    root: Path,
    name: str,
    *,
    published_at: str,
    title: str,
    script_body: str = "**小夏**：2027年消费税改革落地后4S店亏损面与零公里二手车风险上升。",
    cards_yaml: str | None = None,
    storyboard: dict | None = None,
) -> Path:
    ep_dir = root / name
    ep_dir.mkdir(parents=True, exist_ok=True)
    (ep_dir / "script_final_deai.md").write_text(
        f"# {title}\n\n> 制作日期：{published_at}\n\n---\n\n{script_body}\n",
        encoding="utf-8",
    )
    (ep_dir / "verified_facts.json").write_text(
        json.dumps({"topic": title, "date": published_at, "facts": []}, ensure_ascii=False),
        encoding="utf-8",
    )
    (ep_dir / "publish_pack.json").write_text(
        json.dumps({"topic": title, "duration_sec": 600.0, "chapters": []}, ensure_ascii=False),
        encoding="utf-8",
    )
    if cards_yaml is not None:
        (ep_dir / "cards_spec.yaml").write_text(cards_yaml, encoding="utf-8")
    if storyboard is not None:
        (ep_dir / "storyboard.json").write_text(json.dumps(storyboard, ensure_ascii=False), encoding="utf-8")
    return ep_dir


def test_legacy_db_migrates_visual_profile_column_and_preserves_existing_rows(tmp_path: Path):
    db = tmp_path / "legacy_vp.db"
    conn = sqlite3.connect(str(db))
    conn.executescript(
        """
        CREATE TABLE episodes (
            episode_id TEXT PRIMARY KEY,
            show_type TEXT NOT NULL DEFAULT 'guancha',
            episode_num INTEGER,
            title TEXT NOT NULL,
            published_at TEXT NOT NULL,
            bvid TEXT NOT NULL DEFAULT '',
            duration_sec REAL NOT NULL DEFAULT 0.0,
            summary TEXT NOT NULL DEFAULT '',
            chapters_json TEXT NOT NULL DEFAULT '[]',
            source_dir TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );
        INSERT INTO episodes VALUES (
            'guancha_legacy', 'guancha', 1, '旧期节目', '2026-10-01', 'BV1OLD0001',
            900.0, '旧摘要', '[]', '', '2026-10-01', '2026-10-01'
        );
        """
    )
    conn.close()

    store = ChannelMemoryStore(db)
    ep = store.get_episode("guancha_legacy")
    assert ep is not None
    assert ep["bvid"] == "BV1OLD0001"
    assert ep["visual_profile"] == {}

    vp = {
        "opening_style": "webpage_evidence",
        "hero_motif": "税务凭单拆解",
        "remotion_mix": {"DocScrollHighlight": 1},
        "card_type_mix": {"webpage_evidence": 3, "html_svg": 2},
        "custom_svg_count": 2,
        "real_media_count": 0,
    }
    store.upsert_episode(
        episode_id="guancha_legacy",
        show_type="guancha",
        episode_num=1,
        title="旧期节目",
        published_at="2026-10-01",
        visual_profile=vp,
    )
    # Subsequent upsert without visual_profile must preserve the stored profile
    store.upsert_episode(
        episode_id="guancha_legacy",
        show_type="guancha",
        episode_num=1,
        title="旧期节目（修订标题）",
        published_at="2026-10-01",
    )
    ep_after = store.get_episode("guancha_legacy")
    assert ep_after is not None
    assert ep_after["visual_profile"] == vp


def test_extract_visual_profile_priority_counts_and_fallbacks(tmp_path: Path):
    # 1. Missing both files -> safe empty dict with all 6 contract keys
    empty_dir = tmp_path / "empty_ep"
    empty_dir.mkdir()
    empty_vp = extract_visual_profile(empty_dir)
    assert empty_vp == {
        "opening_style": "",
        "hero_motif": "",
        "remotion_mix": {},
        "card_type_mix": {},
        "custom_svg_count": 0,
        "real_media_count": 0,
    }

    # 2. cards_spec.yaml takes precedence over storyboard.json
    yaml_spec = """
visual_treatment:
  hero_motif: 财政分账天平
cards:
  c01:
    type: motion_clip
    composition: MicroBillLedger
  c02:
    type: webpage_evidence
  c03:
    type: html_svg
  c04:
    type: custom_svg
  c05:
    type: news_photo
  c06:
    type: map
  c07:
    type: motion_clip
    composition: DocScrollHighlight
"""
    ep_yaml = _make_ep_dir(
        tmp_path,
        "ep_yaml",
        published_at="2026-12-20",
        title="YAML 优先测试",
        cards_yaml=yaml_spec,
        storyboard={"hero_motif": "不应使用", "cards": [{"type": "dark_chapter"}]},
    )
    vp_yaml = extract_visual_profile(ep_yaml)
    assert vp_yaml["opening_style"] == "motion_clip:MicroBillLedger"
    assert vp_yaml["hero_motif"] == "财政分账天平"
    assert vp_yaml["remotion_mix"] == {"MicroBillLedger": 1, "DocScrollHighlight": 1}
    assert vp_yaml["card_type_mix"] == {
        "motion_clip": 2,
        "webpage_evidence": 1,
        "html_svg": 1,
        "custom_svg": 1,
        "news_photo": 1,
        "map": 1,
    }
    assert vp_yaml["custom_svg_count"] == 2
    assert vp_yaml["real_media_count"] == 2

    # 3. Fallback to storyboard.json when cards_spec.yaml is absent
    ep_sb = _make_ep_dir(
        tmp_path,
        "ep_sb",
        published_at="2026-12-21",
        title="Storyboard 回退测试",
        storyboard={
            "hero_motif": "双轨账本",
            "cards": [
                {"type": "real_photo"},
                {"type": "html_svg"},
                {"type": "photo"},
            ],
        },
    )
    vp_sb = extract_visual_profile(ep_sb)
    assert vp_sb["opening_style"] == "real_photo"
    assert vp_sb["hero_motif"] == "双轨账本"
    assert vp_sb["custom_svg_count"] == 1
    assert vp_sb["real_media_count"] == 2


def test_ingest_commentary_and_get_recent_visual_profiles_order_and_filtering(tmp_path: Path):
    store = ChannelMemoryStore(tmp_path / "mem.db")

    # Episode without visual spec -> stored with empty {}, skipped by get_recent_visual_profiles
    ep0 = _make_ep_dir(tmp_path, "ep00_empty", published_at="2026-12-29", title="空画像期")
    ingest_commentary_episode(store, ep0, episode_num=99)

    for num, date_s, opening, hero in (
        (1, "2026-12-01", "webpage_evidence", "motif_1"),
        (2, "2026-12-10", "dark_chapter", "motif_2"),
        (3, "2026-12-18", "dark_chapter", "motif_3"),
        (4, "2026-12-25", "html_svg", "motif_4"),
    ):
        ep_dir = _make_ep_dir(
            tmp_path,
            f"ep{num:02d}",
            published_at=date_s,
            title=f"第{num}期测试",
            cards_yaml=f"hero_motif: {hero}\ncards:\n  - type: {opening}\n  - type: html_svg\n",
        )
        res = ingest_commentary_episode(store, ep_dir, episode_num=num)
        assert res["visual_profile"]["hero_motif"] == hero

    # Abandoned episode must be skipped
    store.set_episode_status("guancha_ep04", "abandoned")

    recent = store.get_recent_visual_profiles(show_type="guancha", limit=3)
    assert [r["episode_num"] for r in recent] == [3, 2, 1]
    assert recent[0]["visual_profile"]["hero_motif"] == "motif_3"
    assert recent[1]["visual_profile"]["opening_style"] == "dark_chapter"
    assert recent[2]["visual_profile"]["opening_style"] == "webpage_evidence"


def test_recall_and_callback_brief_include_visual_cooling_advice(tmp_path: Path):
    store = ChannelMemoryStore(tmp_path / "recall_vp.db")

    # Last 2 episodes both open with dark_chapter -> must trigger cooling advice
    for num, date_s, hero in (
        (1, "2026-12-10", "红头文件切片"),
        (2, "2026-12-18", "消费税分账树"),
    ):
        ep_dir = _make_ep_dir(
            tmp_path,
            f"ep{num:02d}_tax",
            published_at=date_s,
            title=f"消费税改革第{num}期",
            cards_yaml=(
                f"visual_treatment:\n"
                f"  hero_motif: {hero}\n"
                f"cards:\n"
                f"  - type: dark_chapter\n"
                f"  - type: motion_clip\n"
                f"    composition: MicroBillLedger\n"
                f"  - type: html_svg\n"
            ),
        )
        ingest_commentary_episode(store, ep_dir, episode_num=num, bvid=f"BV1TAX000{num}")

    matches = recall_related_memory(store, "2027年消费税改革4S店零公里二手车", top_k=3)
    assert len(matches) >= 1
    assert len(matches[0]["recent_visual_profiles"]) == 2
    assert any("冷却建议" in tip and "dark_chapter" in tip for tip in matches[0]["visual_cooling_advice"])

    brief_md = render_callback_brief("2027年消费税改革4S店零公里二手车", matches)
    assert "近 3 期视觉画像与本期冷却建议" in brief_md
    assert "消费税分账树" in brief_md
    assert "MicroBillLedger" in brief_md
    assert "冷却建议" in brief_md
    assert "dark_chapter" in brief_md
    assert "原件直击" in brief_md or "实景切入" in brief_md

    # Even when matches is empty, passing store= renders the visual profile section
    empty_brief = render_callback_brief("完全不相关的新选题", [], store=store)
    assert "近 3 期视觉画像与本期冷却建议" in empty_brief
    assert "冷却建议" in empty_brief
