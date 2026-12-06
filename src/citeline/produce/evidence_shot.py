"""Playwright webpage screenshot & archival evidence-card capture for 03_produce."""

from __future__ import annotations

import hashlib
import html
import re
from pathlib import Path
from typing import Literal, Optional

from pydantic import BaseModel

from citeline.schema.models import InvestigationBrief, UnifiedItem
from citeline.storage.archive import ArchiveStore


class EvidenceCardAsset(BaseModel):
    """Rendered PNG evidence card bound to a claim/quote."""

    asset_key: str
    item_id: str
    source_name: str
    source_url: str
    depth_level: str
    quote: str
    image_path: str
    capture_mode: Literal["live_webpage", "rendered_card"]


def make_asset_key(item_id: str, quote: str) -> str:
    """Deterministic key for (item_id, quote) pair."""
    q_hash = hashlib.sha1(quote.encode("utf-8")).hexdigest()[:8]
    return f"{item_id[:10]}_{q_hash}"


def _extract_snippet_context(clean_text: str, quote: str, *, radius: int = 240) -> tuple[str, str, str]:
    """Return (before, match, after) around `quote` inside `clean_text`."""
    if not clean_text:
        return ("", quote, "")
    idx = clean_text.find(quote)
    if idx == -1 and len(quote) > 12:
        # Try matching a shorter anchor
        anchor = quote[:12]
        idx = clean_text.find(anchor)
        if idx != -1:
            end = min(len(clean_text), idx + len(quote))
            before = clean_text[max(0, idx - radius) : idx]
            match = clean_text[idx:end]
            after = clean_text[end : min(len(clean_text), end + radius)]
            return (before, match, after)
    if idx == -1:
        return ("", quote, clean_text[:radius])
    before = clean_text[max(0, idx - radius) : idx]
    after_start = idx + len(quote)
    after = clean_text[after_start : min(len(clean_text), after_start + radius)]
    return (before, quote, after)


def build_evidence_card_html(
    item: Optional[UnifiedItem],
    quote: str,
    depth_level: str,
    *,
    claim_statement: str = "",
) -> str:
    """Build a crisp, editorial white-paper evidence card HTML document."""
    source_name = html.escape(item.source_name if item else "公开信源")
    source_url = html.escape(item.url if item else "")
    first_line = (item.raw_text.splitlines()[0][:60] if (item and item.raw_text) else "")
    title = html.escape(claim_statement[:60] or first_line or "事实核验摘录")
    pub_time = (
        item.published_at.strftime("%Y-%m-%d %H:%M")
        if (item and item.published_at)
        else "已归档信源"
    )
    tier_label = {
        "L1_timeline": "L1 · 事实时间线",
        "L2_rules": "L2 · 法规与制度",
        "L3_public_data": "L3 · 公开统计数据",
    }.get(depth_level, depth_level)

    clean_text = item.raw_text if item else quote
    before, match, after = _extract_snippet_context(clean_text, quote)

    before_esc = html.escape(before).replace("\n", "<br>")
    match_esc = html.escape(match).replace("\n", "<br>")
    after_esc = html.escape(after).replace("\n", "<br>")
    prefix_ellipsis = "……" if before else ""
    suffix_ellipsis = "……" if after else ""

    return f"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8" />
<style>
  * {{ box-sizing: border-box; margin: 0; padding: 0; }}
  body {{
    width: 1280px;
    height: 820px;
    background: #ffffff;
    color: #181a1f;
    font-family: "Microsoft YaHei", "PingFang SC", "Noto Sans CJK SC", sans-serif;
    padding: 44px 56px;
    display: flex;
    flex-direction: column;
    justify-content: space-between;
  }}
  .top-bar {{
    display: flex;
    align-items: center;
    justify-content: space-between;
    border-bottom: 2px solid #ece7df;
    padding-bottom: 18px;
    margin-bottom: 22px;
  }}
  .source-badge {{
    display: inline-flex;
    align-items: center;
    gap: 12px;
  }}
  .source-pill {{
    background: #181a1f;
    color: #ffffff;
    font-size: 20px;
    font-weight: 700;
    padding: 8px 18px;
    border-radius: 8px;
  }}
  .tier-pill {{
    background: #fdf0e1;
    color: #b45309;
    border: 1px solid #f5cba0;
    font-size: 18px;
    font-weight: 700;
    padding: 7px 14px;
    border-radius: 8px;
  }}
  .pub-time {{
    font-size: 18px;
    color: #6b7280;
  }}
  .article-title {{
    font-size: 32px;
    font-weight: 800;
    line-height: 1.35;
    color: #111827;
    margin-bottom: 24px;
  }}
  .excerpt-box {{
    flex: 1;
    background: #faf8f4;
    border: 1px solid #e6dfd4;
    border-left: 6px solid #e68a3e;
    border-radius: 10px;
    padding: 28px 34px;
    font-size: 25px;
    line-height: 1.85;
    color: #2d3138;
    overflow: hidden;
  }}
  mark.hl {{
    background: #ffe566;
    color: #111111;
    padding: 3px 6px;
    border-radius: 4px;
    font-weight: 700;
    box-shadow: 0 1px 0 #e6b800;
  }}
  .footer-url {{
    margin-top: 20px;
    padding-top: 14px;
    border-top: 1px solid #ece7df;
    font-size: 16px;
    color: #6b7280;
    font-family: Consolas, monospace;
    white-space: nowrap;
    overflow: hidden;
    text-overflow: ellipsis;
  }}
</style>
</head>
<body>
  <div>
    <div class="top-bar">
      <div class="source-badge">
        <span class="source-pill">{source_name}</span>
        <span class="tier-pill">{html.escape(tier_label)}</span>
      </div>
      <div class="pub-time">{html.escape(pub_time)}</div>
    </div>
    <h1 class="article-title">{title}</h1>
  </div>
  <div class="excerpt-box">
    {prefix_ellipsis}{before_esc}<mark class="hl">{match_esc}</mark>{after_esc}{suffix_ellipsis}
  </div>
  <div class="footer-url">ORIGIN: {source_url}</div>
</body>
</html>"""


def _is_article_screenshot_candidate(url: str) -> bool:
    return bool(url and url.startswith("http"))


def _is_bilibili_video(url: str) -> bool:
    return "bilibili.com/video/" in (url or "").lower()


def _highlight_live_page_script(quote: str, *, is_bilibili: bool = False) -> str:
    """JS snippet to hide overlays, expand truncated video titles, highlight quote, and verify visibility."""
    safe_quote = quote.replace("\\", "\\\\").replace("'", "\\'").replace("\n", " ").strip()
    bili_css_block = (
        """
      const styleEl = document.createElement('style');
      styleEl.textContent = `
        h1.video-title, .video-title, .video-info-title, .video-info-title-inner {
          white-space: normal !important;
          overflow: visible !important;
          text-overflow: clip !important;
          height: auto !important;
          max-height: none !important;
          line-height: 1.35 !important;
        }
        .recommend-list-v1, .rec-list, .next-play, .pop-live-small-mode,
        .ad-report, .video-card-ad-small, .bpx-player-dm-wrap {
          display: none !important;
        }
      `;
      document.head.appendChild(styleEl);
        """
        if is_bilibili
        else ""
    )
    return f"""() => {{
      const fullQuote = '{safe_quote}';
      {bili_css_block}
      const selectors = [
        '[class*="login"]', '[class*="modal"]', '[class*="popup"]',
        '[class*="download"]', '[class*="banner"]', '[id*="login"]',
        '.bpx-player-toast-wrap', '.bili-mini-mask'
      ];
      for (const sel of selectors) {{
        document.querySelectorAll(sel).forEach(el => {{
          const st = window.getComputedStyle(el);
          if (st.position === 'fixed' || st.position === 'sticky' || sel.startsWith('.bpx-') || sel.startsWith('.bili-')) {{
            el.style.display = 'none';
          }}
        }});
      }}
      document.querySelectorAll('video').forEach(v => {{ try {{ v.pause(); }} catch (e) {{}} }});
      if (!fullQuote) return false;

      // Try full quote first, then safe shorter anchors (never slicing inside ASCII/digits)
      const anchors = [fullQuote];
      for (const n of [36, 22, 12]) {{
        if (fullQuote.length > n) {{
          let end = n;
          while (end < fullQuote.length && /[0-9a-zA-Z.%亿元万]/.test(fullQuote[end])) {{
            end += 1;
          }}
          anchors.push(fullQuote.slice(0, end));
        }}
      }}

      for (const anchor of anchors) {{
        const walker = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
        let node;
        while ((node = walker.nextNode())) {{
          const val = node.nodeValue || '';
          const idx = val.indexOf(anchor);
          if (idx !== -1 && node.parentElement && node.parentElement.offsetParent !== null) {{
            const range = document.createRange();
            range.setStart(node, idx);
            range.setEnd(node, Math.min(val.length, idx + anchor.length));
            const mark = document.createElement('mark');
            mark.style.background = '#ffe566';
            mark.style.color = '#111';
            mark.style.padding = '2px 4px';
            mark.style.borderRadius = '3px';
            mark.style.fontWeight = 'bold';
            range.surroundContents(mark);
            mark.scrollIntoView({{ block: 'center', behavior: 'instant' }});
            const rect = mark.getBoundingClientRect();
            const visible = (
              rect.width >= 8 &&
              rect.height >= 8 &&
              rect.left >= -4 &&
              rect.right <= (window.innerWidth + 8)
            );
            if (!visible) {{
              // Clipped or off-screen highlight: unwrap and reject live capture
              const parent = mark.parentNode;
              if (parent) {{
                while (mark.firstChild) parent.insertBefore(mark.firstChild, mark);
                parent.removeChild(mark);
              }}
              return false;
            }}
            return true;
          }}
        }}
      }}
      return false;
    }}"""


def capture_evidence_cards(
    brief: InvestigationBrief,
    store: ArchiveStore,
    out_dir: Path,
    *,
    timeout_ms: int = 12000,
    use_playwright: bool = True,
    prefer_live_webpage: bool = True,
    force_recapture: bool = False,
) -> dict[str, EvidenceCardAsset]:
    """Capture or render PNG evidence cards for every unique (item_id, quote) in brief."""
    out_dir.mkdir(parents=True, exist_ok=True)
    targets: dict[str, tuple[str, str, str, str]] = {}
    for claim in brief.claims:
        for cit in claim.citations:
            key = make_asset_key(cit.item_id, cit.quote)
            if key not in targets:
                targets[key] = (cit.item_id, cit.quote, claim.depth_level.value, claim.statement)

    assets: dict[str, EvidenceCardAsset] = {}
    if not targets:
        return assets

    if not use_playwright:
        # Lightweight deterministic placeholder PNGs for headless/mocked unit tests
        for key, (item_id, quote, depth_level, statement) in targets.items():
            item = store.get(item_id)
            png_path = out_dir / f"{key}.png"
            png_path.write_bytes(b"\x89PNG\r\n\x1a\n" + key.encode("ascii"))
            assets[key] = EvidenceCardAsset(
                asset_key=key,
                item_id=item_id,
                source_name=item.source_name if item else "公开信源",
                source_url=item.url if item else "",
                depth_level=depth_level,
                quote=quote,
                image_path=str(png_path),
                capture_mode="rendered_card",
            )
        return assets

    from playwright.sync_api import sync_playwright

    with sync_playwright() as pw:
        browser = pw.chromium.launch(channel="msedge", headless=True)
        context = browser.new_context(viewport={"width": 1280, "height": 820}, device_scale_factor=1)
        page = context.new_page()

        for key, (item_id, quote, depth_level, statement) in targets.items():
            item = store.get(item_id)
            url = item.url if item else ""
            source_name = item.source_name if item else "公开信源"
            png_path = out_dir / f"{key}.png"
            mode: Literal["live_webpage", "rendered_card"] = "rendered_card"

            if not force_recapture and png_path.is_file() and png_path.stat().st_size > 1024:
                assets[key] = EvidenceCardAsset(
                    asset_key=key,
                    item_id=item_id,
                    source_name=source_name,
                    source_url=url,
                    depth_level=depth_level,
                    quote=quote,
                    image_path=str(png_path),
                    capture_mode="live_webpage" if prefer_live_webpage and _is_article_screenshot_candidate(url) else "rendered_card",
                )
                continue

            if prefer_live_webpage and _is_article_screenshot_candidate(url):
                try:
                    is_bili = _is_bilibili_video(url)
                    page.goto(url, wait_until="domcontentloaded", timeout=timeout_ms)
                    page.wait_for_timeout(2400 if is_bili else 1200)
                    found = page.evaluate(_highlight_live_page_script(quote, is_bilibili=is_bili))
                    if found:
                        page.wait_for_timeout(300)
                        page.screenshot(path=str(png_path))
                        mode = "live_webpage"
                except Exception:
                    mode = "rendered_card"

            if mode == "rendered_card":
                card_html = build_evidence_card_html(
                    item,
                    quote,
                    depth_level,
                    claim_statement=statement,
                )
                page.set_content(card_html, wait_until="load")
                page.screenshot(path=str(png_path))

            assets[key] = EvidenceCardAsset(
                asset_key=key,
                item_id=item_id,
                source_name=source_name,
                source_url=url,
                depth_level=depth_level,
                quote=quote,
                image_path=str(png_path),
                capture_mode=mode,
            )

        browser.close()

    return assets


def capture_episode_evidence_cards(
    briefs_and_stores: list[tuple[InvestigationBrief, ArchiveStore]],
    out_dir: Path,
    *,
    timeout_ms: int = 12000,
    use_playwright: bool = True,
    prefer_live_webpage: bool = True,
    force_recapture: bool = False,
) -> dict[str, EvidenceCardAsset]:
    """Capture/render PNG evidence cards across multiple (brief, store) pairs."""
    merged: dict[str, EvidenceCardAsset] = {}
    for brief, store in briefs_and_stores:
        part = capture_evidence_cards(
            brief,
            store,
            out_dir,
            timeout_ms=timeout_ms,
            use_playwright=use_playwright,
            prefer_live_webpage=prefer_live_webpage,
            force_recapture=force_recapture,
        )
        merged.update(part)
    return merged
