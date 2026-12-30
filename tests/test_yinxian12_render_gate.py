"""Regression tests for yinxian12 render/subtitle/cover/visual-audit gates."""

from __future__ import annotations

import base64
import io
import re
from pathlib import Path
from types import SimpleNamespace

from PIL import Image, ImageDraw

from citeline.produce.cover import COVER_BG_SAFE_INSET_PCT, build_cover_html
from citeline.produce.evidence_shot import EvidenceCardAsset, make_asset_key, make_clean_card_key
from citeline.produce.renderer import (
    _expand_long_subtitle_manifest,
    _plain_subtitle_len,
    _split_subtitle_text_safely,
    _stabilize_shot_dwell_times,
    audit_rendered_manifest,
    build_player_html,
    build_render_manifest,
    inspect_visual_card_blank_body,
)


def _make_vcard_png(path: Path | None, *, populate_body: bool) -> bytes:
    """Create a synthetic 1320x660 vcard PNG with header/footer and optional central body content."""
    im = Image.new("RGB", (1320, 660), (247, 244, 238))
    draw = ImageDraw.Draw(im)
    # Header bar (top 18%)
    draw.rectangle([48, 32, 1272, 118], fill=(32, 36, 48))
    # Footer attribution bar (bottom 14%)
    draw.rectangle([48, 575, 1272, 628], fill=(224, 218, 206))
    if populate_body:
        # Horizontal bars + value blocks inside central ROI (y=24%..78%, x=10%..90%)
        for idx, bar_w in enumerate((620, 480, 340, 220)):
            y0 = 190 + idx * 78
            draw.rectangle([180, y0, 180 + bar_w, y0 + 44], fill=(124, 29, 36))
    buf = io.BytesIO()
    im.save(buf, format="PNG")
    data = buf.getvalue()
    if path is not None:
        path.write_bytes(data)
    return data


def _make_png(path: Path, *, transparent: bool = False) -> None:
    if transparent:
        im = Image.new("RGBA", (320, 180), (0, 0, 0, 0))
        draw = ImageDraw.Draw(im)
        draw.rectangle([20, 20, 300, 160], fill=(255, 255, 255, 224))
    else:
        im = Image.new("RGB", (320, 180), (248, 246, 240))
    im.save(path, format="PNG")


# ---------------------------------------------------------------------------
# 1. P0 visual_audit blank data card pixel detection
# ---------------------------------------------------------------------------


def test_visual_audit_detects_blank_vcard_body_and_blocks_passed(tmp_path: Path) -> None:
    blank_png = tmp_path / "vcard_blank_tbl.png"
    good_png = tmp_path / "vcard_good_bar.png"
    _make_vcard_png(blank_png, populate_body=False)
    _make_vcard_png(good_png, populate_body=True)

    blank_reason = inspect_visual_card_blank_body(blank_png)
    assert blank_reason is not None and "blank_data_card_body" in blank_reason
    assert inspect_visual_card_blank_body(good_png) is None

    # Audit via assets dict -> blank vcard blocks passed=False
    assets_bad = {
        "vcard_blank_tbl": EvidenceCardAsset(
            asset_key="vcard_blank_tbl",
            item_id="vcard_blank_tbl",
            source_name="国家统计局",
            source_url="",
            depth_level="L1_timeline",
            quote="",
            image_path=str(blank_png),
        )
    }
    manifest_bad = {
        "sentences": [
            {
                "i": 0,
                "chapter_id": "ch1",
                "asset_key": "vcard_blank_tbl",
                "shot_type": "editorial_clipping",
                "a": 0.0,
                "b": 5.0,
                "text": "对比表格测试。",
            }
        ],
        "images": {},
    }
    audit_bad = audit_rendered_manifest(manifest_bad, assets=assets_bad)
    assert audit_bad["passed"] is False
    assert any(
        w.get("asset_key") == "vcard_blank_tbl" and w.get("source") == "pixel_body_audit"
        for w in audit_bad["empty_card_warnings"]
    )

    # Audit via base64 data URI in manifest["images"] (rerender path without assets object)
    b64_blank = base64.b64encode(blank_png.read_bytes()).decode("ascii")
    manifest_b64 = {
        "sentences": manifest_bad["sentences"],
        "images": {"vcard_blank_tbl": f"data:image/png;base64,{b64_blank}"},
    }
    audit_b64 = audit_rendered_manifest(manifest_b64)
    assert audit_b64["passed"] is False
    assert any(w.get("asset_key") == "vcard_blank_tbl" for w in audit_b64["empty_card_warnings"])

    # Populated vcard passes cleanly
    assets_ok = {
        "vcard_good_bar": EvidenceCardAsset(
            asset_key="vcard_good_bar",
            item_id="vcard_good_bar",
            source_name="国家统计局",
            source_url="",
            depth_level="L1_timeline",
            quote="",
            image_path=str(good_png),
        )
    }
    manifest_ok = {
        "sentences": [
            {
                "i": 0,
                "chapter_id": "ch1",
                "asset_key": "vcard_good_bar",
                "shot_type": "editorial_clipping",
                "a": 0.0,
                "b": 5.0,
                "text": "柱状图测试。",
            }
        ],
        "images": {},
    }
    audit_ok = audit_rendered_manifest(manifest_ok, assets=assets_ok)
    assert audit_ok["passed"] is True
    assert audit_ok["empty_card_warnings"] == []


# ---------------------------------------------------------------------------
# 2. P1 build_chapter_title_card_html fallback & first-text-card masthead guard
# ---------------------------------------------------------------------------


def test_photoless_news_photo_uses_chapter_title_card_html(tmp_path: Path) -> None:
    item_id = "ch1_item_1234567890"
    clean_key = make_clean_card_key(item_id)
    clean_png = tmp_path / f"{clean_key}.png"
    _make_png(clean_png, transparent=False)

    assets = {
        clean_key: EvidenceCardAsset(
            asset_key=clean_key,
            item_id=item_id,
            source_name="新华社",
            source_url="https://example.com/1",
            depth_level="L1_timeline",
            quote="正文导语内容充足，超过一百字用于测试完整报头卡。",
            image_path=str(clean_png),
        )
    }
    ch1 = SimpleNamespace(
        chapter_id="ep_t1",
        label="育儿补贴落地",
        title="育儿补贴制度落地全国",
        model_dump=lambda: {"chapter_id": "ep_t1", "label": "育儿补贴落地", "title": "育儿补贴制度落地全国"},
    )
    script = SimpleNamespace(
        topic_id="ep_title_fb",
        title="测试期",
        chapters=[ch1],
        lines=[
            SimpleNamespace(
                line_id=0,
                chapter_id="ep_t1",
                claim_id=None,
                display_text="先看第一条，育儿补贴制度在全国落地。",
                spoken_text="先看第一条，育儿补贴制度在全国落地。",
                evidence_item_id=item_id,
                highlight_quote="",
                shot_type="news_photo",
                depth_level="L1_timeline",
                actor="",
                event_time="",
                source_name="新华社",
                tts_group=0,
                visual_card_id=None,
            ),
            SimpleNamespace(
                line_id=1,
                chapter_id="ep_t1",
                claim_id="C1",
                display_text="政策明确按年发放基础补贴。",
                spoken_text="政策明确按年发放基础补贴。",
                evidence_item_id=item_id,
                highlight_quote="",
                shot_type="context_clean",
                depth_level="L1_timeline",
                actor="",
                event_time="",
                source_name="新华社",
                tts_group=1,
                visual_card_id=None,
            ),
        ],
    )
    timeline = {
        "duration": 10.0,
        "sentences": [
            {"i": 0, "a": 0.0, "b": 4.8, "text": "先看第一条，育儿补贴制度在全国落地。"},
            {"i": 1, "a": 4.8, "b": 10.0, "text": "政策明确按年发放基础补贴。"},
        ],
    }

    manifest = build_render_manifest(
        script,
        timeline,
        assets,
        embed_base64=False,
        base_dir=tmp_path,
    )
    s0, s1 = manifest["sentences"][0], manifest["sentences"][1]
    assert s0["asset_key"] == "ch_title_ep_t1"
    assert s0["shot_type"] == "news_photo"
    assert "ch_title_ep_t1" in manifest["chapter_title_cards"]
    assert "育儿补贴制度落地全国" in manifest["chapter_title_cards"]["ch_title_ep_t1"]
    assert "ch_title_ep_t1" in manifest["images"]
    assert s1["asset_key"] == clean_key
    assert s1["shot_type"] == "context_clean"

    audit = audit_rendered_manifest(manifest, script=script, assets=assets, raise_on_critical=True)
    assert audit["passed"] is True
    assert audit["cross_chapter_violations"] == []


def test_chapter_first_text_card_never_downgrades_to_continuation(tmp_path: Path) -> None:
    item_id = "ch5_item_9876543210"
    clean_lead_key = make_clean_card_key(item_id)
    cont_red_key = make_asset_key(item_id, "续卡引语")

    lead_png = tmp_path / f"{clean_lead_key}.png"
    cont_png = tmp_path / f"{cont_red_key}.png"
    _make_png(lead_png, transparent=False)
    _make_png(cont_png, transparent=True)

    assets = {
        clean_lead_key: EvidenceCardAsset(
            asset_key=clean_lead_key,
            item_id=item_id,
            source_name="新京报",
            source_url="https://example.com/5",
            depth_level="L1_timeline",
            quote="第五章完整报头主卡正文内容。",
            image_path=str(lead_png),
            is_transparent=False,
        ),
        cont_red_key: EvidenceCardAsset(
            asset_key=cont_red_key,
            item_id=item_id,
            source_name="新京报",
            source_url="https://example.com/5",
            depth_level="L1_timeline",
            quote="续卡引语",
            image_path=str(cont_png),
            is_transparent=True,
        ),
    }
    ch5 = SimpleNamespace(
        chapter_id="ep_t5",
        label="教师法修订",
        title="教师法修订草案公开征求意见",
        model_dump=lambda: {"chapter_id": "ep_t5", "label": "教师法修订", "title": "教师法修订草案公开征求意见"},
    )
    script = SimpleNamespace(
        topic_id="ep_ch5_guard",
        title="测试期",
        chapters=[ch5],
        lines=[
            SimpleNamespace(
                line_id=0,
                chapter_id="ep_t5",
                claim_id="C5",
                display_text="第五章首句直接绑定了透明续卡。",
                spoken_text="第五章首句直接绑定了透明续卡。",
                evidence_item_id=item_id,
                highlight_quote="续卡引语",
                shot_type="editorial_clipping",
                depth_level="L1_timeline",
                actor="",
                event_time="",
                source_name="新京报",
                tts_group=0,
                visual_card_id=None,
            ),
            SimpleNamespace(
                line_id=1,
                chapter_id="ep_t5",
                claim_id="C5",
                display_text="第二句可以正常切到透明续卡。",
                spoken_text="第二句可以正常切到透明续卡。",
                evidence_item_id=item_id,
                highlight_quote="续卡引语",
                shot_type="editorial_clipping",
                depth_level="L1_timeline",
                actor="",
                event_time="",
                source_name="新京报",
                tts_group=1,
                visual_card_id=None,
            ),
        ],
    )
    timeline = {
        "duration": 12.0,
        "sentences": [
            {"i": 0, "a": 0.0, "b": 6.0, "text": "第五章首句直接绑定了透明续卡。"},
            {"i": 1, "a": 6.0, "b": 12.0, "text": "第二句可以正常切到透明续卡。"},
        ],
    }

    manifest = build_render_manifest(script, timeline, assets, embed_base64=False)
    # First text card of chapter 5 MUST be upgraded to full-masthead non-transparent lead card
    assert manifest["sentences"][0]["asset_key"] == clean_lead_key
    assert manifest["sentences"][0]["asset_key"] not in set(manifest["transparent_cards"])
    # Second sentence may still show the transparent continuation card
    assert manifest["sentences"][1]["asset_key"] == cont_red_key

    # Dwell stabilizer must also refuse absorbing a short first text card into a transparent continuation card
    short_first = [
        {"i": 0, "chapter_id": "ep_t5", "claim_id": "C5", "asset_key": clean_lead_key, "shot_type": "context_clean", "a": 0.0, "b": 3.0},
        {"i": 1, "chapter_id": "ep_t5", "claim_id": "C5", "asset_key": cont_red_key, "shot_type": "editorial_clipping", "a": 3.0, "b": 9.0},
    ]
    stabilized = _stabilize_shot_dwell_times(
        short_first,
        min_dwell_sec=4.5,
        available_assets={clean_lead_key, cont_red_key},
        transparent_cards={cont_red_key},
    )
    assert stabilized[0]["asset_key"] == clean_lead_key


# ---------------------------------------------------------------------------
# 3. P1 Quote-safe & mobile-friendly (<=24 chars) subtitle splitting
# ---------------------------------------------------------------------------


def _has_unclosed_quotes(chunk: str) -> bool:
    for op, cl in (("“", "”"), ("「", "」"), ("《", "》"), ("『", "』")):
        if chunk.count(op) != chunk.count(cl):
            return True
    return False


def test_subtitle_splitting_never_breaks_unclosed_quotes_and_respects_24_chars() -> None:
    # Exact yinxian12 02:57 regression sentence
    s_quote = "草案共9章47条，拟明确教师享有“对学生进行表扬、批评以及教育惩戒”的权利。"
    parts = _split_subtitle_text_safely(s_quote, max_plain_chars=24)
    assert len(parts) >= 2
    assert all(not _has_unclosed_quotes(p) for p in parts), f"Broken quote in {parts}"
    assert all(_plain_subtitle_len(p) <= 24 for p in parts), f"Too long in {parts}"
    assert any("“对学生进行表扬、批评以及教育惩戒”" in p for p in parts)

    # Corner quotes 「...」 and book titles 《...》 must also stay intact
    s_book = "教育部发布通知，明确要求各地认真落实《新时代中小学教师职业行为十项准则、细则》规定。"
    parts_book = _split_subtitle_text_safely(s_book, max_plain_chars=24)
    assert all(not _has_unclosed_quotes(p) for p in parts_book)
    assert any("《新时代中小学教师职业行为十项准则、细则》" in p for p in parts_book)

    s_corner = "发言人回应称，相关部门将持续推进「全国统一大市场建设、要素配置改革」等重点任务。"
    parts_corner = _split_subtitle_text_safely(s_corner, max_plain_chars=24)
    assert all(not _has_unclosed_quotes(p) for p in parts_corner)
    assert any("「全国统一大市场建设、要素配置改革」" in p for p in parts_corner)

    # Dense 30-33 char line (like yinxian12 04:10) splits into <=24-char mobile-friendly cues
    s_dense = "成都市市场监管局已联合多部门成立调查组，目前涉事企业已被依法责令停业整顿。"
    assert _plain_subtitle_len(s_dense) > 24
    m = {
        "duration": 6.0,
        "sentences": [
            {
                "i": 0,
                "a": 0.0,
                "b": 6.0,
                "chapter_id": "ch4",
                "asset_key": "clean_x",
                "shot_type": "context_clean",
                "tts_group": 4,
                "text": s_dense,
            }
        ],
    }
    exp = _expand_long_subtitle_manifest(m)
    assert len(exp["sentences"]) == 2
    assert all(_plain_subtitle_len(s["text"]) <= 24 for s in exp["sentences"])
    assert exp["sentences"][0]["b"] == exp["sentences"][1]["a"]
    assert exp["sentences"][0]["chapter_id"] == exp["sentences"][1]["chapter_id"] == "ch4"
    assert exp["sentences"][0]["asset_key"] == exp["sentences"][1]["asset_key"] == "clean_x"

    # Unbreakable quoted span with no outside pause stays intact rather than splitting inside quotes
    s_unbreakable = "“对学生进行表扬、批评以及教育惩戒等一系列合法履职行为均受保护”"
    parts_unb = _split_subtitle_text_safely(s_unbreakable, max_plain_chars=24)
    assert parts_unb == [s_unbreakable]
    assert not _has_unclosed_quotes(parts_unb[0])

    # Player HTML JS mirrors quote-safe <=24 splitting
    html_doc = build_player_html(m, inline_images=False)
    assert "_splitSubtitleSegments" in html_doc
    assert "maxPlain = 24" in html_doc


# ---------------------------------------------------------------------------
# 4. P1 Cover watermark / corner safe-crop
# ---------------------------------------------------------------------------


def test_cover_html_applies_corner_watermark_safe_crop_for_both_ratios() -> None:
    assert COVER_BG_SAFE_INSET_PCT >= 10
    for ratio in ("16:9", "4:3"):
        doc = build_cover_html("育儿补贴落地", "教师法征求意见", aspect_ratio=ratio)
        # .bg-photo must use percentage overscan inset (not tiny -10px) inside overflow:hidden .inner-stage
        m = re.search(r"\.bg-photo\s*\{[^}]*inset:\s*-(\d+)%;", doc, re.DOTALL)
        assert m is not None, f"Missing safe percentage inset in {ratio} cover HTML"
        assert int(m.group(1)) >= 10
        assert "overflow: hidden;" in doc
        assert "radial-gradient(" in doc
