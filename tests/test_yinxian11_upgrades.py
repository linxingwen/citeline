"""Regression tests for yinxian11 Mode-2 quality upgrades & audio-reactive avatar ring."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path
import numpy as np
import soundfile as sf

from citeline.audio.qwen3_tts_cli import trim_natural_edges
from citeline.investigate.funnel import build_event_shortlist
from citeline.produce.audio_audit import detect_tail_cutoff
from citeline.produce.evidence_shot import _clean_editorial_text
from citeline.produce.renderer import (
    _avatar_circle_geometry,
    _compute_frame_audio_levels,
    _draw_avatar_audio_ring,
    _parse_rgb_triplet,
)
from citeline.schema import UnifiedItem
from citeline.shared.publish_utils import extract_clean_tags, render_publish_ready_md


def test_trim_natural_edges_cosine_fade_and_hot_tail_pad() -> None:
    sr = 24000
    t = np.linspace(0.0, 0.5, int(sr * 0.5), endpoint=False, dtype=np.float32)
    hot_wave = 0.25 * np.sin(2.0 * np.pi * 440.0 * t).astype(np.float32)
    out = trim_natural_edges(hot_wave, sr)
    # Hot source ending gets extra tail buffer AFTER cosine fade-out so seam has zero pop/cliff
    assert out.size > hot_wave.size
    seam_idx = hot_wave.size
    assert abs(float(out[seam_idx - 1]) - float(out[seam_idx])) < 1e-3
    assert float(np.sqrt(np.mean(out[-int(sr * 0.01) :] ** 2))) < 0.01
    # Last sample reaches 0 via cosine fade + zero pad
    assert abs(float(out[-1])) < 1e-4


def test_detect_tail_cutoff_flags_abrupt_cliff() -> None:
    sr = 24000
    # Construct waveform matching yinxian11 00:34: loud speech ending abruptly in silence
    speech = 0.15 * np.sin(2.0 * np.pi * 300.0 * np.arange(int(sr * 0.4), dtype=np.float32) / sr)
    tail_zero = np.zeros(int(sr * 0.02), dtype=np.float32)
    bad = np.concatenate([speech, tail_zero]).astype(np.float32)
    res_bad = detect_tail_cutoff(bad, sr)
    assert res_bad["flagged"] is True
    assert "tail_cutoff" in res_bad["reason"]

    # Also catches abrupt cliff occurring 60ms before end (bypassing pad<40ms check)
    cliff_60ms = np.concatenate([speech * 0.6, np.zeros(int(sr * 0.06), dtype=np.float32)]).astype(np.float32)
    res_cliff = detect_tail_cutoff(cliff_60ms, sr)
    assert res_cliff["flagged"] is True
    assert "tail_cliff" in res_cliff["reason"]

    # Smooth natural decay (80ms cosine fade) + 180ms tail pad passes cleanly
    decay_n = int(sr * 0.08)
    decayed_speech = speech.copy()
    decayed_speech[-decay_n:] *= 0.5 * (1.0 + np.cos(np.pi * np.linspace(0.0, 1.0, decay_n, dtype=np.float32)))
    good_raw = np.concatenate([decayed_speech, np.zeros(int(sr * 0.25), dtype=np.float32)]).astype(np.float32)
    good = trim_natural_edges(good_raw, sr)
    res_good = detect_tail_cutoff(good, sr)
    assert res_good["flagged"] is False


def test_clean_editorial_text_does_not_swallow_body_after_photo_credit() -> None:
    sample = (
        "2027年春节前计划新增投放约1万辆出租汽车运力。"
        " 图片来源：视觉中国 除了王自强这类回归的“老司机”，最近加入资格证考试大军的也有不少“新的哥”。"
    )
    cleaned = _clean_editorial_text(sample)
    assert "视觉中国" not in cleaned
    assert "图片来源" not in cleaned
    assert "除了王自强这类回归的“老司机”" in cleaned
    assert "不少“新的哥”。" in cleaned


def test_subtitle_format_preserves_space_before_digits_after_comma() -> None:
    from citeline.produce.renderer import build_player_html

    html = build_player_html({"duration": 10, "sentences": [], "chapters": [], "images": {}})
    # Ensure redundant-space cleanup runs BEFORE comma-to-space replacement
    idx_strip = html.find("([\\u4e00-\\u9fff])")
    if idx_strip < 0:
        idx_strip = html.find("([\u4e00-\u9fff])")
    idx_comma = html.find("s.replace(/[，；]+/g")
    assert idx_strip > 0 and idx_comma > 0
    assert idx_strip < idx_comma


def test_avatar_audio_ring_envelope_and_draw(tmp_path: Path) -> None:
    sr = 16000
    dur = 1.0
    t = np.linspace(0.0, dur, int(sr * dur), endpoint=False, dtype=np.float32)
    wave = np.zeros_like(t)
    # Loud middle section, silent start and end
    wave[sr // 4 : (3 * sr) // 4] = 0.4 * np.sin(2.0 * np.pi * 440.0 * t[sr // 4 : (3 * sr) // 4])
    wav_p = tmp_path / "test_vo.wav"
    sf.write(str(wav_p), wave, sr)

    levels = _compute_frame_audio_levels(wav_p, total_frames=30, fps=30)
    assert len(levels) == 30
    assert float(levels[15]) > float(levels[1]) + 0.3

    assert _parse_rgb_triplet("174, 150, 228") == (174, 150, 228)
    cx, cy, r = _avatar_circle_geometry("reference_paper", centered=False, width=1920, height=1080)
    assert (cx, cy, r) == (1670, 492, 122)

    base = np.full((1080, 1920, 3), 120, dtype=np.uint8)
    drawn = base.copy()
    _draw_avatar_audio_ring(drawn, cx=cx, cy=cy, r=r, level=0.85, accent_rgb=(174, 150, 228), phase=0.5)
    # Pixels in the ring region changed; far-left card region untouched
    assert not np.array_equal(drawn[cy - r - 25 : cy + r + 25, cx - r - 25 : cx + r + 25], base[cy - r - 25 : cy + r + 25, cx - r - 25 : cx + r + 25])
    assert np.array_equal(drawn[200:400, 100:300], base[200:400, 100:300])


def test_shortlist_ignores_future_dated_item_for_anchor() -> None:
    now = datetime.now(timezone.utc)
    recent_item = UnifiedItem(
        item_id="recent_item_000001",
        source_name="第一财经",
        source_url="https://www.yicai.com/news/1.html",
        url="https://www.yicai.com/news/1.html",
        channel="news_app",
        actor_level="central_media",
        title="2027年国补政策发布，首批400亿元资金下达",
        raw_text="国家发改委、财政部发布关于2027年实施大规模设备更新和消费品以旧换新政策的通知，首批400亿元资金下达。",
        published_at=now - timedelta(hours=4),
        collected_at=now,
    )
    future_item = UnifiedItem(
        item_id="future_item_000002",
        source_name="World Bank-新闻API直连JSON",
        source_url="https://www.worldbank.org/en/future",
        url="https://www.worldbank.org/en/future",
        channel="gov",
        actor_level="central_gov",
        title="South Asia Economic Update Future",
        raw_text="World Bank economic update report with a far-future publication date metadata field.",
        published_at=now + timedelta(days=90),
        collected_at=now,
    )
    res = build_event_shortlist([recent_item, future_item], track="reference", max_age_days=3)
    titles = [c.title for c in res]
    assert any("国补" in t for t in titles)


def test_publish_utils_preserves_mixed_tag_and_uses_real_duration() -> None:
    tags = extract_clean_tags(
        show_name="引线简报",
        corpus="",
        domain_keywords=[],
        default_seeds=("资讯",),
        fallback_tags=("社会热点",),
        chapters=[{"label": "银企直联遭AI攻击"}, {"label": "明年国补范围调整"}],
    )
    assert "银企直联遭AI攻击" in tags
    assert "银企直联遭" not in tags

    md = render_publish_ready_md(
        show_type="jianbao",
        show_name="引线简报",
        topic_id="yinxian11",
        title_options=[{"style": "热点", "chars": 20, "title": "测试标题"}],
        recommended_zone="资讯 · 社会",
        recommended_tags=tags,
        description_text="测试简介",
        chapters=[{"label": "银企直联遭AI攻击"}],
        duration_sec=390.23,
    )
    assert "7 分钟快速读完" in md
    assert "5 分钟快速读完" not in md
