"""Tests for unified dual-line audio QA: homophone denoising, shared review reel, and handoff fixes."""

from __future__ import annotations

import json
import wave
from pathlib import Path

import numpy as np

from citeline.commentary.audio import (
    build_pronunciation_review_reel as commentary_build_reel,
)
from citeline.commentary.handoff import write_commentary_video_handoff
from citeline.produce.audio_audit import (
    build_pronunciation_review_reel as produce_build_reel,
    diff_pinyin_sequences,
    run_pinyin_asr_audit_for_utterances,
)
from citeline.produce.handoff import write_video_handoff
from citeline.shared.review_reel import (
    build_pronunciation_review_reel as shared_build_reel,
    extract_asr_info,
    is_pure_homophone_asr,
)


def _write_tone_wav(path: Path, dur_sec: float = 0.6, sr: int = 24000, freq: float = 220.0) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    t = np.linspace(0.0, dur_sec, int(round(sr * dur_sec)), endpoint=False, dtype=np.float32)
    pcm = (0.25 * np.sin(2.0 * np.pi * freq * t) * 32767.0).astype(np.int16)
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sr)
        wf.writeframes(pcm.tobytes())
    return path


def test_diff_pinyin_downgrades_pure_homophones_to_info() -> None:
    # Multi-char pure homophone: 时令 vs 十另 (2 consecutive differing chars, same toneless pinyin: shi ling)
    homo = diff_pinyin_sequences("今年四时令来了", "今年四十另来了")
    assert homo["mismatch_ratio"] == 0.0
    assert homo["flagged"] is False
    assert homo["severity"] == "info"
    assert homo["level"] == "同音词复核提示"
    assert homo["homophone_word_warnings"], "must retain homophone details for traceability"

    # Real syllable misread: 应(ying) -> 因(yin) stays flagged as warning
    err = diff_pinyin_sequences("应国内产业申请启动复审", "因国内产业申请启动复审")
    assert err["flagged"] is True
    assert err["severity"] == "warning"
    assert err["mismatch_ratio"] > 0.0

    # Exact match: ok
    ok = diff_pinyin_sequences("今天天气很好", "今天天气很好")
    assert ok["flagged"] is False
    assert ok["severity"] == "ok"
    assert ok["mismatch_ratio"] == 0.0


def test_is_pure_homophone_and_extract_asr_info() -> None:
    flat_homo = {"mismatch_ratio": 0.0, "mismatches": [{"tag": "homophone_replace"}]}
    nested_homo = {"key": "k1", "asr": {"severity": "info", "mismatch_ratio": 0.0}}
    flat_real = {"mismatch_ratio": 0.12, "mismatches": [{"tag": "replace", "expected_py": "ying", "asr_py": "yin"}]}
    nested_real = {"key": "k2", "asr": {"severity": "warning", "mismatch_ratio": 0.15}}

    assert is_pure_homophone_asr(flat_homo) is True
    assert is_pure_homophone_asr(nested_homo) is True
    assert is_pure_homophone_asr(flat_real) is False
    assert is_pure_homophone_asr(nested_real) is False
    assert extract_asr_info(nested_real)["mismatch_ratio"] == 0.15
    assert extract_asr_info(flat_real)["mismatch_ratio"] == 0.12


def test_run_pinyin_asr_audit_filters_homophones_and_builds_review_reel(tmp_path: Path) -> None:
    wav_real = _write_tone_wav(tmp_path / "wavs" / "s1.wav", dur_sec=0.8)
    wav_homo = _write_tone_wav(tmp_path / "wavs" / "s2.wav", dur_sec=0.6)
    reel_dir = tmp_path / "reel_out"

    utterances = [
        {"i": 0, "key": "s1", "text": "应国内产业申请", "spoken_text": "应国内产业申请", "wav_path": str(wav_real), "a": 1.0, "b": 1.8},
        {"i": 1, "key": "s2", "text": "遵循四时令变化", "spoken_text": "遵循四时令变化", "wav_path": str(wav_homo), "a": 2.0, "b": 2.6},
    ]

    def _fake_auditor(wav_p: Path, expected: str) -> dict:
        if wav_p.name == "s1.wav":
            res = diff_pinyin_sequences(expected, "因国内产业申请")
            res["ok"] = True
            return res
        # Deliberately pass flagged=True with mismatch_ratio=0.0 to ensure downgrade guard works
        return {
            "ok": True,
            "flagged": True,
            "mismatch_ratio": 0.0,
            "level": "同音词复核提示",
            "asr_text": "遵循四十令变化",
            "mismatches": [{"tag": "homophone_replace", "expected_chars": "四时令", "expected_py": "si shi ling", "asr_chars": "四十令", "asr_py": "si shi ling"}],
        }

    out = run_pinyin_asr_audit_for_utterances(
        utterances,
        asr_auditor=_fake_auditor,
        review_reel_dir=reel_dir,
        max_reel_sec=45.0,
    )
    assert out["ok"] is True
    assert out["audited_count"] == 2
    assert out["flagged_count"] == 1
    assert out["homophone_info_count"] == 1
    assert [r["key"] for r in out["asr_anomalies"]] == ["s1"]
    assert [r["key"] for r in out["homophone_info_items"]] == ["s2"]
    assert out["homophone_info_items"][0]["severity"] == "info"
    assert out["homophone_info_items"][0]["flagged"] is False

    # Review reel generated with only real misread s1
    assert out["review_reel_wav"] is not None
    assert Path(out["review_reel_wav"]).is_file()
    assert Path(out["review_reel_json"]).is_file()
    idx = json.loads(Path(out["review_reel_json"]).read_text(encoding="utf-8"))
    assert [e["chunk_id"] for e in idx["entries"]] == ["s1"]

    # Gracefully skips creating reel files when only homophones / clean utterances exist
    empty_reel_dir = tmp_path / "empty_reel"
    out_empty = run_pinyin_asr_audit_for_utterances(
        [utterances[1]],
        asr_auditor=_fake_auditor,
        review_reel_dir=empty_reel_dir,
    )
    assert out_empty["flagged_count"] == 0
    assert out_empty["homophone_info_count"] == 1
    assert out_empty["review_reel_wav"] is None
    assert out_empty["review_reel_json"] is None
    assert not (empty_reel_dir / "pronunciation_review_reel.wav").exists()
    assert not (empty_reel_dir / "pronunciation_review_reel.json").exists()


def test_commentary_and_produce_share_review_reel_implementation(tmp_path: Path) -> None:
    assert produce_build_reel is shared_build_reel
    sr = 24000
    items = [
        {"id": "S001", "speaker_cn": "小夏", "display": "纯同音词句子"},
        {"id": "S002", "speaker_cn": "沈清", "display": "真实错读句子"},
    ]
    wav_map = {
        "S001": {"wave": np.full(sr // 2, 0.1, dtype=np.float32)},
        "S002": {"wave": np.full(sr // 2, 0.2, dtype=np.float32)},
    }
    res = commentary_build_reel(
        tmp_path / "comm_reel",
        items,
        wav_map,
        sr,
        asr_anomalies=[
            {"key": "S001", "asr": {"mismatch_ratio": 0.0, "severity": "info"}},
            {"key": "S002", "asr": {"mismatch_ratio": 0.25, "severity": "warning"}},
        ],
        item_bounds={"S001": (0.0, 0.5), "S002": (1.0, 1.5)},
    )
    assert res["selected_count"] == 1
    assert [e["chunk_id"] for e in res["entries"]] == ["S002"]
    assert Path(res["reel_wav"]).is_file()
    assert Path(res["reel_json"]).is_file()


def test_commentary_handoff_reads_asr_anomalies_filters_homophones_and_mounts_reel(tmp_path: Path) -> None:
    ep_dir = tmp_path / "ep_comm_fix"
    aud_dir = ep_dir / "audio"
    aud_dir.mkdir(parents=True)
    hdir = ep_dir / "handoff"

    (aud_dir / "vo_manifest.json").write_text(
        json.dumps({"duration_sec": 90.0, "sentences": []}, ensure_ascii=False),
        encoding="utf-8",
    )
    (aud_dir / "audio_audit.json").write_text(
        json.dumps(
            {
                "flagged_count": 0,
                "items": [
                    {
                        "key": "S001",
                        "speaker_cn": "沈清",
                        "text": "嵌套无reason真实错读",
                        "a": 5.0,
                        "asr": {
                            "flagged": True,
                            "mismatch_ratio": 0.2,
                            "mismatches": [
                                {"tag": "replace", "expected_chars": "应", "expected_py": "ying", "asr_chars": "因", "asr_py": "yin"}
                            ],
                        },
                    }
                ],
                "asr_anomalies": [
                    {
                        "key": "S002",
                        "speaker_cn": "小夏",
                        "text": "扁平结构真实错读",
                        "a": 12.0,
                        "mismatch_ratio": 0.15,
                        "diff": "「胴」(dong)→「同」(tong)",
                    },
                    {
                        "key": "S003",
                        "speaker_cn": "沈清",
                        "text": "嵌套结构顶层错读",
                        "a": 25.0,
                        "asr": {
                            "flagged": True,
                            "mismatch_ratio": 0.18,
                            "asr_text": "转写示例文本",
                        },
                    },
                    {
                        "key": "S004",
                        "speaker_cn": "小夏",
                        "text": "纯同音词噪点应被过滤",
                        "a": 40.0,
                        "mismatch_ratio": 0.0,
                        "severity": "info",
                        "mismatches": [{"tag": "homophone_replace"}],
                    },
                ],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    reel_wav = aud_dir / "pronunciation_review_reel.wav"
    _write_tone_wav(reel_wav, dur_sec=1.5)
    (aud_dir / "pronunciation_review_reel.json").write_text(
        json.dumps(
            {
                "reel_wav": str(reel_wav),
                "duration_sec": 1.5,
                "selected_count": 2,
                "total_candidates": 2,
                "entries": [
                    {"chunk_id": "S002", "reel_a": 0.0, "reel_b": 0.7, "ep_a": 12.0, "ep_b": 12.7, "reasons": ["asr_anomaly"], "text": "扁平结构真实错读"},
                    {"chunk_id": "S003", "reel_a": 1.15, "reel_b": 1.5, "ep_a": 25.0, "ep_b": 25.35, "reasons": ["asr_anomaly"], "text": "嵌套结构顶层错读"},
                ],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    out_path = write_commentary_video_handoff(episode_dir=ep_dir, handoff_dir=hdir, episode_id="ep_comm_fix")
    txt = out_path.read_text(encoding="utf-8")

    # S001 (nested without reason), S002 (flat asr_anomalies), S003 (nested asr_anomalies) MUST appear
    assert "S001" in txt and "「应」(ying)→「因」(yin)" in txt
    assert "S002" in txt and "「胴」(dong)→「同」(tong)" in txt
    assert "S003" in txt and "转写示例文本" in txt
    # S004 pure homophone MUST be filtered out
    assert "S004" not in txt
    assert "纯同音词噪点应被过滤" not in txt
    # Review reel mounted with timestamp index table in B-column
    assert "pronunciation_review_reel.wav" in txt
    assert "`00:00–00:01`" in txt or "`00:00–00:00`" in txt
    assert "`00:12`" in txt and "`00:25`" in txt


def test_produce_handoff_filters_homophones_and_mounts_review_reel(tmp_path: Path) -> None:
    video_dir = tmp_path / "ep_prod" / "video"
    video_dir.mkdir(parents=True)
    hdir = tmp_path / "ep_prod" / "handoff"

    (video_dir / "timeline.json").write_text(json.dumps({"duration": 20.0, "sentences": []}), encoding="utf-8")
    (video_dir / "audio_audit.json").write_text(
        json.dumps(
            {
                "items": [],
                "asr_anomalies": [
                    {"key": "k_real", "text": "真实错读句", "a": 3.0, "mm_ss": "00:03", "mismatch_ratio": 0.2, "diff": "应→因"},
                    {"key": "k_homo", "text": "纯同音词句", "a": 8.0, "mm_ss": "00:08", "mismatch_ratio": 0.0, "severity": "info"},
                ],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    reel_wav = video_dir / "pronunciation_review_reel.wav"
    _write_tone_wav(reel_wav, dur_sec=1.0)
    (video_dir / "pronunciation_review_reel.json").write_text(
        json.dumps(
            {
                "reel_wav": str(reel_wav),
                "duration_sec": 1.0,
                "selected_count": 1,
                "total_candidates": 1,
                "entries": [
                    {"chunk_id": "k_real", "reel_a": 0.0, "reel_b": 1.0, "ep_a": 3.0, "ep_b": 4.0, "reasons": ["asr_anomaly"], "text": "真实错读句"}
                ],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    out = write_video_handoff(
        handoff_dir=hdir,
        video_dir=video_dir,
        episode_id="ep_prod",
        manifest={"duration": 20.0, "visual_audit": {"passed": True}, "sentences": []},
    )
    txt = out.read_text(encoding="utf-8")
    assert "k_real" in txt and "应→因" in txt
    assert "k_homo" not in txt
    assert "纯同音词句" not in txt
    assert "pronunciation_review_reel.wav" in txt
    assert "`00:00–00:01`" in txt
    assert "`00:03`" in txt
