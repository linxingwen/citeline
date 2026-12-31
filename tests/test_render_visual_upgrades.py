"""Regression tests for same-paragraph card stability, zero-copy ROI ring restore, and chapter title cards."""

from __future__ import annotations

import inspect

import numpy as np

from citeline.produce.evidence_shot import build_chapter_title_card_html
from citeline.produce.renderer import (
    _avatar_circle_geometry,
    _build_render_transitions,
    _draw_avatar_audio_ring,
    _get_avatar_ring_geom,
    _is_same_article_text_card_transition,
    render_video,
)


def _frames_for_sentences(counts: list[int]) -> list[tuple[int, bool]]:
    keys: list[tuple[int, bool]] = []
    for idx, n in enumerate(counts):
        keys.extend([(idx, True)] * n)
    return keys


def test_same_article_text_card_skips_crossfade() -> None:
    sentences = [
        {
            "chapter_id": "ch1",
            "evidence_item_id": "item_aaa",
            "asset_key": "clean_item_aaa",
            "shot_type": "context_clean",
        },
        {
            "chapter_id": "ch1",
            "evidence_item_id": "item_aaa",
            "asset_key": "item_aaa_1111111111",
            "shot_type": "editorial_clipping",
        },
        {
            "chapter_id": "ch1",
            "evidence_item_id": "item_aaa",
            "asset_key": "item_aaa_2222222222",
            "shot_type": "editorial_clipping",
        },
    ]
    frame_keys = _frames_for_sentences([10, 10, 10])
    transitions = _build_render_transitions(
        frame_keys,
        sentences,
        page_turn_frames=12,
        crossfade_frames=5,
    )
    assert transitions == {}


def test_crossfade_and_page_turn_still_trigger_when_appropriate() -> None:
    sentences = [
        # 0 -> 1: different evidence_item_id, same chapter -> crossfade
        {"chapter_id": "ch1", "evidence_item_id": "item_a", "asset_key": "item_a_1", "shot_type": "editorial_clipping"},
        {"chapter_id": "ch1", "evidence_item_id": "item_b", "asset_key": "item_b_1", "shot_type": "editorial_clipping"},
        # 1 -> 2: same evidence_item_id, switch to vcard_ -> crossfade
        {"chapter_id": "ch1", "evidence_item_id": "item_b", "asset_key": "vcard_chart1", "shot_type": "editorial_clipping"},
        # 2 -> 3: same evidence_item_id, switch to news_photo -> crossfade
        {"chapter_id": "ch1", "evidence_item_id": "item_b", "asset_key": "photo_item_b", "shot_type": "news_photo"},
        # 3 -> 4: same evidence_item_id, switch to host_center -> crossfade
        {"chapter_id": "ch1", "evidence_item_id": "item_b", "asset_key": "", "shot_type": "host_center"},
        # 4 -> 5: different chapter -> page_turn
        {"chapter_id": "ch2", "evidence_item_id": "item_b", "asset_key": "item_b_2", "shot_type": "editorial_clipping"},
        # 5 -> 6: empty evidence_item_id, same chapter -> crossfade
        {"chapter_id": "ch2", "evidence_item_id": "", "asset_key": "x_1", "shot_type": "editorial_clipping"},
        {"chapter_id": "ch2", "evidence_item_id": "", "asset_key": "x_2", "shot_type": "editorial_clipping"},
    ]
    frame_keys = _frames_for_sentences([10] * len(sentences))
    transitions = _build_render_transitions(
        frame_keys,
        sentences,
        page_turn_frames=12,
        crossfade_frames=5,
    )
    assert transitions[10][0] == "crossfade"
    assert transitions[20][0] == "crossfade"
    assert transitions[30][0] == "crossfade"
    assert transitions[40][0] == "crossfade"
    assert transitions[50][0] == "page_turn"
    assert transitions[70][0] == "crossfade"

    # Also verify predicate directly
    assert _is_same_article_text_card_transition(
        {"chapter_id": "ch1", "evidence_item_id": "abc", "asset_key": "abc_1", "shot_type": "editorial_clipping"},
        {"chapter_id": "ch1", "evidence_item_id": "abc", "asset_key": "clean_abc", "shot_type": "context_clean"},
    ) is True
    assert _is_same_article_text_card_transition(
        {"chapter_id": "ch1", "evidence_item_id": "abc", "asset_key": "abc_1", "shot_type": "editorial_clipping"},
        {"chapter_id": "ch1", "evidence_item_id": "abc", "asset_key": "photo_abc", "shot_type": "context_clean"},
    ) is False


def test_zero_copy_roi_restore_preserves_base_frame_exactly() -> None:
    for theme in ("reference_paper", "deep_dive_night"):
        base = np.full((1080, 1920, 3), 90, dtype=np.uint8)
        base[1012:1016, :] = np.array([43, 48, 58], dtype=np.uint8)
        expected = base.copy()
        cx, cy, r = _avatar_circle_geometry(theme, centered=False, width=1920, height=1080)
        geom = _get_avatar_ring_geom(cx, cy, r, 36, base.shape[0], base.shape[1])
        assert geom is not None
        x0, x1, y0, y1 = geom["x0"], geom["x1"], geom["y0"], geom["y1"]

        patch = base[y0:y1, x0:x1].copy()
        assert patch.nbytes < base.nbytes // 10

        _draw_avatar_audio_ring(base, cx=cx, cy=cy, r=r, level=0.9, accent_rgb=(174, 150, 228), phase=0.4)
        assert not np.array_equal(base[y0:y1, x0:x1], patch)

        # Simulate progress bar overwrite inside deep_dive_night ROI
        base[1012:1016, :1900] = np.array([230, 138, 62], dtype=np.uint8)
        base[1012:1016, :1900] = np.array([43, 48, 58], dtype=np.uint8)
        base[y0:y1, x0:x1] = patch
        assert np.array_equal(base, expected)

    # Guardrail: render_video uses local ROI backup & restore instead of unconditional arr.copy()
    src = inspect.getsource(render_video)
    assert "roi_backup" in src
    assert "arr[ry0:ry1, rx0:rx1].copy()" in src
    assert "arr[ry0:ry1, rx0:rx1] = patch" in src


def test_build_chapter_title_card_html_layout_escaping_and_palette() -> None:
    card = build_chapter_title_card_html(
        label="深度<追踪>",
        title="财政部发布 & 解读新规",
        chapter_num=2,
        total_chapters=5,
        palette={
            "paper_bg": "#f4efe6",
            "paper_grid": "#dfd6c7",
            "accent_color": "#c2410c",
            "chapter_active_bg": "#1e293b",
        },
    )
    assert "width: 1320px;" in card
    assert "height: 660px;" in card
    assert "02 / 05" in card
    assert "深度&lt;追踪&gt;" in card
    assert "财政部发布 &amp; 解读新规" in card
    assert "#fcfbf8" in card
    assert "#1e293b" in card
    assert "#c2410c" in card
    assert "#1e293b" in card
    assert card.count('class="ch-seg active"') == 1
    assert card.count('class="ch-seg"') == 4

    # Long title shrinks font size & out-of-range indices clamp cleanly
    long_card = build_chapter_title_card_html(
        label="快讯",
        title="这是一段非常长的章节标题用来验证字号会自动缩放从而避免在卡片画布内产生溢出或截断风险的回归测试",
        chapter_num=9,
        total_chapters=3,
    )
    assert "03 / 03" in long_card
    assert "font-size: 34px;" in long_card
