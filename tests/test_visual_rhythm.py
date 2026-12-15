"""Unit tests for clean contextual cards and minimum shot dwell time stabilization."""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

from citeline.produce.evidence_shot import (
    EvidenceCardAsset,
    _isolate_crop_group_script,
    build_clean_card_html,
    capture_evidence_cards,
    make_asset_key,
    make_clean_card_key,
    make_photo_asset_key,
)
from citeline.produce.renderer import (
    _stabilize_shot_dwell_times,
    build_player_html,
    build_render_manifest,
)
from citeline.schema.models import (
    ActorLevel,
    Channel,
    CitationSpan,
    FactClaim,
    InvestigationBrief,
    InvestigationDepth,
    UnifiedItem,
)
from citeline.storage.archive import ArchiveStore


def _make_item(
    *,
    url: str = "https://example.com/news/clean-1",
    title: str | None = "某地发布最新产业扶持细则",
    raw_text: str = "2026年12月5日，当地发改委正式印发实施方案，明确全年安排专项资金12亿元用于制造业技改升级。",
    source_name: str = "澎湃新闻",
) -> UnifiedItem:
    return UnifiedItem.create(
        channel=Channel.NEWS_APP,
        actor_level=ActorLevel.COMMERCIAL_MEDIA,
        source_name=source_name,
        published_at=datetime(2026, 12, 5, tzinfo=timezone.utc),
        collected_at=datetime(2026, 12, 6, tzinfo=timezone.utc),
        url=url,
        title=title,
        raw_text=raw_text,
    )


def test_make_clean_card_key_and_build_clean_card_html() -> None:
    item = _make_item()
    key = make_clean_card_key(item.item_id)
    assert key == f"clean_{item.item_id[:10]}"

    card_html = build_clean_card_html(item)
    assert "某地发布最新产业扶持细则" in card_html
    assert "专项资金12亿元" in card_html
    assert "信源：澎湃新闻 · 2026-12-05" in card_html
    # Strictly no red underline or highlight markup
    assert "<mark" not in card_html
    assert "#e11d48" not in card_html
    assert "border-bottom" not in card_html


def test_isolate_crop_group_script_suppresses_embedded_charts_for_text_blocks() -> None:
    quote_js = _isolate_crop_group_script(["quote"])
    assert '[data-citeline-keep="quote"] figure' in quote_js
    assert '[data-citeline-keep="quote"] [class*="chart"]' in quote_js
    assert "display: none !important;" in quote_js

    clean_js = _isolate_crop_group_script(["header", "clean"])
    assert '[data-citeline-keep="clean"] figure' in clean_js
    assert '[data-citeline-keep="clean"] img' in clean_js


def test_capture_evidence_cards_generates_clean_card_without_playwright(tmp_path: Path) -> None:
    store = ArchiveStore(tmp_path / "archive")
    item = _make_item()
    store.save(item)
    quote = "明确全年安排专项资金12亿元用于制造业技改升级"
    brief = InvestigationBrief(
        topic_id="t_clean",
        title="产业扶持政策观察",
        claims=[
            FactClaim(
                claim_id="C1",
                statement="当地明确全年安排专项资金12亿元。",
                depth_level=InvestigationDepth.L1_TIMELINE,
                citations=[
                    CitationSpan(
                        item_id=item.item_id,
                        quote=quote,
                        char_start=item.raw_text.index(quote),
                        char_end=item.raw_text.index(quote) + len(quote),
                    )
                ],
            )
        ],
    )

    out_dir = tmp_path / "cards"
    assets = capture_evidence_cards(brief, store, out_dir, use_playwright=False)
    q_key = make_asset_key(item.item_id, quote)
    c_key = make_clean_card_key(item.item_id)

    assert q_key in assets
    assert c_key in assets
    assert Path(assets[c_key].image_path).is_file()
    assert assets[c_key].item_id == item.item_id
    assert assets[c_key].quote == ""


def test_build_render_manifest_resolves_context_clean_to_clean_card_and_photo_fallback(tmp_path: Path) -> None:
    item_id_1 = "abcdef1234567890abcd"
    item_id_2 = "9876543210fedcba9876"

    red_key = make_asset_key(item_id_1, "红线原文引语")
    clean_key_1 = make_clean_card_key(item_id_1)
    photo_key_2 = make_photo_asset_key(item_id_2)

    png_bytes = b"\x89PNG\r\n\x1a\n" + b"\x00" * 32
    assets: dict[str, EvidenceCardAsset] = {}
    for k, iid in ((red_key, item_id_1), (clean_key_1, item_id_1), (photo_key_2, item_id_2)):
        p = tmp_path / f"{k}.png"
        p.write_bytes(png_bytes)
        assets[k] = EvidenceCardAsset(
            asset_key=k,
            item_id=iid,
            source_name="澎湃新闻",
            source_url="https://example.com",
            depth_level="L1_timeline",
            quote="",
            image_path=str(p),
        )

    chapter = SimpleNamespace(
        chapter_id="ch1",
        label="产业观察",
        model_dump=lambda: {"chapter_id": "ch1", "label": "产业观察"},
    )
    script = SimpleNamespace(
        topic_id="ep_clean",
        title="测试期",
        chapters=[chapter],
        lines=[
            SimpleNamespace(
                line_id=0,
                chapter_id="ch1",
                claim_id="C1",
                display_text="这是一句需要红线核验的核心数据句。",
                spoken_text="这是一句需要红线核验的核心数据句。",
                evidence_item_id=item_id_1,
                highlight_quote="红线原文引语",
                shot_type="editorial_clipping",
                depth_level="L1_timeline",
                actor="",
                event_time="",
                source_name="澎湃新闻",
                tts_group=None,
                visual_card_id=None,
            ),
            SimpleNamespace(
                line_id=1,
                chapter_id="ch1",
                claim_id="",
                display_text="这是一句没有红线的背景过渡句。",
                spoken_text="这是一句没有红线的背景过渡句。",
                evidence_item_id=item_id_1,
                highlight_quote=None,
                shot_type="context_clean",
                depth_level="L1_timeline",
                actor="",
                event_time="",
                source_name="澎湃新闻",
                tts_group=None,
                visual_card_id=None,
            ),
            SimpleNamespace(
                line_id=2,
                chapter_id="ch1",
                claim_id="",
                display_text="另一条报道仅有实景图时的洁净回退。",
                spoken_text="另一条报道仅有实景图时的洁净回退。",
                evidence_item_id=item_id_2,
                highlight_quote=None,
                shot_type="context_clean",
                depth_level="L1_timeline",
                actor="",
                event_time="",
                source_name="澎湃新闻",
                tts_group=None,
                visual_card_id=None,
            ),
        ],
    )
    timeline = {
        "duration": 18.0,
        "sentences": [
            {"i": 0, "text": "句0", "a": 0.0, "b": 6.0},
            {"i": 1, "text": "句1", "a": 6.0, "b": 12.0},
            {"i": 2, "text": "句2", "a": 12.0, "b": 18.0},
        ],
    }

    manifest = build_render_manifest(script, timeline, assets, embed_base64=False)
    sents = manifest["sentences"]
    assert sents[0]["asset_key"] == red_key
    assert sents[1]["asset_key"] == clean_key_1
    assert sents[1]["shot_type"] == "context_clean"
    assert sents[2]["asset_key"] == photo_key_2
    assert sents[2]["shot_type"] == "context_clean"

    # Canvas player treats only host_center as centered host; context_clean uses standard card frame
    player_html = build_player_html(manifest)
    assert 'active.shot_type === "host_center"' in player_html


def test_stabilize_shot_dwell_times_merges_short_cuts_and_preserves_anchors() -> None:
    sentences = [
        {"i": 0, "chapter_id": "ch1", "claim_id": "", "asset_key": "clean_a", "shot_type": "host_center", "a": 0.0, "b": 2.0, "source_name": "S1"},
        {"i": 1, "chapter_id": "ch1", "claim_id": "", "asset_key": "photo_a", "shot_type": "news_photo", "a": 2.0, "b": 5.2, "source_name": "S1"},
        {"i": 2, "chapter_id": "ch1", "claim_id": "C1", "asset_key": "card_a1", "shot_type": "editorial_clipping", "a": 5.2, "b": 10.2, "source_name": "S1"},
        {"i": 3, "chapter_id": "ch1", "claim_id": "C1", "asset_key": "card_a2", "shot_type": "editorial_clipping", "a": 10.2, "b": 12.3, "source_name": "S2"},
        {"i": 4, "chapter_id": "ch1", "claim_id": "C2", "asset_key": "clean_a", "shot_type": "context_clean", "a": 12.3, "b": 14.5, "source_name": "S1"},
        {"i": 5, "chapter_id": "ch1", "claim_id": "C3", "asset_key": "card_a3", "shot_type": "editorial_clipping", "a": 14.5, "b": 20.0, "source_name": "S3"},
        {"i": 6, "chapter_id": "ch2", "claim_id": "C1", "asset_key": "clean_b1", "shot_type": "context_clean", "a": 20.0, "b": 22.0, "source_name": "B1"},
        {"i": 7, "chapter_id": "ch2", "claim_id": "C1", "asset_key": "clean_b2", "shot_type": "context_clean", "a": 22.0, "b": 27.5, "source_name": "B2"},
        {"i": 8, "chapter_id": "ch2", "claim_id": "", "asset_key": "clean_b", "shot_type": "host_center", "a": 27.5, "b": 30.0, "source_name": "B2"},
    ]

    result = _stabilize_shot_dwell_times(sentences, min_dwell_sec=4.5)

    assert result[0]["shot_type"] == "host_center"
    assert result[8]["shot_type"] == "host_center"
    assert result[1]["shot_type"] == "news_photo"
    assert result[1]["asset_key"] == "photo_a"

    # Same-claim short cut merged into card_a1
    assert result[2]["asset_key"] == "card_a1"
    assert result[3]["asset_key"] == "card_a1"
    # Different-claim clean run NEVER absorbed into unrelated redline card_a1 or card_a3
    assert result[4]["asset_key"] == "clean_a"
    assert result[5]["asset_key"] == "card_a3"

    # Chapter 2 short clean run merged forward into clean_b2 (never into ch1)
    assert result[6]["chapter_id"] == "ch2"
    assert result[6]["asset_key"] == "clean_b2"
    assert result[7]["asset_key"] == "clean_b2"


def test_missing_news_photo_falls_back_to_clean_card_never_redline(tmp_path: Path) -> None:
    item_id = "6a89da2c901234567890"
    red_key = make_asset_key(item_id, "无关的红线引语")
    clean_key = make_clean_card_key(item_id)
    png_bytes = b"\x89PNG\r\n\x1a\n" + b"\x00" * 32
    assets: dict[str, EvidenceCardAsset] = {}
    for k in (red_key, clean_key):
        p = tmp_path / f"{k}.png"
        p.write_bytes(png_bytes)
        assets[k] = EvidenceCardAsset(
            asset_key=k,
            item_id=item_id,
            source_name="界面新闻",
            source_url="https://example.com",
            depth_level="L1_timeline",
            quote="",
            image_path=str(p),
        )

    chapter = SimpleNamespace(chapter_id="ch1", label="调查", model_dump=lambda: {"chapter_id": "ch1", "label": "调查"})
    script = SimpleNamespace(
        topic_id="ep_photo_guard",
        title="测试",
        chapters=[chapter],
        lines=[
            SimpleNamespace(
                line_id=0,
                chapter_id="ch1",
                claim_id="C2",
                display_text="单个对象全年累计服务不少于48小时",
                spoken_text="单个对象全年累计服务不少于48小时",
                evidence_item_id=item_id,
                highlight_quote="无关的红线引语",
                shot_type="news_photo",
                depth_level="L1_timeline",
                actor="",
                event_time="",
                source_name="界面新闻",
                tts_group=0,
                visual_card_id=None,
            )
        ],
    )
    timeline = {"duration": 5.0, "sentences": [{"i": 0, "text": "单个对象全年累计服务不少于48小时", "a": 0.0, "b": 5.0}]}
    manifest = build_render_manifest(script, timeline, assets, embed_base64=False)
    assert manifest["sentences"][0]["asset_key"] == clean_key
    assert manifest["sentences"][0]["shot_type"] == "context_clean"


def test_split_subtitle_clauses_avoids_mid_word_and_dangling_comma() -> None:
    from citeline.produce.scriptwriter import _split_subtitle_clauses

    parts = _split_subtitle_clauses("协会会长伍柳英12月9日向界面新闻否认存在时长造假和服务摆拍。")
    assert all(not p.endswith("存") for p in parts)
    assert any("存在" in p for p in parts)

    parts2 = _split_subtitle_clauses("对于处罚，我们都认，”")
    assert all(not p.endswith("，”") for p in parts2)

    parts3 = _split_subtitle_clauses("公报汇总了1997至2023年全国80份公开裁判文书并公布了统计结果。")
    assert any("1997至2023年" in p for p in parts3)
    assert all(not p.endswith(("。", "，", "、", "；", "：")) for p in parts3)
