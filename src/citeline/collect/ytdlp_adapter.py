"""Pluggable yt-dlp video subtitle/audio collector & anti-deletion archival backend."""

from __future__ import annotations

import hashlib
import html
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Optional
from urllib.parse import parse_qs, urlparse

from citeline.collect.adapters import TranscriptResult
from citeline.schema.models import ActorLevel, Channel, UnifiedItem

_SRT_INDEX_RE = re.compile(r"^\d+$")
_TIME_ARROW_RE = re.compile(r"\d{1,2}:\d{2}:\d{2}[.,]\d{3}\s*-->\s*\d{1,2}:\d{2}:\d{2}[.,]\d{3}")
_VTT_TAG_RE = re.compile(r"<[^>]+>")
_SUB_EXTS = (".srt", ".vtt")
_AUDIO_EXTS = (".m4a", ".mp3", ".opus", ".webm", ".wav", ".ogg", ".flac", ".aac")


def canonicalize_media_url(media_url: str) -> str:
    """Normalize Bilibili and YouTube URLs by stripping tracking query parameters."""
    raw = (media_url or "").strip()
    parsed = urlparse(raw)
    host = (parsed.hostname or "").lower()
    if "bilibili.com" in host and "/video/" in parsed.path:
        path = parsed.path if parsed.path.endswith("/") else f"{parsed.path}/"
        return f"https://www.bilibili.com{path}"
    if host in ("youtu.be", "www.youtu.be"):
        vid = parsed.path.strip("/").split("/")[0]
        if vid:
            return f"https://www.youtube.com/watch?v={vid}"
    if "youtube.com" in host:
        qs = parse_qs(parsed.query)
        vid = (qs.get("v") or [""])[0].strip()
        if vid:
            return f"https://www.youtube.com/watch?v={vid}"
    return raw


def clean_subtitle_text(raw_sub: str) -> str:
    """Convert .srt or .vtt subtitle text into clean verbatim plain text without timestamps or cue tags."""
    out_lines: list[str] = []
    prev_norm = ""
    for line in (raw_sub or "").splitlines():
        s = line.strip()
        if not s:
            continue
        if s.upper().startswith("WEBVTT") or s.startswith("Kind:") or s.startswith("Language:") or s.startswith("NOTE"):
            continue
        if _SRT_INDEX_RE.match(s) or _TIME_ARROW_RE.search(s):
            continue
        s = _VTT_TAG_RE.sub("", s)
        s = html.unescape(s)
        s = re.sub(r"\s+", " ", s).strip()
        if not s:
            continue
        if s == prev_norm:
            continue
        out_lines.append(s)
        prev_norm = s
    return "\n".join(out_lines)


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def _parse_ytdlp_published_at(meta: dict[str, Any], fallback: datetime) -> datetime:
    ts = meta.get("timestamp") or meta.get("release_timestamp")
    if isinstance(ts, (int, float)) and ts > 0:
        try:
            return datetime.fromtimestamp(float(ts), tz=timezone.utc)
        except (OSError, OverflowError, ValueError):
            pass
    upload_date = str(meta.get("upload_date") or "").strip()
    if len(upload_date) == 8 and upload_date.isdigit():
        try:
            return datetime.strptime(upload_date, "%Y%m%d").replace(tzinfo=timezone.utc)
        except ValueError:
            pass
    return fallback


def resolve_ytdlp_command(
    *,
    which_fn: Callable[[str], Optional[str]] = shutil.which,
    find_spec_fn: Callable[[str], Any] = importlib.util.find_spec,
) -> Optional[list[str]]:
    """Resolve yt-dlp invocation as argv list without assuming global base-env installs."""
    exe = which_fn("yt-dlp")
    if exe:
        return [exe]
    if find_spec_fn("yt_dlp") is not None:
        return [sys.executable, "-m", "yt_dlp"]
    return None


@dataclass(frozen=True)
class YtDlpExtraction:
    """Full structured result of one yt-dlp subtitle-first / audio-fallback archival run."""

    canonical_url: str
    title: str
    uploader: str
    published_at: datetime
    transcript: TranscriptResult
    mode: str  # "subtitle" | "audio_asr" | "audio_only"
    audio_path: Optional[str] = None
    audio_sha256: Optional[str] = None
    audit_path: Optional[str] = None


class YtDlpTranscriptAdapter:
    """Pluggable yt-dlp TranscriptAdapter: native subtitles first, audio + SHA-256 archival fallback."""

    def __init__(
        self,
        *,
        cache_dir: Path | str = Path("data/ytdlp_cache"),
        sub_langs: str = "zh-Hans,zh-CN,zh,ai-zh,en",
        cookies_from_browser: Optional[str] = None,
        timeout_s: float = 120.0,
        asr_fn: Optional[Callable[[Path], str]] = None,
        run_fn: Callable[..., Any] = subprocess.run,
        which_fn: Callable[[str], Optional[str]] = shutil.which,
        find_spec_fn: Callable[[str], Any] = importlib.util.find_spec,
    ) -> None:
        self.cache_dir = Path(cache_dir)
        self.sub_langs = sub_langs
        env_browser = os.getenv("CITELINE_YTDLP_COOKIES_FROM_BROWSER", "").strip()
        self.cookies_from_browser = (
            cookies_from_browser.strip() if cookies_from_browser is not None else env_browser
        )
        self.timeout_s = timeout_s
        self.asr_fn = asr_fn
        self._run_fn = run_fn
        self._which_fn = which_fn
        self._find_spec_fn = find_spec_fn

    def _base_cmd(self) -> list[str]:
        cmd = resolve_ytdlp_command(which_fn=self._which_fn, find_spec_fn=self._find_spec_fn)
        if not cmd:
            raise RuntimeError(
                "yt-dlp is not available in the active Python environment. "
                "Install it in your project venv via `pip install yt-dlp`."
            )
        if self.cookies_from_browser:
            cmd = [*cmd, "--cookies-from-browser", self.cookies_from_browser]
        return cmd

    def _exec(self, args: list[str]) -> Any:
        try:
            proc = self._run_fn(
                args,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=self.timeout_s,
            )
        except subprocess.TimeoutExpired as exc:
            raise TimeoutError(f"yt-dlp timed out after {self.timeout_s}s") from exc
        if getattr(proc, "returncode", 1) != 0:
            err = (getattr(proc, "stderr", "") or getattr(proc, "stdout", "") or "").strip()
            raise RuntimeError(f"yt-dlp exited with code {getattr(proc, 'returncode', 1)}: {err[:240]}")
        return proc

    def fetch_metadata(self, media_url: str) -> dict[str, Any]:
        """Run `yt-dlp --dump-json --no-playlist --skip-download` safely with argv list."""
        clean_url = canonicalize_media_url(media_url)
        proc = self._exec([*self._base_cmd(), "--dump-json", "--no-playlist", "--skip-download", clean_url])
        stdout = (getattr(proc, "stdout", "") or "").strip()
        if not stdout:
            return {}
        # Pick the first valid JSON object line
        for line in stdout.splitlines():
            s = line.strip()
            if s.startswith("{"):
                try:
                    return dict(json.loads(s))
                except json.JSONDecodeError:
                    continue
        return {}

    def extract(self, media_url: str) -> YtDlpExtraction:
        """Extract native subtitles first (skipping media download); fallback to audio + SHA-256 archival."""
        now = datetime.now(timezone.utc)
        clean_url = canonicalize_media_url(media_url)
        key = hashlib.sha1(clean_url.encode("utf-8")).hexdigest()[:12]
        work_dir = self.cache_dir / key
        work_dir.mkdir(parents=True, exist_ok=True)

        meta: dict[str, Any] = {}
        try:
            meta = self.fetch_metadata(clean_url)
        except Exception:
            # Metadata failure should still bubble up if subsequent download also fails
            meta = {}

        canonical = canonicalize_media_url(str(meta.get("webpage_url") or clean_url))
        title = str(meta.get("title") or "").strip()
        uploader = str(meta.get("uploader") or meta.get("channel") or "").strip()
        published_at = _parse_ytdlp_published_at(meta, now)

        out_tmpl = str(work_dir / f"{key}.%(ext)s")

        # 1) Subtitle-first pass (skips video/audio download)
        sub_cmd = [
            *self._base_cmd(),
            "--no-playlist",
            "--skip-download",
            "--write-subs",
            "--write-auto-subs",
            "--sub-langs",
            self.sub_langs,
            "--sub-format",
            "srt/vtt/best",
            "-o",
            out_tmpl,
            canonical,
        ]
        self._exec(sub_cmd)

        sub_files = sorted(
            [p for p in work_dir.iterdir() if p.is_file() and p.suffix.lower() in _SUB_EXTS],
            key=lambda p: (0 if p.suffix.lower() == ".srt" else 1, p.name),
        )
        if sub_files:
            best_sub = sub_files[0]
            clean_text = clean_subtitle_text(best_sub.read_text(encoding="utf-8", errors="replace"))
            if clean_text:
                audit_path = work_dir / f"{key}.audit.json"
                audit_path.write_text(
                    json.dumps(
                        {
                            "canonical_url": canonical,
                            "title": title,
                            "uploader": uploader,
                            "published_at": published_at.isoformat(),
                            "collected_at": now.isoformat(),
                            "mode": "subtitle",
                            "subtitle_path": str(best_sub),
                            "subtitle_sha256": _sha256_file(best_sub),
                        },
                        ensure_ascii=False,
                        indent=2,
                    ),
                    encoding="utf-8",
                )
                return YtDlpExtraction(
                    canonical_url=canonical,
                    title=title,
                    uploader=uploader,
                    published_at=published_at,
                    transcript=TranscriptResult(full_text=clean_text, segments_path=str(best_sub)),
                    mode="subtitle",
                    audit_path=str(audit_path),
                )

        # 2) Audio-stream fallback when no subtitles are available
        audio_cmd = [
            *self._base_cmd(),
            "--no-playlist",
            "-x",
            "--audio-format",
            "m4a",
            "-o",
            out_tmpl,
            canonical,
        ]
        self._exec(audio_cmd)

        audio_files = sorted(
            [p for p in work_dir.iterdir() if p.is_file() and p.suffix.lower() in _AUDIO_EXTS],
            key=lambda p: p.stat().st_size,
            reverse=True,
        )
        if not audio_files:
            raise RuntimeError(f"yt-dlp produced neither subtitles nor audio file in {work_dir}")

        audio_file = audio_files[0]
        audio_sha = _sha256_file(audio_file)
        asr_text = ""
        mode = "audio_only"
        if self.asr_fn is not None:
            asr_text = (self.asr_fn(audio_file) or "").strip()
            if asr_text:
                mode = "audio_asr"

        if not asr_text:
            asr_text = f"[AUDIO_ARCHIVED_PENDING_ASR] {title or canonical} (sha256={audio_sha[:16]})"

        audit_path = work_dir / f"{key}.audit.json"
        audit_path.write_text(
            json.dumps(
                {
                    "canonical_url": canonical,
                    "title": title,
                    "uploader": uploader,
                    "published_at": published_at.isoformat(),
                    "collected_at": now.isoformat(),
                    "mode": mode,
                    "audio_path": str(audio_file),
                    "audio_sha256": audio_sha,
                },
                ensure_ascii=False,
                indent=2,
            ),
            encoding="utf-8",
        )
        return YtDlpExtraction(
            canonical_url=canonical,
            title=title,
            uploader=uploader,
            published_at=published_at,
            transcript=TranscriptResult(full_text=asr_text, segments_path=str(audio_file)),
            mode=mode,
            audio_path=str(audio_file),
            audio_sha256=audio_sha,
            audit_path=str(audit_path),
        )

    def transcribe(self, media_url: str) -> TranscriptResult:
        """Implement TranscriptAdapter protocol returning TranscriptResult."""
        return self.extract(media_url).transcript

    def collect_item(
        self,
        *,
        media_url: str,
        source_name: str,
        published_at: datetime | None = None,
        actor_level: ActorLevel = ActorLevel.INDIVIDUAL,
        location_hint: str | None = None,
    ) -> UnifiedItem:
        """Extract video transcript/audio archive and wrap as a 01_collect UnifiedItem."""
        now = datetime.now(timezone.utc)
        ext = self.extract(media_url)
        media_refs = [ref for ref in (ext.transcript.segments_path, ext.audit_path) if ref]
        return UnifiedItem.create(
            channel=Channel.SHORT_VIDEO,
            actor_level=actor_level,
            source_name=source_name,
            published_at=published_at or ext.published_at,
            collected_at=now,
            url=ext.canonical_url,
            title=ext.title or None,
            location_hint=location_hint,
            raw_text=ext.transcript.full_text,
            media_refs=media_refs,
        )
