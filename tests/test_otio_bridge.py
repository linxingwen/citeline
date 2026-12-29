"""Tests for Scheme B: pure-Python multi-track OTIO + UTF-8 SRT bridge for DaVinci Resolve 18.6.6."""

from __future__ import annotations

import json
import wave
from pathlib import Path
from unittest.mock import patch

import pytest
from PIL import Image

from citeline.commentary.otio_bridge import (
    compute_snapped_shot_spans,
    export_commentary_otio,
    export_srt,
    file_uri_to_path,
    import_otio_overrides,
    path_to_file_uri,
)


def _write_png(path: Path, size: tuple[int, int] = (1920, 1080), color: tuple[int, int, int, int] = (20, 30, 60, 255)) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGBA", size, color).save(path, format="PNG")
    return path


def _write_silent_wav(path: Path, duration_sec: float = 12.0, sample_rate: int = 24000) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    n_frames = int(round(duration_sec * sample_rate))
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(b"\x00\x00" * n_frames)
    return path


def _make_synthetic_episode(root: Path, *, with_bgm: bool = True, with_chinese_names: bool = False) -> Path:
    ep = root / ("ep_测试 春秋假" if with_chinese_names else "ep_synth")
    cards = ep / "cards"
    motion = ep / "motion"
    audio = ep / "audio"
    cards.mkdir(parents=True, exist_ok=True)
    motion.mkdir(parents=True, exist_ok=True)
    audio.mkdir(parents=True, exist_ok=True)

    c1_name = "开场 标题.png" if with_chinese_names else "ch01_opening.png"
    c2_name = "政策 原文.png" if with_chinese_names else "web_policy.png"
    c3_name = "charts_data.png"
    _write_png(cards / c1_name)
    _write_png(cards / c2_name)
    _write_png(cards / c3_name, size=(1560, 796))
    (cards / Path(c2_name).with_suffix(".hl.json").name).write_text(
        json.dumps(
            {
                "version": 2,
                "schema_version": 2,
                "stage_size": [1920, 1080],
                "rects": [{"x": 200, "y": 400, "w": 520, "h": 46}],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    # Dummy motion clip placeholder
    (motion / "clip_scroll.mp4").write_bytes(b"\x00\x00\x00\x18ftypmp42")
    _write_silent_wav(audio / "vo_full.wav", duration_sec=20.0)
    if with_bgm:
        _write_silent_wav(audio / "bgm.wav", duration_sec=20.0)

    sb = {
        "show_name": "引线观察",
        "episode_tag": "EP99 · 测试期",
        "manifest": "audio/vo_manifest.json",
        "audio": "audio/vo_full.wav",
        "fps": 30,
        "shots": [
            {"from_s": 1, "to_s": 1, "asset": f"cards/{c1_name}", "focus": False},
            {
                "from_s": 2,
                "to_s": 2,
                "asset": f"cards/{c2_name}",
                "focus": False,
                "stage_mode": "fullbleed",
                "highlight_start_sec": 6.5,
                "highlight_meta": f"cards/{Path(c2_name).with_suffix('.hl.json').name}",
            },
            {"from_s": 3, "to_s": 3, "motion_clip": "motion/clip_scroll.mp4", "stage_mode": "fullbleed", "focus": False},
            {"from_s": 4, "to_s": 4, "asset": f"cards/{c3_name}", "focus": True},
        ],
    }
    (ep / "storyboard.json").write_text(json.dumps(sb, ensure_ascii=False, indent=2), encoding="utf-8")

    manifest = {
        "topic": "synth",
        "sample_rate": 24000,
        "duration_sec": 20.0,
        "sentences": [
            {"id": "S001_1", "tts_group": "S001", "speaker": "xiaoxia", "text": "欢迎收看测试期。", "a": 0.1, "b": 4.9},
            {"id": "S002_1", "tts_group": "S002", "speaker": "shenqing", "text": "先看第一份政策文件。", "a": 5.0, "b": 9.8},
            {"id": "S003_1", "tts_group": "S003", "speaker": "xiaoxia", "text": "再看一段滚动动画。", "a": 10.0, "b": 14.9},
            {"id": "S004_1", "tts_group": "S004", "speaker": "shenqing", "text": "最后看核心图表。", "a": 15.0, "b": 19.6},
        ],
    }
    (audio / "vo_manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    return ep


def test_windows_chinese_space_file_uri_roundtrip() -> None:
    raw = r"C:\Users\jinx\Desktop\引线观察 测试\cards\政策 原文.png"
    uri = path_to_file_uri(raw)
    assert uri.startswith("file:///C:/")
    assert " " not in uri
    assert "%E6%94%BF%E7%AD%96" in uri
    assert "%20" in uri
    decoded = file_uri_to_path(uri)
    assert decoded == "C:/Users/jinx/Desktop/引线观察 测试/cards/政策 原文.png"


def test_zero_gap_integer_frame_snapping_15_minutes() -> None:
    fps = 30
    duration_sec = 900.017  # ~15 minutes, non-integer frame boundary
    expected_total_frames = int(round(duration_sec * fps))
    shots = [{"from_s": i + 1, "to_s": i + 1, "asset": f"cards/s{i+1:02d}.png"} for i in range(30)]
    sentences = []
    step = duration_sec / 30.0
    for i in range(30):
        sentences.append(
            {
                "id": f"S{i+1:03d}_1",
                "tts_group": f"S{i+1:03d}",
                "text": f"句{i+1}",
                "a": i * step + 0.037,
                "b": (i + 1) * step - 0.041,
            }
        )
    spans, total_frames = compute_snapped_shot_spans(shots, sentences, duration_sec, fps)
    assert total_frames == expected_total_frames
    assert len(spans) == 30
    assert spans[0]["start_frame"] == 0
    assert spans[-1]["end_frame"] == total_frames
    assert sum(sp["duration_frames"] for sp in spans) == total_frames
    for i in range(len(spans) - 1):
        assert spans[i]["end_frame"] == spans[i + 1]["start_frame"]
        assert isinstance(spans[i]["duration_frames"], int)
        assert spans[i]["duration_frames"] >= 1


def test_srt_utf8_and_micro_gap_bridge(tmp_path: Path) -> None:
    sents = [
        {"a": 1.0, "b": 2.50, "text": "第一句，间隙小于0.18秒。"},
        {"a": 2.60, "b": 4.00, "text": "第二句，间隙大于0.18秒。"},
        {"a": 4.50, "b": 6.00, "text": "第三句结束。"},
    ]
    out_srt = tmp_path / "sub.srt"
    path, count = export_srt(sents, out_srt)
    assert count == 3
    text = path.read_text(encoding="utf-8")
    # 2.60 - 2.50 = 0.10 < 0.18 -> bridged to 00:00:02,600
    assert "00:00:01,000 --> 00:00:02,600" in text
    # 4.50 - 4.00 = 0.50 >= 0.18 -> NOT bridged
    assert "00:00:02,600 --> 00:00:04,000" in text
    assert "第一句，间隙小于0.18秒。" in text


def test_export_otio_schema_multitrack_and_still_ranges(tmp_path: Path) -> None:
    ep = _make_synthetic_episode(tmp_path, with_bgm=True, with_chinese_names=True)
    out_dir = tmp_path / "export_out"
    res = export_commentary_otio(episode_dir=ep, out_dir=out_dir)

    assert res["ok"] is True
    assert res["tracks"][:3] == ["V1_BG", "V2_SHOTS", "V3_HIGHLIGHTS"]
    assert "V5_CHROME" in res["tracks"]
    assert res["tracks"][-2:] == ["A1_VO", "A2_BGM"]
    assert res["shot_count"] == 4
    assert res["highlight_count"] == 1
    assert res["subtitle_count"] == 4

    otio_doc = json.loads(Path(res["otio_path"]).read_text(encoding="utf-8"))
    assert otio_doc["OTIO_SCHEMA"] == "Timeline.1"
    assert otio_doc["tracks"]["OTIO_SCHEMA"] == "Stack.1"

    tracks = {tr["name"]: tr for tr in otio_doc["tracks"]["children"]}
    v1_bg = tracks["V1_BG"]["children"][0]
    assert v1_bg["OTIO_SCHEMA"] == "Clip.2"
    assert Path(file_uri_to_path(v1_bg["media_references"]["DEFAULT_MEDIA"]["target_url"])).is_file()

    # Check Midnight Indigo background color at pixel (1, 1) (off the 48px grid line)
    bg_im = Image.open(res["bg_png_path"]).convert("RGB")
    assert bg_im.size == (1920, 1080)
    assert bg_im.getpixel((1, 1)) == (22, 24, 44)
    assert bg_im.getpixel((0, 0)) == (30, 33, 59)

    # Check V2 shot clips: integer-frame zero-gap + still PNG available_range >= source_range
    v2_children = tracks["V2_SHOTS"]["children"]
    assert len(v2_children) == 4
    total_dur = 0
    for clip in v2_children:
        assert clip["OTIO_SCHEMA"] == "Clip.2"
        sr = clip["source_range"]
        ref = clip["media_references"]["DEFAULT_MEDIA"]
        ar = ref["available_range"]
        assert sr["OTIO_SCHEMA"] == "TimeRange.1"
        assert ar["OTIO_SCHEMA"] == "TimeRange.1"
        assert sr["duration"]["rate"] == 30.0
        assert isinstance(sr["duration"]["value"], int)
        assert isinstance(ar["duration"]["value"], int)
        assert ar["duration"]["value"] >= sr["duration"]["value"]
        # DaVinci Resolve 18.6.6 on Windows rejects file:///C:/... URIs and requires plain forward-slash paths.
        assert not ref["target_url"].startswith("file://")
        assert "\\" not in ref["target_url"]
        assert Path(ref["target_url"]).is_file()
        total_dur += sr["duration"]["value"]
    assert total_dur == res["total_frames"]

    # Check V3 highlight clip is transparent RGBA PNG
    v3_clips = [c for c in tracks["V3_HIGHLIGHTS"]["children"] if c["OTIO_SCHEMA"] == "Clip.2"]
    assert len(v3_clips) == 1
    hl_path = Path(file_uri_to_path(v3_clips[0]["media_references"]["DEFAULT_MEDIA"]["target_url"]))
    hl_im = Image.open(hl_path)
    assert hl_im.mode == "RGBA"
    assert hl_im.getpixel((10, 10))[3] == 0


def test_import_roundtrip_metadata_preserved_and_stripped(tmp_path: Path) -> None:
    ep = _make_synthetic_episode(tmp_path, with_bgm=False)
    out_dir = tmp_path / "otio_out"
    res = export_commentary_otio(episode_dir=ep, out_dir=out_dir)
    otio_path = Path(res["otio_path"])

    # 1) Metadata preserved
    ov_keep = import_otio_overrides(otio_path=otio_path, episode_dir=ep)
    assert ov_keep["schema_version"] == 1
    assert set(ov_keep["shots"].keys()) == {"shot_01", "shot_02", "shot_03", "shot_04"}
    assert all(ov_keep["shots"][k]["enabled"] is True for k in ov_keep["shots"])
    assert ov_keep["highlights"]["shot_02"]["enabled"] is True
    assert ov_keep["extra_clips"] == []

    # 2) Strip all clip metadata (simulate DaVinci Resolve 18.6.6 export) + delete shot_03 + reorder shot_04 before shot_02 + insert B-roll
    doc = json.loads(otio_path.read_text(encoding="utf-8"))
    for tr in doc["tracks"]["children"]:
        tr["metadata"] = {}
        for item in tr.get("children") or []:
            item["metadata"] = {}

    v2 = next(t for t in doc["tracks"]["children"] if t["name"] == "V2_SHOTS")
    c1, c2, _c3_deleted, c4 = v2["children"]
    broll = {
        "OTIO_SCHEMA": "Clip.2",
        "metadata": {},
        "name": "user_broll_city",
        "source_range": {
            "OTIO_SCHEMA": "TimeRange.1",
            "start_time": {"OTIO_SCHEMA": "RationalTime.1", "rate": 30.0, "value": 0},
            "duration": {"OTIO_SCHEMA": "RationalTime.1", "rate": 30.0, "value": 90},
        },
        "enabled": True,
        "media_references": {
            "DEFAULT_MEDIA": {
                "OTIO_SCHEMA": "ExternalReference.1",
                "metadata": {},
                "name": "user_broll_city.mp4",
                "available_range": {
                    "OTIO_SCHEMA": "TimeRange.1",
                    "start_time": {"OTIO_SCHEMA": "RationalTime.1", "rate": 30.0, "value": 0},
                    "duration": {"OTIO_SCHEMA": "RationalTime.1", "rate": 30.0, "value": 90},
                },
                "target_url": "file:///C:/Users/demo/B%E5%8D%B7/user_broll_city.mp4",
            }
        },
        "active_media_reference_key": "DEFAULT_MEDIA",
    }
    # Reorder: c1, c4, broll, c2 (c3 deleted)
    v2["children"] = [c1, c4, broll, c2]

    # Also rename c2 to something generic so stem fallback is exercised
    c2["name"] = "Video Clip 99"

    edited_path = tmp_path / "resolve_edited.otio"
    edited_path.write_text(json.dumps(doc, ensure_ascii=False, indent=2), encoding="utf-8")

    base_ov = tmp_path / "base_overrides.json"
    base_ov.write_text(
        json.dumps({"schema_version": 1, "sentences": {"S001": {"pause_after_sec": 0.4}}}, ensure_ascii=False),
        encoding="utf-8",
    )
    out_ov = tmp_path / "overrides_out.json"
    ov_edit = import_otio_overrides(
        otio_path=edited_path,
        out_overrides_path=out_ov,
        episode_dir=ep,
        base_overrides_path=base_ov,
    )
    assert out_ov.is_file()
    assert ov_edit["sentences"]["S001"]["pause_after_sec"] == 0.4
    assert ov_edit["shots"]["shot_03"]["enabled"] is False
    assert ov_edit["shots"]["shot_04"]["order"] == 1
    assert ov_edit["shots"]["shot_02"]["order"] == 2
    assert len(ov_edit["extra_clips"]) == 1
    assert ov_edit["extra_clips"][0]["name"] == "user_broll_city"
    assert ov_edit["extra_clips"][0]["duration_sec"] == pytest.approx(3.0, abs=0.01)
    assert ov_edit["highlights"]["shot_02"]["enabled"] is True


def test_cli_export_import_and_render_overrides_flag(tmp_path: Path) -> None:
    from citeline.cli import main

    ep = _make_synthetic_episode(tmp_path, with_bgm=False)
    out_dir = tmp_path / "cli_otio"

    rc = main(["commentary", "export-otio", "--episode-dir", str(ep), "--out-dir", str(out_dir)])
    assert rc == 0
    otio_file = out_dir / f"{ep.name}.otio"
    assert otio_file.is_file()

    out_ov = tmp_path / "cli_overrides.json"
    out_ov.write_text(
        json.dumps({"schema_version": 1, "sentences": {"S002": {"pron": "定制读音", "pause_after_sec": 0.5}}}, ensure_ascii=False),
        encoding="utf-8",
    )
    # In-place update using --overrides (without --out) must preserve existing sentences overrides
    rc = main(
        [
            "commentary",
            "import-otio",
            "--otio",
            str(otio_file),
            "--episode-dir",
            str(ep),
            "--overrides",
            str(out_ov),
        ]
    )
    assert rc == 0
    assert out_ov.is_file()
    merged = json.loads(out_ov.read_text(encoding="utf-8"))
    assert merged["sentences"]["S002"]["pron"] == "定制读音"
    assert merged["sentences"]["S002"]["pause_after_sec"] == 0.5

    # Default ep/overrides.json without --out or --overrides must also preserve existing sentences
    ep_ov = ep / "overrides.json"
    ep_ov.write_text(
        json.dumps({"schema_version": 1, "sentences": {"S003": {"pause_after_sec": 0.3}}}, ensure_ascii=False),
        encoding="utf-8",
    )
    rc = main(["commentary", "import-otio", "--otio", str(otio_file), "--episode-dir", str(ep)])
    assert rc == 0
    merged_ep = json.loads(ep_ov.read_text(encoding="utf-8"))
    assert merged_ep["sentences"]["S003"]["pause_after_sec"] == 0.3

    # Verify delta_start_sec falls back to metadata orig_start_sec when manifest is absent
    sb_only_dir = tmp_path / "sb_only"
    sb_only_dir.mkdir(parents=True, exist_ok=True)
    sb_only_path = sb_only_dir / "storyboard.json"
    sb_only_path.write_text((ep / "storyboard.json").read_text(encoding="utf-8"), encoding="utf-8")
    ov_no_manifest = import_otio_overrides(
        otio_path=otio_file,
        episode_dir=sb_only_dir,
        storyboard_path=sb_only_path,
    )
    assert ov_no_manifest["shots"]["shot_02"]["delta_start_sec"] == pytest.approx(0.0, abs=0.05)

    def _fake_render(**kwargs):
        return tmp_path / "fake.mp4"

    with patch("citeline.commentary.renderer.render_commentary_episode", side_effect=_fake_render) as m_render:
        rc = main(
            [
                "commentary",
                "render",
                "--episode-dir",
                str(ep),
                "--overrides",
                str(out_ov),
                "--start-sec",
                "2.5",
                "--duration-sec",
                "5.0",
                "--skip-approval-check",
            ]
        )
    assert rc == 0
    assert m_render.call_count == 1
    call_kwargs = m_render.call_args.kwargs
    assert call_kwargs["start_sec"] == 2.5
    assert call_kwargs["duration_sec"] == 5.0


def test_real_ep03_readonly_export_and_import(tmp_path: Path) -> None:
    ep03 = Path(r"C:\Users\jinx\Desktop\proj\citeline\data\commentary\ep03_spring_autumn_break")
    if not ep03.is_dir() or not (ep03 / "storyboard.json").is_file():
        pytest.skip("Local ep03_spring_autumn_break episode directory not available")

    out_dir = tmp_path / "ep03_otio"
    res = export_commentary_otio(episode_dir=ep03, out_dir=out_dir)
    assert res["ok"] is True
    assert res["shot_count"] >= 20
    assert res["total_frames"] > 25000
    assert "V1_BG" in res["tracks"]
    assert "V2_SHOTS" in res["tracks"]
    assert "V5_CHROME" in res["tracks"]
    assert "A1_VO" in res["tracks"]
    assert res["chrome_clip_count"] >= 1
    assert Path(res["srt_path"]).is_file()
    srt_text = Path(res["srt_path"]).read_text(encoding="utf-8")
    assert "引线观察" in srt_text

    # Confirm V2 total frames == total_frames with zero gaps
    otio_doc = json.loads(Path(res["otio_path"]).read_text(encoding="utf-8"))
    tracks_by_name = {t["name"]: t for t in otio_doc["tracks"]["children"]}
    v2 = tracks_by_name["V2_SHOTS"]
    assert sum(c["source_range"]["duration"]["value"] for c in v2["children"]) == res["total_frames"]

    # Confirm V5_CHROME covers full timeline and has transparent center
    v5 = tracks_by_name["V5_CHROME"]
    assert sum(c["source_range"]["duration"]["value"] for c in v5["children"]) == res["total_frames"]
    ch_url = v5["children"][0]["media_references"]["DEFAULT_MEDIA"]["target_url"]
    ch_im = Image.open(ch_url)
    assert ch_im.mode == "RGBA"
    assert ch_im.getpixel((960, 540))[3] == 0

    # Confirm V6_PROGRESS exists and points to non-empty .mov
    assert "V6_PROGRESS" in tracks_by_name
    v6_url = tracks_by_name["V6_PROGRESS"]["children"][0]["media_references"]["DEFAULT_MEDIA"]["target_url"]
    assert Path(v6_url).is_file() and Path(v6_url).stat().st_size > 0

    # Confirm A1_VO is converted to 48kHz Stereo PCM16 WAV for Resolve 18.6 channel mapping
    import wave as _wave

    a1 = tracks_by_name["A1_VO"]
    assert a1["metadata"].get("Resolve_OTIO", {}).get("Audio Type") == "Stereo"
    a1_url = a1["children"][0]["media_references"]["DEFAULT_MEDIA"]["target_url"]
    with _wave.open(a1_url, "rb") as wf:
        assert wf.getnchannels() == 2
        assert wf.getframerate() == 48000

    # Confirm V4_AVATARS (when local profiles exist) is RGBA and sums to total_frames
    if "V4_AVATARS" in tracks_by_name:
        v4 = tracks_by_name["V4_AVATARS"]
        assert sum(c["source_range"]["duration"]["value"] for c in v4["children"]) == res["total_frames"]
        v4_clips = [c for c in v4["children"] if c["OTIO_SCHEMA"] == "Clip.2"]
        assert len(v4_clips) >= 1
        av_url = v4_clips[0]["media_references"]["DEFAULT_MEDIA"]["target_url"]
        av_im = Image.open(av_url)
        assert av_im.mode == "RGBA"
        assert av_im.getpixel((960, 540))[3] == 0

    # Round-trip import strictly into tmp_path (never writing to ep03)
    ov_path = tmp_path / "ep03_overrides.json"
    ov = import_otio_overrides(otio_path=Path(res["otio_path"]), out_overrides_path=ov_path, episode_dir=ep03)
    assert ov_path.is_file()
    assert len(ov["shots"]) == res["shot_count"]
    assert all(v.get("enabled") is True for v in ov["shots"].values())
