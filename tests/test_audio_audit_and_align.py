"""Unit tests for P1-2: RMS dropout detection, toneless-pinyin ASR audit, retry trim/cache safety, and subtitle_align."""

from __future__ import annotations

import json
import sys
import wave
from pathlib import Path

import numpy as np

from citeline.produce.audio_audit import detect_audio_dropout, diff_pinyin_sequences
from citeline.produce.scriptwriter import synthesize_voiceover
from citeline.produce.subtitle_align import _align_group_clauses_from_words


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


def test_rms_dropout_detects_synthetic_gap_and_ignores_normal_pause(tmp_path: Path) -> None:
    # Normal sentence with 1 comma pause (0.30s) -> excess dead air = 0.0s -> NOT flagged
    clean_wav = _write_tone_wav(
        tmp_path / "clean.wav",
        [(0.8, 0.25), (0.30, 0.0), (0.9, 0.25)],
    )
    res_clean = detect_audio_dropout(clean_wav, "第一句测试内容，第二句继续播报。")
    assert res_clean["ok"] is True
    assert res_clean["flagged"] is False
    assert res_clean["excess_dead_air_sec"] == 0.0

    # Inject a 0.25s dead-air gap inside a NO-comma sentence -> excess dead air = 0.25s >= 0.20s -> FLAGGED
    bad_wav = _write_tone_wav(
        tmp_path / "bad.wav",
        [(0.8, 0.25), (0.25, 0.0), (0.8, 0.25)],
    )
    res_bad = detect_audio_dropout(bad_wav, "这里本来没有逗号停顿。")
    assert res_bad["ok"] is True
    assert res_bad["flagged"] is True
    assert res_bad["excess_dead_air_sec"] >= 0.24

    # 3 short comma pauses (0.12s) + 1 mid-word 0.25s dropout -> caught by comma_slot_outlier heuristic
    comma_drop_wav = _write_tone_wav(
        tmp_path / "comma_drop.wav",
        [(0.5, 0.25), (0.12, 0.0), (0.5, 0.25), (0.12, 0.0), (0.4, 0.25), (0.25, 0.0), (0.4, 0.25), (0.12, 0.0), (0.5, 0.25)],
    )
    res_cd = detect_audio_dropout(comma_drop_wav, "第一句，第二句，第三句词中停顿了，第四句。")
    assert res_cd["flagged"] is True
    assert "comma_slot_outlier" in res_cd["reason"]


def test_pinyin_diff_catches_misread_and_ignores_homophones() -> None:
    # 应(ying) vs 因(yin) MUST be flagged
    res_err = diff_pinyin_sequences("应国内产业申请启动复审", "因国内产业申请启动复审")
    assert res_err["flagged"] is True
    assert res_err["level"] == "定向抽听提示"
    assert any(m["expected_py"] == "ying" and m["asr_py"] == "yin" for m in res_err["mismatches"])

    # Homophones 胴体/冻体 and 莒县/举线 MUST NOT false-trigger
    res_homo1 = diff_pinyin_sequences("供应猪胴体九百吨", "供应猪冻体九百吨")
    assert res_homo1["flagged"] is False
    res_homo2 = diff_pinyin_sequences("山东日照莒县调查组", "山东日照举线调查组")
    assert res_homo2["flagged"] is False


def test_synthesize_voiceover_trims_retry_and_skips_caching_persistent_dropout(tmp_path: Path) -> None:
    # Mock TTS script that always produces an interior 0.26s dropout flanked by 0.5s leading/trailing silence
    mock_tts = tmp_path / "mock_tts.py"
    mock_tts.write_text(
        "import argparse, json, wave, numpy as np\n"
        "from pathlib import Path\n"
        "ap = argparse.ArgumentParser()\n"
        "ap.add_argument('--text-file'); ap.add_argument('--voice'); ap.add_argument('--speed');\n"
        "ap.add_argument('--pause-ms'); ap.add_argument('--out'); ap.add_argument('--timeline');\n"
        "a = ap.parse_args()\n"
        "sr = 24000\n"
        "def mk(d, amp):\n"
        "    n = int(round(d * sr))\n"
        "    return np.zeros(n, dtype=np.int16) if amp <= 0 else (amp * np.sin(2*np.pi*220*np.arange(n)/sr) * 32767).astype(np.int16)\n"
        "sig = np.concatenate([mk(0.5, 0.0), mk(0.6, 0.25), mk(0.26, 0.0), mk(0.6, 0.25), mk(0.5, 0.0)])\n"
        "with wave.open(a.out, 'wb') as wf:\n"
        "    wf.setnchannels(1); wf.setsampwidth(2); wf.setframerate(sr); wf.writeframes(sig.tobytes())\n"
        "Path(a.timeline).write_text(json.dumps({'duration': len(sig)/sr, 'sentences': [{'i':0,'a':0.5,'b':1.96,'text':'t'}]}), encoding='utf-8')\n",
        encoding="utf-8",
    )
    vo = tmp_path / "vo_lines.txt"
    vo.write_text("没有停顿的一句测试文本。 || 没有停顿的一句测试文本。\n", encoding="utf-8")
    out_wav = tmp_path / "vo.wav"
    out_tl = tmp_path / "timeline.json"
    cache_dir = tmp_path / "tts_cache"

    synthesize_voiceover(
        vo,
        out_wav,
        out_tl,
        tts_python=sys.executable,
        tts_script=str(mock_tts),
        cache_dir=cache_dir,
    )
    assert out_wav.is_file()
    # Retry audio MUST have been trimmed by r_tl [0.5, 1.96] -> ~1.46s (NOT 2.46s untrimmed!)
    tl_obj = json.loads(out_tl.read_text(encoding="utf-8"))
    dur = float(tl_obj["sentences"][0]["b"]) - float(tl_obj["sentences"][0]["a"])
    assert 1.35 <= dur <= 1.60, f"expected trimmed ~1.46s, got {dur}"
    # Persistent dropout audio MUST NOT pollute permanent tts_cache
    assert list(cache_dir.glob("*.wav")) == []
    audit = json.loads((tmp_path / "audio_audit.json").read_text(encoding="utf-8"))
    assert audit["flagged_count"] == 1


def test_subtitle_align_ultra_short_group_never_inverts_and_maps_spoken_to_display() -> None:
    # 1. Ultra-short 0.35s group with 3 clauses -> strict a < b monotonic bounds
    clauses_short = [
        {"i": 0, "text": "短甲", "a": 1.0, "b": 1.12},
        {"i": 1, "text": "短乙", "a": 1.12, "b": 1.24},
        {"i": 2, "text": "短丙", "a": 1.24, "b": 1.35},
    ]
    words_short = [("短甲", 1.0, 1.10), ("短乙", 1.10, 1.22), ("短丙", 1.22, 1.35)]
    out_short = _align_group_clauses_from_words(clauses_short, words_short, 1.0, 1.35, lead_sec=0.05)
    assert all(c["a"] < c["b"] for c in out_short), out_short
    assert out_short[0]["a"] == 1.0 and out_short[-1]["b"] == 1.35

    # 2. Spoken-vs-display length shift (digits/percent expanded in spoken_text)
    clauses_dual = [
        {"i": 0, "text": "2026年12月20日", "spoken_text": "二零二六年十二月二十日", "a": 0.0, "b": 2.0},
        {"i": 1, "text": "税率达222%", "spoken_text": "税率达百分之两百二十二", "a": 2.0, "b": 5.0},
    ]
    words_dual = [
        ("二零二六年十二月二十日", 0.0, 2.6),
        ("税率达百分之两百二十二", 2.8, 5.0),
    ]
    out_dual = _align_group_clauses_from_words(clauses_dual, words_dual, 0.0, 5.0, lead_sec=0.10)
    # Display text must stay completely untouched; boundary should shift near 2.6-2.7s (not stuck at 2.0s)
    assert out_dual[0]["text"] == "2026年12月20日"
    assert out_dual[1]["text"] == "税率达222%"
    assert 2.4 <= out_dual[0]["b"] <= 2.8
    assert out_dual[0]["b"] == out_dual[1]["a"]

    # 3. Large spoken-vs-display length shift (8%到10% <-> 百分之八至百分之十)
    clauses_pct = [
        {"i": 0, "text": "信用评分占比8%到10%", "spoken_text": "信用评分占比百分之八至百分之十", "a": 0.0, "b": 2.2},
        {"i": 1, "text": "明显偏向本地企业", "spoken_text": "明显偏向本地企业", "a": 2.2, "b": 4.2},
    ]
    words_pct = [
        ("信用评分占比百分之八至百分之十", 0.0, 2.75),
        ("明显偏向本地企业", 2.90, 4.2),
    ]
    out_pct = _align_group_clauses_from_words(clauses_pct, words_pct, 0.0, 4.2, lead_sec=0.10)
    assert out_pct[0]["text"] == "信用评分占比8%到10%"
    assert 2.60 <= out_pct[0]["b"] <= 2.90
    assert out_pct[0]["b"] == out_pct[1]["a"]


def test_detect_intraword_prosody_splits_catches_midword_and_filters_noise() -> None:
    from citeline.produce.subtitle_align import detect_intraword_prosody_splits

    # With jieba + custom pronunciation dict:
    # - intra-word split inside "病害" (病->害 gap=0.24s) -> HIT
    # - intra-word split inside custom-dict "飞行检查" (行->检 gap=0.20s) -> HIT
    # - intra-word split inside "屠宰" (屠->宰 gap=0.22s) -> HIT
    # - punctuation pause after comma (0.35s) -> SKIP
    # - inter-word phrasing pauses ("支付|直达", "企业|发出了", "国务院令|第74")
    #   even at 0.32s -> SKIP (0 false positives)
    text = "归病害猪，转移支付直达。飞行检查三家企业发出了通知，国务院令第742号，每头600元到960元屠宰。"
    aligned = [
        ("归", 0.00, 0.15),
        ("病", 0.15, 0.30),
        ("害", 0.54, 0.70),  # gap=0.24s inside 病害 -> HIT
        ("猪", 0.70, 0.85),
        ("转", 1.20, 1.35),  # gap=0.35s after comma -> SKIP
        ("移", 1.35, 1.50),
        ("支", 1.50, 1.65),
        ("付", 1.65, 1.80),
        ("直", 2.12, 2.25),  # gap=0.32s inter-word 支付|直达 -> SKIP
        ("达", 2.25, 2.40),
        ("飞", 2.60, 2.75),
        ("行", 2.75, 2.90),
        ("检", 3.10, 3.25),  # gap=0.20s inside custom-dict 飞行检查 -> HIT
        ("查", 3.25, 3.40),
        ("三", 3.50, 3.65),
        ("家", 3.65, 3.80),
        ("企", 3.80, 3.95),
        ("业", 3.95, 4.10),
        ("发", 4.42, 4.55),  # gap=0.32s inter-word 企业|发出 -> SKIP
        ("出", 4.55, 4.70),
        ("了", 4.70, 4.85),
        ("通", 4.85, 5.00),
        ("知", 5.00, 5.15),
        ("国", 5.30, 5.45),
        ("务", 5.45, 5.60),
        ("院", 5.60, 5.75),
        ("令", 5.75, 5.90),
        ("第", 6.22, 6.35),  # gap=0.32s inter-word 国务院令|第 -> SKIP
        ("742", 6.35, 6.65),
        ("号", 6.65, 6.80),
        ("每", 7.00, 7.15),
        ("头", 7.15, 7.30),
        ("600", 7.30, 7.60),
        ("元", 7.60, 7.75),
        ("到", 7.76, 7.90),
        ("960", 7.90, 8.20),
        ("元", 8.20, 8.35),
        ("屠", 8.35, 8.50),
        ("宰", 8.72, 8.85),  # gap=0.22s inside 屠宰 -> HIT
    ]
    alerts = detect_intraword_prosody_splits(text, aligned)
    words = [a["word"] for a in alerts]
    snips = [a["snippet"] for a in alerts]
    assert words == ["病害", "飞行检查", "屠宰"], alerts
    assert any("病|害" in s for s in snips), alerts
    assert any("行|检" in s for s in snips), alerts
    assert any("屠|宰" in s for s in snips), alerts
    assert not any("付|直" in s for s in snips), alerts
    assert not any("业|发" in s for s in snips), alerts
    assert not any("令|第" in s for s in snips), alerts


def test_synthesize_voiceover_persists_pinyin_asr_audit_and_renders_handoff_b_column(tmp_path: Path) -> None:
    """Offline regression test: pinyin ASR anomalies persist into audio_audit.json and surface in 02_video_review.md B-column."""
    from citeline.produce.audio_audit import format_pinyin_mismatches
    from citeline.produce.handoff import write_video_handoff

    # Mock TTS script that synthesizes 2 clean 1.5s utterances
    mock_tts = tmp_path / "mock_tts_clean.py"
    mock_tts.write_text(
        "import argparse, json, wave, numpy as np\n"
        "from pathlib import Path\n"
        "ap = argparse.ArgumentParser()\n"
        "ap.add_argument('--text-file'); ap.add_argument('--voice'); ap.add_argument('--speed');\n"
        "ap.add_argument('--pause-ms'); ap.add_argument('--out'); ap.add_argument('--timeline');\n"
        "a = ap.parse_args()\n"
        "lines = [ln.strip() for ln in Path(a.text_file).read_text(encoding='utf-8').splitlines() if ln.strip()]\n"
        "sr = 24000\n"
        "chunks = []\n"
        "sents = []\n"
        "cur = 0\n"
        "for idx, ln in enumerate(lines):\n"
        "    n = int(round(1.5 * sr))\n"
        "    t = np.arange(n, dtype=np.float32) / sr\n"
        "    sig = (0.25 * np.sin(2 * np.pi * 220 * t) * 32767).astype(np.int16)\n"
        "    chunks.append(sig)\n"
        "    sents.append({'i': idx, 'a': round(cur / sr, 4), 'b': round((cur + n) / sr, 4), 'text': ln.split('||')[0].strip()})\n"
        "    cur += n\n"
        "    if idx < len(lines) - 1:\n"
        "        gap = int(round(0.12 * sr))\n"
        "        chunks.append(np.zeros(gap, dtype=np.int16))\n"
        "        cur += gap\n"
        "full = np.concatenate(chunks)\n"
        "with wave.open(a.out, 'wb') as wf:\n"
        "    wf.setnchannels(1); wf.setsampwidth(2); wf.setframerate(sr); wf.writeframes(full.tobytes())\n"
        "Path(a.timeline).write_text(json.dumps({'duration': cur / sr, 'sentences': sents}, ensure_ascii=False), encoding='utf-8')\n",
        encoding="utf-8",
    )

    video_dir = tmp_path / "video"
    video_dir.mkdir(parents=True, exist_ok=True)
    vo = video_dir / "vo_lines.txt"
    vo.write_text(
        "第一句正常播报。 || 第一句正常播报。\n"
        "应国内产业申请此前启动复审。 || 应国内产业申请此前启动复审。\n",
        encoding="utf-8",
    )
    out_wav = video_dir / "vo.wav"
    out_tl = video_dir / "timeline.json"
    cache_dir = video_dir / "tts_cache"

    def _mock_asr(wav_path: Path, expected_text: str) -> dict:
        assert wav_path.is_file()
        if "此前" in expected_text:
            # Simulate misread 应->因 and swallowed word 此前
            res = diff_pinyin_sequences(expected_text, "因国内产业申请启动复审")
            res["ok"] = True
            return res
        res = diff_pinyin_sequences(expected_text, expected_text)
        res["ok"] = True
        return res

    synthesize_voiceover(
        vo,
        out_wav,
        out_tl,
        tts_python=sys.executable,
        tts_script=str(mock_tts),
        cache_dir=cache_dir,
        pause_ms=260,
        asr_auditor=_mock_asr,
    )

    audit_path = video_dir / "audio_audit.json"
    assert audit_path.is_file()
    audit = json.loads(audit_path.read_text(encoding="utf-8"))
    assert audit["asr_status"] == "completed"
    assert audit["asr_audited_count"] == 2
    assert audit["asr_flagged_count"] == 1
    assert len(audit["asr_anomalies"]) == 1

    row = audit["asr_anomalies"][0]
    assert row["i"] == 1
    assert row["mm_ss"] == "00:02"  # 1.5s + 0.26s = 1.76s -> 00:02
    assert row["a"] >= 1.7
    assert row["wav_name"].endswith(".wav")
    assert Path(row["wav_path"]).is_file()
    assert "ying" in row["reason"] and "yin" in row["reason"]
    assert "此前" in row["reason"]
    assert format_pinyin_mismatches(row["mismatches"])

    # Also verify prosody_splits + asr_anomalies both render cleanly into 02_video_review.md B-column
    audit["prosody_splits"] = [{"word": "内需", "gap_sec": 0.24, "a": 1.2, "text": "内需对经济贡献"}]
    audit_path.write_text(json.dumps(audit, ensure_ascii=False, indent=2), encoding="utf-8")

    handoff_dir = tmp_path / "handoff"
    manifest = {
        "sentences": json.loads(out_tl.read_text(encoding="utf-8"))["sentences"],
        "visual_audit": {"passed": True},
        "loudness_audit": {"integrated_lufs": -14.1},
    }
    review_md = write_video_handoff(
        handoff_dir=handoff_dir,
        video_dir=video_dir,
        episode_id="yinxian_test_asr",
        manifest=manifest,
    )
    md_text = review_md.read_text(encoding="utf-8")
    assert "拼音 ASR 提示" in md_text
    assert "`00:02`" in md_text
    assert "此前" in md_text
    assert row["wav_name"] in md_text
    assert "句内劈词" in md_text
    assert "内需" in md_text


def test_pyproject_has_no_stale_review_or_openai_entries() -> None:
    repo_root = Path(__file__).resolve().parents[1]
    pyproject_text = (repo_root / "pyproject.toml").read_text(encoding="utf-8")
    assert "citeline.review" not in pyproject_text
    assert "openai>=" not in pyproject_text
