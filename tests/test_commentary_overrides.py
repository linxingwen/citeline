"""Unit and integration tests for Citeline Scheme A:
`overrides.json` + single-sentence `qwen3_tts` cache + fast partial render.
"""

from __future__ import annotations

import json
import wave
from pathlib import Path
from unittest.mock import MagicMock, patch

import numpy as np
import pytest
from PIL import Image

from citeline.audio.tts_backend import make_tts_cache_key
from citeline.commentary import audio as c_audio
from citeline.commentary import renderer as c_renderer
from citeline.commentary.overrides import (
    OVERRIDES_SCHEMA_VERSION,
    apply_sentence_overrides,
    apply_shot_overrides,
    default_overrides,
    load_overrides,
    merge_overrides,
    resolve_highlight_override,
    save_overrides,
    validate_overrides,
)


def _write_tone_wav(path: Path, dur_sec: float = 0.6, sr: int = 24000, freq: float = 440.0) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    n = int(round(dur_sec * sr))
    t = np.linspace(0.0, dur_sec, n, endpoint=False, dtype=np.float32)
    samples = 0.25 * np.sin(2.0 * np.pi * freq * t)
    pcm = (np.clip(samples, -1.0, 1.0) * 32767.0).astype("<i2")
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sr)
        wf.writeframes(pcm.tobytes())


def _write_png(path: Path, color: tuple[int, int, int] = (40, 80, 120), size: tuple[int, int] = (320, 180)) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGBA", size, (*color, 255)).save(path)


def test_overrides_schema_validation_and_noop(tmp_path: Path):
    empty = load_overrides(tmp_path / "does_not_exist.json")
    assert empty == default_overrides()
    assert validate_overrides({}) == default_overrides()

    full_payload = {
        "schema_version": OVERRIDES_SCHEMA_VERSION,
        "fps": 30,
        "sentences": {
            "S042": {
                "pron": "自定义读音。",
                "display": "自定义字幕。",
                "pause_after_sec": 0.45,
                "speed": 1.05,
                "skip_cache": False,
                "note": "polyphone fix",
            }
        },
        "shots": {
            "shot_02": {
                "card_id": "web_mee_policy",
                "from_s": 9,
                "to_s": 14,
                "start_sec": 70.0,
                "duration_sec": 24.5,
                "delta_start_sec": 0.0,
                "enabled": True,
                "asset_path": "cards/web_mee_policy.png",
                "motion_clip": "",
                "stage_mode": "fullbleed",
                "focus": False,
                "order": 2,
                "note": "",
            }
        },
        "highlights": {
            "shot_02": {
                "start_sec": 72.012,
                "offset_sec": 0.25,
                "enabled": True,
                "sweep_dur_sec": 0.6,
            }
        },
        "extra_clips": [
            {
                "track": "V2",
                "name": "user_broll_01",
                "asset_path": "broll/clip.mp4",
                "start_sec": 120.0,
                "duration_sec": 4.0,
                "stage_mode": "fullbleed",
            }
        ],
    }
    saved = save_overrides(tmp_path / "overrides.json", full_payload)
    reloaded = load_overrides(saved)
    assert reloaded["schema_version"] == 1
    assert reloaded["sentences"]["S042"]["pause_after_sec"] == 0.45
    assert reloaded["shots"]["shot_02"]["stage_mode"] == "fullbleed"
    assert reloaded["highlights"]["shot_02"]["sweep_dur_sec"] == 0.6
    assert reloaded["extra_clips"][0]["name"] == "user_broll_01"

    with pytest.raises(ValueError, match="schema_version"):
        validate_overrides({"schema_version": 99})
    with pytest.raises(ValueError, match="pause_after_sec"):
        validate_overrides({"sentences": {"S001": {"pause_after_sec": -0.1}}})
    with pytest.raises(ValueError, match="speed"):
        validate_overrides({"sentences": {"S001": {"speed": 0.0}}})
    with pytest.raises(ValueError, match="stage_mode"):
        validate_overrides({"shots": {"shot_01": {"stage_mode": "invalid"}}})
    with pytest.raises(ValueError, match="duration_sec"):
        validate_overrides({"shots": {"shot_01": {"duration_sec": 0.0}}})
    with pytest.raises(ValueError, match="track"):
        validate_overrides({"extra_clips": [{"track": "V9", "asset_path": "a.mp4", "start_sec": 1.0, "duration_sec": 2.0}]})


def test_merge_and_apply_helpers_are_non_destructive():
    base = {
        "schema_version": 1,
        "fps": 30,
        "sentences": {"S001": {"pron": "甲。", "pause_after_sec": 0.3}},
        "shots": {"shot_01": {"enabled": True, "asset_path": "cards/a.png"}},
        "highlights": {"shot_01": {"offset_sec": 0.1}},
        "extra_clips": [],
    }
    patch_d = {
        "sentences": {"S001": {"pause_after_sec": 0.6}, "S002": {"pron": "乙。"}},
        "shots": {"shot_01": {"focus": True}},
    }
    merged = merge_overrides(base, patch_d)
    assert base["sentences"]["S001"]["pause_after_sec"] == 0.3
    assert "S002" not in base["sentences"]
    assert merged["sentences"]["S001"]["pron"] == "甲。"
    assert merged["sentences"]["S001"]["pause_after_sec"] == 0.6
    assert merged["shots"]["shot_01"]["asset_path"] == "cards/a.png"
    assert merged["shots"]["shot_01"]["focus"] is True

    raw_items = [
        {"id": "S001", "display": "原文甲。", "pron": "原读音甲。"},
        {"id": "S002", "display": "原文乙。", "pron": "原读音乙。"},
    ]
    new_items = apply_sentence_overrides(raw_items, merged)
    assert raw_items[0]["pron"] == "原读音甲。"
    assert new_items[0]["pron"] == "甲。"
    assert new_items[0]["pause_after_sec_override"] == 0.6
    assert new_items[1]["pron"] == "乙。"

    raw_shots = [{"from_s": 1, "to_s": 2, "asset": "cards/orig.png", "focus": False}]
    new_shots = apply_shot_overrides(raw_shots, merged)
    assert raw_shots[0]["asset"] == "cards/orig.png"
    assert raw_shots[0]["focus"] is False
    assert new_shots[0]["asset"] == "cards/a.png"
    assert new_shots[0]["focus"] is True

    hl_st, hl_sw = resolve_highlight_override(merged, shot_key="shot_01", card_id="a", base_start_sec=10.0)
    assert hl_st == pytest.approx(10.1)
    assert hl_sw == pytest.approx(0.48)
    hl_off, _ = resolve_highlight_override(
        {"highlights": {"shot_01": {"enabled": False}}},
        shot_key="shot_01",
        card_id="a",
        base_start_sec=10.0,
    )
    assert hl_off is None


def test_qwen3_cache_key_tracks_speed_and_seed_and_preserves_omnivoice():
    legacy = make_tts_cache_key(
        engine="omnivoice",
        voice_or_ref="female_news_low",
        speed=0.84,
        spoken_text="测试句子。",
    )
    # Exact legacy OmniVoice format check
    import hashlib

    expected_legacy = hashlib.sha1("female_news_low|0.840|测试句子。".encode("utf-8")).hexdigest()[:16]
    assert legacy == expected_legacy

    k_base = make_tts_cache_key(
        engine="qwen3_tts",
        voice_or_ref="xiaoxia_p1_ref.wav",
        speed=1.0,
        spoken_text="测试句子。",
        seed=42,
    )
    k_speed = make_tts_cache_key(
        engine="qwen3_tts",
        voice_or_ref="xiaoxia_p1_ref.wav",
        speed=1.15,
        spoken_text="测试句子。",
        seed=42,
    )
    k_seed = make_tts_cache_key(
        engine="qwen3_tts",
        voice_or_ref="xiaoxia_p1_ref.wav",
        speed=1.0,
        spoken_text="测试句子。",
        seed=7,
    )
    assert len({k_base, k_speed, k_seed}) == 3


def test_single_sentence_qwen3_tts_cache_hit_and_invalidation(tmp_path: Path):
    script = tmp_path / "script.md"
    orig_script_text = "**小夏**：第一句用于测试单句缓存的完整内容。第二句用于测试单句缓存的完整内容。\n"
    script.write_text(orig_script_text, encoding="utf-8")
    ref_wav = tmp_path / "ref.wav"
    _write_tone_wav(ref_wav, dur_sec=0.3)

    fake_profile = {
        "hosts": {
            "left": {
                "id": "xiaoxia",
                "name": "小夏",
                "tts_engine": "qwen3_tts",
                "ref_wav": str(ref_wav),
                "ref_text": "参考。",
                "voice": "x",
                "speed": 1.0,
                "pause_ms": 200,
                "target_rms_db": -18.5,
            },
            "right": {
                "id": "shenqing",
                "name": "沈清",
                "tts_engine": "qwen3_tts",
                "ref_wav": str(ref_wav),
                "ref_text": "参考。",
                "voice": "s",
                "speed": 1.0,
                "pause_ms": 200,
                "target_rms_db": -18.5,
            },
        },
        "audio": {
            "max_tts_chunk_len": 30,  # 2 separate chunks (S001, S002), each > 12 chars
            "intro_pad_sec": 0.0,
            "pause_speaker_switch_sec": 0.4,
            "pause_paragraph_sec": 0.3,
            "pause_sentence_sec": 0.2,
            "pause_intra_sentence_sec": 0.1,
            "trim_silence_db": -50.0,
            "trim_pad_ms": 85.0,
            "edge_fade_ms": 22.0,
            "min_cps_guard": 1.0,
            "max_cps_guard": 20.0,
            "peak_ceiling_db": -1.0,
            "whisper_model_size": "base",
            "whisper_onset_lead_sec": 0.0,
        },
        "subtitles": {"max_clause_len": 29},
    }

    synth_calls: list[list[str]] = []

    def fake_subprocess_run(cmd, stdout=None, stderr=None, check=False):
        txt_file = Path(cmd[cmd.index("--text-file") + 1])
        out_wav = Path(cmd[cmd.index("--out") + 1])
        out_tl = Path(cmd[cmd.index("--timeline") + 1])
        lines = [ln.strip() for ln in txt_file.read_text(encoding="utf-8").splitlines() if ln.strip()]
        synth_calls.append(lines)
        sr = 24000
        seg_dur = 2.0
        segs = []
        entries = []
        cursor = 0.0
        for i, ln in enumerate(lines):
            disp, spk = [p.strip() for p in ln.split("||", 1)]
            t = np.linspace(0.0, seg_dur, int(sr * seg_dur), endpoint=False, dtype=np.float32)
            segs.append(0.2 * np.sin(2.0 * np.pi * (330.0 + 40.0 * i) * t))
            entries.append({"text": disp, "spoken": spk, "a": round(cursor, 3), "b": round(cursor + seg_dur, 3)})
            cursor += seg_dur
        pcm = (np.clip(np.concatenate(segs), -1.0, 1.0) * 32767.0).astype("<i2")
        with wave.open(str(out_wav), "wb") as wf:
            wf.setnchannels(1)
            wf.setsampwidth(2)
            wf.setframerate(sr)
            wf.writeframes(pcm.tobytes())
        out_tl.write_text(json.dumps({"sentences": entries}, ensure_ascii=False), encoding="utf-8")
        res = MagicMock()
        res.returncode = 0
        return res

    out_dir = tmp_path / "audio"
    with (
        patch.object(c_audio, "load_commentary_profile", return_value=fake_profile),
        patch.object(c_audio.subprocess, "run", side_effect=fake_subprocess_run),
    ):
        # Run 1: cold cache -> synthesizes both sentences
        r1 = c_audio.produce_commentary_audio(
            script,
            out_dir,
            skip_approval_check=True,
            align_backend="none",
            run_whisper=False,
        )
        assert len(synth_calls) == 1
        assert len(synth_calls[0]) == 2
        assert r1["tts_cache_hits"] == 0
        assert r1["tts_cache_misses"] == 2
        assert len(list((out_dir / "tts_cache").glob("*.wav"))) == 2
        base_dur = r1["duration_sec"]

        # Run 2: identical inputs -> 0 subprocess calls, 100% cache hit
        synth_calls.clear()
        r2 = c_audio.produce_commentary_audio(
            script,
            out_dir,
            skip_approval_check=True,
            align_backend="none",
            run_whisper=False,
        )
        assert synth_calls == []
        assert r2["tts_cache_hits"] == 2
        assert r2["tts_cache_misses"] == 0

        # Run 3: edit ONLY S002 pron via overrides.json -> ONLY S002 re-synthesized
        ovr_path = tmp_path / "overrides.json"
        save_overrides(
            ovr_path,
            {"schema_version": 1, "sentences": {"S002": {"pron": "第二句改读音。"}}},
        )
        synth_calls.clear()
        r3 = c_audio.produce_commentary_audio(
            script,
            out_dir,
            overrides_path=ovr_path,
            skip_approval_check=True,
            align_backend="none",
            run_whisper=False,
        )
        assert len(synth_calls) == 1
        assert len(synth_calls[0]) == 1
        assert "第二句改读音。" in synth_calls[0][0]
        assert r3["tts_cache_hits"] == 1
        assert r3["tts_cache_misses"] == 1
        assert r3["overrides_applied"] is True

        # Run 4: pause-only override -> 0 subprocess calls, duration grows by +0.8s
        save_overrides(
            ovr_path,
            {
                "schema_version": 1,
                "sentences": {
                    "S002": {"pron": "第二句改读音。", "pause_after_sec": 1.4},
                },
            },
        )
        synth_calls.clear()
        r4 = c_audio.produce_commentary_audio(
            script,
            out_dir,
            overrides_path=ovr_path,
            skip_approval_check=True,
            align_backend="none",
            run_whisper=False,
        )
        assert synth_calls == []
        assert r4["tts_cache_hits"] == 2
        assert r4["duration_sec"] == pytest.approx(base_dur + 0.8, abs=0.05)

    # Non-destructive SSOT: script.md untouched
    assert script.read_text(encoding="utf-8") == orig_script_text


def test_renderer_applies_overrides_and_partial_render_args(tmp_path: Path):
    ep_dir = tmp_path / "ep"
    ep_dir.mkdir()
    _write_png(ep_dir / "cards" / "orig_1.png", (30, 60, 90))
    _write_png(ep_dir / "cards" / "orig_2.png", (90, 30, 30))
    _write_png(ep_dir / "cards" / "swap_2.png", (20, 140, 80))
    _write_png(ep_dir / "cards" / "broll_x.png", (180, 120, 20))
    _write_png(ep_dir / "avatar_l.png", (200, 100, 100), (100, 100))
    _write_png(ep_dir / "avatar_r.png", (100, 100, 200), (100, 100))
    (ep_dir / "cards" / "swap_2.hl.json").write_text(
        json.dumps({"schema_version": 2, "rects": [{"x": 10, "y": 10, "w": 100, "h": 24}]}),
        encoding="utf-8",
    )

    wav_p = ep_dir / "audio" / "vo_full.wav"
    _write_tone_wav(wav_p, dur_sec=6.0)

    sb_data = {
        "show_name": "引线观察",
        "fps": 30,
        "manifest": "audio/vo_manifest.json",
        "audio": "audio/vo_full.wav",
        "hosts": {
            "left": {"id": "xiaoxia", "name": "小夏", "avatar": str(ep_dir / "avatar_l.png")},
            "right": {"id": "shenqing", "name": "沈清", "avatar": str(ep_dir / "avatar_r.png")},
        },
        "chapters": [{"id": 1, "label": "正文", "turns": [1]}],
        "shots": [
            {"from_s": 1, "to_s": 1, "asset": "cards/orig_1.png", "stage_mode": "studio"},
            {
                "from_s": 2,
                "to_s": 2,
                "asset": "cards/orig_2.png",
                "stage_mode": "fullbleed",
                "highlight_start_sec": 2.5,
            },
            {"from_s": 3, "to_s": 3, "asset": "cards/orig_1.png", "stage_mode": "studio"},
        ],
    }
    sb_path = ep_dir / "storyboard.json"
    sb_raw = json.dumps(sb_data, ensure_ascii=False, indent=2)
    sb_path.write_text(sb_raw, encoding="utf-8")

    man_data = {
        "duration_sec": 6.0,
        "sentences": [
            {"id": "S001_1", "tts_group": "S001", "turn_idx": 1, "speaker": "xiaoxia", "text": "第一句", "a": 0.0, "b": 2.0},
            {"id": "S002_1", "tts_group": "S002", "turn_idx": 1, "speaker": "shenqing", "text": "第二句", "a": 2.0, "b": 4.0},
            {"id": "S003_1", "tts_group": "S003", "turn_idx": 1, "speaker": "xiaoxia", "text": "第三句", "a": 4.0, "b": 6.0},
        ],
    }
    man_path = ep_dir / "audio" / "vo_manifest.json"
    man_raw = json.dumps(man_data, ensure_ascii=False, indent=2)
    man_path.write_text(man_raw, encoding="utf-8")

    ovr_path = ep_dir / "overrides.json"
    save_overrides(
        ovr_path,
        {
            "schema_version": 1,
            "fps": 30,
            "shots": {
                "shot_01": {"enabled": False},
                "shot_02": {"asset_path": "cards/swap_2.png", "stage_mode": "fullbleed"},
                "shot_03": {"start_sec": 4.0, "duration_sec": 2.0},
            },
            "highlights": {
                "shot_02": {"offset_sec": 0.2, "sweep_dur_sec": 0.35},
            },
            "extra_clips": [
                {
                    "track": "V2",
                    "name": "broll_x",
                    "asset_path": "cards/broll_x.png",
                    "start_sec": 4.2,
                    "duration_sec": 1.6,
                    "stage_mode": "fullbleed",
                }
            ],
        },
    )

    captured_cmds: list[list[str]] = []
    frames_written = 0

    class FakeStdin:
        def write(self, data: bytes) -> int:
            nonlocal frames_written
            frames_written += 1
            return len(data)

        def close(self) -> None:
            pass

    class FakeProc:
        def __init__(self, cmd, **kwargs):
            captured_cmds.append(list(cmd))
            self.stdin = FakeStdin()

        def wait(self) -> int:
            return 0

    out_mp4 = ep_dir / "partial.mp4"
    with (
        patch.object(c_renderer, "_has_nvenc", return_value=False),
        patch.object(c_renderer.subprocess, "Popen", side_effect=FakeProc),
        patch("citeline.produce.audio_sfx.measure_ebur128_loudness", return_value=None),
    ):
        res = c_renderer.render_commentary_episode(
            episode_dir=ep_dir,
            overrides_path=ovr_path,
            out_video=out_mp4,
            start_sec=2.0,
            duration_sec=2.0,
            skip_approval_check=True,
        )

    assert res == out_mp4
    assert len(captured_cmds) == 1
    cmd = captured_cmds[0]
    assert cmd[cmd.index("-ss") + 1] == "2.000"
    assert cmd[cmd.index("-t") + 1] == "2.000"
    assert frames_written == 60  # 2.0s * 30fps

    audit = json.loads((ep_dir / "render_audit.json").read_text(encoding="utf-8"))
    assert audit["overrides_applied"] is True
    assert audit["partial_render"] == {"start_sec": 2.0, "duration_sec": 2.0}
    assert len(audit["dynamic_highlights_applied"]) == 1
    assert audit["dynamic_highlights_applied"][0]["asset"] == "swap_2.png"
    assert audit["dynamic_highlights_applied"][0]["highlight_start_sec"] == pytest.approx(2.7)

    # Non-destructive SSOT: storyboard.json and vo_manifest.json untouched
    assert sb_path.read_text(encoding="utf-8") == sb_raw
    assert man_path.read_text(encoding="utf-8") == man_raw
