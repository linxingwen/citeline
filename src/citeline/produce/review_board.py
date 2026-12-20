"""Static visual review board (Gate 2) for 03_produce before TTS/video rendering."""

from __future__ import annotations

import base64
import html
from pathlib import Path
from typing import Any

from citeline.produce.data_cards import make_visual_card_asset_key
from citeline.produce.evidence_shot import (
    EvidenceCardAsset,
    clean_media_source_name,
    compute_paragraph_idf,
    make_asset_key,
    make_clean_card_key,
    make_photo_asset_key,
    score_paragraph_relevance,
)
from citeline.produce.scriptwriter import (
    VideoScript,
    clause_quote_overlap,
    is_low_credibility_ugc_source,
)


def _encode_thumb(path: Path) -> str:
    if not path.is_file():
        return ""
    b64 = base64.b64encode(path.read_bytes()).decode("ascii")
    return f"data:image/png;base64,{b64}"


def audit_script_visual_bindings(
    script: VideoScript,
    assets: dict[str, EvidenceCardAsset],
) -> list[dict[str, Any]]:
    """Inspect every ScriptLine's evidence binding and flag potential editorial/visual risks."""
    para_clean_by_prefix: dict[str, list[EvidenceCardAsset]] = {}
    for k, a in assets.items():
        if k.startswith("clean_") and getattr(a, "item_id", "") and getattr(a, "quote", ""):
            if k != make_clean_card_key(a.item_id):
                para_clean_by_prefix.setdefault(a.item_id[:10], []).append(a)

    rows: list[dict[str, Any]] = []
    for ln in script.lines:
        asset = None
        # Match renderer.py priority: visual_card_id FIRST, then editorial_clipping, news_photo, context_clean
        if getattr(ln, "visual_card_id", None):
            asset = assets.get(make_visual_card_asset_key(str(ln.visual_card_id)))
        if asset is None and ln.evidence_item_id and ln.highlight_quote:
            asset = assets.get(make_asset_key(ln.evidence_item_id, ln.highlight_quote))
        elif asset is None and ln.evidence_item_id:
            if ln.shot_type == "news_photo":
                asset = assets.get(make_photo_asset_key(ln.evidence_item_id))
            is_opener = ln.claim_id is None and ln.shot_type != "host_center"
            if asset is None and not is_opener:
                cands = para_clean_by_prefix.get(ln.evidence_item_id[:10], [])
                if cands and ln.display_text:
                    bg_idf, num_idf = compute_paragraph_idf([a.quote for a in cands]) if len(cands) >= 2 else (None, None)
                    scored = [
                        (score_paragraph_relevance(ln.display_text, a.quote, bigram_idf=bg_idf, num_idf=num_idf), a)
                        for a in cands
                    ]
                    best_sc, best_a = max(scored, key=lambda x: x[0])
                    if best_sc >= 0.14:
                        asset = best_a
            if asset is None:
                asset = assets.get(make_clean_card_key(ln.evidence_item_id))
        capture_mode = (
            asset.capture_mode
            if asset is not None
            else ("host_center" if ln.shot_type == "host_center" else "missing")
        )
        overlap = clause_quote_overlap(ln.display_text, ln.highlight_quote or "")
        flags: list[str] = []
        raw_src = ln.source_name or (asset.source_name if asset else "")
        src_name = clean_media_source_name(raw_src) if raw_src else ""
        src_url = asset.source_url if asset else ""
        if is_low_credibility_ugc_source(raw_src or src_name, src_url):
            flags.append("LOW_CRED_UGC")
        if ln.claim_id and ln.highlight_quote and len(ln.display_text) >= 8 and overlap < 0.15:
            flags.append(f"LOW_OVERLAP({overlap:.2f})")
        if len(ln.display_text) > 26:
            flags.append(f"LONG_SUBTITLE({len(ln.display_text)}字)")
        rows.append(
            {
                "line_id": ln.line_id,
                "chapter_id": ln.chapter_id,
                "claim_id": ln.claim_id or "",
                "display_text": ln.display_text,
                "spoken_text": ln.spoken_text,
                "source_name": src_name,
                "capture_mode": capture_mode,
                "quote": ln.highlight_quote or "",
                "image_path": asset.image_path if asset else "",
                "overlap": round(overlap, 3),
                "flags": flags,
            }
        )
    return rows


def generate_review_board_html(
    script: VideoScript,
    assets: dict[str, EvidenceCardAsset],
    out_html: Path,
) -> tuple[Path, dict[str, Any]]:
    """Generate a self-contained static HTML review board for 10-second pre-render inspection."""
    rows = audit_script_visual_bindings(script, assets)
    flagged_count = sum(1 for r in rows if r["flags"])
    thumb_cache: dict[str, str] = {}

    cards_html: list[str] = []
    for r in rows:
        img_path = r["image_path"]
        if img_path and img_path not in thumb_cache:
            thumb_cache[img_path] = _encode_thumb(Path(img_path))
        thumb_uri = thumb_cache.get(img_path, "")
        img_tag = (
            f'<img class="thumb" src="{thumb_uri}" alt="evidence" />'
            if thumb_uri
            else '<div class="thumb missing">无证据截图</div>'
        )
        badges = "".join(
            f'<span class="badge warn">{html.escape(f)}</span>' for f in r["flags"]
        ) or '<span class="badge ok">OK</span>'
        row_cls = "row flagged" if r["flags"] else "row"
        cards_html.append(
            f"""<tr class="{row_cls}">
  <td class="col-id">#{r["line_id"]}<br/><span class="muted">{html.escape(r["chapter_id"])}</span><br/><span class="muted">{html.escape(r["claim_id"])}</span></td>
  <td class="col-text">
    <div class="sub">{html.escape(r["display_text"])}</div>
    <div class="spoken">口播：{html.escape(r["spoken_text"])}</div>
    <div class="meta">信源：<strong>{html.escape(r["source_name"])}</strong> · 模式：{html.escape(r["capture_mode"])} · 图文重合：{r["overlap"]:.2f}</div>
    <div class="quote">高亮引文：{html.escape(r["quote"])}</div>
    <div class="badges">{badges}</div>
  </td>
  <td class="col-img">{img_tag}</td>
</tr>"""
        )

    doc = f"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8" />
<title>Citeline 审片板 - {html.escape(script.title)}</title>
<style>
  body {{ font-family: "Microsoft YaHei", "PingFang SC", sans-serif; background: #f5f2ec; color: #1f2329; margin: 0; padding: 24px; }}
  header {{ display: flex; justify-content: space-between; align-items: baseline; border-bottom: 2px solid #d6cec2; padding-bottom: 12px; margin-bottom: 20px; }}
  h1 {{ margin: 0; font-size: 22px; }}
  .stats {{ font-size: 14px; color: #57534e; }}
  table {{ width: 100%; border-collapse: collapse; background: #fff; box-shadow: 0 2px 10px rgba(0,0,0,0.06); }}
  th, td {{ border-bottom: 1px solid #e7e2d9; padding: 12px 14px; vertical-align: top; text-align: left; }}
  th {{ background: #262932; color: #fff; font-size: 13px; }}
  tr.flagged {{ background: #fff7ed; }}
  .col-id {{ width: 90px; font-weight: 700; font-size: 13px; }}
  .col-text {{ width: 52%; }}
  .col-img {{ width: 38%; }}
  .sub {{ font-size: 17px; font-weight: 700; margin-bottom: 6px; }}
  .spoken {{ font-size: 13px; color: #4b5563; margin-bottom: 6px; }}
  .meta {{ font-size: 12px; color: #6b7280; margin-bottom: 6px; }}
  .quote {{ font-size: 12px; background: #fef9c3; padding: 6px 8px; border-radius: 4px; margin-bottom: 8px; }}
  .muted {{ font-weight: 400; color: #6b7280; font-size: 12px; }}
  .badge {{ display: inline-block; font-size: 11px; font-weight: 700; padding: 2px 8px; border-radius: 999px; margin-right: 6px; }}
  .badge.ok {{ background: #dcfce7; color: #166534; }}
  .badge.warn {{ background: #fee2e2; color: #991b1b; }}
  .thumb {{ width: 100%; max-width: 460px; border: 1px solid #d6d3d1; border-radius: 6px; display: block; background-color: #ece6dc; background-image: linear-gradient(to right, rgba(149,138,175,0.22) 1px, transparent 1px), linear-gradient(to bottom, rgba(149,138,175,0.22) 1px, transparent 1px); background-size: 16px 16px; }}
  .thumb.missing {{ height: 120px; display: flex; align-items: center; justify-content: center; background: #f3f4f6; color: #9ca3af; }}
</style>
</head>
<body>
<header>
  <h1>Citeline 静态图文审片板：{html.escape(script.title)}</h1>
  <div class="stats">总句数：{len(rows)} · 证据卡：{len(assets)} · 风险提示：{flagged_count}</div>
</header>
<table>
  <thead>
    <tr><th>序号/章节</th><th>口播字幕、信源与高亮引文</th><th>实况证据卡预览</th></tr>
  </thead>
  <tbody>
    {"".join(cards_html)}
  </tbody>
</table>
</body>
</html>"""

    out_html.parent.mkdir(parents=True, exist_ok=True)
    out_html.write_text(doc, encoding="utf-8")
    summary = {
        "review_board": str(out_html),
        "total_lines": len(rows),
        "flagged_lines": flagged_count,
    }
    return out_html, summary
