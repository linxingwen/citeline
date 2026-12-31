"""Unit tests for relaxed audio seam defaults and inter-chapter pause stitching."""

from __future__ import annotations

import inspect
import json
import sys
from pathlib import Path

import numpy as np

from citeline.audio.qwen3_tts_cli import build_arg_parser, trim_natural_edges
from citeline.produce.profiles import REFERENCE_PROFILE, ShowProfile
from citeline.produce.tts_pipeline import synthesize_voiceover


def _write_mock_tts(tmp_path: Path, seg_sec: float = 0.5) -> Path:
    mock_tts = tmp_path / "mock_tts_seam.py"
    mock_tts.write_text(
        "import argparse, json, wave, numpy as np\n"
        "from pathlib import Path\n"
        "ap = argparse.ArgumentParser()\n"
        "ap.add_argument('--text-file'); ap.add_argument('--voice'); ap.add_argument('--speed');\n"
        "ap.add_argument('--pause-ms'); ap.add_argument('--out'); ap.add_argument('--timeline');\n"
        "a = ap.parse_args()\n"
        "lines = [ln.strip() for ln in Path(a.text_file).read_text(encoding='utf-8').splitlines() if ln.strip()]\n"
        "sr = 24000\n"
        f"seg_n = int(round({seg_sec!r} * sr))\n"
        "chunks, sents, cur = [], [], 0\n"
        "for idx, ln in enumerate(lines):\n"
        "    t = np.arange(seg_n, dtype=np.float32) / sr\n"
        "    sig = (0.25 * np.sin(2 * np.pi * 220 * t) * 32767).astype(np.int16)\n"
        "    chunks.append(sig)\n"
        "    sents.append({'i': idx, 'a': round(cur / sr, 4), 'b': round((cur + seg_n) / sr, 4), 'text': ln.split('||')[0].strip()})\n"
        "    cur += seg_n\n"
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
    return mock_tts


def test_trim_natural_edges_defaults_smooth_decay_and_strict_zero_tail() -> None:
    sig = inspect.signature(trim_natural_edges)
    assert sig.parameters["tail_pad_ms"].default == 240.0
    assert sig.parameters["fade_ms"].default == 60.0

    parser = build_arg_parser()
    args = parser.parse_args(
        [
            "--text-file",
            "vo.txt",
            "--voice",
            "ref.wav",
            "--ref-text",
            "ref",
            "--out",
            "out.wav",
            "--timeline",
            "tl.json",
        ]
    )
    assert args.tail_pad_ms == 240.0
    assert args.fade_ms == 60.0

    sr = 24000
    # 1) Normal speech followed by 400ms trailing silence -> trimmed tail preserves 240ms pad
    speech_n = int(sr * 0.4)
    silence_n = int(sr * 0.4)
    t = np.arange(speech_n, dtype=np.float32) / sr
    speech = 0.25 * np.sin(2.0 * np.pi * 300.0 * t)
    raw = np.concatenate([speech, np.zeros(silence_n, dtype=np.float32)])
    trimmed = trim_natural_edges(raw, sr)
    assert trimmed.size == speech_n + int(round(sr * 0.240))
    assert float(trimmed[-1]) == 0.0

    # 2) Hot-ending constant amplitude waveform -> short 12ms anti-click ramp + 140ms zero pad, strictly zero at tail
    hot_n = int(sr * 0.5)
    hot = np.full(hot_n, 0.25, dtype=np.float32)
    faded = trim_natural_edges(hot, sr)
    fade_n = int(round(sr * 0.012))
    extra_n = int(round(sr * 0.140))
    assert faded.size == hot_n + extra_n

    fade_region = faded[hot_n - fade_n : hot_n]
    # Cosine fade is monotonically non-increasing and reaches exact 0 at boundary
    assert np.all(np.diff(fade_region) <= 1e-6)
    assert abs(float(fade_region[fade_n // 2]) - 0.125) < 0.01
    assert float(fade_region[-1]) == 0.0
    assert np.all(faded[hot_n:] == 0.0)
    assert float(faded[-1]) == 0.0


def test_show_profile_default_tts_chapter_pause_ms() -> None:
    prof = ShowProfile()
    assert prof.tts_chapter_pause_ms == 580
    assert REFERENCE_PROFILE.tts_chapter_pause_ms == 580


def test_synthesize_voiceover_intra_and_inter_chapter_pauses(tmp_path: Path) -> None:
    mock_tts = _write_mock_tts(tmp_path, seg_sec=0.5)
    vo = tmp_path / "vo_lines.txt"
    vo.write_text(
        "第一章第一句。 || 第一章第一句。\n"
        "第一章第二句。 || 第一章第二句。\n"
        "第二章第一句。 || 第二章第一句。\n",
        encoding="utf-8",
    )
    cache_dir = tmp_path / "tts_cache"

    # 1) With chapter_ids and default chapter_pause_ms (reads REFERENCE_PROFILE.tts_chapter_pause_ms = 580ms)
    tl_default_ch = tmp_path / "tl_default_ch.json"
    synthesize_voiceover(
        vo,
        tmp_path / "vo_default_ch.wav",
        tl_default_ch,
        tts_python=sys.executable,
        tts_script=str(mock_tts),
        cache_dir=cache_dir,
        pause_ms=260,
        chapter_ids=["ch1", "ch1", "ch2"],
    )
    sents = json.loads(tl_default_ch.read_text(encoding="utf-8"))["sentences"]
    gap_intra = sents[1]["a"] - sents[0]["b"]
    gap_inter = sents[2]["a"] - sents[1]["b"]
    assert abs(gap_intra - 0.260) < 1e-3, f"expected 0.260s intra gap, got {gap_intra}"
    assert abs(gap_inter - 0.580) < 1e-3, f"expected 0.580s inter gap, got {gap_inter}"

    # 2) Explicit chapter_pause_ms overrides default
    tl_custom_ch = tmp_path / "tl_custom_ch.json"
    synthesize_voiceover(
        vo,
        tmp_path / "vo_custom_ch.wav",
        tl_custom_ch,
        tts_python=sys.executable,
        tts_script=str(mock_tts),
        cache_dir=cache_dir,
        pause_ms=260,
        chapter_pause_ms=700,
        chapter_ids=["ch1", "ch1", "ch2"],
    )
    sents_custom = json.loads(tl_custom_ch.read_text(encoding="utf-8"))["sentences"]
    assert abs((sents_custom[1]["a"] - sents_custom[0]["b"]) - 0.260) < 1e-3
    assert abs((sents_custom[2]["a"] - sents_custom[1]["b"]) - 0.700) < 1e-3

    # 3) Without chapter_ids -> falls back to pause_ms for every gap
    tl_no_ch = tmp_path / "tl_no_ch.json"
    synthesize_voiceover(
        vo,
        tmp_path / "vo_no_ch.wav",
        tl_no_ch,
        tts_python=sys.executable,
        tts_script=str(mock_tts),
        cache_dir=cache_dir,
        pause_ms=260,
    )
    sents_no_ch = json.loads(tl_no_ch.read_text(encoding="utf-8"))["sentences"]
    assert abs((sents_no_ch[1]["a"] - sents_no_ch[0]["b"]) - 0.260) < 1e-3
    assert abs((sents_no_ch[2]["a"] - sents_no_ch[1]["b"]) - 0.260) < 1e-3


def test_trim_natural_edges_hot_tail_preserves_vowel_energy() -> None:
    import numpy as np
    from citeline.audio.qwen3_tts_cli import trim_natural_edges

    sr = 24000
    # 0.5s sine ending abruptly at full energy (simulates EOS mid-vowel)
    t = np.linspace(0.0, 0.5, int(sr * 0.5), endpoint=False, dtype=np.float32)
    raw = 0.25 * np.sin(2.0 * np.pi * 220.0 * t).astype(np.float32)
    out = trim_natural_edges(raw, sr)
    # Trailing zero buffer >= 120ms (default hard_tail_extra_ms=140ms)
    extra = out[raw.size :]
    assert extra.size >= int(sr * 0.12)
    assert float(np.max(np.abs(extra))) == 0.0
    # Vowel energy 20ms..50ms before raw end MUST stay intact (not crushed by 60ms fade)
    pre_end = out[raw.size - int(sr * 0.05) : raw.size - int(sr * 0.02)]
    assert float(np.sqrt(np.mean(pre_end ** 2))) > 0.15
