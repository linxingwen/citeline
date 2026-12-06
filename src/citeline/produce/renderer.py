"""Deterministic HTML5 Canvas renderer and Playwright->FFmpeg video encoder."""

from __future__ import annotations

import base64
import json
import subprocess
from pathlib import Path
from typing import Any, Optional

from citeline.produce.evidence_shot import EvidenceCardAsset, make_asset_key
from citeline.produce.profiles import REFERENCE_PROFILE, ShowProfile
from citeline.produce.scriptwriter import VideoScript


def build_render_manifest(
    script: VideoScript,
    timeline: dict[str, Any],
    assets: dict[str, EvidenceCardAsset],
    *,
    embed_base64: bool = True,
    profile: Optional[ShowProfile] = None,
    host_avatar_path: Optional[Path] = None,
) -> dict[str, Any]:
    """Combine VideoScript, TTS timeline.json, and PNG assets into one render manifest."""
    raw_sentences = timeline.get("sentences", [])
    duration = float(timeline.get("duration") or 0.0)
    if duration <= 0.0 and raw_sentences:
        duration = float(raw_sentences[-1]["b"]) + 0.5

    # Encode unique images once
    image_map: dict[str, str] = {}
    for key, asset in assets.items():
        p = Path(asset.image_path)
        if embed_base64 and p.exists():
            b64 = base64.b64encode(p.read_bytes()).decode("ascii")
            image_map[key] = f"data:image/png;base64,{b64}"
        else:
            image_map[key] = p.as_uri() if p.exists() else ""

    lines_by_idx = {ln.line_id: ln for ln in script.lines}
    has_tts_groups = any(ln.tts_group is not None for ln in script.lines)
    grouped_lines: dict[int, list[Any]] = {}
    if has_tts_groups:
        for ln in script.lines:
            if ln.tts_group is not None:
                grouped_lines.setdefault(ln.tts_group, []).append(ln)

    def _resolve_asset_key(ln: Any) -> str:
        if ln and ln.evidence_item_id and ln.highlight_quote:
            cand = make_asset_key(ln.evidence_item_id, ln.highlight_quote)
            if cand in assets:
                return cand
        return next(iter(assets.keys())) if assets else ""

    synced_sentences: list[dict[str, Any]] = []
    sub_idx = 0
    for s in raw_sentences:
        idx = int(s["i"])
        a_ts = float(s["a"])
        b_ts = float(s["b"])
        grp = grouped_lines.get(idx) if has_tts_groups else None
        if grp:
            total_chars = sum(max(1, len(x.display_text)) for x in grp)
            cursor = a_ts
            span = max(0.2, b_ts - a_ts)
            for j, ln in enumerate(grp):
                w = max(1, len(ln.display_text)) / total_chars
                seg_end = b_ts if j == len(grp) - 1 else round(cursor + span * w, 3)
                asset_key = _resolve_asset_key(ln)
                synced_sentences.append(
                    {
                        "i": sub_idx,
                        "text": ln.display_text,
                        "a": round(cursor, 3),
                        "b": seg_end,
                        "chapter_id": ln.chapter_id,
                        "claim_id": ln.claim_id or "",
                        "asset_key": asset_key,
                        "depth_level": ln.depth_level or "L1_timeline",
                        "actor": ln.actor or "",
                        "event_time": ln.event_time or "",
                        "source_name": ln.source_name or (assets[asset_key].source_name if asset_key in assets else ""),
                    }
                )
                cursor = seg_end
                sub_idx += 1
            continue

        ln = lines_by_idx.get(idx)
        asset_key = _resolve_asset_key(ln)
        synced_sentences.append(
            {
                "i": sub_idx,
                "text": s["text"],
                "a": a_ts,
                "b": b_ts,
                "chapter_id": ln.chapter_id if ln else script.chapters[0].chapter_id,
                "claim_id": ln.claim_id if ln else "",
                "asset_key": asset_key,
                "depth_level": (ln.depth_level or "L1_timeline") if ln else "L1_timeline",
                "actor": (ln.actor or "") if ln else "",
                "event_time": (ln.event_time or "") if ln else "",
                "source_name": (ln.source_name or (assets[asset_key].source_name if asset_key in assets else ""))
                if ln
                else "",
            }
        )
        sub_idx += 1

    prof = profile or REFERENCE_PROFILE
    if host_avatar_path is not None and host_avatar_path.is_file():
        if embed_base64:
            mime = "image/jpeg" if host_avatar_path.suffix.lower() in (".jpg", ".jpeg") else "image/png"
            b64 = base64.b64encode(host_avatar_path.read_bytes()).decode("ascii")
            image_map["__host_avatar__"] = f"data:{mime};base64,{b64}"
        else:
            image_map["__host_avatar__"] = host_avatar_path.as_uri()

    return {
        "topic_id": script.topic_id,
        "title": script.title,
        "show_name": prof.show_name,
        "header_subtitle": prof.header_subtitle,
        "badge_title": prof.badge_title,
        "badge_subtitle": prof.badge_subtitle,
        "duration": round(duration, 3),
        "chapters": [ch.model_dump() for ch in script.chapters],
        "sentences": synced_sentences,
        "images": image_map,
    }


def build_player_html(manifest: dict[str, Any], *, width: int = 1920, height: int = 1080) -> str:
    """Generate standalone HTML5 Canvas player exposing deterministic `window.renderAt(t)`."""
    manifest_json = json.dumps(manifest, ensure_ascii=False)
    return f"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8" />
<title>{manifest.get("title", "Citeline Video")}</title>
<style>
  html, body {{
    margin: 0;
    padding: 0;
    width: {width}px;
    height: {height}px;
    overflow: hidden;
    background: #e8dfd3;
  }}
  canvas {{
    display: block;
    width: {width}px;
    height: {height}px;
  }}
</style>
</head>
<body>
<canvas id="stage" width="{width}" height="{height}"></canvas>
<script>
const MANIFEST = {manifest_json};
const W = {width};
const H = {height};
const canvas = document.getElementById("stage");
const ctx = canvas.getContext("2d");

const imgCache = {{}};
const imgKeys = Object.keys(MANIFEST.images || {{}});
let loadedCount = 0;
window.__IMAGES_READY__ = imgKeys.length === 0;

for (const k of imgKeys) {{
  const im = new Image();
  im.onload = im.onerror = () => {{
    loadedCount += 1;
    if (loadedCount >= imgKeys.length) {{
      window.__IMAGES_READY__ = true;
    }}
  }};
  im.src = MANIFEST.images[k];
  imgCache[k] = im;
}}

function roundRectPath(x, y, w, h, r) {{
  ctx.beginPath();
  ctx.moveTo(x + r, y);
  ctx.arcTo(x + w, y, x + w, y + h, r);
  ctx.arcTo(x + w, y + h, x, y + h, r);
  ctx.arcTo(x, y + h, x, y, r);
  ctx.arcTo(x, y, x + w, y, r);
  ctx.closePath();
}}

function getSentenceAt(t) {{
  const arr = MANIFEST.sentences || [];
  if (!arr.length) return null;
  let active = arr[0];
  for (let i = 0; i < arr.length; i++) {{
    if (t >= arr[i].a) {{
      active = arr[i];
    }} else {{
      break;
    }}
  }}
  return active;
}}

function getDisplaySubtitle(t) {{
  const arr = MANIFEST.sentences || [];
  for (let i = 0; i < arr.length; i++) {{
    if (t >= arr[i].a && t <= arr[i].b + 0.14) {{
      return arr[i].text;
    }}
  }}
  return "";
}}

function drawPaperBackground() {{
  ctx.fillStyle = "#e8dfd3";
  ctx.fillRect(0, 0, W, H);
  ctx.strokeStyle = "#dcd1c1";
  ctx.lineWidth = 1;
  const step = 48;
  ctx.beginPath();
  for (let x = 0; x <= W; x += step) {{
    ctx.moveTo(x + 0.5, 0);
    ctx.lineTo(x + 0.5, H);
  }}
  for (let y = 0; y <= H; y += step) {{
    ctx.moveTo(0, y + 0.5);
    ctx.lineTo(W, y + 0.5);
  }}
  ctx.stroke();
}}

function drawTopHeader(active) {{
  ctx.fillStyle = "#4b453d";
  ctx.font = 'bold 22px "Microsoft YaHei", "PingFang SC", sans-serif';
  ctx.textBaseline = "middle";
  ctx.textAlign = "left";
  const showName = MANIFEST.show_name || "参考信息";
  const headerSub = MANIFEST.header_subtitle || "公开信源读报";
  const srcLabel = (active && active.source_name) ? ("  |  信源：" + active.source_name) : "";
  ctx.fillText(showName + " · " + headerSub + srcLabel, 56, 36);

  ctx.fillStyle = "#7a7064";
  ctx.font = '20px "Microsoft YaHei", "PingFang SC", sans-serif';
  ctx.textAlign = "right";
  const titleText = (MANIFEST.title || "").slice(0, 32);
  ctx.fillText(titleText, 1484, 36);
}}

function drawEvidenceCard(active, t) {{
  const cardX = 54, cardY = 64, cardW = 1430, cardH = 820;
  ctx.save();
  ctx.shadowColor = "rgba(35, 28, 20, 0.16)";
  ctx.shadowBlur = 28;
  ctx.shadowOffsetY = 10;
  ctx.fillStyle = "#ffffff";
  roundRectPath(cardX, cardY, cardW, cardH, 16);
  ctx.fill();
  ctx.restore();

  ctx.save();
  roundRectPath(cardX, cardY, cardW, cardH, 16);
  ctx.clip();

  const key = active ? active.asset_key : "";
  const im = imgCache[key];
  if (im && im.complete && im.naturalWidth > 0) {{
    const pad = 14;
    const innerW = cardW - pad * 2;
    const innerH = cardH - pad * 2;
    const scale = Math.min(innerW / im.naturalWidth, innerH / im.naturalHeight);
    const dw = im.naturalWidth * scale;
    const dh = im.naturalHeight * scale;
    const dx = cardX + (cardW - dw) / 2;
    const dy = cardY + (cardH - dh) / 2;
    ctx.drawImage(im, dx, dy, dw, dh);
  }} else {{
    ctx.fillStyle = "#faf8f4";
    ctx.fillRect(cardX, cardY, cardW, cardH);
  }}
  ctx.restore();
}}

function drawRightPanel(active) {{
  const px = 1516, py = 64, pw = 350, ph = 820;
  // Warm amber glow behind emblem (minimalist Reference-Info style)
  const cx = px + pw / 2;
  const cy = py + ph / 2 - 20;
  const grad = ctx.createRadialGradient(cx, cy, 24, cx, cy, 210);
  grad.addColorStop(0, "rgba(235, 140, 58, 0.34)");
  grad.addColorStop(0.6, "rgba(235, 140, 58, 0.12)");
  grad.addColorStop(1, "rgba(235, 140, 58, 0.0)");
  ctx.fillStyle = grad;
  ctx.fillRect(px, py, pw, ph);

  // Circular emblem (optional host avatar or minimalist text emblem)
  const avatarIm = imgCache["__host_avatar__"];
  ctx.save();
  ctx.shadowColor = "rgba(180, 95, 20, 0.22)";
  ctx.shadowBlur = 20;
  ctx.fillStyle = "#fffaf3";
  ctx.beginPath();
  ctx.arc(cx, cy, 96, 0, Math.PI * 2);
  ctx.fill();
  ctx.restore();

  if (avatarIm && avatarIm.complete && avatarIm.naturalWidth > 0) {{
    ctx.save();
    ctx.beginPath();
    ctx.arc(cx, cy, 94, 0, Math.PI * 2);
    ctx.clip();
    const s = Math.max(188 / avatarIm.naturalWidth, 188 / avatarIm.naturalHeight);
    const aw = avatarIm.naturalWidth * s;
    const ah = avatarIm.naturalHeight * s;
    ctx.drawImage(avatarIm, cx - aw / 2, cy - ah / 2, aw, ah);
    ctx.restore();
  }} else {{
    ctx.fillStyle = "#181a1f";
    ctx.font = 'bold 32px "Microsoft YaHei", "PingFang SC", sans-serif';
    ctx.textAlign = "center";
    ctx.textBaseline = "middle";
    ctx.fillText(MANIFEST.badge_title || "参考信息", cx, cy - 10);
    ctx.fillStyle = "#b45309";
    ctx.font = 'bold 18px Consolas, monospace';
    ctx.fillText(MANIFEST.badge_subtitle || "CITELINE", cx, cy + 24);
  }}

  ctx.save();
  ctx.beginPath();
  ctx.arc(cx, cy, 96, 0, Math.PI * 2);
  ctx.lineWidth = 4;
  ctx.strokeStyle = "#e68a3e";
  ctx.stroke();
  ctx.restore();
}}

function drawSubtitle(text) {{
  if (!text) return;
  ctx.save();
  ctx.font = 'bold 40px "Microsoft YaHei", "PingFang SC", "Noto Sans CJK SC", sans-serif';
  ctx.textAlign = "center";
  ctx.textBaseline = "middle";
  ctx.lineJoin = "round";
  ctx.lineWidth = 8;
  ctx.strokeStyle = "#141414";
  ctx.strokeText(text, W / 2, 946);
  ctx.fillStyle = "#ffffff";
  ctx.fillText(text, W / 2, 946);
  ctx.restore();
}}

function getChapterSpans() {{
  const chapters = MANIFEST.chapters || [];
  const sentences = MANIFEST.sentences || [];
  const total = Math.max(1, MANIFEST.duration || 1);
  if (!chapters.length) return [];

  const bounds = {{}};
  for (const s of sentences) {{
    const cid = s.chapter_id;
    if (!bounds[cid]) {{
      bounds[cid] = {{ start: s.a, end: s.b }};
    }} else {{
      bounds[cid].start = Math.min(bounds[cid].start, s.a);
      bounds[cid].end = Math.max(bounds[cid].end, s.b);
    }}
  }}

  const spans = [];
  let cursor = 0;
  for (let i = 0; i < chapters.length; i++) {{
    const ch = chapters[i];
    const b = bounds[ch.chapter_id];
    const start = i === 0 ? 0 : cursor;
    let end = i === chapters.length - 1 ? total : (b ? b.end : start + total / chapters.length);
    if (i < chapters.length - 1 && sentences.length) {{
      // Extend right up to the next chapter's first sentence start for seamless alignment
      const nextCh = chapters[i + 1];
      const nextB = bounds[nextCh.chapter_id];
      if (nextB) end = Math.max(end, nextB.start);
    }}
    end = Math.min(total, Math.max(start + 0.5, end));
    spans.push({{ ...ch, start, end }});
    cursor = end;
  }}
  return spans;
}}

function drawChapterBar(active, t) {{
  const barY = 1012;
  const barH = 68;
  ctx.fillStyle = "#121418";
  ctx.fillRect(0, barY, W, barH);

  const total = Math.max(1, MANIFEST.duration || 1);
  const ratio = Math.min(1, Math.max(0, t / total));
  const spans = getChapterSpans();
  if (!spans.length) return;
  const activeCh = active ? active.chapter_id : spans[0].chapter_id;

  ctx.font = 'bold 23px "Microsoft YaHei", "PingFang SC", sans-serif';
  ctx.textAlign = "center";
  ctx.textBaseline = "middle";

  for (let i = 0; i < spans.length; i++) {{
    const ch = spans[i];
    const sx = (ch.start / total) * W;
    const segW = ((ch.end - ch.start) / total) * W;
    const isAct = ch.chapter_id === activeCh;
    if (isAct) {{
      ctx.fillStyle = "rgba(230, 138, 62, 0.20)";
      ctx.fillRect(sx, barY + 4, segW, barH - 4);
    }}
    if (i > 0) {{
      ctx.fillStyle = "#2b303a";
      ctx.fillRect(Math.round(sx) - 1, barY + 12, 2, barH - 24);
    }}
    ctx.fillStyle = isAct ? "#f59e0b" : "#9ca3af";
    ctx.fillText(ch.label, sx + segW / 2, barY + barH / 2 + 2);
  }}

  // Top progress line drawn after segments so it aligns 1:1 with chapter dividers
  ctx.fillStyle = "#2b303a";
  ctx.fillRect(0, barY, W, 4);
  ctx.fillStyle = "#e68a3e";
  ctx.fillRect(0, barY, W * ratio, 4);
}}

window.renderAt = function(t) {{
  const active = getSentenceAt(t);
  drawPaperBackground();
  drawTopHeader(active);
  drawEvidenceCard(active, t);
  drawRightPanel(active);
  drawSubtitle(getDisplaySubtitle(t));
  drawChapterBar(active, t);
}};

window.renderAt(0);
</script>
</body>
</html>"""


def render_video(
    manifest: dict[str, Any],
    out_mp4: Path,
    audio_path: Path,
    *,
    fps: int = 30,
    width: int = 1920,
    height: int = 1080,
    preview_dir: Optional[Path] = None,
    player_html_path: Optional[Path] = None,
) -> Path:
    """Render deterministic Canvas frames via Playwright msedge piped to FFmpeg."""
    from playwright.sync_api import sync_playwright

    out_mp4.parent.mkdir(parents=True, exist_ok=True)
    html_text = build_player_html(manifest, width=width, height=height)
    if player_html_path is not None:
        player_html_path.parent.mkdir(parents=True, exist_ok=True)
        player_html_path.write_text(html_text, encoding="utf-8")

    duration = float(manifest.get("duration") or 0.0)
    if duration <= 0.0:
        raise ValueError("Manifest duration must be > 0")
    total_frames = max(1, int(round(duration * fps)))

    ffmpeg_cmd = [
        "ffmpeg",
        "-y",
        "-f",
        "image2pipe",
        "-vcodec",
        "mjpeg",
        "-r",
        str(fps),
        "-i",
        "-",
        "-i",
        str(audio_path),
        "-c:v",
        "libx264",
        "-preset",
        "medium",
        "-crf",
        "19",
        "-pix_fmt",
        "yuv420p",
        "-c:a",
        "aac",
        "-b:a",
        "192k",
        "-shortest",
        str(out_mp4),
    ]

    preview_targets: dict[int, str] = {}
    if preview_dir is not None:
        preview_dir.mkdir(parents=True, exist_ok=True)
        preview_targets = {
            max(0, int(total_frames * 0.08)): "preview_01_intro.png",
            max(0, int(total_frames * 0.45)): "preview_02_mid.png",
            max(0, int(total_frames * 0.85)): "preview_03_end.png",
        }

    with sync_playwright() as pw:
        browser = pw.chromium.launch(channel="msedge", headless=True)
        page = browser.new_page(viewport={"width": width, "height": height}, device_scale_factor=1)
        page.set_content(html_text, wait_until="load")
        page.wait_for_function("() => window.__IMAGES_READY__ === true", timeout=15000)

        ffmpeg_log_path = out_mp4.with_suffix(".ffmpeg.log")
        with ffmpeg_log_path.open("wb") as log_fh:
            proc = subprocess.Popen(
                ffmpeg_cmd,
                stdin=subprocess.PIPE,
                stdout=subprocess.DEVNULL,
                stderr=log_fh,
            )
            assert proc.stdin is not None
            try:
                for frame_idx in range(total_frames):
                    t = frame_idx / fps
                    page.evaluate("t => window.renderAt(t)", t)
                    if frame_idx in preview_targets:
                        page.screenshot(path=str(preview_dir / preview_targets[frame_idx]))
                    jpg_bytes = page.screenshot(type="jpeg", quality=92)
                    proc.stdin.write(jpg_bytes)
                proc.stdin.close()
                ret = proc.wait()
                if ret != 0:
                    err_tail = ffmpeg_log_path.read_text(encoding="utf-8", errors="replace")[-1200:]
                    raise RuntimeError(f"FFmpeg encode failed (code={ret}): {err_tail}")
            finally:
                if proc.poll() is None:
                    proc.kill()
                browser.close()

    return out_mp4
