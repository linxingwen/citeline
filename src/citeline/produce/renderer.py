"""Deterministic HTML5 Canvas renderer and Playwright->FFmpeg video encoder."""

from __future__ import annotations

import base64
import io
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
            def _acoustic_weight(ln_obj: Any, is_last: bool) -> float:
                spk = (ln_obj.spoken_text or ln_obj.display_text or "").strip()
                commas = sum(spk.count(p) for p in ("，", "、", "；", "：", "。"))
                core_chars = max(1, len(spk) - commas)
                # Account for natural Chinese comma breath pauses (~1.8 chars) and clause boundaries
                return float(core_chars) + 1.8 * commas + (0.0 if is_last else 1.8)

            weights = [_acoustic_weight(x, j == len(grp) - 1) for j, x in enumerate(grp)]
            total_weight = sum(weights) or 1.0
            cursor = a_ts
            span = max(0.2, b_ts - a_ts)
            for j, ln in enumerate(grp):
                w = weights[j] / total_weight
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
  if (t >= 0) {{
    ctx.fillStyle = "#e68a3e";
    ctx.fillRect(0, barY, W * ratio, 4);
  }}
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

window.renderBase = function(activeIdx, showSubtitle) {{
  const arr = MANIFEST.sentences || [];
  const active = (activeIdx >= 0 && activeIdx < arr.length) ? arr[activeIdx] : (arr[0] || null);
  drawPaperBackground();
  drawTopHeader(active);
  drawEvidenceCard(active, 0);
  drawRightPanel(active);
  drawSubtitle(showSubtitle && active ? active.text : "");
  drawChapterBar(active, -1);
}};

window.renderAt(0);
</script>
</body>
</html>"""


def compute_frame_states(
    manifest: dict[str, Any],
    *,
    fps: int = 30,
) -> tuple[list[tuple[int, bool]], list[tuple[int, bool]]]:
    """Map every frame to its unique static visual state (active_sentence_idx, show_subtitle)."""
    duration = float(manifest.get("duration") or 0.0)
    if duration <= 0.0:
        raise ValueError("Manifest duration must be > 0")
    total_frames = max(1, int(round(duration * fps)))
    sentences = manifest.get("sentences") or []

    frame_keys: list[tuple[int, bool]] = []
    unique_keys: list[tuple[int, bool]] = []
    seen: set[tuple[int, bool]] = set()

    for frame_idx in range(total_frames):
        t = frame_idx / fps
        if not sentences:
            key = (-1, False)
        else:
            active_idx = 0
            for i, s in enumerate(sentences):
                if t >= float(s["a"]):
                    active_idx = i
                else:
                    break
            show_sub = False
            for s in sentences:
                if float(s["a"]) <= t <= float(s["b"]) + 0.14:
                    show_sub = True
                    break
            key = (active_idx, show_sub)
        frame_keys.append(key)
        if key not in seen:
            seen.add(key)
            unique_keys.append(key)

    return frame_keys, unique_keys


def _detect_video_encoder() -> list[str]:
    """Auto-detect NVIDIA NVENC hardware encoder; fall back cleanly to libx264."""
    try:
        probe = subprocess.run(
            [
                "ffmpeg",
                "-hide_banner",
                "-loglevel",
                "error",
                "-f",
                "lavfi",
                "-i",
                "color=c=black:s=64x64:d=0.04",
                "-c:v",
                "h264_nvenc",
                "-f",
                "null",
                "-",
            ],
            capture_output=True,
            timeout=5,
        )
        if probe.returncode == 0:
            return ["-c:v", "h264_nvenc", "-preset", "p4", "-cq", "20"]
    except Exception:
        pass
    return ["-c:v", "libx264", "-preset", "fast", "-crf", "19"]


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
    """Render deterministic Canvas base states via Playwright, stamp progress bar in NumPy, pipe to FFmpeg."""
    import numpy as np
    from PIL import Image
    from playwright.sync_api import sync_playwright

    out_mp4.parent.mkdir(parents=True, exist_ok=True)
    html_text = build_player_html(manifest, width=width, height=height)
    if player_html_path is not None:
        player_html_path.parent.mkdir(parents=True, exist_ok=True)
        player_html_path.write_text(html_text, encoding="utf-8")

    duration = float(manifest.get("duration") or 0.0)
    frame_keys, unique_keys = compute_frame_states(manifest, fps=fps)
    total_frames = len(frame_keys)

    preview_targets: dict[int, str] = {}
    if preview_dir is not None:
        preview_dir.mkdir(parents=True, exist_ok=True)
        preview_targets = {
            max(0, int(total_frames * 0.08)): "preview_01_intro.png",
            max(0, int(total_frames * 0.45)): "preview_02_mid.png",
            max(0, int(total_frames * 0.85)): "preview_03_end.png",
        }

    # Phase 1: Render ONLY the ~60-110 unique static base frames in Playwright (~3s total)
    base_cache: dict[tuple[int, bool], np.ndarray] = {}
    with sync_playwright() as pw:
        browser = pw.chromium.launch(channel="msedge", headless=True)
        page = browser.new_page(viewport={"width": width, "height": height}, device_scale_factor=1)
        page.set_content(html_text, wait_until="load")
        page.wait_for_function("() => window.__IMAGES_READY__ === true", timeout=15000)

        for active_idx, show_sub in unique_keys:
            page.evaluate("([idx, sub]) => window.renderBase(idx, sub)", [active_idx, show_sub])
            png_bytes = page.screenshot(type="png")
            arr = np.asarray(Image.open(io.BytesIO(png_bytes)).convert("RGB"), dtype=np.uint8).copy()
            base_cache[(active_idx, show_sub)] = arr
        browser.close()

    # Phase 2: Stamp the 4px orange progress bar in NumPy and pipe raw RGB24 directly to FFmpeg
    encoder_args = _detect_video_encoder()
    ffmpeg_cmd = [
        "ffmpeg",
        "-y",
        "-f",
        "rawvideo",
        "-pix_fmt",
        "rgb24",
        "-s",
        f"{width}x{height}",
        "-r",
        str(fps),
        "-i",
        "-",
        "-i",
        str(audio_path),
        *encoder_args,
        "-pix_fmt",
        "yuv420p",
        "-c:a",
        "aac",
        "-b:a",
        "192k",
        "-shortest",
        str(out_mp4),
    ]

    bar_y = height - 64
    orange_rgb = np.array([230, 138, 62], dtype=np.uint8)
    track_rgb = np.array([43, 48, 58], dtype=np.uint8)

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
            for frame_idx, state_key in enumerate(frame_keys):
                arr = base_cache[state_key]
                ratio = min(1.0, max(0.0, (frame_idx / fps) / duration))
                prog_px = int(round(width * ratio))
                if prog_px > 0:
                    arr[bar_y : bar_y + 4, :prog_px] = orange_rgb
                if frame_idx in preview_targets:
                    Image.fromarray(arr).save(preview_dir / preview_targets[frame_idx])
                proc.stdin.write(arr.tobytes())
                if prog_px > 0:
                    arr[bar_y : bar_y + 4, :prog_px] = track_rgb
            proc.stdin.close()
            ret = proc.wait()
            if ret != 0:
                err_tail = ffmpeg_log_path.read_text(encoding="utf-8", errors="replace")[-1200:]
                raise RuntimeError(f"FFmpeg encode failed (code={ret}): {err_tail}")
        finally:
            if proc.poll() is None:
                proc.kill()

    return out_mp4
