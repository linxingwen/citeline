from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pytest

from citeline.commentary.audio import (
    DEAD_AIR_BLOCKING_SEC,
    MICRO_SFX_KINDS,
    MICRO_SFX_MAX_DB,
    MICRO_SFX_MIN_DB,
    PROSODY_SPLIT_BLOCKING_GAP_SEC,
    apply_editorial_micro_sfx,
    classify_dead_air_issue,
    classify_prosody_split,
    produce_commentary_audio,
    synthesize_editorial_micro_sfx,
)
from citeline.commentary.handoff import write_commentary_video_handoff
from citeline.research.evidence_gap import check_evidence_gaps
from citeline.research.fact_gate import run_fact_gate


def test_audio_severity_classification_dead_air_and_prosody() -> None:
    hard = classify_dead_air_issue({"flagged": True, "max_dead_air_sec": DEAD_AIR_BLOCKING_SEC, "reason": "gap"})
    assert hard["severity"] == "BLOCKING"
    assert hard["must_resynth"] is True
    assert "必须重配" in hard["label"]

    minor = classify_dead_air_issue({"flagged": True, "max_dead_air_sec": 0.38, "reason": "mid_gap"})
    assert minor["severity"] == "MINOR"
    assert minor["must_resynth"] is False
    assert "轻微" in minor["label"]

    ok = classify_dead_air_issue({"flagged": False, "max_dead_air_sec": 0.12})
    assert ok["severity"] == "OK"
    assert ok["must_resynth"] is False

    ps_block = classify_prosody_split({"gap_sec": PROSODY_SPLIT_BLOCKING_GAP_SEC, "snippet": "病|害猪"})
    assert ps_block["severity"] == "BLOCKING"
    assert ps_block["must_resynth"] is True

    ps_minor = classify_prosody_split({"gap_sec": 0.11, "snippet": "短|停"})
    assert ps_minor["severity"] == "MINOR"
    assert ps_minor["must_resynth"] is False


def test_micro_sfx_synthesis_clamping_and_default_safe_hook() -> None:
    sr = 24000
    for kind in MICRO_SFX_KINDS:
        a = synthesize_editorial_micro_sfx(kind, sample_rate=sr, gain_db=-22.0)
        b = synthesize_editorial_micro_sfx(kind, sample_rate=sr, gain_db=-22.0)
        assert a.size > 0
        assert np.allclose(a, b)  # deterministic
        peak_max = 10.0 ** (MICRO_SFX_MAX_DB / 20.0)
        assert float(np.max(np.abs(a))) <= peak_max + 1e-6

    # Gain is clamped inside [-24, -20] dB
    too_loud = synthesize_editorial_micro_sfx("data_pop", sample_rate=sr, gain_db=-6.0)
    assert float(np.max(np.abs(too_loud))) <= (10.0 ** (MICRO_SFX_MAX_DB / 20.0)) + 1e-6
    too_quiet = synthesize_editorial_micro_sfx("data_pop", sample_rate=sr, gain_db=-45.0)
    assert pytest.approx(float(np.max(np.abs(too_quiet))), rel=1e-3) == 10.0 ** (MICRO_SFX_MIN_DB / 20.0)

    with pytest.raises(ValueError):
        synthesize_editorial_micro_sfx("unknown_boom", sample_rate=sr)

    base = np.zeros(sr * 2, dtype=np.float32)
    events = [
        {"time_sec": 0.2, "kind": "chapter_thump"},
        {"time_sec": 0.8, "kind": "page_turn"},
        {"time_sec": 1.2, "kind": "highlight"},
        {"time_sec": 1.5, "kind": "data_pop"},
    ]
    # Disabled by default -> untouched
    untouched, count_off = apply_editorial_micro_sfx(base, sr, events, enabled=False)
    assert count_off == 0
    assert np.allclose(untouched, base)

    # Enabled with filter -> mixes allowed kinds only
    mixed, count_on = apply_editorial_micro_sfx(
        base,
        sr,
        events,
        enabled=True,
        gain_db=-22.0,
        enabled_kinds={"page_turn": True, "highlight": False, "data_pop": True, "chapter_thump": True},
    )
    assert count_on == 3
    assert float(np.max(np.abs(mixed))) > 0.0
    assert float(np.max(np.abs(mixed))) <= (10.0 ** (MICRO_SFX_MAX_DB / 20.0)) + 1e-6


def test_produce_commentary_audio_writes_blocking_counts_and_zero_bgm_meta(tmp_path: Path, monkeypatch) -> None:
    import citeline.commentary.audio as ca_mod
    import citeline.produce.audio_sfx as sfx_mod

    script_md = tmp_path / "script_final.md"
    script_md.write_text("**沈清**：这是一句用于验证硬断拍分级的测试台词。\n", encoding="utf-8")
    out_dir = tmp_path / "audio"

    def _fake_synth_batch(speaker, speaker_items, **kwargs):
        sr = 24000
        t = np.linspace(0, 0.7, int(sr * 0.7), endpoint=False, dtype=np.float32)
        tone = 0.25 * np.sin(2.0 * np.pi * 220.0 * t).astype(np.float32)
        gap = np.zeros(int(sr * 0.65), dtype=np.float32)  # >= 0.55s hard dead air
        wave = np.concatenate([tone, gap, tone])
        return {it["id"]: {"sr": sr, "wave": wave} for it in speaker_items}, []

    monkeypatch.setattr(ca_mod, "_synth_speaker_batch", _fake_synth_batch)
    monkeypatch.setattr(
        sfx_mod,
        "measure_ebur128_loudness",
        lambda *a, **kw: {"integrated_lufs": -16.0, "lra_lu": 2.0, "true_peak_dbfs": -1.4, "target_lufs": -16.0, "within_1lu": True},
    )

    res = produce_commentary_audio(
        script_md=script_md,
        out_dir=out_dir,
        omnivoice_python="fake_py",
        omnivoice_tts="fake_tts.py",
        run_whisper=False,
        preview_sec=0.0,
        skip_approval_check=True,
    )
    assert res["ok"] is True

    audit = json.loads((out_dir / "audio_audit.json").read_text(encoding="utf-8"))
    assert audit["blocking_dead_air_count"] >= 1
    assert audit["blocking_count"] >= 1
    assert audit["items"][0]["severity"] == "BLOCKING"
    assert audit["items"][0]["must_resynth"] is True

    manifest = json.loads((out_dir / "vo_manifest.json").read_text(encoding="utf-8"))
    assert manifest["micro_sfx"]["bgm_enabled"] is False
    assert manifest["micro_sfx"]["enabled"] is False
    assert manifest["micro_sfx"]["applied_count"] == 0


def test_handoff_video_review_separates_blocking_from_minor_hints(tmp_path: Path) -> None:
    ep_dir = tmp_path / "ep_block"
    (ep_dir / "audio").mkdir(parents=True)
    hdir = tmp_path / "handoff_block"
    (ep_dir / "ep_block.mp4").write_bytes(b"mp4")
    (ep_dir / "audio" / "vo_manifest.json").write_text(
        json.dumps(
            {
                "duration_sec": 60.0,
                "sentences": [
                    {"id": "S001_1", "tts_group": "S001", "speaker": "shenqing", "speaker_cn": "沈清", "text": "正常句子。", "a": 1.0, "b": 3.0}
                ],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    (ep_dir / "audio" / "audio_audit.json").write_text(
        json.dumps(
            {
                "flagged_count": 3,
                "items": [
                    {
                        "key": "S010",
                        "speaker": "shenqing",
                        "speaker_cn": "沈清",
                        "text": "轻微停顿测试句",
                        "cps": 4.8,
                        "dropout": {"flagged": True, "reason": "mid_gap", "max_dead_air_sec": 0.35},
                        "a": 5.0,
                        "b": 8.0,
                    },
                    {
                        "key": "S020",
                        "speaker": "xiaoxia",
                        "speaker_cn": "小夏",
                        "text": "硬断拍阻断测试句",
                        "cps": 4.6,
                        "dropout": {"flagged": True, "reason": "hard_gap", "max_dead_air_sec": 0.72},
                        "a": 15.0,
                        "b": 18.0,
                    },
                    {
                        "key": "S030",
                        "speaker": "shenqing",
                        "speaker_cn": "沈清",
                        "text": "逗号噪声应过滤",
                        "cps": 5.0,
                        "dropout": {"flagged": True, "reason": "comma_slot_outlier(0.32s)", "max_dead_air_sec": 0.32},
                        "a": 25.0,
                        "b": 28.0,
                    },
                ],
                "prosody_splits": [
                    {"tts_group": "S040", "speaker": "shenqing", "speaker_cn": "沈清", "snippet": "归病|害猪", "gap_sec": 0.28, "t": 35.0},
                    {"tts_group": "S050", "speaker": "xiaoxia", "speaker_cn": "小夏", "snippet": "微|停", "gap_sec": 0.12, "t": 45.0},
                ],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    out_md = write_commentary_video_handoff(episode_dir=ep_dir, handoff_dir=hdir, episode_id="ep_block")
    txt = out_md.read_text(encoding="utf-8")

    # Blocking rows labeled unmistakably and ranked before minor hints
    assert "🔴 阻断 · 硬断拍（必须重配）" in txt
    assert "🔴 阻断 · 句内劈词（必须重配）" in txt
    assert "RMS 断拍 · 轻微停顿提示" in txt
    assert "句内劈词 · 轻微停顿提示" in txt
    assert "comma_slot_outlier" not in txt
    assert txt.index("S020") < txt.index("S010")
    assert txt.index("S040") < txt.index("S050")
    assert "音频阻断门禁" in txt
    assert "硬断拍 1 处 / 句内劈词 1 处" in txt


def test_fact_gate_blocks_wikipedia_and_warns_missing_micro_anchor_boundary() -> None:
    facts = {
        "topic": "维基拦截测试",
        "facts": [
            {
                "id": "F1",
                "source": "Wikipedia 词条",
                "url": "https://zh.wikipedia.org/wiki/Example_Topic",
                "exact_quotes": [],
                "numbers": ["2025", "100", "200", "300", "400"],
            }
        ],
    }
    rep_wiki = run_fact_gate("沈清：2025年总量100亿元。", facts)
    assert rep_wiki.passed is False
    wiki_issues = [i for i in rep_wiki.issues if i.category == "URL" and i.severity == "FAIL"]
    assert len(wiki_issues) == 1
    assert "wikipedia.org" in wiki_issues[0].message
    assert "OECD" in wiki_issues[0].message

    # Clean URL, macro-heavy script lacking micro anchor & scope boundary -> non-blocking WARN
    facts_ok = {
        "topic": "微观锚点测试",
        "facts": [
            {
                "id": "F1",
                "source": "统计公报",
                "url": "https://www.stats.gov.cn/sj/zxfb/202602/t20260228_123456.html",
                "exact_quotes": [],
                "numbers": ["100", "200", "300", "400"],
            }
        ],
    }
    macro_para = (
        "沈清：第一项规模达到100亿元，第二项支出达到200亿元，"
        "第三项拨款达到300亿元，第四项总额达到400亿元。"
        "地方财政和部门预算都在同一张表里滚动推进，我们需要逐条核对这些数字背后的资金流向和执行节奏。\n"
    )
    rep_warn = run_fact_gate(macro_para * 8, facts_ok)
    assert rep_warn.passed is True
    ev_msgs = [i.message for i in rep_warn.issues if i.category == "EVIDENCE" and i.severity == "WARN"]
    assert any("微观账单" in m for m in ev_msgs)
    assert any("口径边界" in m for m in ev_msgs)

    # Adding micro anchor + scope boundary clears those warnings
    grounded_para = (
        "沈清：第一项规模达到100亿元，第二项支出达到200亿元，"
        "第三项拨款达到300亿元，第四项总额达到400亿元。"
        "按统计口径，这里不含转移支付；落到一个家庭的月账单上，差异依然非常清楚。\n"
    )
    rep_grounded = run_fact_gate(grounded_para * 8, facts_ok)
    assert rep_grounded.passed is True
    assert not any(i.category == "EVIDENCE" for i in rep_grounded.issues)


def test_evidence_gap_blocks_wikipedia_and_warns_scope_boundary() -> None:
    brief = (
        "# 研究底稿\n"
        "- [x] 中国硬底账\n"
        "- [x] 全球学术/跨国对照\n"
        "- [x] 中文社科/纵轴\n"
        "- [x] 严肃媒体\n"
        "- [x] 线上活田野\n"
        "- [x] STORM 红蓝对抗 + Python 算账 + 口径边界\n\n"
        "今年总量100亿元，支出200亿元，结余300亿元。\n"
    )
    facts = {
        "facts": [
            {
                "id": "F1",
                "source": "English Wikipedia",
                "url": "https://en.wikipedia.org/wiki/Gross_domestic_product",
                "numbers": ["100", "200", "300"],
            }
        ]
    }
    rep = check_evidence_gaps(brief, facts)
    assert rep.passed is False
    assert any(g.code == "URL_WIKIPEDIA_ENDPOINT" and g.severity == "FAIL" for g in rep.gaps)
    assert any(g.code == "MISSING_MICRO_ANCHOR" and g.severity == "WARN" for g in rep.gaps)
    assert "4. 微观账单锚点与口径边界提示" in rep.to_markdown()
