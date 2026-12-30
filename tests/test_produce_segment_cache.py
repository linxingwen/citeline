"""Unit tests for chapter-level segment render hash cache & lossless ffmpeg concat."""

from __future__ import annotations

import json
import shutil
import wave
from pathlib import Path
from unittest.mock import MagicMock

import numpy as np
import pytest
from PIL import Image

from citeline.produce import renderer


def _write_png(path: Path, color: tuple[int, int, int]) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (64, 64), color).save(path, format="PNG")
    return path


def _write_wav(path: Path, duration_sec: float = 3.0, sample_rate: int = 24000) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    n_frames = int(round(duration_sec * sample_rate))
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(b"\x00\x00" * n_frames)
    return path


def _make_manifest(tmp_path: Path) -> tuple[dict, Path]:
    cards_dir = tmp_path / "evidence_cards"
    _write_png(cards_dir / "c1.png", (200, 40, 40))
    _write_png(cards_dir / "c2.png", (40, 160, 40))
    _write_png(cards_dir / "c3.png", (40, 80, 200))
    _write_png(cards_dir / "c4.png", (180, 120, 40))
    audio_p = _write_wav(tmp_path / "vo.wav", duration_sec=4.0)
    manifest = {
        "topic_id": "seg_test",
        "title": "分段缓存测试",
        "show_name": "引线简报",
        "visual_theme": "reference_paper",
        "show_chapter_bar": True,
        "palette": {"accent_color": "#e68a3e"},
        "duration": 4.0,
        "chapters": [
            {"chapter_id": "ch1", "label": "一"},
            {"chapter_id": "ch2", "label": "二"},
            {"chapter_id": "ch3", "label": "三"},
            {"chapter_id": "ch4", "label": "四"},
        ],
        "sentences": [
            {"i": 0, "text": "第一章第一句", "a": 0.0, "b": 1.0, "chapter_id": "ch1", "asset_key": "k1", "shot_type": "editorial_clipping"},
            {"i": 1, "text": "第二章第一句", "a": 1.0, "b": 2.0, "chapter_id": "ch2", "asset_key": "k2", "shot_type": "editorial_clipping"},
            {"i": 2, "text": "第三章第一句", "a": 2.0, "b": 3.0, "chapter_id": "ch3", "asset_key": "k3", "shot_type": "editorial_clipping"},
            {"i": 3, "text": "第四章第一句", "a": 3.0, "b": 4.0, "chapter_id": "ch4", "asset_key": "k4", "shot_type": "editorial_clipping"},
        ],
        "images": {
            "k1": "evidence_cards/c1.png",
            "k2": "evidence_cards/c2.png",
            "k3": "evidence_cards/c3.png",
            "k4": "evidence_cards/c4.png",
        },
    }
    return manifest, audio_p


def test_compute_chapter_render_segments_and_selective_hash(tmp_path: Path) -> None:
    manifest, _ = _make_manifest(tmp_path)
    frame_keys, _ = renderer.compute_frame_states(manifest, fps=10)
    segments = renderer.compute_chapter_render_segments(frame_keys, manifest["sentences"])
    assert len(segments) == 4
    assert [s["chapter_id"] for s in segments] == ["ch1", "ch2", "ch3", "ch4"]
    assert segments[0]["start_frame"] == 0
    assert segments[-1]["end_frame"] == len(frame_keys)
    for i in range(len(segments) - 1):
        assert segments[i]["end_frame"] == segments[i + 1]["start_frame"]

    h_before = [
        renderer.compute_chapter_segment_hash(manifest, frame_keys, s, fps=10, width=320, height=180, base_dir=tmp_path)
        for s in segments
    ]
    # Identical inputs -> identical hashes
    h_repeat = [
        renderer.compute_chapter_segment_hash(manifest, frame_keys, s, fps=10, width=320, height=180, base_dir=tmp_path)
        for s in segments
    ]
    assert h_before == h_repeat

    # Modify chapter 2's card image -> ch2 and its outgoing page-turn boundary in ch3 invalidate; ch1 & ch4 stay cached
    _write_png(tmp_path / "evidence_cards" / "c2.png", (255, 255, 0))
    h_after_card = [
        renderer.compute_chapter_segment_hash(manifest, frame_keys, s, fps=10, width=320, height=180, base_dir=tmp_path)
        for s in segments
    ]
    assert h_after_card[0] == h_before[0]
    assert h_after_card[1] != h_before[1]
    assert h_after_card[2] != h_before[2]  # boundary frame for ch2->ch3 page turn
    assert h_after_card[3] == h_before[3]

    # Modify last chapter's card -> only ch4 invalidates
    _write_png(tmp_path / "evidence_cards" / "c4.png", (255, 0, 255))
    h_after_last = [
        renderer.compute_chapter_segment_hash(manifest, frame_keys, s, fps=10, width=320, height=180, base_dir=tmp_path)
        for s in segments
    ]
    assert h_after_last[0] == h_after_card[0]
    assert h_after_last[1] == h_after_card[1]
    assert h_after_last[2] == h_after_card[2]
    assert h_after_last[3] != h_after_card[3]


def test_render_video_segment_cache_hit_and_partial_invalidation(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    if shutil.which("ffmpeg") is None:
        pytest.skip("ffmpeg not installed")

    manifest, audio_p = _make_manifest(tmp_path)
    out_mp4 = tmp_path / "episode.mp4"
    cache_dir = tmp_path / "seg_cache"

    # Mock Playwright to return tiny deterministic PNG bytes quickly (counts browser launches & rendered states)
    pw_calls = {"launches": 0, "states": []}

    class _FakePage:
        def set_content(self, html: str, wait_until: str = "load") -> None:
            pass

        def wait_for_function(self, expr: str, timeout: int = 15000) -> None:
            pass

        def evaluate(self, expr: str, args: list) -> None:
            pw_calls["states"].append(tuple(args))

        def screenshot(self, type: str = "png") -> bytes:
            import io

            idx = pw_calls["states"][-1][0] if pw_calls["states"] else 0
            color = [(200, 50, 50), (50, 200, 50), (50, 50, 200)][max(0, idx) % 3]
            buf = io.BytesIO()
            Image.new("RGB", (320, 180), color).save(buf, format="PNG")
            return buf.getvalue()

    class _FakeBrowser:
        def new_page(self, **kwargs):
            return _FakePage()

        def close(self) -> None:
            pass

    class _FakePW:
        def __enter__(self):
            pw_calls["launches"] += 1
            return self

        def __exit__(self, *args):
            return False

        @property
        def chromium(self):
            m = MagicMock()
            m.launch.return_value = _FakeBrowser()
            return m

    import playwright.sync_api as pw_mod

    monkeypatch.setattr(pw_mod, "sync_playwright", lambda: _FakePW())
    monkeypatch.setattr(renderer, "_detect_video_encoder", lambda: ["-c:v", "libx264", "-preset", "ultrafast", "-crf", "28"])

    # Run 1: cold cache -> 0 hits, 4 misses
    renderer.render_video(
        manifest,
        out_mp4,
        audio_p,
        fps=10,
        width=320,
        height=180,
        segment_cache_dir=cache_dir,
    )
    assert out_mp4.is_file() and out_mp4.stat().st_size > 0
    stats1 = json.loads((cache_dir / "last_render_stats.json").read_text(encoding="utf-8"))
    assert stats1["segments_total"] == 4
    assert stats1["cache_hits"] == 0
    assert stats1["cache_misses"] == 4
    assert pw_calls["launches"] == 1

    # Run 2: warm cache (no changes) -> 4 hits, 0 misses, Playwright NOT launched!
    pw_calls["launches"] = 0
    pw_calls["states"].clear()
    renderer.render_video(
        manifest,
        out_mp4,
        audio_p,
        fps=10,
        width=320,
        height=180,
        segment_cache_dir=cache_dir,
    )
    stats2 = json.loads((cache_dir / "last_render_stats.json").read_text(encoding="utf-8"))
    assert stats2["cache_hits"] == 4
    assert stats2["cache_misses"] == 0
    assert pw_calls["launches"] == 0
    assert out_mp4.is_file() and out_mp4.stat().st_size > 0

    # Run 3: edit single card in chapter 2 -> ch1 & ch4 hit cache, ch2 & ch2->ch3 boundary miss
    _write_png(tmp_path / "evidence_cards" / "c2.png", (255, 255, 0))
    pw_calls["launches"] = 0
    pw_calls["states"].clear()
    renderer.render_video(
        manifest,
        out_mp4,
        audio_p,
        fps=10,
        width=320,
        height=180,
        segment_cache_dir=cache_dir,
    )
    stats3 = json.loads((cache_dir / "last_render_stats.json").read_text(encoding="utf-8"))
    assert stats3["cache_hits"] == 2
    assert stats3["cache_misses"] == 2
    assert pw_calls["launches"] == 1
    assert out_mp4.is_file() and out_mp4.stat().st_size > 0

    # Run 4: edit single card in last chapter (ch4) -> 3 hits, 1 miss!
    _write_png(tmp_path / "evidence_cards" / "c4.png", (255, 0, 255))
    pw_calls["launches"] = 0
    pw_calls["states"].clear()
    renderer.render_video(
        manifest,
        out_mp4,
        audio_p,
        fps=10,
        width=320,
        height=180,
        segment_cache_dir=cache_dir,
    )
    stats4 = json.loads((cache_dir / "last_render_stats.json").read_text(encoding="utf-8"))
    assert stats4["cache_hits"] == 3
    assert stats4["cache_misses"] == 1
    assert pw_calls["launches"] == 1
    assert out_mp4.is_file() and out_mp4.stat().st_size > 0
