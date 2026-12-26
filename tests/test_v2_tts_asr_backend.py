"""Regression tests for Citeline 2.0 IndexTTS-2.5 & Qwen3-ASR/Aligner backend integration."""

from __future__ import annotations

import json
import subprocess
import wave
from pathlib import Path

from citeline.audio.tts_backend import (
    build_tts_cli_command,
    make_tts_cache_key,
    resolve_tts_backend_config,
)
from citeline.produce.audio_audit import diff_pinyin_sequences, run_pinyin_asr_audit_for_utterances
from citeline.produce.profiles import ShowProfile
from citeline.produce.subtitle_align import _align_manifest_with_qwen3
from citeline.produce.tts_pipeline import synthesize_voiceover
from citeline.shared.audio_utils import (
    compile_tts_spoken_text,
    load_tts_pinyin_overrides,
    strip_tts_inline_pronunciation,
)


def _write_sine_wav(path: Path, dur_sec: float = 2.0, sr: int = 16000) -> None:
    import math
    import struct

    n = int(dur_sec * sr)
    frames = b"".join(struct.pack("<h", int(12000 * math.sin(2.0 * math.pi * 440.0 * i / sr))) for i in range(n))
    path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sr)
        wf.writeframes(frames)


def test_compile_tts_spoken_text_engine_aware() -> None:
    dict_path = Path("config/tts_pronunciation.yaml")
    overrides = load_tts_pinyin_overrides(dict_path)
    assert overrides["押解"] == {"target": "解", "pinyin": "JIE4"}
    assert overrides["少子化"] == {"target": "少", "pinyin": "SHAO3"}

    src = "10年期国债收益率回落，央行会商稳定市场，嫌犯已押解回国，日本少子化持续，绿色出行推进。"

    # IndexTTS-2.5: native inline <字|PINYIN>, 10年期 -> 十年期, zero homophone typos
    idx_out = compile_tts_spoken_text(src, engine="indextts25", pronunciation_dict_path=dict_path)
    assert "十年期" in idx_out
    assert "央<行|HANG2>" in idx_out
    assert "押<解|JIE4>" in idx_out
    assert "<少|SHAO3>子化" in idx_out
    assert "绿色出行" in idx_out
    assert "银航" not in idx_out and "押戒" not in idx_out and "央航" not in idx_out

    # Idempotent: calling twice never double-wraps tags
    assert compile_tts_spoken_text(idx_out, engine="indextts25", pronunciation_dict_path=dict_path) == idx_out

    # Qwen3-TTS: clean Chinese without inline tags or homophone typos
    q_out = compile_tts_spoken_text(src, engine="qwen3_tts", pronunciation_dict_path=dict_path)
    assert "十年期" in q_out
    assert "<" not in q_out and "银航" not in q_out

    # Legacy OmniVoice: keeps homophone replacements untouched
    o_out = compile_tts_spoken_text("央行和银行", engine="omnivoice", pronunciation_dict_path=dict_path)
    assert o_out == "央航和银航"


def test_strip_inline_pronunciation_and_pinyin_diff() -> None:
    annotated = "央<行|HANG2>与押<解|JIE4>以及<少|SHAO3>子化"
    assert strip_tts_inline_pronunciation(annotated) == "央行与押解以及少子化"
    res = diff_pinyin_sequences(annotated, "央行与押解以及少子化")
    assert not res["flagged"]
    assert res["similarity"] == 1.0


def test_tts_backend_config_cmd_and_cache_key_isolation() -> None:
    # Explicit legacy python+script without engine -> stays omnivoice
    legacy = resolve_tts_backend_config(tts_python="py.exe", tts_script="tts.py", voice="female_news_low", speed=0.84)
    assert legacy.engine == "omnivoice"
    k_legacy = make_tts_cache_key(engine="omnivoice", voice_or_ref="female_news_low", speed=0.84, spoken_text="你好")

    idx_cfg = resolve_tts_backend_config(
        engine="indextts25",
        tts_python=r"D:\ai_models\indextts_env\Scripts\python.exe",
        tts_ref_wav="profiles/voices/female_news_low.wav",
        duration_factor=0.90,
        pause_ms=250,
    )
    assert idx_cfg.engine == "indextts25"
    assert idx_cfg.duration_factor == 0.90
    cmd = build_tts_cli_command(idx_cfg, text_file=Path("vo.txt"), out_wav=Path("vo.wav"), out_tl=Path("tl.json"))
    assert "--duration-factor" in cmd and "0.900" in cmd
    assert "--speed" not in cmd

    k_idx_fast = make_tts_cache_key(
        engine="indextts25",
        voice_or_ref="profiles/voices/female_news_low.wav",
        speed=0.81,
        duration_factor=0.90,
        spoken_text="你好",
    )
    k_idx_std = make_tts_cache_key(
        engine="indextts25",
        voice_or_ref="profiles/voices/female_news_low.wav",
        speed=0.81,
        duration_factor=1.00,
        spoken_text="你好",
    )
    assert k_idx_fast != k_legacy
    assert k_idx_fast != k_idx_std


def test_synthesize_voiceover_indextts25_and_qwen3_asr_mocked(tmp_path: Path, monkeypatch) -> None:
    fake_py = tmp_path / "fake_py.exe"
    fake_py.write_text("", encoding="utf-8")
    fake_script = tmp_path / "fake_indextts.py"
    fake_script.write_text("", encoding="utf-8")
    fake_gpu_py = tmp_path / "fake_gpu_py.exe"
    fake_gpu_py.write_text("", encoding="utf-8")
    ref_wav = tmp_path / "ref.wav"
    _write_sine_wav(ref_wav, dur_sec=1.0)

    vo_file = tmp_path / "vo_lines.txt"
    vo_file.write_text(
        "10年期国债收益率回落。 || 10年期国债收益率回落。\n"
        "嫌犯已押解回国。 || 嫌犯已押解回国。\n",
        encoding="utf-8",
    )
    out_wav = tmp_path / "vo.wav"
    out_tl = tmp_path / "timeline.json"
    captured_texts: list[str] = []

    def _fake_run(cmd, **kwargs):
        cmd_s = " ".join(str(x) for x in cmd)
        if "qwen3_worker.py" in cmd_s:
            in_p = Path(cmd[cmd.index("--in-json") + 1])
            out_p = Path(cmd[cmd.index("--out-json") + 1])
            in_obj = json.loads(in_p.read_text(encoding="utf-8"))
            res = [
                {"key": in_obj["items"][0]["key"], "text": "十年期国债收益率回落。"},
                {"key": in_obj["items"][1]["key"], "text": "嫌犯已押解回国。"},
            ]
            out_p.write_text(json.dumps({"device": "cuda", "results": res}, ensure_ascii=False), encoding="utf-8")
            return subprocess.CompletedProcess(cmd, 0, "", "")

        # IndexTTS subprocess
        tf = Path(cmd[cmd.index("--text-file") + 1])
        captured_texts.append(tf.read_text(encoding="utf-8"))
        ow = Path(cmd[cmd.index("--out") + 1])
        ot = Path(cmd[cmd.index("--timeline") + 1])
        _write_sine_wav(ow, dur_sec=4.0)
        ot.write_text(
            json.dumps(
                {
                    "duration": 4.0,
                    "sentences": [
                        {"i": 0, "a": 0.0, "b": 2.0, "text": "10年期国债收益率回落。"},
                        {"i": 1, "a": 2.12, "b": 4.0, "text": "嫌犯已押解回国。"},
                    ],
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        return subprocess.CompletedProcess(cmd, 0, "", "")

    monkeypatch.setattr(subprocess, "run", _fake_run)
    synthesize_voiceover(
        vo_file,
        out_wav,
        out_tl,
        tts_engine="indextts25",
        tts_python=str(fake_py),
        tts_script=str(fake_script),
        tts_ref_wav=str(ref_wav),
        duration_factor=0.90,
        pronunciation_dict_path="config/tts_pronunciation.yaml",
        enable_asr_audit=True,
        asr_engine="qwen3",
        gpu_python=str(fake_gpu_py),
    )

    assert captured_texts and "十年期国债收益率回落" in captured_texts[0]
    assert "押<解|JIE4>" in captured_texts[0]
    audit = json.loads((tmp_path / "audio_audit.json").read_text(encoding="utf-8"))
    assert audit["tts_engine"] == "indextts25"
    assert audit["asr_backend"] == "qwen3_asr"
    assert audit["asr_status"] == "completed"
    assert audit["asr_flagged_count"] == 0


def test_qwen3_align_subprocess_fallback_and_prosody_splits(tmp_path: Path, monkeypatch) -> None:
    import builtins

    fake_gpu_py = tmp_path / "fake_gpu_py.exe"
    fake_gpu_py.write_text("", encoding="utf-8")
    wav_p = tmp_path / "vo.wav"
    _write_sine_wav(wav_p, dur_sec=4.0)

    manifest = {
        "sentences": [
            {"tts_group": 0, "chapter_id": "c1", "text": "紧盯机构的交易行为", "full_sentence": "紧盯机构的交易行为并且稳市", "a": 0.0, "b": 2.0},
            {"tts_group": 0, "chapter_id": "c1", "text": "并且稳市", "full_sentence": "紧盯机构的交易行为并且稳市", "a": 2.0, "b": 4.0},
        ]
    }

    real_import = builtins.__import__

    def _block_qwen_asr(name, *args, **kwargs):
        if name == "qwen_asr":
            raise ImportError("not in main venv")
        return real_import(name, *args, **kwargs)

    def _fake_run(cmd, **kwargs):
        out_p = Path(cmd[cmd.index("--out-json") + 1])
        payload = {
            "device": "cuda",
            "groups": {
                "0": [
                    ["紧盯", 0.0, 0.4],
                    ["机构的", 0.4, 0.9],
                    ["交", 0.9, 1.1],
                    ["易", 1.35, 1.55],  # 0.25s mid-word gap inside 交易
                    ["行为", 1.6, 2.0],
                    ["并且", 2.1, 2.5],
                    ["稳市", 2.5, 3.0],
                ]
            },
        }
        out_p.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        return subprocess.CompletedProcess(cmd, 0, "", "")

    monkeypatch.setattr(builtins, "__import__", _block_qwen_asr)
    monkeypatch.setattr(subprocess, "run", _fake_run)
    _, stats = _align_manifest_with_qwen3(manifest, wav_p, gpu_python=str(fake_gpu_py))
    assert stats["aligned"] is True
    assert stats["backend"] == "qwen3"
    assert stats["device"] == "cuda"
    assert len(stats["prosody_splits"]) >= 1


def test_show_profile_tts_engine_fields() -> None:
    prof = ShowProfile(
        profile_id="test_idx",
        tts_engine="indextts25",
        tts_ref_wav="profiles/voices/female_news_low.wav",
        tts_duration_factor=0.90,
        tts_style_instruct="语速偏快、平淡克制",
        asr_engine="qwen3",
    )
    assert prof.tts_engine == "indextts25"
    assert prof.tts_duration_factor == 0.90
    assert prof.asr_engine == "qwen3"
    # Verify local standalone ASR helper handles empty list cleanly
    empty_res = run_pinyin_asr_audit_for_utterances([], asr_engine="qwen3")
    assert empty_res["asr_backend"] == "none"
