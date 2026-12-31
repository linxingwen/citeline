"""Regression tests for D1-01 (shared detect_tail_cutoff & commentary retry) and D1-02 (micro-SFX cooldown & per-kind gains)."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import numpy as np
import pytest

import citeline.commentary.audio as ca_mod
from citeline.commentary.audio import (
    DEAD_AIR_BLOCKING_SEC,
    MICRO_SFX_DEFAULT_COOLDOWN_SEC,
    MICRO_SFX_DEFAULT_KIND_OFFSETS_DB,
    MICRO_SFX_MAX_DB,
    MICRO_SFX_MIN_DB,
    _resynth_score,
    _resynth_seed,
    _synth_speaker_batch,
    apply_editorial_micro_sfx,
    derive_micro_sfx_events,
    load_commentary_profile,
    produce_commentary_audio,
    resolve_micro_sfx_gain_db,
)
from citeline.produce.audio_audit import detect_tail_cutoff as reexported_detect_tail_cutoff
from citeline.shared.audio_utils import (
    detect_tail_cutoff as shared_detect_tail_cutoff,
    normalize_active_rms_for_tail_check,
)


def _make_smooth_wave(sr: int = 24000, body_sec: float = 1.6, fade_sec: float = 0.08, amp: float = 0.18) -> np.ndarray:
    t = np.linspace(0.0, body_sec, int(round(sr * body_sec)), endpoint=False, dtype=np.float32)
    sig = amp * np.sin(2.0 * np.pi * 220.0 * t).astype(np.float32)
    fade_n = int(round(sr * fade_sec))
    if fade_n > 0:
        sig[-fade_n:] *= np.linspace(1.0, 0.0, fade_n, dtype=np.float32) ** 2
    pad = np.zeros(int(round(sr * 0.06)), dtype=np.float32)
    return np.concatenate([sig, pad])


def _make_tail_cliff_wave(sr: int = 24000, body_sec: float = 1.6, amp: float = 0.18, zero_pad_ms: float = 50.0) -> np.ndarray:
    t = np.linspace(0.0, body_sec, int(round(sr * body_sec)), endpoint=False, dtype=np.float32)
    sig = amp * np.sin(2.0 * np.pi * 220.0 * t).astype(np.float32)
    pad = np.zeros(int(round(sr * zero_pad_ms / 1000.0)), dtype=np.float32)
    return np.concatenate([sig, pad])


def _make_quiet_weak_cliff_wave(sr: int = 24000) -> np.ndarray:
    # Quiet raw waveform (~0.025 active RMS) that becomes a clear cliff after active-RMS normalization
    return _make_tail_cliff_wave(sr=sr, body_sec=1.6, amp=0.036, zero_pad_ms=50.0)


def _make_2frame_hard_drop_wave(sr: int = 24000) -> np.ndarray:
    seg = int(round(sr * 0.010))
    t = np.linspace(0.0, 0.010, seg, endpoint=False, dtype=np.float32)
    unit = np.sin(2.0 * np.pi * 300.0 * t).astype(np.float32)
    unit = unit / (float(np.sqrt(np.mean(unit**2))) + 1e-9)
    # 10 active frames -> 0.043 -> 0.013 -> 0.0003 -> 0.0
    frames = [unit * 0.043] * 10 + [unit * 0.013, unit * 0.0003, np.zeros(seg, dtype=np.float32), np.zeros(seg, dtype=np.float32)]
    return np.concatenate(frames).astype(np.float32)


def _noop_loudness(*args, **kwargs):
    return {
        "integrated_lufs": -16.0,
        "lra_lu": 2.0,
        "true_peak_dbfs": -1.4,
        "target_lufs": -16.0,
        "within_1lu": True,
    }


def test_detect_tail_cutoff_shared_ssot_reexport_and_semantics() -> None:
    # Single source of truth: audio_audit re-exports the exact shared function object
    assert reexported_detect_tail_cutoff is shared_detect_tail_cutoff

    sr = 24000
    assert shared_detect_tail_cutoff(_make_tail_cliff_wave(sr), sr)["flagged"] is True
    assert shared_detect_tail_cutoff(_make_smooth_wave(sr), sr)["flagged"] is False
    res_2f = shared_detect_tail_cutoff(_make_2frame_hard_drop_wave(sr), sr)
    assert res_2f["flagged"] is True
    assert "weak_tail_cliff" in res_2f["reason"]


def test_normalize_active_rms_for_tail_check_scales_quiet_and_preserves_loud() -> None:
    sr = 24000
    quiet = _make_quiet_weak_cliff_wave(sr)
    scaled = normalize_active_rms_for_tail_check(quiet, sr)
    assert float(np.max(np.abs(scaled))) > float(np.max(np.abs(quiet))) * 3.0
    assert float(np.max(np.abs(scaled))) <= 1.0
    assert shared_detect_tail_cutoff(scaled, sr)["flagged"] is True

    loud = _make_smooth_wave(sr, amp=0.30)
    unchanged = normalize_active_rms_for_tail_check(loud, sr)
    assert np.allclose(unchanged, loud)


def test_resynth_score_ranks_dead_air_then_tail_cutoff_then_cps() -> None:
    pron = "这是一句用于验证排序优先级规则的测试句。"
    clean = {"max_dead_air_sec": 0.05, "dur": 3.8, "cps": 4.7, "is_tail_cliff": False}
    tail_bad = {"max_dead_air_sec": 0.05, "dur": 3.8, "cps": 4.7, "is_tail_cliff": True}
    dead_air_bad = {"max_dead_air_sec": 0.65, "dur": 3.8, "cps": 4.7, "is_tail_cliff": False}
    assert _resynth_score(clean, pron) < _resynth_score(tail_bad, pron) < _resynth_score(dead_air_bad, pron)


def test_commentary_synth_retries_on_tail_cliff_and_keeps_cleanest_take(tmp_path: Path, monkeypatch) -> None:
    sr = 24000
    calls = {"n": 0}
    seen_seeds: list[int] = []

    def _fake_subproc(cmd, stdout=None, stderr=None, check=False):
        calls["n"] += 1
        tl_path = Path(cmd[cmd.index("--timeline") + 1])
        wav_path = Path(cmd[cmd.index("--out") + 1])
        if "_retry_1" in wav_path.name:
            seed = _resynth_seed(42, 1)
            sig = _make_smooth_wave(sr, body_sec=2.6)
        else:
            seed = 42
            sig = _make_tail_cliff_wave(sr, body_sec=2.6)
        seen_seeds.append(seed)
        ca_mod.write_wav_mono(wav_path, sr, sig)
        tl_path.write_text(json.dumps([{"start": 0.0, "end": len(sig) / sr}]), encoding="utf-8")

        class _R:
            returncode = 0

        return _R()

    monkeypatch.setattr(subprocess, "run", _fake_subproc)
    items = [{"id": "S001", "display": "这是一句验证尾音断崖自动重配自愈的句子。", "pron": "这是一句验证尾音断崖自动重配自愈的句子。"}]
    out_map, anoms = _synth_speaker_batch(
        "shenqing",
        items,
        host_cfg={"voice": "test", "seed": 42, "speed": 1.0, "pause_ms": 160, "target_rms_db": -18.0, "top_p": 0.9},
        audio_dir=tmp_path,
        cache_dir=tmp_path / "cache",
        omnivoice_python=sys.executable,
        omnivoice_tts="mock.py",
        max_resynth_retries=2,
        dead_air_retry_sec=DEAD_AIR_BLOCKING_SEC,
    )

    assert calls["n"] == 2
    assert seen_seeds == [42, _resynth_seed(42, 1)]
    assert anoms[0]["trigger"] == "tail_cutoff"
    assert anoms[0]["tail_cutoff_flagged"] is True
    assert anoms[0]["final_tail_cutoff_flagged"] is False
    assert anoms[0]["selected_attempt"] == 1

    sh = out_map["S001"]["selfheal"]
    assert sh["auto_retried"] is True
    assert sh["retry_count"] == 1
    assert sh["exhausted"] is False
    assert sh["attempts"][0]["tail_cutoff_flagged"] is True
    assert sh["attempts"][1]["tail_cutoff_flagged"] is False
    assert sh["attempts"][1]["top_p"] == pytest.approx(0.95)
    assert out_map["S001"]["is_tail_cliff"] is False


def test_commentary_synth_tail_cliff_caps_at_2_retries_and_records_meta(tmp_path: Path, monkeypatch) -> None:
    import citeline.produce.audio_sfx as sfx_mod

    sr = 24000
    calls = {"n": 0}

    def _fake_subproc(cmd, stdout=None, stderr=None, check=False):
        calls["n"] += 1
        tl_path = Path(cmd[cmd.index("--timeline") + 1])
        wav_path = Path(cmd[cmd.index("--out") + 1])
        # Always produce a tail cliff so retry loop must cap at 2 retries (3 total calls)
        sig = _make_tail_cliff_wave(sr, body_sec=2.6)
        ca_mod.write_wav_mono(wav_path, sr, sig)
        tl_path.write_text(json.dumps([{"start": 0.0, "end": len(sig) / sr}]), encoding="utf-8")

        class _R:
            returncode = 0

        return _R()

    monkeypatch.setattr(subprocess, "run", _fake_subproc)
    monkeypatch.setattr(sfx_mod, "measure_ebur128_loudness", _noop_loudness)

    script_md = tmp_path / "script_tail.md"
    script_md.write_text(
        "<!-- CHAPTER: 01 测试 -->\n"
        "**沈清**：这是一句始终出现尾音断崖但必须封顶重试两次的句子。\n",
        encoding="utf-8",
    )
    out_dir = tmp_path / "audio"
    res = produce_commentary_audio(
        script_md=script_md,
        out_dir=out_dir,
        omnivoice_python=sys.executable,
        omnivoice_tts="mock.py",
        run_whisper=False,
        preview_sec=0.0,
        skip_approval_check=True,
    )
    assert res["ok"] is True
    assert calls["n"] == 3  # 1 initial + 2 retries
    assert res["auto_retried"] is True
    assert res["retry_count"] == 2

    audit = json.loads((out_dir / "audio_audit.json").read_text(encoding="utf-8"))
    assert audit["tail_cutoff_retry_count"] == 2
    assert audit["selfheal_items"][0]["exhausted"] is True

    manifest = json.loads((out_dir / "vo_manifest.json").read_text(encoding="utf-8"))
    assert manifest["selfheal"]["tail_cutoff_retry_count"] == 2
    assert manifest["micro_sfx"]["bgm_enabled"] is False


def test_default_profile_exposes_sfx_cooldown_and_kind_offsets_in_bounds() -> None:
    prof = load_commentary_profile(Path("__nonexistent_profile__.yaml"))
    aud = prof["audio"]
    assert aud["micro_sfx_min_spacing_sec"] == MICRO_SFX_DEFAULT_COOLDOWN_SEC
    assert aud["micro_sfx_kind_offsets_db"] == MICRO_SFX_DEFAULT_KIND_OFFSETS_DB
    base_db = float(aud["micro_sfx_gain_db"])
    for kind, offset in aud["micro_sfx_kind_offsets_db"].items():
        eff = resolve_micro_sfx_gain_db(kind, base_db, kind_offsets_db=aud["micro_sfx_kind_offsets_db"])
        assert MICRO_SFX_MIN_DB <= eff <= MICRO_SFX_MAX_DB, f"{kind} offset {offset} out of bounds: {eff}"


def test_micro_sfx_cooldown_filters_dense_non_chapter_and_exempts_chapter_thump() -> None:
    items = [
        {"chapter_label": "01 开场", "card_id": ""},
        {"chapter_label": "01 开场", "card_id": "card_a"},
        {"chapter_label": "01 开场", "card_id": "data_bar_b"},   # too close to card_a (2.0s < 4.5s)
        {"chapter_label": "02 深入", "card_id": "card_c"},        # chapter_thump exempt from 4.5s non-chapter cooldown
        {"chapter_label": "02 深入", "card_id": "card_d", "card_focus": True},  # 5.0s after card_a -> allowed
    ]
    starts = [0.5, 2.5, 4.5, 5.0, 7.5]
    events = derive_micro_sfx_events(
        items,
        starts,
        lead_sec=0.12,
        min_gap_sec=1.5,
        min_spacing_sec=4.5,
        chapter_exempt=True,
    )
    assert [e["kind"] for e in events] == ["chapter_thump", "page_turn", "chapter_thump", "highlight"]

    # Also verify mix-time cooldown enforcement on unsorted explicit events
    sr = 24000
    base = np.zeros(sr * 10, dtype=np.float32)
    explicit = [
        {"time_sec": 3.0, "kind": "data_pop"},      # dropped (within 4.0s of 1.0)
        {"time_sec": 1.0, "kind": "page_turn"},     # kept
        {"time_sec": 3.5, "kind": "chapter_thump"}, # kept (exempt from non-chapter cooldown)
        {"time_sec": 5.5, "kind": "highlight"},     # kept (4.5s after 1.0)
    ]
    mixed, applied = apply_editorial_micro_sfx(
        base,
        sr,
        explicit,
        min_spacing_sec=4.0,
        chapter_min_gap_sec=1.0,
    )
    assert applied == 3
    assert float(np.max(np.abs(mixed))) <= (10.0 ** (MICRO_SFX_MAX_DB / 20.0)) + 1e-6


def test_micro_sfx_per_kind_offsets_and_gains_strictly_clamped() -> None:
    assert resolve_micro_sfx_gain_db("chapter_thump", -22.0, kind_offsets_db={"chapter_thump": 10.0}) == MICRO_SFX_MAX_DB
    assert resolve_micro_sfx_gain_db("data_pop", -22.0, kind_offsets_db={"data_pop": -10.0}) == MICRO_SFX_MIN_DB
    assert resolve_micro_sfx_gain_db("page_turn", -22.0, kind_offsets_db={"page_turn": -1.5}) == pytest.approx(-23.5)
    assert resolve_micro_sfx_gain_db("highlight", -22.0, kind_gains_db={"highlight": -21.0}) == pytest.approx(-21.0)
    assert resolve_micro_sfx_gain_db("highlight", -22.0, kind_gains_db={"highlight": -5.0}) == MICRO_SFX_MAX_DB
    assert resolve_micro_sfx_gain_db("highlight", -22.0, kind_gains_db={"highlight": -40.0}) == MICRO_SFX_MIN_DB

    sr = 24000
    base = np.zeros(sr * 4, dtype=np.float32)
    events = [
        {"time_sec": 0.2, "kind": "data_pop"},
        {"time_sec": 2.0, "kind": "chapter_thump"},
    ]
    mixed, applied = apply_editorial_micro_sfx(
        base,
        sr,
        events,
        gain_db=-22.0,
        kind_offsets_db={"data_pop": -5.0, "chapter_thump": 8.0},
    )
    assert applied == 2
    peak_pop = float(np.max(np.abs(mixed[: sr])))
    peak_thump = float(np.max(np.abs(mixed[sr * 2 :])))
    assert peak_pop == pytest.approx(10.0 ** (MICRO_SFX_MIN_DB / 20.0), rel=1e-3)
    assert peak_thump == pytest.approx(10.0 ** (MICRO_SFX_MAX_DB / 20.0), rel=1e-3)
