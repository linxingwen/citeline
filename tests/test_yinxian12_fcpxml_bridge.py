"""Regression tests for 5-track 1:1 visual-parity FCPXML 1.9 export (`fcpxml_bridge.py`)."""

from __future__ import annotations

import json
import xml.etree.ElementTree as ET
from pathlib import Path

from PIL import Image

from citeline.produce.fcpxml_bridge import export_produce_fcpxml


def _write_dummy_png(path: Path, size: tuple[int, int], color: tuple[int, int, int, int]) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGBA", size, color).save(path, "PNG")
    return path


def test_produce_fcpxml_exports_5_tracks_1920x1080_with_resolve_redlines(tmp_path: Path) -> None:
    vid_dir = tmp_path / "ep_demo" / "video"
    cards_dir = vid_dir / "evidence_cards"
    card_png = _write_dummy_png(cards_dir / "c1.png", (1320, 660), (255, 255, 255, 255))
    avatar_png = _write_dummy_png(vid_dir / "avatar.png", (512, 512), (120, 140, 220, 255))

    manifest = {
        "topic_id": "ep_demo",
        "title": "引线简报 测试期",
        "show_name": "引线简报",
        "visual_theme": "reference_paper",
        "show_chapter_bar": True,
        "palette": {
            "paper_bg": "#a99fc0",
            "paper_grid": "#958aaf",
            "accent_color": "#7e79c9",
            "accent_glow_rgb": "174, 150, 228",
            "chapter_active_bg": "#393c70",
            "title_stroke_rgba": "rgba(104, 82, 156, 0.65)",
        },
        "duration": 12.0,
        "chapters": [
            {"chapter_id": "ep_t1", "label": "章节一测试", "title": "标题一"},
            {"chapter_id": "ep_t2", "label": "章节二测试", "title": "标题二"},
        ],
        "sentences": [
            {"i": 0, "chapter_id": "ep_t1", "shot_type": "host_center", "asset_key": "", "a": 0.0, "b": 2.0, "text": "欢迎收看本期引线简报。"},
            {
                "i": 1,
                "chapter_id": "ep_t1",
                "shot_type": "editorial_clipping",
                "asset_key": "c1",
                "a": 2.0,
                "b": 7.0,
                "text": "草案共9章47条，拟明确教师享有“对学生进行表扬、批评以及教育惩戒”的权利。",
            },
            {"i": 2, "chapter_id": "ep_t2", "shot_type": "editorial_clipping", "asset_key": "c1", "a": 7.0, "b": 10.0, "text": "第二章测试内容，简洁明快。"},
            {"i": 3, "chapter_id": "ep_t2", "shot_type": "host_center", "asset_key": "", "a": 10.0, "b": 12.0, "text": "我们下期再见。"},
        ],
        "images": {
            "c1": str(card_png),
            "__host_avatar__": str(avatar_png),
        },
        "transparent_cards": [],
    }
    (vid_dir / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")

    res = export_produce_fcpxml(episode_dir=vid_dir, reuse_cached_media=False)
    assert res["ok"] is True
    assert res["card_clip_count"] == 2
    assert res["avatar_clip_count"] == 3      # center -> side -> center
    assert res["chapter_bar_clip_count"] == 4 # neutral -> ep_t1 -> ep_t2 -> neutral
    assert res["broadcast_sub_count"] >= 5    # sentence 1 split into quote-safe <=24-char cues

    xml_text = Path(res["fcpxml_path"]).read_text(encoding="utf-8")
    assert "adjust-transform" not in xml_text
    assert "adjust-blend" not in xml_text

    root = ET.fromstring(xml_text)
    assets = list(root.findall("./resources/asset"))
    assert len(assets) > 0
    for asset in assets:
        if asset.get("hasVideo") == "1" and asset.get("hasAudio") == "0":
            assert asset.get("duration") == "0s", f"Still asset {asset.get('name')} must declare duration='0s'"

    # Verify lanes 1..4 all populated on spine video
    spine_vid = root.find("./library/event/project/sequence/spine/video")
    assert spine_vid is not None
    lanes = {el.get("lane") for el in spine_vid if el.get("lane") is not None}
    assert {"1", "2", "3", "4"}.issubset(lanes), f"Expected video lanes 1..4, got {lanes}"

    # Verify positioned card, avatar overlays, and chapter bar are 1920x1080 RGBA
    assets_dir = vid_dir / "otio" / "otio_assets"
    pos_cards = list((assets_dir / "positioned_cards").glob("*.png"))
    assert len(pos_cards) == 1
    with Image.open(pos_cards[0]) as im:
        assert im.size == (1920, 1080) and im.mode == "RGBA"
        # Card sits on left slot (x=96..1416), so right area (x=1670) must be transparent
        assert im.getpixel((1670, 492))[3] == 0

    for fname in ("avatar_center.png", "avatar_side.png"):
        with Image.open(assets_dir / fname) as im:
            assert im.size == (1920, 1080) and im.mode == "RGBA"

    for fname in ("bar_neutral.png", "bar_ep_t1.png", "bar_ep_t2.png"):
        with Image.open(assets_dir / "chapter_bars" / fname) as im:
            assert im.size == (1920, 1080) and im.mode == "RGBA"
            # Upper area is transparent, bottom bar is opaque
            assert im.getpixel((960, 200))[3] == 0
            assert im.getpixel((960, 1050))[3] == 255
