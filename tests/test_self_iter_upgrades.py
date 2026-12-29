"""Regression tests for Phase 1 self-iteration upgrades:
- fact_gate: Shenqing/all-female host regexes + quantitative style_metrics
- visual_gate: audit_storyboard_transitions
- renderer: _MotionClipReader EOF last-frame hold & smooth transition state
- commentary/audio: scan_high_risk_pronunciations + build_pronunciation_review_reel
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from unittest.mock import patch

import numpy as np
from PIL import Image

from citeline.commentary.audio import (
    build_pronunciation_review_reel,
    scan_high_risk_pronunciations,
    write_wav_mono,
)
from citeline.commentary.renderer import _MotionClipReader
from citeline.commentary.visual_gate import audit_storyboard_transitions
from citeline.research.fact_gate import compute_corpus_style_baseline, compute_style_metrics, run_fact_gate


def test_fact_gate_shenqing_speaker_and_style_metrics() -> None:
    script = (
        "# 测试稿\n\n"
        "**小夏**：沈清，第一问来了。\n\n"
        "**沈清**：" + "这是一个超过二百字的沈清长段展开，用来验证小夏回合切分不会被沈清覆盖。" * 6 + "\n\n"
        "**小夏**：沈清，第二问来了。\n\n"
        "**小夏**：沈清，第三问来了。\n\n"
        "**小夏**：沈清，第四问来了。\n\n"
        "**沈清**：去年那个被大家反复讨论的特别复杂的关于地方财政的方案终于落地了。\n"
    )
    facts = {"facts": [], "assertions": [], "allowed_spoken_numbers": []}
    report = run_fact_gate(script, facts)
    data = report.to_dict()

    assert report.passed is True
    assert "style_metrics" in data
    sm = data["style_metrics"]
    assert sm["total_spoken_chars"] > 100
    assert sm["long_left_modifier_count"] >= 1
    assert sm["avg_clause_len"] > 0
    assert "sentence_len_cv" in sm

    msgs = [i["message"] for i in data["issues"]]
    # Must catch 4x '沈清，' mechanical name-calling
    assert any("沈清/大维" in m for m in msgs)
    # Must NOT falsely flag 小夏's short turn as >180 chars because 沈清's block followed it
    assert not any("小夏第 2 次出场长达" in m for m in msgs)


def test_compute_corpus_style_baseline(tmp_path: Path) -> None:
    d = tmp_path / "corpus"
    d.mkdir()
    sample = "今天我们看一个具体的账本。地方财政去年少了十亿元。问题卡在哪里？学校老师还在加班。\n" * 20
    (d / "ep001.txt").write_text(sample, encoding="utf-8")
    base = compute_corpus_style_baseline(d, max_files=10)
    assert base["files_analyzed"] == 1
    assert base["avg_clause_len"] > 0
    assert base["avg_spoken_chars"] > 500


def test_motion_clip_reader_eof_holds_last_frame(tmp_path: Path) -> None:
    reader = _MotionClipReader(tmp_path / "dummy.mp4", width=16, height=16, fps=10)
    frame_bytes = 16 * 16 * 3
    fake_raw = bytes([120] * frame_bytes)

    class _FakeStdout:
        def __init__(self) -> None:
            self.calls = 0

        def read(self, n: int) -> bytes:
            self.calls += 1
            return fake_raw if self.calls == 1 else b""

        def close(self) -> None:
            pass

    class _FakeProc:
        def __init__(self) -> None:
            self.stdout = _FakeStdout()

        def poll(self) -> int:
            return 0

        def wait(self, timeout: int = 5) -> int:
            return 0

    with patch("subprocess.Popen", return_value=_FakeProc()):
        f1 = reader.read_frame()
        f2 = reader.read_frame()
        f3 = reader.read_frame()

    assert f1 is not None
    assert f2 is not None
    assert f3 is not None
    assert reader.eof_hold_frames == 2
    assert f2.size == (16, 16)
    reader.close()


def test_audit_storyboard_transitions_detects_gaps_missing_and_valid_clips(tmp_path: Path) -> None:
    ep = tmp_path / "ep"
    (ep / "cards").mkdir(parents=True)
    img_p = ep / "cards" / "c1.png"
    Image.new("RGB", (1920, 1080), (45, 41, 56)).save(img_p)

    # Gap + missing asset
    bad_sb = {
        "shots": [
            {"from_s": 1, "to_s": 2, "asset": "cards/c1.png"},
            {"from_s": 4, "to_s": 5, "asset": "cards/missing.png"},
        ]
    }
    res_bad = audit_storyboard_transitions(bad_sb, ep)
    assert res_bad["passed"] is False
    assert any("gap=" in f for f in res_bad["fails"])
    assert any("missing_asset=" in f for f in res_bad["fails"])

    # Valid static shots
    good_sb = {
        "shots": [
            {"from_s": 1, "to_s": 3, "asset": "cards/c1.png"},
        ]
    }
    manifest = {
        "sentences": [
            {"tts_group": "S001", "a": 0.0, "b": 4.0},
            {"tts_group": "S002", "a": 4.2, "b": 8.0},
            {"tts_group": "S003", "a": 8.2, "b": 12.0},
        ]
    }
    res_good = audit_storyboard_transitions(good_sb, ep, manifest=manifest)
    assert res_good["passed"] is True
    assert res_good["fail_count"] == 0
    assert "rhythm_audit" in res_good


def test_audit_storyboard_transitions_probes_short_motion_clip(tmp_path: Path) -> None:
    ep = tmp_path / "ep"
    (ep / "motion").mkdir(parents=True)
    clip = ep / "motion" / "short.mp4"
    # Create a real 1.0s 1920x1080 mp4 if ffmpeg is available
    proc = subprocess.run(
        [
            "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
            "-f", "lavfi", "-i", "color=c=#2D2938:s=1920x1080:d=1.0:r=30",
            "-c:v", "libx264", "-pix_fmt", "yuv420p", str(clip),
        ],
        check=False,
    )
    if proc.returncode != 0 or not clip.is_file():
        return

    sb = {"shots": [{"from_s": 1, "to_s": 2, "motion_clip": "motion/short.mp4", "stage_mode": "fullbleed"}]}
    manifest = {
        "sentences": [
            {"tts_group": "S001", "a": 0.0, "b": 2.5},
            {"tts_group": "S002", "a": 2.6, "b": 5.5},
        ]
    }
    res = audit_storyboard_transitions(sb, ep, manifest=manifest)
    assert res["passed"] is True
    assert res["warning_count"] == 1
    assert any("motion_clip_short" in w for w in res["warnings"])
    assert res["motion_clip_checks"][0]["eof_hold_sec"] > 1.5


def test_scan_high_risk_pronunciations_and_review_reel(tmp_path: Path) -> None:
    items = [
        {"id": "S001", "speaker": "xiaoxia", "speaker_cn": "小夏", "display": "今天聊一个常见话题。"},
        {"id": "S002", "speaker": "shenqing", "speaker_cn": "沈清", "display": "韩国PISA和hagwon补习班值得对照。"},
        {"id": "S003", "speaker": "shenqing", "speaker_cn": "沈清", "display": "地方把成本转嫁给双职工家庭。"},
    ]
    flagged = scan_high_risk_pronunciations(items)
    keys = [f["key"] for f in flagged]
    assert "S001" not in keys
    assert "S002" in keys
    assert "S003" in keys
    s2 = next(f for f in flagged if f["key"] == "S002")
    assert "PISA" in s2["matched_terms"]
    assert "hagwon" in s2["matched_terms"]

    sr = 24000
    wav_map = {
        "S001": {"wave": np.full(sr, 0.05, dtype=np.float32), "sr": sr},
        "S002": {"wave": np.full(sr, 0.08, dtype=np.float32), "sr": sr},
        "S003": {"wave": np.full(int(sr * 1.2), 0.06, dtype=np.float32), "sr": sr},
    }
    out_dir = tmp_path / "audio"
    res = build_pronunciation_review_reel(
        out_dir,
        items,
        wav_map,
        sr,
        high_risk_items=flagged,
        asr_anomalies=[{"key": "S003"}],
        audio_audit_items=[],
        item_bounds={"S002": (2.0, 3.0), "S003": (3.5, 4.7)},
    )
    assert res["selected_count"] == 2
    assert res["reel_wav"] is not None and Path(res["reel_wav"]).is_file()
    # ASR anomaly S003 must come BEFORE plain high-risk S002
    assert res["entries"][0]["chunk_id"] == "S003"
    assert res["entries"][1]["chunk_id"] == "S002"
    assert res["duration_sec"] > 2.5
    reel_meta = json.loads(Path(res["reel_json"]).read_text(encoding="utf-8"))
    assert len(reel_meta["entries"]) == 2


def test_remotion_scenes_are_generic_and_support_decimals() -> None:
    repo_root = Path(__file__).resolve().parents[1]
    flow_tsx = (repo_root / "motion_studio" / "src" / "scenes" / "FlowDiagram.tsx").read_text(encoding="utf-8")
    assert "征管后移" not in flow_tsx
    assert "收入判定" not in flow_tsx
    assert "edgeLabels" in flow_tsx
    assert "isBottom" in flow_tsx

    ledger_tsx = (repo_root / "motion_studio" / "src" / "scenes" / "ProgressiveLedger.tsx").read_text(encoding="utf-8")
    assert "decimals?: number" in ledger_tsx
    assert "toFixed(decimals)" in ledger_tsx


def test_qwen3_safe_batch_size_avoids_8gb_thrashing() -> None:
    from citeline.audio.qwen3_tts_cli import compute_safe_batch_size

    assert compute_safe_batch_size(4, 512, vram_gib=8.0) == 1
    assert compute_safe_batch_size(4, 340, vram_gib=8.0) == 2
    assert compute_safe_batch_size(4, 200, vram_gib=8.0) == 4
    assert compute_safe_batch_size(4, 512, vram_gib=24.0) == 4


def test_review_reel_ranks_real_asr_mismatches_and_skips_homophones(tmp_path: Path) -> None:
    sr = 24000
    items = [
        {"id": "S001", "speaker_cn": "小夏", "display": "纯同音误报句"},
        {"id": "S002", "speaker_cn": "沈清", "display": "低错配率句子"},
        {"id": "S003", "speaker_cn": "沈清", "display": "高错配率句子"},
    ]
    wav_map = {it["id"]: {"wave": np.full(sr, 0.05, dtype=np.float32), "sr": sr} for it in items}
    res = build_pronunciation_review_reel(
        tmp_path,
        items,
        wav_map,
        sr,
        asr_anomalies=[
            {"key": "S001", "asr": {"mismatch_ratio": 0.0}},
            {"key": "S002", "asr": {"mismatch_ratio": 0.03}},
            {"key": "S003", "asr": {"mismatch_ratio": 0.14}},
        ],
    )
    ids = [e["chunk_id"] for e in res["entries"]]
    assert ids == ["S003", "S002"]



