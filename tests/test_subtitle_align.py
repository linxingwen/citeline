"""Unit tests for Qwen3-ForcedAligner-0.6B and Faster-Whisper unified subtitle alignment."""
from __future__ import annotations

import wave
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from citeline.produce.subtitle_align import (
    _sanitize_aligned_words,
    align_manifest_subtitles,
)


@dataclass
class _FakeAlignToken:
    text: str
    start_time: float
    end_time: float


class _FakeQwen3Aligner:
    """Offline mock of Qwen3ForcedAligner including a zero-duration [t, t] edge case."""

    def align(self, *, audio: str, text: str, language: str = "Chinese"):
        assert Path(audio).is_file()
        assert language == "Chinese"
        # Simulate token timestamps with a zero-duration anomaly in the middle
        return [
            [
                _FakeAlignToken("2026年", 0.05, 0.55),
                _FakeAlignToken("一季度", 0.55, 1.05),
                _FakeAlignToken("财政收入", 1.05, 1.05),  # zero-duration anomaly [t, t]
                _FakeAlignToken("增长", 1.35, 1.75),
                _FakeAlignToken("百分之四点二", 1.80, 2.55),
                _FakeAlignToken("地方本级", 2.80, 3.30),
                _FakeAlignToken("保持稳定", 3.35, 3.90),
            ]
        ]


def _make_dummy_wav(path: Path, duration_sec: float = 4.2, sr: int = 16000) -> Path:
    n = int(duration_sec * sr)
    pcm = (np.zeros(n, dtype=np.int16)).tobytes()
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sr)
        wf.writeframes(pcm)
    return path


def test_sanitize_aligned_words_fixes_zero_duration_and_monotonicity():
    raw = [("甲", 1.0, 1.0), ("乙", 0.9, 1.2), ("丙", 1.2, 1.5)]
    cleaned = _sanitize_aligned_words(raw, group_start=1.0, group_end=2.0, min_span_sec=0.02)
    assert cleaned[0][2] > cleaned[0][1]
    assert cleaned[1][1] >= cleaned[0][2]
    assert cleaned[2][2] <= 2.0


def test_align_manifest_subtitles_qwen3_backend_and_lead(tmp_path: Path):
    wav = _make_dummy_wav(tmp_path / "vo.wav", duration_sec=4.2)
    manifest = {
        "duration_sec": 4.2,
        "sentences": [
            {
                "id": "S001_1",
                "tts_group": "S001",
                "text": "2026年一季度财政收入增长百分之四点二，",
                "full_sentence": "2026年一季度财政收入增长百分之四点二，地方本级保持稳定。",
                "a": 0.0,
                "b": 2.1,
            },
            {
                "id": "S001_2",
                "tts_group": "S001",
                "text": "地方本级保持稳定。",
                "full_sentence": "2026年一季度财政收入增长百分之四点二，地方本级保持稳定。",
                "a": 2.1,
                "b": 4.0,
            },
        ],
    }

    updated, stats = align_manifest_subtitles(
        manifest,
        wav,
        backend="qwen3",
        lead_sec=0.12,
        qwen_aligner_model=_FakeQwen3Aligner(),
    )
    assert stats["aligned"] is True
    assert stats["backend"] == "qwen3"
    assert stats["adjusted_groups"] == 1
    # Boundary should move near ~2.68s (between 2.55 and 2.80 with 0.12s lead) instead of naive 2.1s
    cut = updated["sentences"][0]["b"]
    assert 2.45 <= cut <= 2.75
    assert updated["sentences"][1]["a"] == cut
    assert updated["sentences"][1]["b"] == 4.0
