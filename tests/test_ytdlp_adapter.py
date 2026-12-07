"""Offline unit tests for yt-dlp TranscriptAdapter, BiliNote fallback, and runtime_deps probe."""

from __future__ import annotations

import hashlib
import json
import subprocess
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from citeline.collect.adapters import TranscriptResult
from citeline.collect.video_adapter import (
    BiliNoteTranscriptAdapter,
    FallbackTranscriptAdapter,
    build_transcript_adapter,
    canonicalize_video_url,
)
from citeline.collect.ytdlp_adapter import (
    YtDlpTranscriptAdapter,
    clean_subtitle_text,
)
from citeline.config import CitelineConfig
from citeline.runtime_deps import probe_ytdlp
from citeline.schema.models import ActorLevel, Channel


def test_clean_subtitle_text_strips_srt_and_vtt_noise() -> None:
    vtt = """WEBVTT
Kind: captions
Language: zh-Hans

00:00:01.000 --> 00:00:03.500
<c>大家好，欢迎收看本期节目</c>

00:00:03.500 --> 00:00:05.000
大家好，欢迎收看本期节目

00:00:05.000 --> 00:00:08.000
今天我们核查&amp;对比三个公开数据。
"""
    cleaned = clean_subtitle_text(vtt)
    assert cleaned == "大家好，欢迎收看本期节目\n今天我们核查&对比三个公开数据。"


def test_canonicalize_video_url_handles_bilibili_and_youtube() -> None:
    assert (
        canonicalize_video_url("https://www.bilibili.com/video/BV1xx411c7mD?spm_id_from=333.999")
        == "https://www.bilibili.com/video/BV1xx411c7mD/"
    )
    assert (
        canonicalize_video_url("https://youtu.be/dQw4w9WgXcQ?si=tracking123")
        == "https://www.youtube.com/watch?v=dQw4w9WgXcQ"
    )
    assert (
        canonicalize_video_url("https://www.youtube.com/watch?v=dQw4w9WgXcQ&feature=share")
        == "https://www.youtube.com/watch?v=dQw4w9WgXcQ"
    )


def test_ytdlp_subtitle_first_skips_audio_download_and_parses_metadata(tmp_path: Path) -> None:
    calls: list[list[str]] = []

    def fake_run(cmd: list[str], **kwargs: Any) -> SimpleNamespace:
        calls.append(cmd)
        assert isinstance(cmd, list)  # Must never use shell string
        if "--dump-json" in cmd:
            meta = {
                "title": "测试视频标题",
                "uploader": "权威机构官号",
                "timestamp": 1733558400,  # 2024-12-07 08:00:00 UTC
                "webpage_url": "https://www.bilibili.com/video/BV1test00001/",
            }
            return SimpleNamespace(returncode=0, stdout=json.dumps(meta, ensure_ascii=False), stderr="")
        if "--write-subs" in cmd:
            out_idx = cmd.index("-o") + 1
            out_tmpl = cmd[out_idx]
            srt_path = Path(out_tmpl.replace("%(ext)s", "zh-Hans.srt"))
            srt_path.parent.mkdir(parents=True, exist_ok=True)
            srt_path.write_text(
                "1\n00:00:00,000 --> 00:00:02,000\n第一句原声字幕。\n\n2\n00:00:02,500 --> 00:00:05,000\n第二句原声字幕。\n",
                encoding="utf-8",
            )
            return SimpleNamespace(returncode=0, stdout="", stderr="")
        raise AssertionError(f"Audio download should not be invoked when subtitles exist: {cmd}")

    adapter = YtDlpTranscriptAdapter(
        cache_dir=tmp_path / "cache",
        cookies_from_browser="edge",
        run_fn=fake_run,
        which_fn=lambda _: "yt-dlp",
    )
    item = adapter.collect_item(
        media_url="https://www.bilibili.com/video/BV1test00001?vd_source=abc",
        source_name="B站-权威机构",
        actor_level=ActorLevel.CENTRAL_MEDIA,
    )
    assert item.channel == Channel.SHORT_VIDEO
    assert item.url == "https://www.bilibili.com/video/BV1test00001/"
    assert item.title == "测试视频标题"
    assert item.published_at == datetime(2024, 12, 7, 8, 0, tzinfo=timezone.utc)
    assert item.raw_text == "第一句原声字幕。\n第二句原声字幕。"
    assert len(calls) == 2  # dump-json + write-subs only; NO audio download
    assert "--cookies-from-browser" in calls[0] and "edge" in calls[0]


def test_ytdlp_audio_fallback_archives_sha256_and_supports_asr_hook(tmp_path: Path) -> None:
    audio_bytes = b"FAKE_M4A_AUDIO_PAYLOAD_FOR_AUDIT"
    expected_sha = hashlib.sha256(audio_bytes).hexdigest()

    def fake_run(cmd: list[str], **kwargs: Any) -> SimpleNamespace:
        if "--dump-json" in cmd:
            return SimpleNamespace(
                returncode=0,
                stdout=json.dumps({"title": "无字幕现场视频", "upload_date": "20261201"}),
                stderr="",
            )
        if "--write-subs" in cmd:
            # No subtitle files produced
            return SimpleNamespace(returncode=0, stdout="", stderr="")
        if "-x" in cmd:
            out_idx = cmd.index("-o") + 1
            out_tmpl = cmd[out_idx]
            audio_path = Path(out_tmpl.replace("%(ext)s", "m4a"))
            audio_path.parent.mkdir(parents=True, exist_ok=True)
            audio_path.write_bytes(audio_bytes)
            return SimpleNamespace(returncode=0, stdout="", stderr="")
        return SimpleNamespace(returncode=1, stdout="", stderr="unexpected")

    adapter = YtDlpTranscriptAdapter(
        cache_dir=tmp_path / "cache",
        asr_fn=lambda p: f"本地ASR转写完成:{p.name}",
        run_fn=fake_run,
        which_fn=lambda _: "yt-dlp",
    )
    ext = adapter.extract("https://www.youtube.com/watch?v=abc123XYZ")
    assert ext.mode == "audio_asr"
    assert ext.audio_sha256 == expected_sha
    assert ext.audio_path and Path(ext.audio_path).is_file()
    assert ext.audit_path and Path(ext.audit_path).is_file()
    audit = json.loads(Path(ext.audit_path).read_text(encoding="utf-8"))
    assert audit["audio_sha256"] == expected_sha
    assert ext.transcript.full_text.startswith("本地ASR转写完成:")
    assert ext.published_at == datetime(2026, 12, 1, 0, 0, tzinfo=timezone.utc)


def test_ytdlp_timeout_and_failure_raise_clear_errors(tmp_path: Path) -> None:
    def _timeout_run(cmd: list[str], **kwargs: Any) -> Any:
        raise subprocess.TimeoutExpired(cmd=cmd, timeout=5)

    adapter_to = YtDlpTranscriptAdapter(
        cache_dir=tmp_path / "c1",
        timeout_s=5.0,
        run_fn=_timeout_run,
        which_fn=lambda _: "yt-dlp",
    )
    with pytest.raises(TimeoutError, match="timed out"):
        adapter_to.transcribe("https://www.bilibili.com/video/BV1timeout/")

    def _fail_run(cmd: list[str], **kwargs: Any) -> SimpleNamespace:
        return SimpleNamespace(returncode=1, stdout="", stderr="ERROR: Sign in to confirm you're not a bot")

    adapter_err = YtDlpTranscriptAdapter(
        cache_dir=tmp_path / "c2",
        run_fn=_fail_run,
        which_fn=lambda _: "yt-dlp",
    )
    with pytest.raises(RuntimeError, match="exited with code 1"):
        adapter_err.transcribe("https://www.youtube.com/watch?v=blocked123")


def test_fallback_transcript_adapter_degrades_from_bilinote_to_ytdlp() -> None:
    class _BrokenBiliNote:
        def transcribe(self, media_url: str) -> TranscriptResult:
            raise ConnectionError("127.0.0.1:8483 connection refused")

    class _WorkingYtDlp:
        def transcribe(self, media_url: str) -> TranscriptResult:
            return TranscriptResult(full_text="降级字幕正文", segments_path="/tmp/demo.srt")

    fb = FallbackTranscriptAdapter(primary=_BrokenBiliNote(), fallback=_WorkingYtDlp())
    res = fb.transcribe("https://www.bilibili.com/video/BV1demo/")
    assert res.full_text == "降级字幕正文"
    assert fb.last_backend == "_WorkingYtDlp"
    assert "8483" in fb.last_primary_error

    cfg = CitelineConfig(transcript_backend="auto")
    assert isinstance(build_transcript_adapter(cfg), FallbackTranscriptAdapter)
    assert isinstance(build_transcript_adapter(cfg, backend="bilinote"), BiliNoteTranscriptAdapter)
    assert isinstance(build_transcript_adapter(cfg, backend="ytdlp"), YtDlpTranscriptAdapter)


def test_probe_ytdlp_detects_cli_module_and_missing() -> None:
    cli_res = probe_ytdlp(which_fn=lambda _: "/usr/bin/yt-dlp", find_spec_fn=lambda _: None)
    assert cli_res["available"] is True and cli_res["mode"] == "cli"

    mod_res = probe_ytdlp(which_fn=lambda _: None, find_spec_fn=lambda _: object())
    assert mod_res["available"] is True and mod_res["mode"] == "module"

    miss_res = probe_ytdlp(which_fn=lambda _: None, find_spec_fn=lambda _: None)
    assert miss_res["available"] is False
    assert "pip install yt-dlp" in miss_res["hint"]
