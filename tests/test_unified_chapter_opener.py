"""Tests for Unified Chapter Opener (dual-mode chapter title + news photo cards)."""

from __future__ import annotations

import re

from citeline.produce.evidence_shot import (
    EDITORIAL_CARD_RENDER_VERSION,
    _protect_numeric_units_html,
    build_chapter_title_card_html,
    build_photo_card_html,
)

_DUMMY_IMG = "data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=="


def test_editorial_card_render_version_bumped_for_unified_opener() -> None:
    assert EDITORIAL_CARD_RENDER_VERSION >= 11


def test_photo_card_with_chapter_opener_renders_pill_spine_and_separated_credit() -> None:
    doc = build_photo_card_html(
        _DUMMY_IMG,
        "新华社",
        "2026-12-31",
        fit_mode="cover",
        headline="美联储意外降息50个基点引发全球市场震荡",
        topic_label="宏观利率",
        chapter_index=1,
        chapter_total=8,
        accent_color="#393c70",
    )
    # Fixed top-left Chapter Index Pill with 01 / 08 and topic label
    assert 'class="chapter-index-pill"' in doc
    assert "01 / 08" in doc
    assert "宏观利率" in doc
    assert "top: 18px;" in doc
    assert "left: 18px;" in doc
    assert "background: #393c70;" in doc

    # Left brand accent bar matching title card spine
    assert "border-left: 6px solid #393c70;" in doc

    # Source credit separated in top-right pill, NOT inside chapter-index-pill or eyebrow
    assert 'class="photo-credit-top"' in doc
    assert "图源：新华社 · 2026-12-31" in doc
    pill_match = re.search(r'<div class="chapter-index-pill">(.*?)</div>', doc, re.S)
    assert pill_match is not None
    assert "图源" not in pill_match.group(1)
    assert "新华社" not in pill_match.group(1)

    # Numeric+unit protection in photo headline
    assert '<span class="nowrap">50个基点</span>' in doc
    assert ".nowrap {" in doc


def test_photo_card_backward_compat_when_chapter_index_zero() -> None:
    # Pure legacy photo card (no headline, no chapter index)
    legacy = build_photo_card_html(_DUMMY_IMG, "路透社", "2026-12-30", fit_mode="cover")
    assert 'class="chapter-index-pill"' not in legacy
    assert 'class="photo-credit"' in legacy
    assert "图源：路透社 · 2026-12-30" in legacy

    # Headline without chapter index keeps photo-tag eyebrow and separates credit to top-right
    with_headline = build_photo_card_html(
        _DUMMY_IMG,
        "财新网",
        "2026-12-30",
        fit_mode="cover",
        headline="新规落地后单笔罚款200万元",
        topic_label="监管动态",
        chapter_index=0,
        chapter_total=8,
    )
    assert '<div class="chapter-index-pill">' not in with_headline
    assert 'class="photo-tag"' in with_headline
    assert "监管动态" in with_headline
    assert 'class="photo-credit-top"' in with_headline
    assert '<span class="nowrap">200万元</span>' in with_headline


def test_chapter_title_card_uses_unified_pill_and_nowrap_units() -> None:
    doc = build_chapter_title_card_html(
        label="央行政策",
        title="降息50个基点后的资产再定价",
        chapter_num=3,
        total_chapters=8,
    )
    assert 'class="chapter-index-pill"' in doc
    assert "03 / 08" in doc
    assert "央行政策" in doc
    assert "#393c70" in doc
    assert '<span class="nowrap">50个基点</span>' in doc
    assert ".nowrap {" in doc


def test_protect_numeric_units_html_covers_common_chinese_units() -> None:
    samples = [
        ("降息50个基点", "50个基点"),
        ("增速上升1.4个百分点", "1.4个百分点"),
        ("补贴200万元", "200万元"),
        ("规模达到1万亿元", "1万亿元"),
        ("占比达47.0%", "47.0%"),
        ("覆盖1.8亿用户", "1.8亿用户"),
        ("新增60万个岗位", "60万个"),
        ("耗时40分钟", "40分钟"),
    ]
    for text, token in samples:
        out = _protect_numeric_units_html(text)
        assert f'<span class="nowrap">{token}</span>' in out, f"{token!r} not wrapped in {out!r}"
