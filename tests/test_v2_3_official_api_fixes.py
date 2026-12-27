"""Regression tests for Citeline v2.3 official API fixes."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

from citeline.audio import qwen3_worker
from citeline.audio.indextts_cli import merge_short_indextts_sentences
from citeline.produce import audio_audit, renderer, subtitle_align
from citeline.produce.profiles import DEEP_DIVE_PROFILE, REFERENCE_PROFILE
from citeline.produce.remotion_cards import build_remotion_props_for_card
from citeline.schema.models import VisualDataCardSpec


def test_merge_short_indextts_sentences_respects_plain_len() -> None:
    sents = [
        "12月26日，国家文物局在北京举行发布会。",
        "子弹库战国帛书第一卷回归祖国，三卷全部合璧。",
        "2025年5月，第二第三卷已先行返<还|HUAN2>。",
        "好的，本期引线简报就是这些，我们下期再见。",
    ]
    merged = merge_short_indextts_sentences(sents, max_chars=50)
    assert len(merged) == 2
    assert "举行发布会。" in merged[0] and "三卷全部合璧。" in merged[0]
    assert "返<还|HUAN2>" in merged[1] and "下期再见。" in merged[1]

    # Disabled when max_chars <= 0
    assert merge_short_indextts_sentences(sents, max_chars=0) == sents


def test_qwen3_worker_batch_align_and_asr_context(tmp_path: Path, monkeypatch) -> None:
    seen_asr_kwargs: list[dict] = []
    seen_align_calls: list[tuple] = []

    class FakeASR:
        @classmethod
        def from_pretrained(cls, *a, **kw):
            return cls()

        def transcribe(self, **kw):
            seen_asr_kwargs.append(kw)
            return [SimpleNamespace(text=f"ok_{i}") for i in range(len(kw["audio"]))]

    class FakeAligner:
        @classmethod
        def from_pretrained(cls, *a, **kw):
            return cls()

        def align(self, **kw):
            seen_align_calls.append((kw["audio"], kw["text"], kw["language"]))
            return [[SimpleNamespace(text="词", start_time=0.0, end_time=0.5)] for _ in kw["audio"]]

    import sys

    fake_torch = SimpleNamespace(
        cuda=SimpleNamespace(is_available=lambda: False),
        bfloat16="bf16",
        float32="fp32",
    )
    fake_qwen = SimpleNamespace(Qwen3ASRModel=FakeASR, Qwen3ForcedAligner=FakeAligner)
    monkeypatch.setitem(sys.modules, "torch", fake_torch)
    monkeypatch.setitem(sys.modules, "qwen_asr", fake_qwen)
    monkeypatch.setattr(qwen3_worker, "resolve_local_hf_snapshot", lambda model_id: None)

    in_asr = tmp_path / "asr_in.json"
    out_asr = tmp_path / "asr_out.json"
    in_asr.write_text(
        json.dumps(
            {
                "context": "吃空饷、子弹库、引线",
                "items": [{"key": "k1", "wav_path": "a.wav"}, {"key": "k2", "wav_path": "b.wav"}],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    assert qwen3_worker._run_asr(in_asr, out_asr, "Qwen/Qwen3-ASR-0.6B") == 0
    assert seen_asr_kwargs and seen_asr_kwargs[0]["context"] == "吃空饷、子弹库、引线"
    assert len(seen_asr_kwargs[0]["audio"]) == 2

    in_al = tmp_path / "al_in.json"
    out_al = tmp_path / "al_out.json"
    in_al.write_text(
        json.dumps(
            {
                "items": [
                    {"group_id": "g1", "wav_path": "1.wav", "text": "第一句"},
                    {"group_id": "g2", "wav_path": "2.wav", "text": "第二句"},
                ]
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    assert qwen3_worker._run_align(in_al, out_al, "Qwen/Qwen3-ForcedAligner-0.6B") == 0
    assert len(seen_align_calls) == 1
    assert seen_align_calls[0][0] == ["1.wav", "2.wav"]
    assert seen_align_calls[0][2] == ["Chinese", "Chinese"]
    data = json.loads(out_al.read_text(encoding="utf-8"))
    assert "g1" in data["groups"] and "g2" in data["groups"]


def test_subtitle_align_prefers_cuda_subprocess_over_inproc(tmp_path: Path, monkeypatch) -> None:
    import wave

    wav_p = tmp_path / "vo.wav"
    with wave.open(str(wav_p), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(16000)
        wf.writeframes(b"\x00\x00" * 32000)

    fake_gpu_py = tmp_path / "gpu_python.exe"
    fake_gpu_py.write_bytes(b"")

    called_cmds: list[list[str]] = []

    def fake_run(cmd, **kw):
        called_cmds.append(cmd)
        out_idx = cmd.index("--out-json") + 1
        Path(cmd[out_idx]).write_text(
            json.dumps(
                {
                    "device": "cuda",
                    "groups": {
                        "0": [
                            ["第", 0.0, 0.3],
                            ["一", 0.3, 0.6],
                            ["第", 0.8, 1.1],
                            ["二", 1.1, 1.4],
                        ]
                    },
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    monkeypatch.setattr(subprocess, "run", fake_run)
    manifest = {
        "duration": 2.0,
        "sentences": [
            {"a": 0.0, "b": 0.8, "chapter_id": "c1", "tts_group": 1, "text": "第一"},
            {"a": 0.8, "b": 1.6, "chapter_id": "c1", "tts_group": 1, "text": "第二"},
        ],
    }
    _m, stats = subtitle_align._align_manifest_with_qwen3(
        manifest,
        wav_p,
        gpu_python=str(fake_gpu_py),
    )
    assert called_cmds, "Expected isolated CUDA worker subprocess to be invoked first"
    assert called_cmds[0][0] == str(fake_gpu_py)
    assert stats["aligned"] is True
    assert stats["device"] == "cuda"


def test_audio_audit_hotword_context() -> None:
    ctx = audio_audit.build_asr_hotword_context(max_chars=120)
    assert ctx
    assert len(ctx) <= 120
    assert "引线" in ctx or "吃空饷" in ctx or "央行" in ctx


def test_nvenc_constant_quality_and_remotion_dynamic_dimensions(monkeypatch) -> None:
    mock_probe = MagicMock(return_value=SimpleNamespace(returncode=0))
    monkeypatch.setattr(subprocess, "run", mock_probe)
    enc = renderer._detect_video_encoder()
    assert "-c:v" in enc and "h264_nvenc" in enc
    assert "-rc" in enc and "vbr" in enc
    assert "-b:v" in enc and "0" in enc

    spec = VisualDataCardSpec(
        card_id="t_demo",
        card_type="bar_chart",
        title="注销牌照构成",
        subtitle="截至12月25日",
        note="60% (9/15)",
        source_attribution="第一财经",
        series=[
            {"label": "储值账户Ⅱ类", "value": 9, "unit": "家", "style": "highlight"},
            {"label": "其他类别", "value": 6, "unit": "家"},
        ],
    )
    comp_id, ref_props = build_remotion_props_for_card(spec, profile=REFERENCE_PROFILE, duration_sec=6.0)
    assert comp_id == "SubtractiveBarChart"
    assert ref_props["width"] == 1320
    assert ref_props["height"] == 660
    assert ref_props["themeId"] == "reference_paper"

    _, dark_props = build_remotion_props_for_card(spec, profile=DEEP_DIVE_PROFILE, duration_sec=6.0)
    assert dark_props["themeId"] == "commentary_dark"
    assert "width" not in dark_props and "height" not in dark_props
