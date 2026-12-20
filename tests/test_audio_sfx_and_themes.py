"""Unit tests for broadcast SFX mixing and dual-theme ShowProfile rendering."""

from __future__ import annotations

import wave
from pathlib import Path

import numpy as np

from citeline.produce.audio_sfx import (
    detect_chapter_transition_times,
    mix_broadcast_sfx,
    synthesize_intro_chime,
    synthesize_page_turn_sfx,
)
from citeline.produce.profiles import DEEP_DIVE_PROFILE, REFERENCE_PROFILE
from citeline.produce.renderer import build_player_html, build_render_manifest
from citeline.produce.scriptwriter import ChapterSpec, ScriptLine, VideoScript


def _write_silent_wav(path: Path, *, sample_rate: int = 24000, duration_s: float = 3.0) -> None:
    n = int(sample_rate * duration_s)
    pcm = np.zeros(n, dtype=np.int16)
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(pcm.tobytes())


def test_sfx_synthesis_and_mixing(tmp_path: Path) -> None:
    chime = synthesize_intro_chime(24000, 0.5)
    turn = synthesize_page_turn_sfx(24000, 0.36)
    assert chime.size == 12000
    assert turn.size == 8640
    assert float(np.max(np.abs(chime))) > 0.02
    assert float(np.max(np.abs(turn))) > 0.05

    manifest = {
        "sentences": [
            {"i": 0, "chapter_id": "ch1", "a": 0.0, "b": 1.0},
            {"i": 1, "chapter_id": "ch1", "a": 1.0, "b": 1.8},
            {"i": 2, "chapter_id": "ch2", "a": 1.8, "b": 2.9},
        ]
    }
    assert detect_chapter_transition_times(manifest) == [1.8]

    src_wav = tmp_path / "vo.wav"
    out_wav = tmp_path / "vo_mixed.wav"
    _write_silent_wav(src_wav, sample_rate=24000, duration_s=3.0)

    res = mix_broadcast_sfx(src_wav, out_wav, manifest, enable_intro_chime=True, enable_page_turn=True)
    assert res == out_wav
    with wave.open(str(out_wav), "rb") as wf:
        assert wf.getnframes() == 72000
        mixed = np.frombuffer(wf.readframes(wf.getnframes()), dtype=np.int16)
    # Chime present near start and page-turn present around 1.7s
    assert int(np.max(np.abs(mixed[:12000]))) > 500
    assert int(np.max(np.abs(mixed[38000:46000]))) > 500


def test_dual_theme_manifest_and_player_html() -> None:
    script = VideoScript(
        topic_id="demo",
        title="演示",
        chapters=[ChapterSpec(chapter_id="c1", label="测试章", title="测试章")],
        lines=[
            ScriptLine(
                line_id=0,
                chapter_id="c1",
                display_text="这是一条测试字幕",
                spoken_text="这是一条测试字幕",
                shot_type="host_center",
            )
        ],
    )
    timeline = {"duration": 2.0, "sentences": [{"i": 0, "text": "这是一条测试字幕", "a": 0.0, "b": 1.8}]}

    ref_manifest = build_render_manifest(script, timeline, {}, profile=REFERENCE_PROFILE)
    assert ref_manifest["visual_theme"] == "reference_paper"
    assert ref_manifest["show_chapter_bar"] is True
    assert ref_manifest["sentences"][0]["shot_type"] == "host_center"
    ref_html = build_player_html(ref_manifest)
    assert "#7c1d24" in ref_html
    assert "formatBroadcastSubtitle" in ref_html
    assert "splitBalancedSubtitleLines" not in ref_html

    dd_manifest = build_render_manifest(script, timeline, {}, profile=DEEP_DIVE_PROFILE)
    assert dd_manifest["visual_theme"] == "deep_dive_night"
    assert dd_manifest["show_chapter_bar"] is False
    dd_html = build_player_html(dd_manifest)
    assert "deep_dive_night" in dd_html
    assert "#081326" in dd_html


def test_real_webpage_splice_and_stock_guard(tmp_path: Path) -> None:
    import io
    from datetime import datetime, timezone
    from PIL import Image
    from citeline.schema.models import ActorLevel, Channel, UnifiedItem
    from citeline.produce.evidence_shot import (
        _cleanup_webpage_script,
        _isolate_crop_group_script,
        build_evidence_card_html,
        compose_spliced_card,
        is_commercial_stock_photo,
    )

    assert is_commercial_stock_photo("图：视觉中国【财新网】") is True
    assert is_commercial_stock_photo("现场监控截图", "https://example.com/a.jpg") is False

    # Verify 1-crop and 2-crop vertical splice with source_footer produce crisp 1320x660 PNGs
    buf1, buf2 = io.BytesIO(), io.BytesIO()
    Image.new("RGB", (800, 180), (245, 245, 248)).save(buf1, format="PNG")
    Image.new("RGB", (800, 260), (252, 252, 252)).save(buf2, format="PNG")
    out1 = compose_spliced_card(
        [buf1.getvalue()], tmp_path / "single.png", source_footer="信源：测试媒体 · 2026-12-05"
    )
    out2 = compose_spliced_card(
        [buf1.getvalue(), buf2.getvalue()], tmp_path / "spliced.png", source_footer="信源：测试媒体 · 2026-12-05"
    )
    assert Image.open(out1).size == (1320, 660)
    assert Image.open(out2).size == (1320, 660)

    # Verify Bilibili keeps UP panel visible while hiding recommendations, and article cleanup strips paywall prompts
    bili_js = _cleanup_webpage_script(is_bilibili=True)
    assert ".up-panel-container" in bili_js
    assert ".recommend-list-v1" in bili_js
    art_js = _cleanup_webpage_script(is_bilibili=False)
    assert "订阅后继续阅读" in art_js
    iso_js = _isolate_crop_group_script(["header", "quote"])
    assert "visibility: hidden !important" in iso_js
    assert '[data-citeline-keep="quote"]' in iso_js

    # Fallback card must be clean white-paper red-underline with zero fabricated media badges
    now = datetime(2026, 12, 5, tzinfo=timezone.utc)
    item = UnifiedItem(
        item_id="it_demo_0123456789abcdef",
        channel=Channel.NEWS_APP,
        actor_level=ActorLevel.LOCAL_MEDIA,
        source_name="RSSHub-财新网",
        url="https://example.com/news/1",
        published_at=now,
        collected_at=now,
        raw_text="图：视觉中国【财新网】12月4日，最高人民法院发布物业纠纷典型案例，明确物业费调整须业主共同决定。",
    )
    fb_html = build_evidence_card_html(item, "12月4日，最高人民法院发布物业纠纷典型案例", "L1_timeline")
    assert "pub-avatar" not in fb_html
    assert "视觉中国" not in fb_html
    assert "border-bottom: 6px solid #e11d48" in fb_html


def test_p2_2_review_board_vcard_sfx_clamp_ebur128_and_cover_safe_zone(tmp_path: Path, capsys) -> None:
    from citeline.produce.audio_sfx import (
        detect_chapter_transition_spans,
        normalize_wav_loudness,
        parse_ebur128_summary,
    )
    from citeline.produce.cover import build_cover_html
    from citeline.produce.evidence_shot import EvidenceCardAsset
    from citeline.produce.review_board import audit_script_visual_bindings
    from citeline.produce.scriptwriter import ScriptLine, VideoScript

    # 1. review_board resolves visual_card_id FIRST and marks host_center cleanly
    sc = VideoScript(
        topic_id="rb_vc",
        title="审片板测试",
        chapters=[{"chapter_id": "ep_t1", "label": "一", "title": "测试"}],
        lines=[
            ScriptLine(line_id=0, chapter_id="ep_t1", display_text="欢迎收看。", spoken_text="欢迎收看。", shot_type="host_center"),
            ScriptLine(
                line_id=1, chapter_id="ep_t1", claim_id="C1",
                display_text="查看图卡数据。", spoken_text="查看图卡数据。",
                evidence_item_id="it_1", visual_card_id="t5_refund", shot_type="context_clean",
            ),
        ],
    )
    vc_png = tmp_path / "vcard_t5_refund.png"
    vc_png.write_bytes(b"png")
    assets = {
        "vcard_t5_refund": EvidenceCardAsset(
            asset_key="vcard_t5_refund", item_id="t5_refund", source_name="联合早报",
            source_url="", depth_level="L3_public_data", quote="退款账本", image_path=str(vc_png),
        )
    }
    rows = audit_script_visual_bindings(sc, assets)
    assert rows[0]["capture_mode"] == "host_center"
    assert rows[1]["image_path"] == str(vc_png)

    # 2. SFX chapter transition spans return (prev_b, next_a)
    mf = {
        "sentences": [
            {"chapter_id": "ep_t1", "a": 0.0, "b": 4.0},
            {"chapter_id": "ep_t2", "a": 4.20, "b": 8.0},
        ]
    }
    assert detect_chapter_transition_spans(mf) == [(4.0, 4.20)]

    # 3. EBU R128 parser matches ffmpeg summary accurately + loudnorm failure logs warning (not silent)
    sample_stderr = (
        "Summary:\n\n"
        "  Integrated loudness:\n"
        "    I:         -16.0 LUFS\n"
        "    Threshold: -26.5 LUFS\n\n"
        "  Loudness range:\n"
        "    LRA:         2.3 LU\n\n"
        "  True peak:\n"
        "    Peak:       -1.4 dBFS\n"
    )
    parsed = parse_ebur128_summary(sample_stderr, target_lufs=-16.0)
    assert parsed == {
        "integrated_lufs": -16.0,
        "lra_lu": 2.3,
        "true_peak_dbfs": -1.4,
        "target_lufs": -16.0,
        "within_1lu": True,
    }
    missing_wav = tmp_path / "nope.wav"
    normalize_wav_loudness(missing_wav, tmp_path / "out.wav")
    assert "[audio_sfx][WARN]" in capsys.readouterr().err

    # 4. cover.py caps long headline width inside right safe zone when host sticker is present
    from PIL import Image

    sticker = tmp_path / "host.png"
    Image.new("RGBA", (200, 200), (255, 255, 255, 0)).save(sticker, format="PNG")
    c_html = build_cover_html(
        "这是一行非常非常长必须缩字防撞的超级新闻标题测试",
        "第二行同样特别长用于确认安全区不会压住右下角贴纸",
        host_sticker_path=sticker,
        aspect_ratio="16:9",
    )
    assert "lengthAdjust=\"spacingAndGlyphs\"" in c_html or "font-size=\"68\"" in c_html or "font-size=\"7" in c_html



