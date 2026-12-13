"""Tests for decoupled multi-track JianYing draft export and Faster-Whisper subtitle alignment."""

from __future__ import annotations

import json
import wave
from pathlib import Path

import numpy as np
from PIL import Image

from citeline.produce.jianying_export import export_jianying_draft
from citeline.produce.subtitle_align import _align_group_clauses_from_words


def _write_silent_wav(path: Path, duration_sec: float = 10.0, sr: int = 24000) -> None:
    samples = np.zeros(int(duration_sec * sr), dtype=np.int16)
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sr)
        wf.writeframes(samples.tobytes())


def test_export_jianying_draft_creates_decoupled_multitrack_project(tmp_path: Path) -> None:
    video_dir = tmp_path / "video"
    cards_dir = video_dir / "evidence_cards"
    cards_dir.mkdir(parents=True)

    # Create two distinct evidence card PNGs and a host avatar PNG
    Image.new("RGB", (1320, 660), (250, 250, 250)).save(cards_dir / "clean_item1.png")
    Image.new("RGB", (1320, 660), (255, 245, 245)).save(cards_dir / "item1_red.png")
    avatar_png = tmp_path / "avatar.png"
    Image.new("RGB", (300, 300), (180, 140, 220)).save(avatar_png)
    _write_silent_wav(video_dir / "voiceover_raw.wav", duration_sec=12.0)

    manifest = {
        "topic_id": "ep_test_jy",
        "title": "测试剪映多轨导出",
        "show_name": "引线简报",
        "show_chapter_bar": True,
        "palette": {"paper_bg": "#e8dfd3", "paper_grid": "#dcd1c1", "chapter_active_bg": "#7c1d24", "accent_color": "#e68a3e"},
        "duration": 12.0,
        "chapters": [
            {"chapter_id": "ep_t1", "label": "一·测试头条", "title": "测试头条"},
            {"chapter_id": "ep_t2", "label": "二·第二新闻", "title": "第二新闻"},
        ],
        "sentences": [
            {"i": 0, "chapter_id": "ep_t1", "asset_key": "clean_item1", "shot_type": "host_center", "a": 0.0, "b": 2.0, "text": "欢迎收看本期引线简报"},
            {"i": 1, "chapter_id": "ep_t1", "asset_key": "clean_item1", "shot_type": "context_clean", "a": 2.0, "b": 6.0, "text": "第一条新闻导语"},
            {"i": 2, "chapter_id": "ep_t2", "asset_key": "item1_red", "shot_type": "editorial_clipping", "a": 6.0, "b": 10.5, "text": "第二条红线铁证"},
            {"i": 3, "chapter_id": "ep_t2", "asset_key": "item1_red", "shot_type": "host_center", "a": 10.5, "b": 12.0, "text": "我们下期再见"},
        ],
        "images": {},
    }
    (video_dir / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False), encoding="utf-8")

    drafts_root = tmp_path / "jianying_drafts"
    res = export_jianying_draft(
        video_dir,
        draft_name="unit_test_draft",
        drafts_dir=drafts_root,
        host_avatar_path=avatar_png,
    )

    draft_dir = Path(res["draft_path"])
    assert draft_dir.is_dir()
    assert (draft_dir / "draft_content.json").is_file()
    assert res["tracks"]["evidence_card_clips"] == 2
    assert res["tracks"]["subtitle_clips"] == 4
    assert res["tracks"]["chapter_bar_clips"] == 2
    assert res["tracks"]["sfx_clips"] == 2
    assert res["tracks"]["has_host_avatar"] is True

    content = json.loads((draft_dir / "draft_content.json").read_text(encoding="utf-8"))
    track_types = [t["type"] for t in content["tracks"]]
    assert track_types.count("video") == 4  # bg, cards, host, chapter_bar
    assert track_types.count("text") == 1   # subtitles
    assert track_types.count("audio") == 2  # vo + sfx


def test_align_group_clauses_from_words_refines_internal_boundary() -> None:
    clauses = [
        {"i": 0, "a": 50.0, "b": 56.2, "text": "药明巨诺CAR-T抗癌药以28.86万元入选"},
        {"i": 1, "a": 56.2, "b": 60.0, "text": "较此前129万元下降超77%"},
    ]
    # Simulate Faster-Whisper detecting "入选" ending at 55.60s (0.6s earlier than acoustic estimate)
    words = [
        ("药明巨诺", 50.0, 51.0),
        ("CART", 51.0, 52.0),
        ("抗癌药", 52.0, 53.0),
        ("以28.86万元", 53.0, 55.0),
        ("入选", 55.0, 55.60),
        ("较此前", 55.7, 56.5),
        ("129万元", 56.5, 58.0),
        ("下降超77%", 58.0, 59.9),
    ]
    aligned = _align_group_clauses_from_words(clauses, words, 50.0, 60.0)
    assert aligned[0]["a"] == 50.0
    assert abs(aligned[0]["b"] - 55.6) < 0.05
    assert abs(aligned[1]["a"] - 55.6) < 0.05
    assert aligned[1]["b"] == 60.0


def test_split_subtitle_clauses_never_leaves_orphan_closing_quote() -> None:
    from citeline.produce.scriptwriter import _split_subtitle_clauses

    parts = _split_subtitle_clauses("12月11日，中国民航局在官网发布《旅客携带充电宝乘机的规定》征求意见稿")
    assert all(not p.startswith(("》", "”", "）", "】")) for p in parts)
