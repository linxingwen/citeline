"""Regression unit tests for P2 produce fixes:
1. data_cards.py: bar-top value label gridline collision avoidance + background knockout pill.
2. evidence_shot.py: editorial_html adjacent-paragraph truncation snapping to sentence-ending punctuation.
3. audio_audit.py: calibrated comma_slot_outlier heuristic without relaxing hard max_gap >= 0.55s gate.
"""

from __future__ import annotations

import re
import wave
from datetime import datetime, timezone
from pathlib import Path

import numpy as np

from citeline.produce.audio_audit import detect_audio_dropout
from citeline.produce.data_cards import (
    DATA_CARD_RENDER_VERSION,
    _render_bar_chart_svg,
    _theme_tokens,
    build_data_card_html,
)
from citeline.produce.evidence_shot import (
    _is_sentence_end_punct,
    _short_context_excerpt,
    build_evidence_card_html,
)
from citeline.produce.profiles import DEEP_DIVE_PROFILE, ShowProfile
from citeline.schema.models import ActorLevel, Channel, UnifiedItem, VisualDataCardSpec


def _write_tone_wav(path: Path, segments: list[tuple[float, float]], sr: int = 24000) -> Path:
    """Create a 16-bit mono PCM WAV from `(duration_sec, amplitude)` segments."""
    chunks: list[np.ndarray] = []
    for dur, amp in segments:
        n = int(round(dur * sr))
        if amp <= 0:
            chunks.append(np.zeros(n, dtype=np.int16))
        else:
            t = np.arange(n, dtype=np.float32) / sr
            sig = amp * np.sin(2.0 * np.pi * 220.0 * t)
            chunks.append((sig * 32767.0).astype(np.int16))
    arr = np.concatenate(chunks)
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sr)
        wf.writeframes(arr.tobytes())
    return path


# ---------------------------------------------------------------------------
# 1. data_cards.py: bar-top value label vs horizontal gridline collision
# ---------------------------------------------------------------------------


def test_bar_chart_value_labels_avoid_gridlines_and_emit_knockout_pills() -> None:
    assert DATA_CARD_RENDER_VERSION >= 4

    # Max=12 -> nice ticks [0, 3, 6, 9, 12]; 8.6 and 11.4 sit right under gridlines 9 and 12
    series = [
        {"label": "甲省", "value": 8.6, "unit": "%"},
        {"label": "乙省", "value": 11.4, "unit": "%"},
        {"label": "丙省", "value": 5.8, "unit": "%"},
        {"label": "丁省", "value": 2.9, "unit": "%"},
    ]
    for profile in (DEEP_DIVE_PROFILE, ShowProfile(visual_theme="reference_paper")):
        tok = _theme_tokens(profile)
        svg = _render_bar_chart_svg(series, tok)

        # Every bar value label gets a background knockout pill matching theme bg
        pills = re.findall(r'<rect class="bar-val-bg"[^>]*fill="([^"]+)"', svg)
        assert len(pills) == len(series)
        assert all(fill == tok["bg"] for fill in pills)

        # Parse horizontal gridline y coordinates and bar value <text> y coordinates
        grid_ys = [
            float(m.group(1))
            for m in re.finditer(r'<line x1="[^"]+" y1="([0-9.]+)" x2="[^"]+" y2="\1"', svg)
        ]
        val_texts = [
            (float(m.group(1)), int(m.group(2)), m.group(3))
            for m in re.finditer(
                r'<text x="[^"]+" y="([0-9.]+)" text-anchor="middle" fill="[^"]+" '
                r'font-size="(\d+)" font-weight="700"[^>]*>([^<]+)</text>',
                svg,
            )
        ]
        assert len(val_texts) == len(series)

        # No bar value label's glyph vertical box should be sliced by any horizontal gridline
        for val_y, font_sz, label_txt in val_texts:
            glyph_top = val_y - font_sz * 0.85
            glyph_bot = val_y + 3.0
            for gy in grid_ys:
                assert not (glyph_top <= gy <= glyph_bot), (
                    f"Label {label_txt!r} (y={val_y}, box=[{glyph_top:.1f}, {glyph_bot:.1f}]) "
                    f"collides with gridline gy={gy:.1f}"
                )

    # Full HTML card smoke check (including negative value bar)
    spec = VisualDataCardSpec(
        card_id="p2_bar_grid_check",
        card_type="bar_chart",
        title="柱顶数值避让网格线测试",
        subtitle="验证正负柱顶微底衬与位置避让",
        source_attribution="测试数据",
        series=[
            {"label": "上涨项", "value": 8.7, "unit": "%"},
            {"label": "回调项", "value": -2.8, "unit": "%"},
            {"label": "基准项", "value": 12.0, "unit": "%"},
        ],
    )
    card_html = build_data_card_html(spec, profile=DEEP_DIVE_PROFILE)
    assert 'class="bar-val-bg"' in card_html
    assert "8.7%" in card_html and "-2.8%" in card_html


# ---------------------------------------------------------------------------
# 2. evidence_shot.py: adjacent-paragraph sentence-ending truncation snapping
# ---------------------------------------------------------------------------


def test_short_context_excerpt_prefers_sentence_end_punctuation_cn_and_en() -> None:
    # Semicolon boundary must be preferred over a later comma (avoiding half-phrase truncation)
    para_semi = "第一条核心措施明确要求建立全流程台账；第二条补充细则仍在征求意见，涉及多个部门会签。"
    ex_head = _short_context_excerpt(para_semi, from_end=False, max_chars=38)
    assert ex_head == "第一条核心措施明确要求建立全流程台账……"
    assert "征求意见" not in ex_head

    # Leading excerpt with English period must snap to "." and NOT split decimal "0.25%"
    para_en = "The central bank cut rates by 0.25% today. Analysts expect further easing in Q4 across regional markets."
    ex_en = _short_context_excerpt(para_en, from_end=False, max_chars=50)
    assert ex_en == "The central bank cut rates by 0.25% today."
    assert not ex_en.endswith("0.")

    # Decimal dot and domain dot are NOT treated as sentence-ending punctuation
    assert _is_sentence_end_punct("rate is 0.25% now.", 9) is False
    assert _is_sentence_end_punct("visit bbc.com today.", 9) is False
    assert _is_sentence_end_punct("rate is 0.25% now.", 17) is True

    # Trailing excerpt (from_end=True) snaps cleanly to semicolon / sentence-ending punctuation
    para_tail = "前期试点阶段覆盖了十二个重点城市；正式推广方案将把所有地级市纳入统一监管平台。"
    ex_tail = _short_context_excerpt(para_tail, from_end=True, max_chars=30)
    assert ex_tail == "……正式推广方案将把所有地级市纳入统一监管平台。"

    # Trailing excerpt keeps closing quotes attached and never starts with orphan ”
    para_quote = "他当时回应称：“这套检测流程绝对安全。”随后调查组在现场发现了多项违规记录。"
    ex_q = _short_context_excerpt(para_quote, from_end=True, max_chars=30)
    assert not ex_q.startswith("”")
    assert ex_q == "随后调查组在现场发现了多项违规记录。"


def test_editorial_html_adjacent_paragraph_snaps_to_sentence_end() -> None:
    now = datetime(2026, 12, 20, tzinfo=timezone.utc)
    raw_text = (
        "地方财政部门此前对无害化处理补贴标准进行了多轮核算；按照最新口径，无害化处理补助仍维持每头80元基准。\n"
        "本次通报明确指出，涉事企业违规套取无害化处理补贴，并倒卖病害猪胴体。\n"
        "监管部门已对涉事企业封存病害猪胴体并停业整顿；后续还将联合公安机关追查下游流向，全面排查全链条风险。"
    )
    item = UnifiedItem(
        item_id="p2_neighbor_snap_0123456789",
        channel=Channel.NEWS_APP,
        actor_level=ActorLevel.CENTRAL_MEDIA,
        source_name="新华社",
        url="https://example.com/p2-snap",
        published_at=now,
        collected_at=now,
        title="监管部门通报病害猪处置进展",
        raw_text=raw_text,
    )
    card_html = build_evidence_card_html(
        item,
        "涉事企业违规套取无害化处理补贴",
        "L1_timeline",
        continuation=True,
    )
    ctx_lines = re.findall(r'<div class="ctx-line">([^<]+)</div>', card_html)
    assert ctx_lines, "expected adjacent context lines in editorial card"
    # Continuation max_chars=42: next_ctx should snap at "；" rather than half-truncating after "，"
    assert any("监管部门已对涉事企业封存病害猪胴体并停业整顿" in ln and "全面排查" not in ln for ln in ctx_lines)


# ---------------------------------------------------------------------------
# 3. audio_audit.py: calibrated comma_slot_outlier & preserved hard gates
# ---------------------------------------------------------------------------


def test_audio_dropout_comma_calibration_and_hard_gates(tmp_path: Path) -> None:
    # 1. Normal single-comma pause (0.35s) + natural breath (0.14s) -> NOT flagged
    single_comma_wav = _write_tone_wav(
        tmp_path / "single_comma.wav",
        [(0.6, 0.25), (0.35, 0.0), (0.5, 0.25), (0.14, 0.0), (0.6, 0.25)],
    )
    res_single = detect_audio_dropout(single_comma_wav, "第一句正常停顿，第二句中间轻微换气。")
    assert res_single["ok"] is True
    assert res_single["flagged"] is False

    # 2. Normal 2-comma breathing pauses (0.31s, 0.26s) + breath (0.14s) -> NOT flagged
    normal_two_wav = _write_tone_wav(
        tmp_path / "normal_two.wav",
        [(0.5, 0.25), (0.31, 0.0), (0.5, 0.25), (0.26, 0.0), (0.4, 0.25), (0.14, 0.0), (0.5, 0.25)],
    )
    res_two = detect_audio_dropout(normal_two_wav, "第一句正常停顿，第二句自然换气，第三句收尾。")
    assert res_two["ok"] is True
    assert res_two["flagged"] is False

    # 3. True mid-word dropout (0.28s) hidden among 3 short comma pauses (0.12s) -> STILL flagged
    true_outlier_wav = _write_tone_wav(
        tmp_path / "true_outlier.wav",
        [(0.5, 0.25), (0.12, 0.0), (0.5, 0.25), (0.28, 0.0), (0.4, 0.25), (0.12, 0.0), (0.4, 0.25), (0.12, 0.0), (0.5, 0.25)],
    )
    res_outlier = detect_audio_dropout(true_outlier_wav, "第一句，第二句词中卡顿了，第三句，第四句。")
    assert res_outlier["flagged"] is True
    assert "comma_slot_outlier" in res_outlier["reason"]

    # 4. Hard long-silence gate (max_gap >= 0.55s) MUST NEVER be relaxed even with commas
    hard_silence_wav = _write_tone_wav(
        tmp_path / "hard_silence.wav",
        [(0.6, 0.25), (0.56, 0.0), (0.6, 0.25), (0.20, 0.0), (0.6, 0.25)],
    )
    res_hard = detect_audio_dropout(hard_silence_wav, "第一句很长停顿，第二句正常停顿，第三句结束。")
    assert res_hard["flagged"] is True
    assert "max_dead_air" in res_hard["reason"]
    assert res_hard["max_dead_air_sec"] >= 0.55

    # 5. Hard excess dead-air gate (excess_gap >= 0.20s) MUST NEVER be relaxed
    hard_excess_wav = _write_tone_wav(
        tmp_path / "hard_excess.wav",
        [(0.5, 0.25), (0.24, 0.0), (0.5, 0.25), (0.21, 0.0), (0.5, 0.25)],
    )
    res_excess = detect_audio_dropout(hard_excess_wav, "只有一个逗号，但有两个明显静音断拍。")
    assert res_excess["flagged"] is True
    assert "excess_dead_air" in res_excess["reason"]
    assert res_excess["excess_dead_air_sec"] >= 0.20
