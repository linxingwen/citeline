"""Regression tests for tail-cutoff auditing and Qwen3-TTS auto-retry loop."""

from __future__ import annotations

import json
import sys
import wave
from pathlib import Path

import numpy as np

from citeline.produce.audio_audit import audit_tts_audio
from citeline.produce.tts_pipeline import synthesize_voiceover


def _write_pcm_wav(path: Path, samples: np.ndarray, sr: int = 24000) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    pcm = np.clip(samples, -1.0, 1.0)
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sr)
        wf.writeframes((pcm * 32767.0).astype(np.int16).tobytes())
    return path


def _make_bad_tail_clip(sr: int = 24000) -> np.ndarray:
    t = np.arange(int(sr * 1.2), dtype=np.float32) / sr
    speech = 0.25 * np.sin(2.0 * np.pi * 260.0 * t)
    tail_zero = np.zeros(int(sr * 0.02), dtype=np.float32)
    return np.concatenate([speech, tail_zero]).astype(np.float32)


def _make_good_tail_clip(sr: int = 24000) -> np.ndarray:
    t = np.arange(int(sr * 1.2), dtype=np.float32) / sr
    speech = 0.25 * np.sin(2.0 * np.pi * 260.0 * t)
    fade_n = int(sr * 0.08)
    speech[-fade_n:] *= 0.5 * (1.0 + np.cos(np.pi * np.linspace(0.0, 1.0, fade_n, dtype=np.float32)))
    tail_zero = np.zeros(int(sr * 0.18), dtype=np.float32)
    return np.concatenate([speech, tail_zero]).astype(np.float32)


def test_audit_tts_audio_flags_tail_cutoff_and_passes_smooth_decay(tmp_path: Path) -> None:
    bad_wav = _write_pcm_wav(tmp_path / "bad_tail.wav", _make_bad_tail_clip())
    good_wav = _write_pcm_wav(tmp_path / "good_tail.wav", _make_good_tail_clip())

    res_bad = audit_tts_audio(bad_wav, "这是一句测试句。", engine="qwen3_tts", key="bad1")
    assert res_bad["flagged"] is True
    assert res_bad["tail_cutoff"]["flagged"] is True
    assert "tail_cutoff" in res_bad["reason"]

    res_good = audit_tts_audio(good_wav, "这是一句测试句。", engine="qwen3_tts", key="good1")
    assert res_good["flagged"] is False
    assert res_good["tail_cutoff"]["flagged"] is False
    assert res_good["reason"] == ""


def test_qwen3_tts_retries_with_new_seed_on_tail_cutoff_and_caches_clean_retry(tmp_path: Path) -> None:
    seed_log = tmp_path / "seeds.json"
    mock_cli = tmp_path / "mock_qwen3_cli.py"
    mock_cli.write_text(
        "import argparse, json, wave, numpy as np\n"
        "from pathlib import Path\n"
        "ap = argparse.ArgumentParser()\n"
        "ap.add_argument('--text-file'); ap.add_argument('--voice'); ap.add_argument('--ref-text', default='');\n"
        "ap.add_argument('--pause-ms', type=int, default=260); ap.add_argument('--temperature', default='0.45');\n"
        "ap.add_argument('--subtalker-temperature', default='0.40'); ap.add_argument('--out'); ap.add_argument('--timeline');\n"
        "ap.add_argument('--speed', default='1.0'); ap.add_argument('--cache-root', default='');\n"
        "ap.add_argument('--seed', type=int, default=42);\n"
        "a = ap.parse_args()\n"
        f"log_p = Path({str(seed_log)!r})\n"
        "seen = json.loads(log_p.read_text(encoding='utf-8')) if log_p.is_file() else []\n"
        "seen.append(a.seed)\n"
        "log_p.write_text(json.dumps(seen), encoding='utf-8')\n"
        "sr = 24000\n"
        "t = np.arange(int(sr * 1.4), dtype=np.float32) / sr\n"
        "speech = 0.25 * np.sin(2.0 * np.pi * 260.0 * t)\n"
        "if a.seed == 42:\n"
        "    sig = np.concatenate([speech, np.zeros(int(sr * 0.02), dtype=np.float32)])\n"
        "else:\n"
        "    fade_n = int(sr * 0.08)\n"
        "    speech[-fade_n:] *= 0.5 * (1.0 + np.cos(np.pi * np.linspace(0.0, 1.0, fade_n, dtype=np.float32)))\n"
        "    sig = np.concatenate([speech, np.zeros(int(sr * 0.18), dtype=np.float32)])\n"
        "with wave.open(a.out, 'wb') as wf:\n"
        "    wf.setnchannels(1); wf.setsampwidth(2); wf.setframerate(sr)\n"
        "    wf.writeframes((np.clip(sig, -1.0, 1.0) * 32767.0).astype(np.int16).tobytes())\n"
        "Path(a.timeline).write_text(json.dumps({'duration': len(sig)/sr, 'sentences': [{'i': 0, 'a': 0.0, 'b': len(sig)/sr, 'text': 't'}]}), encoding='utf-8')\n",
        encoding="utf-8",
    )

    ref_wav = _write_pcm_wav(tmp_path / "ref.wav", _make_good_tail_clip())
    vo = tmp_path / "vo_lines.txt"
    vo.write_text("第一句尾音截断重试测试。 || 第一句尾音截断重试测试。\n", encoding="utf-8")
    out_wav = tmp_path / "vo.wav"
    out_tl = tmp_path / "timeline.json"
    cache_dir = tmp_path / "tts_cache"

    synthesize_voiceover(
        vo,
        out_wav,
        out_tl,
        tts_engine="qwen3_tts",
        tts_python=sys.executable,
        tts_script=str(mock_cli),
        tts_ref_wav=str(ref_wav),
        tts_ref_text="参考音频",
        speed=1.0,
        cache_dir=cache_dir,
    )

    seeds = json.loads(seed_log.read_text(encoding="utf-8"))
    assert len(seeds) == 2
    assert seeds[0] == 42
    assert seeds[1] != 42
    assert len(list(cache_dir.glob("*.wav"))) == 1
    audit = json.loads((tmp_path / "audio_audit.json").read_text(encoding="utf-8"))
    assert audit["flagged_count"] == 0
    assert audit["items"] == []


def test_qwen3_tts_records_persistent_tail_cutoff_in_audio_audit_items(tmp_path: Path) -> None:
    seed_log = tmp_path / "seeds_persist.json"
    mock_cli = tmp_path / "mock_qwen3_bad.py"
    mock_cli.write_text(
        "import argparse, json, wave, numpy as np\n"
        "from pathlib import Path\n"
        "ap = argparse.ArgumentParser()\n"
        "ap.add_argument('--text-file'); ap.add_argument('--voice'); ap.add_argument('--ref-text', default='');\n"
        "ap.add_argument('--pause-ms', type=int, default=260); ap.add_argument('--temperature', default='0.45');\n"
        "ap.add_argument('--subtalker-temperature', default='0.40'); ap.add_argument('--out'); ap.add_argument('--timeline');\n"
        "ap.add_argument('--speed', default='1.0'); ap.add_argument('--cache-root', default='');\n"
        "ap.add_argument('--seed', type=int, default=42);\n"
        "a = ap.parse_args()\n"
        f"log_p = Path({str(seed_log)!r})\n"
        "seen = json.loads(log_p.read_text(encoding='utf-8')) if log_p.is_file() else []\n"
        "seen.append(a.seed)\n"
        "log_p.write_text(json.dumps(seen), encoding='utf-8')\n"
        "sr = 24000\n"
        "t = np.arange(int(sr * 1.4), dtype=np.float32) / sr\n"
        "speech = 0.25 * np.sin(2.0 * np.pi * 260.0 * t)\n"
        "sig = np.concatenate([speech, np.zeros(int(sr * 0.02), dtype=np.float32)])\n"
        "with wave.open(a.out, 'wb') as wf:\n"
        "    wf.setnchannels(1); wf.setsampwidth(2); wf.setframerate(sr)\n"
        "    wf.writeframes((np.clip(sig, -1.0, 1.0) * 32767.0).astype(np.int16).tobytes())\n"
        "Path(a.timeline).write_text(json.dumps({'duration': len(sig)/sr, 'sentences': [{'i': 0, 'a': 0.0, 'b': len(sig)/sr, 'text': 't'}]}), encoding='utf-8')\n",
        encoding="utf-8",
    )

    ref_wav = _write_pcm_wav(tmp_path / "ref.wav", _make_good_tail_clip())
    vo = tmp_path / "vo_lines.txt"
    vo.write_text("持续尾音截断测试句。 || 持续尾音截断测试句。\n", encoding="utf-8")
    out_wav = tmp_path / "vo.wav"
    out_tl = tmp_path / "timeline.json"
    cache_dir = tmp_path / "tts_cache"

    synthesize_voiceover(
        vo,
        out_wav,
        out_tl,
        tts_engine="qwen3_tts",
        tts_python=sys.executable,
        tts_script=str(mock_cli),
        tts_ref_wav=str(ref_wav),
        tts_ref_text="参考音频",
        speed=1.0,
        cache_dir=cache_dir,
    )

    seeds = json.loads(seed_log.read_text(encoding="utf-8"))
    assert len(seeds) == 3
    assert len(set(seeds)) == 3
    assert list(cache_dir.glob("*.wav")) == []
    assert len(list((cache_dir / "_flagged").glob("*.wav"))) == 1

    audit = json.loads((tmp_path / "audio_audit.json").read_text(encoding="utf-8"))
    assert audit["flagged_count"] == 1
    item = audit["items"][0]
    assert item["flagged"] is True
    assert item["tail_cutoff"]["flagged"] is True
    assert "tail_cutoff" in item["reason"]
