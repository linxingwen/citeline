"""Playwright 2x-retina real-webpage crop, in-place red underline, and vertical splice engine."""

from __future__ import annotations

import base64
import hashlib
import html
import io
import re
from pathlib import Path
from typing import Any, Literal, Optional

from pydantic import BaseModel

from citeline.schema.models import InvestigationBrief, UnifiedItem
from citeline.storage.archive import ArchiveStore
from citeline.storage.snapshots import SnapshotStore


class EvidenceCardAsset(BaseModel):
    """Rendered PNG evidence card bound to a claim/quote."""

    asset_key: str
    item_id: str
    source_name: str
    source_url: str
    depth_level: str
    quote: str
    image_path: str
    capture_mode: Literal["live_webpage", "rendered_card"] = "rendered_card"


def make_asset_key(item_id: str, quote: str) -> str:
    """Stable short key for deduplicating evidence cards across script lines."""
    digest = hashlib.sha1(f"{item_id}::{quote}".encode("utf-8")).hexdigest()[:10]
    return f"{item_id[:10]}_{digest}"


def make_photo_asset_key(item_id: str) -> str:
    """Stable key for an article's extracted real lead news photo."""
    return f"photo_{item_id[:10]}"


def make_clean_card_key(item_id: str) -> str:
    """Stable key for an article's clean contextual card without red underline."""
    return f"clean_{item_id[:10]}"


_STOCK_AGENCY_MARKERS = (
    "视觉中国",
    "vcg",
    "东方ic",
    "ic photo",
    "icphoto",
    "getty",
    "cfp",
    "图虫创意",
    "全景视觉",
    "shutterstock",
    "alamy",
)

_CAPTION_NOISE_RE = re.compile(
    r"(?:(?:图\s*)?[：:]\s*(?:视觉中国|新华社|中新社|东方IC|IC\s*photo|Getty|[^\n。！？]{1,24}(?:视觉中国|新华社|财新网))|"
    r"图\s*[：:]\s*[^\n。！？]{2,32}|"
    r"[\u4e00-\u9fff]{2,5}\s*/\s*图\s*|"
    r"图\s*/\s*[\u4e00-\u9fff]{2,5}\s*|"
    r"(?:记者|编辑|责编|责任编辑)[：:]\s*[\u4e00-\u9fff；;、\s]{2,20}|"
    r"【(?:财新网|新华社|央视新闻|澎湃新闻|联合早报|凤凰网)】)",
)


def is_commercial_stock_photo(caption_or_text: str, img_url: str = "") -> bool:
    """Return True if an image or its caption is attributed to a commercial stock photo agency (e.g. VCG/Getty)."""
    haystack = f"{caption_or_text or ''} {img_url or ''}".lower()
    return any(marker in haystack for marker in _STOCK_AGENCY_MARKERS)


def _clean_caption_noise(text: str) -> str:
    """Strip leftover scraped photo credits/tags from plain fallback text."""
    s = _CAPTION_NOISE_RE.sub("", text or "")
    return re.sub(r"[ \t]{2,}", " ", s).strip()


def _is_article_screenshot_candidate(url: str) -> bool:
    return bool(url and url.startswith("http"))


def _is_bilibili_video(url: str) -> bool:
    return "bilibili.com/video/" in (url or "").lower()


def _is_official_gov_page(url: str) -> bool:
    """Return True for official government/judicial/regulatory websites (.gov.cn, etc.)."""
    low = (url or "").lower()
    return any(
        dom in low
        for dom in (
            ".gov.cn/",
            ".court.gov.cn/",
            ".spp.gov.cn/",
            ".npc.gov.cn/",
            ".gov.cn?",
        )
    ) or low.endswith(".gov.cn")


def _extract_lead_photo_url_script() -> str:
    """JS helper that picks the best clean editorial lead photo STRICTLY inside the article body (never sidebars/related feeds)."""
    return """() => {
      const badRe = /(logo|icon|avatar|qrcode|qr_|banner|advert|ad_|loading|placeholder|emoji|watermark|share|btn|sprite|vcg|getty|shutterstock|alamy|icphoto)/i;
      const stockRe = /(视觉中国|vcg|东方ic|ic\\s*photo|getty|cfp|图虫创意|全景视觉|shutterstock|alamy)/i;
      const bodySel = 'article, main, .article, .article-content, .left_zw, .content_main, #artibody, .news_txt, .rich_media_content, .TRS_Editor, .pages_content';
      const skipAncestorSel = 'aside, footer, nav, header, .sidebar, .recommend, .related, .hot, .right, .right_ph, .news_list, .channel_list, [class*="recommend"], [class*="related"], [class*="sidebar"]';
      const imgs = Array.from(document.querySelectorAll(`${bodySel} img`));
      let best = null;
      let bestScore = 0;
      for (const img of imgs) {
        if (img.closest(skipAncestorSel)) continue;
        const src = img.currentSrc || img.src || img.getAttribute('data-src') || '';
        if (!src || !src.startsWith('http') || badRe.test(src)) continue;
        const cls = (img.className || '') + ' ' + (img.id || '') + ' ' + (img.alt || '');
        if (badRe.test(cls) || stockRe.test(cls) || stockRe.test(src)) continue;
        const fig = img.closest('figure, .media_pic, .img_box, p, div');
        const figText = fig ? (fig.innerText || '').slice(0, 260) : '';
        if (stockRe.test(figText)) continue;
        const w = img.naturalWidth || img.width || 0;
        const h = img.naturalHeight || img.height || 0;
        if (w < 420 || h < 220) continue;
        const ratio = w / Math.max(1, h);
        if (ratio < 0.65 || ratio > 2.4) continue;
        const area = w * h;
        if (area > bestScore) {
          bestScore = area;
          best = src;
        }
      }
      return best || '';
    }"""


def build_photo_card_html(
    img_data_uri: str,
    source_name: str,
    pub_time: str = "",
) -> str:
    """Build a crisp 1320x660 framed news photo card with minimal source attribution."""
    clean_source = re.sub(r"^(RSSHub-|DailyHot-)", "", source_name or "公开信源").strip() or "公开信源"
    meta_text = f"图源：{html.escape(clean_source)}" + (f" · {html.escape(pub_time)}" if pub_time else "")
    return f"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8" />
<style>
  * {{ box-sizing: border-box; margin: 0; padding: 0; }}
  body {{
    width: 1320px;
    height: 660px;
    background: #ffffff;
    padding: 16px;
    font-family: "Microsoft YaHei", "PingFang SC", "Noto Sans CJK SC", sans-serif;
  }}
  .photo-wrap {{
    position: relative;
    width: 100%;
    height: 100%;
    border-radius: 4px;
    overflow: hidden;
    background: #181a1f;
  }}
  .photo-wrap img {{
    width: 100%;
    height: 100%;
    object-fit: cover;
    object-position: center 25%;
    display: block;
  }}
  .photo-credit {{
    position: absolute;
    right: 16px;
    bottom: 14px;
    background: rgba(17, 24, 39, 0.72);
    color: #f8fafc;
    font-size: 19px;
    padding: 6px 14px;
    border-radius: 6px;
    letter-spacing: 0.4px;
  }}
</style>
</head>
<body>
  <div class="photo-wrap">
    <img src="{img_data_uri}" alt="news photo" />
    <div class="photo-credit">{meta_text}</div>
  </div>
</body>
</html>"""


def _extract_snippet_context(clean_text: str, quote: str, *, radius: int = 85) -> tuple[str, str, str]:
    """Return (before, match, after) around `quote` snapped to clean sentence boundaries."""
    if not clean_text:
        return ("", _clean_caption_noise(quote), "")
    clean = re.sub(r"[ \t]+", " ", clean_text).strip()
    idx = clean.find(quote)
    match = quote
    if idx == -1 and len(quote) > 12:
        anchor = quote[:12]
        idx = clean.find(anchor)
        if idx != -1:
            end = min(len(clean), idx + len(quote))
            match = clean[idx:end]
    if idx == -1:
        return ("", _clean_caption_noise(quote), "")

    raw_start = max(0, idx - radius)
    if raw_start > 0:
        for sep in ("\n", "。", "！", "？"):
            pos = clean.find(sep, raw_start, idx)
            if pos != -1 and idx - (pos + 1) >= 10:
                raw_start = pos + 1
                break
    before = _clean_caption_noise(clean[raw_start:idx].lstrip())

    after_start = idx + len(match)
    raw_end = min(len(clean), after_start + radius)
    if raw_end < len(clean):
        for sep in ("。", "！", "？", "\n"):
            pos = clean.rfind(sep, after_start, raw_end + 25)
            if pos != -1 and pos >= after_start:
                raw_end = pos + 1
                break
    after = _clean_caption_noise(clean[after_start:raw_end].rstrip())
    return (before, match, after)


def build_evidence_card_html(
    item: Optional[UnifiedItem],
    quote: str,
    depth_level: str,
    *,
    claim_statement: str = "",
) -> str:
    """Minimal plain white-paper red-underline fallback card (never fabricates media logos or titles)."""
    raw_source = item.source_name if item else "公开信源"
    clean_source = re.sub(r"^(RSSHub-|DailyHot-)", "", raw_source).strip() or raw_source
    source_name = html.escape(clean_source)
    pub_time = (
        item.published_at.strftime("%Y-%m-%d")
        if (item and item.published_at)
        else ""
    )
    meta_text = f"信源：{source_name}" + (f" · {html.escape(pub_time)}" if pub_time else "")

    clean_text = item.raw_text if item else quote
    before, match, after = _extract_snippet_context(clean_text, quote, radius=80)

    total_chars = len(before) + len(match) + len(after)
    font_size = 40 if total_chars <= 135 else (36 if total_chars <= 190 else 32)

    before_esc = html.escape(before).replace("\n", "<br/>")
    match_esc = html.escape(match).replace("\n", "<br/>")
    after_esc = html.escape(after).replace("\n", "<br/>")

    return f"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8" />
<style>
  * {{ box-sizing: border-box; margin: 0; padding: 0; }}
  body {{
    width: 1320px;
    height: 660px;
    background: #ffffff;
    color: #24272e;
    font-family: "Microsoft YaHei", "PingFang SC", "Noto Sans CJK SC", sans-serif;
    padding: 56px 68px 42px 68px;
    display: flex;
    flex-direction: column;
    justify-content: space-between;
  }}
  .clipping-body {{
    flex: 1;
    display: flex;
    align-items: center;
  }}
  .clipping-text {{
    font-size: {font_size}px;
    line-height: 1.82;
    letter-spacing: 0.5px;
    color: #262930;
    word-break: break-word;
  }}
  mark.hl {{
    background: transparent;
    color: #111827;
    font-weight: 700;
    border-bottom: 6px solid #e11d48;
    padding-bottom: 2px;
    box-decoration-break: clone;
    -webkit-box-decoration-break: clone;
  }}
  .clipping-footer {{
    margin-top: 22px;
    display: flex;
    justify-content: flex-end;
    align-items: center;
    font-size: 21px;
    color: #8a8176;
    letter-spacing: 0.4px;
  }}
</style>
</head>
<body>
  <div class="clipping-body">
    <div class="clipping-text">{before_esc}<mark class="hl">{match_esc}</mark>{after_esc}</div>
  </div>
  <div class="clipping-footer">{meta_text}</div>
</body>
</html>"""


def build_clean_card_html(
    item: Optional[UnifiedItem],
    *,
    source_name: str = "",
) -> str:
    """Clean white-paper contextual fallback card (headline + lead excerpt, NO red underline)."""
    meta_text = html.escape(_format_source_footer(item, source_name))
    raw_title = (getattr(item, "title", None) or "").strip() if item else ""
    raw_body = _clean_caption_noise(item.raw_text if item else "")
    lines = [ln.strip() for ln in re.split(r"[\r\n]+", raw_body) if ln.strip()]

    title_text = raw_title
    body_lines = lines
    if not title_text and len(lines) >= 2 and 6 <= len(lines[0]) <= 68:
        title_text = lines[0]
        body_lines = lines[1:]

    lead_raw = " ".join(body_lines).strip()
    if title_text and lead_raw.startswith(title_text):
        lead_raw = lead_raw[len(title_text) :].lstrip("：: \t")
    if len(lead_raw) > 190:
        # Snap cleanly to sentence end within 190 chars
        cut = lead_raw[:190]
        best_sep = max(cut.rfind("。"), cut.rfind("！"), cut.rfind("？"))
        if best_sep >= 60:
            lead_raw = cut[: best_sep + 1]
        else:
            lead_raw = cut.rstrip("，、；： ") + "……"

    if not title_text and not lead_raw:
        lead_raw = (source_name or (item.source_name if item else "") or "公开报道").strip()

    title_html = (
        f'<div class="clean-title">{html.escape(title_text)}</div><div class="clean-divider"></div>'
        if title_text
        else ""
    )
    lead_font = 32 if (title_text and len(lead_raw) > 110) else (36 if len(lead_raw) > 120 else 40)
    lead_html = (
        f'<div class="clean-lead">{html.escape(lead_raw)}</div>' if lead_raw else ""
    )

    return f"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8" />
<style>
  * {{ box-sizing: border-box; margin: 0; padding: 0; }}
  body {{
    width: 1320px;
    height: 660px;
    background: #ffffff;
    color: #24272e;
    font-family: "Microsoft YaHei", "PingFang SC", "Noto Sans CJK SC", sans-serif;
    padding: 56px 72px 42px 72px;
    display: flex;
    flex-direction: column;
    justify-content: space-between;
  }}
  .clean-body {{
    flex: 1;
    display: flex;
    flex-direction: column;
    justify-content: center;
    gap: 24px;
  }}
  .clean-title {{
    font-size: 40px;
    font-weight: 700;
    line-height: 1.42;
    color: #111827;
    letter-spacing: 0.4px;
    padding-bottom: 6px;
  }}
  .clean-divider {{
    width: 100%;
    height: 1px;
    background: #e5e7eb;
  }}
  .clean-lead {{
    font-size: {lead_font}px;
    line-height: 1.78;
    letter-spacing: 0.5px;
    color: #374151;
    word-break: break-word;
  }}
  .clean-footer {{
    margin-top: 20px;
    display: flex;
    justify-content: flex-end;
    align-items: center;
    font-size: 21px;
    color: #8a8176;
    letter-spacing: 0.4px;
  }}
</style>
</head>
<body>
  <div class="clean-body">
    {title_html}
    {lead_html}
  </div>
  <div class="clean-footer">{meta_text}</div>
</body>
</html>"""


def _render_clean_card_pillow(
    item: Optional[UnifiedItem],
    out_path: Path,
    *,
    source_name: str = "",
    width: int = 1320,
    height: int = 660,
) -> Path:
    """Fast Pillow fallback for clean contextual cards when Playwright is disabled."""
    out_path.parent.mkdir(parents=True, exist_ok=True)
    try:
        from PIL import Image, ImageDraw

        canvas = Image.new("RGB", (width, height), (255, 255, 255))
        draw = ImageDraw.Draw(canvas)
        title_font = _load_footer_font(36)
        body_font = _load_footer_font(28)
        footer_font = _load_footer_font(21)

        title_text = (getattr(item, "title", None) or "").strip() if item else ""
        lead_text = _clean_caption_noise(item.raw_text if item else "")[:160].replace("\n", " ").strip()
        y = 72
        if title_text:
            draw.text((72, y), title_text[:34], fill=(17, 24, 39), font=title_font)
            y += 68
        if lead_text:
            for idx in range(0, min(len(lead_text), 120), 30):
                draw.text((72, y), lead_text[idx : idx + 30], fill=(55, 65, 81), font=body_font)
                y += 48
        footer = _format_source_footer(item, source_name)
        bbox = draw.textbbox((0, 0), footer, font=footer_font)
        tw_txt = bbox[2] - bbox[0]
        th_txt = bbox[3] - bbox[1]
        draw.text(
            (width - 48 - tw_txt, height - 24 - th_txt),
            footer,
            fill=(132, 124, 114),
            font=footer_font,
        )
        canvas.save(out_path, format="PNG")
    except Exception:
        out_path.write_bytes(b"\x89PNG\r\n\x1a\n" + out_path.stem.encode("ascii", errors="ignore"))
    return out_path


def _format_source_footer(item: Optional[UnifiedItem], source_name: str = "") -> str:
    """Format a clean bottom-right attribution string like '信源：澎湃新闻 · 2026-12-05'."""
    raw_source = (item.source_name if item and item.source_name else source_name) or "公开信源"
    clean_source = re.sub(r"^(RSSHub-|DailyHot-)", "", raw_source).strip() or raw_source
    pub_time = (
        item.published_at.strftime("%Y-%m-%d")
        if (item and item.published_at)
        else ""
    )
    return f"信源：{clean_source}" + (f" · {pub_time}" if pub_time else "")


def _cleanup_webpage_script(*, is_bilibili: bool = False) -> str:
    """Inject generic CSS & DOM cleanup to hide popups, ads, sidebars, and paywall footers while keeping real content intact."""
    if is_bilibili:
        return """() => {
          const st = document.createElement('style');
          st.id = 'citeline-bili-clean';
          st.textContent = `
            .bili-header, .fixed-header, .rcmd-tab, .recommend-list-v1, .reco_list,
            .danmaku-box, #danmukuBox, .bili-mini-mask, .login-tip,
            .bpx-player-dm-wrap, .bpx-player-toast-wrap, .ad-report, .video-card-ad-small,
            .pop-live-small-mode, .activity-m-v1, .video-page-special-card-small,
            .video-page-game-card-small, #right-bottom-banner, #bannerAd, .slide-ad-exp,
            .video-tag-container, .video-desc-container, #comment, #commentapp,
            .next-play, .rec-list, .video-pod, .pod-list, .base-video-sections-v1,
            .left-container-under-player > *:not(.video-toolbar-container):not(.arc_toolbar_report),
            .right-container-inner > *:not(.up-panel-container):not(.up-info-container):not(.membersinfo-upcard) {
              display: none !important;
            }
            .right-container, .right-container-inner {
              display: block !important;
              width: 340px !important;
              margin-left: 20px !important;
            }
            .up-panel-container, .up-info-container, .membersinfo-upcard {
              display: block !important;
              visibility: visible !important;
            }
            h1.video-title, .video-title {
              white-space: normal !important;
              overflow: visible !important;
              text-overflow: clip !important;
              -webkit-line-clamp: unset !important;
              max-height: none !important;
              height: auto !important;
              font-size: 22px !important;
              line-height: 1.42 !important;
            }
          `;
          document.head.appendChild(st);
        }"""
    return """() => {
      const st = document.createElement('style');
      st.textContent = `
        [class*="popup"], [class*="modal"], [class*="dialog"], [class*="login"],
        [class*="qrcode"], [class*="qr-"], [class*="float"], [class*="fixed"],
        [class*="advert"], [class*="ad-"], [class*="banner-ad"], [class*="sidebar"],
        [class*="right-bar"], [class*="recommend"], [class*="share-bar"],
        [class*="paywall"], [class*="subscribe"], [class*="related"], [class*="read-more"],
        [id*="popup"], [id*="modal"], [id*="login"], [id*="ad_"],
        aside, iframe[src*="ad"], .cookie-banner, .paywall-banner {
          display: none !important;
          visibility: hidden !important;
        }
        header, nav { position: static !important; }
      `;
      document.head.appendChild(st);
      // Remove any remaining high-z-index fixed overlays blocking the article
      for (const el of document.querySelectorAll('div, section')) {
        const cs = window.getComputedStyle(el);
        if ((cs.position === 'fixed' || cs.position === 'sticky') && parseInt(cs.zIndex || '0', 10) >= 20) {
          el.style.setProperty('display', 'none', 'important');
        }
      }
      // Hide paywall prompts, word-count gates, related-news blocks, and editor footers generically
      const clutterRe = /(订阅后继续阅读|本文共计\\s*\\d+\\s*字|开通.{0,8}会员|登录.{0,8}继续阅读|扫码.{0,8}阅读|展开全文|查看全文|相关报道|相关推荐|延伸阅读|猜你喜欢|责任编辑|版权声明|免责声明)/;
      for (const el of document.querySelectorAll('p, div, span, section, a, li, footer')) {
        if (el.querySelector('h1, mark')) continue;
        const txt = (el.innerText || '').trim();
        if (txt.length >= 4 && txt.length <= 90 && clutterRe.test(txt)) {
          el.style.setProperty('display', 'none', 'important');
        }
      }
    }"""


def _highlight_live_page_script(quote: str, *, is_bilibili: bool = False) -> str:
    """JS snippet to highlight a quote in-place on a live webpage (crimson underline for articles, yellow for Bilibili)."""
    q_js = repr(quote.strip())
    if is_bilibili:
        style_css = "background:#ffe066;color:#111;padding:2px 4px;border-radius:3px;font-weight:700;"
    else:
        style_css = "background:transparent;color:inherit;border-bottom:3.5px solid #e11d48;padding-bottom:1px;font-weight:600;box-decoration-break:clone;-webkit-box-decoration-break:clone;"
    bili_css_block = (
        """
      if (!document.getElementById('citeline-bili-clean')) {
        const st = document.createElement('style');
        st.id = 'citeline-bili-clean';
        st.textContent = `.rcmd-tab, .recommend-list-v1, .reco_list, .danmaku-box, #danmukuBox { display: none !important; }
          .right-container-inner > *:not(.up-panel-container):not(.up-info-container):not(.membersinfo-upcard) { display: none !important; }
          h1.video-title, .video-title { white-space: normal !important; overflow: visible !important; }`;
        document.head.appendChild(st);
      }"""
        if is_bilibili
        else ""
    )
    return f"""() => {{{bili_css_block}
      // Clear any previous citeline mark from earlier quotes on the same cached page
      for (const old of document.querySelectorAll('mark[data-citeline="1"]')) {{
        const txt = document.createTextNode(old.textContent || '');
        old.replaceWith(txt);
      }}
      document.body.normalize();

      const full = {q_js};
      if (!full || full.length < 4) return false;
      const targets = [full];
      if (full.length > 28) targets.push(full.slice(0, 28));
      if (full.length > 16) targets.push(full.slice(0, 16));
      if (full.length > 10) targets.push(full.slice(0, 10));

      const walker = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
      let node;
      let matchedEl = null;
      while ((node = walker.nextNode())) {{
        const p = node.parentElement;
        if (!p || ['SCRIPT','STYLE','NOSCRIPT','TITLE'].includes(p.tagName)) continue;
        const val = node.nodeValue || '';
        for (const t of targets) {{
          const idx = val.indexOf(t);
          if (idx !== -1) {{
            const before = val.slice(0, idx);
            const mid = val.slice(idx, idx + t.length);
            const after = val.slice(idx + t.length);
            const span = document.createElement('mark');
            span.setAttribute('data-citeline', '1');
            span.setAttribute('style', '{style_css}');
            span.textContent = mid;
            const frag = document.createDocumentFragment();
            if (before) frag.appendChild(document.createTextNode(before));
            frag.appendChild(span);
            if (after) frag.appendChild(document.createTextNode(after));
            node.parentNode.replaceChild(frag, node);
            matchedEl = span;
            break;
          }}
        }}
        if (matchedEl) break;
      }}
      if (!matchedEl) return false;
      matchedEl.scrollIntoView({{block: 'center', inline: 'nearest'}});
      const r = matchedEl.getBoundingClientRect();
      return r.width > 4 && r.height > 4;
    }}"""


def _locate_crop_boxes_script() -> str:
    """Locate & tag the exact DOM elements for the article header and highlighted quote block (zero adjacent-element bleed)."""
    return """() => {
      // Clear any previous tagging
      for (const el of document.querySelectorAll('[data-citeline-keep]')) {
        el.removeAttribute('data-citeline-keep');
      }
      const docY = window.scrollY || document.documentElement.scrollTop || 0;
      const docX = window.scrollX || document.documentElement.scrollLeft || 0;
      const noiseRe = /(订阅后继续阅读|本文共计\\s*\\d+\\s*字|开通.{0,8}会员|登录.{0,8}继续阅读|相关报道|相关推荐|延伸阅读|版权声明|责任编辑)/;
      const toDoc = (el) => {
        if (!el) return null;
        const cs = window.getComputedStyle(el);
        if (cs.display === 'none' || cs.visibility === 'hidden' || parseFloat(cs.opacity || '1') < 0.05) return null;
        const r = el.getBoundingClientRect();
        if (r.width < 120 || r.height < 14) return null;
        return { x: r.left + docX, y: r.top + docY, w: r.width, h: r.height };
      };

      // 1. Find real article headline + publisher/date bar
      let headerBox = null;
      const h1s = Array.from(document.querySelectorAll('h1, .article-title, .index_title, .title'));
      let h1 = null;
      for (const el of h1s) {
        const b = toDoc(el);
        const txt = (el.innerText || '').trim();
        if (b && txt.length >= 6 && txt.length <= 120 && b.y < 1400) {
          h1 = el;
          headerBox = b;
          break;
        }
      }
      if (h1 && headerBox) {
        h1.setAttribute('data-citeline-keep', 'header');
        // Expand downward up to 115px to include real publisher/author/date meta row right below h1
        let minX = headerBox.x;
        let maxX = headerBox.x + headerBox.w;
        let maxY = headerBox.y + headerBox.h;
        const parent = h1.parentElement;
        if (parent) {
          for (const sib of Array.from(parent.children)) {
            if (sib === h1) continue;
            if (sib.querySelector('video, iframe')) continue;
            const bigImg = Array.from(sib.querySelectorAll('img')).some((im) => (im.getBoundingClientRect().width || 0) > 220);
            if (bigImg) continue;
            const sb = toDoc(sib);
            const stxt = (sib.innerText || '').trim();
            if (!sb || !stxt || stxt.length > 160 || noiseRe.test(stxt)) continue;
            if (sb.y >= headerBox.y && sb.y <= headerBox.y + headerBox.h + 110 && sb.h <= 95) {
              sib.setAttribute('data-citeline-keep', 'header');
              minX = Math.min(minX, sb.x);
              maxX = Math.max(maxX, sb.x + sb.w);
              maxY = Math.max(maxY, sb.y + sb.h);
            }
          }
        }
        headerBox = { x: minX, y: headerBox.y, w: Math.min(920, maxX - minX), h: Math.min(340, maxY - headerBox.y) };
      }

      // 2. Find highlighted quote paragraph + up to 1 concise clean neighbor <p>
      let quoteBox = null;
      const mark = document.querySelector('mark[data-citeline="1"]');
      if (mark) {
        const block = mark.closest('p, li, blockquote, dd, div') || mark.parentElement;
        const bb = toDoc(block);
        if (bb) {
          block.setAttribute('data-citeline-keep', 'quote');
          let top = bb.y;
          let bottom = bb.y + bb.h;
          let left = bb.x;
          let right = bb.x + bb.w;
          const prev = block.previousElementSibling;
          if (prev && ['P', 'BLOCKQUOTE'].includes(prev.tagName) && !prev.querySelector('figure, img, canvas, svg, [class*="chart"], [class*="infographic"]')) {
            const pb = toDoc(prev);
            const pt = (prev.innerText || '').trim();
            if (pb && pt.length >= 12 && pt.length <= 150 && !noiseRe.test(pt) && (bb.y - (pb.y + pb.h)) < 48 && (bottom - pb.y) < 330) {
              prev.setAttribute('data-citeline-keep', 'quote');
              top = pb.y;
              left = Math.min(left, pb.x);
              right = Math.max(right, pb.x + pb.w);
            }
          }
          const next = block.nextElementSibling;
          if (next && ['P', 'BLOCKQUOTE'].includes(next.tagName) && !next.querySelector('figure, img, canvas, svg, [class*="chart"], [class*="infographic"]')) {
            const nb = toDoc(next);
            const nt = (next.innerText || '').trim();
            if (nb && nt.length >= 12 && nt.length <= 150 && !noiseRe.test(nt) && (nb.y - bottom) < 48 && (nb.y + nb.h - top) < 360) {
              next.setAttribute('data-citeline-keep', 'quote');
              bottom = nb.y + nb.h;
              left = Math.min(left, nb.x);
              right = Math.max(right, nb.x + nb.w);
            }
          }
          quoteBox = { x: left, y: top, w: Math.min(920, right - left), h: Math.min(420, bottom - top) };
        }
      }
      return {
        headerBox,
        quoteBox,
        pageW: document.documentElement.scrollWidth || window.innerWidth,
        pageH: document.documentElement.scrollHeight || window.innerHeight,
      };
    }"""


def _locate_clean_card_box_script() -> str:
    """Clear any citeline <mark> highlights and locate clean article header + lead paragraph(s) without red underline."""
    return """() => {
      for (const old of document.querySelectorAll('mark[data-citeline="1"]')) {
        const txt = document.createTextNode(old.textContent || '');
        old.replaceWith(txt);
      }
      document.body.normalize();
      for (const el of document.querySelectorAll('[data-citeline-keep]')) {
        el.removeAttribute('data-citeline-keep');
      }

      const docY = window.scrollY || document.documentElement.scrollTop || 0;
      const docX = window.scrollX || document.documentElement.scrollLeft || 0;
      const noiseRe = /(订阅后继续阅读|本文共计\\s*\\d+\\s*字|开通.{0,8}会员|登录.{0,8}继续阅读|相关报道|相关推荐|延伸阅读|版权声明|责任编辑)/;
      const skipAncestorSel = 'aside, footer, nav, .sidebar, .recommend, .related, .hot, [class*="recommend"], [class*="related"], [class*="sidebar"]';
      const toDoc = (el) => {
        if (!el) return null;
        const cs = window.getComputedStyle(el);
        if (cs.display === 'none' || cs.visibility === 'hidden' || parseFloat(cs.opacity || '1') < 0.05) return null;
        const r = el.getBoundingClientRect();
        if (r.width < 120 || r.height < 14) return null;
        return { x: r.left + docX, y: r.top + docY, w: r.width, h: r.height };
      };

      // 1. Locate article headline + publisher/date bar
      let headerBox = null;
      const h1s = Array.from(document.querySelectorAll('h1, .article-title, .index_title, .title'));
      let h1 = null;
      for (const el of h1s) {
        if (el.closest(skipAncestorSel)) continue;
        const b = toDoc(el);
        const txt = (el.innerText || '').trim();
        if (b && txt.length >= 6 && txt.length <= 120 && b.y < 1400) {
          h1 = el;
          headerBox = b;
          break;
        }
      }
      if (h1 && headerBox) {
        h1.setAttribute('data-citeline-keep', 'header');
        let minX = headerBox.x;
        let maxX = headerBox.x + headerBox.w;
        let maxY = headerBox.y + headerBox.h;
        const parent = h1.parentElement;
        if (parent) {
          for (const sib of Array.from(parent.children)) {
            if (sib === h1) continue;
            if (sib.querySelector('video, iframe')) continue;
            const bigImg = Array.from(sib.querySelectorAll('img')).some((im) => (im.getBoundingClientRect().width || 0) > 220);
            if (bigImg) continue;
            const sb = toDoc(sib);
            const stxt = (sib.innerText || '').trim();
            if (!sb || !stxt || stxt.length > 160 || noiseRe.test(stxt)) continue;
            if (sb.y >= headerBox.y && sb.y <= headerBox.y + headerBox.h + 110 && sb.h <= 95) {
              sib.setAttribute('data-citeline-keep', 'header');
              minX = Math.min(minX, sb.x);
              maxX = Math.max(maxX, sb.x + sb.w);
              maxY = Math.max(maxY, sb.y + sb.h);
            }
          }
        }
        headerBox = { x: minX, y: headerBox.y, w: Math.min(920, maxX - minX), h: Math.min(340, maxY - headerBox.y) };
      }

      // 2. Locate first 1-2 clean lead paragraphs below header (excluding embedded charts/figures)
      let leadBox = null;
      const bodySel = 'article p, main p, .article p, .article-content p, .left_zw p, .content_main p, #artibody p, .news_txt p, .rich_media_content p, .TRS_Editor p, .pages_content p, p';
      const minY = headerBox ? (headerBox.y + headerBox.h - 4) : 0;
      let leadTop = Infinity, leadBottom = 0, leadLeft = Infinity, leadRight = 0;
      let picked = 0;
      for (const p of Array.from(document.querySelectorAll(bodySel))) {
        if (picked >= 2) break;
        if (p.closest(skipAncestorSel)) continue;
        if (p.getAttribute('data-citeline-keep')) continue;
        if (p.querySelector('figure, video, iframe, canvas, svg, [class*="chart"], [class*="infographic"]')) continue;
        const hasBigImg = Array.from(p.querySelectorAll('img')).some((im) => (im.getBoundingClientRect().width || 0) > 120);
        if (hasBigImg) continue;
        const pb = toDoc(p);
        const txt = (p.innerText || '').trim();
        if (!pb || txt.length < 22 || txt.length > 260 || noiseRe.test(txt)) continue;
        if (pb.y < minY) continue;
        if (picked > 0 && (pb.y - leadBottom > 60 || (pb.y + pb.h - leadTop) > 320)) break;
        p.setAttribute('data-citeline-keep', 'clean');
        leadTop = Math.min(leadTop, pb.y);
        leadBottom = Math.max(leadBottom, pb.y + pb.h);
        leadLeft = Math.min(leadLeft, pb.x);
        leadRight = Math.max(leadRight, pb.x + pb.w);
        picked += 1;
      }
      if (picked > 0 && leadBottom > leadTop) {
        leadBox = { x: leadLeft, y: leadTop, w: Math.min(920, leadRight - leadLeft), h: Math.min(360, leadBottom - leadTop) };
      }

      return {
        headerBox,
        leadBox,
        pageW: document.documentElement.scrollWidth || window.innerWidth,
        pageH: document.documentElement.scrollHeight || window.innerHeight,
      };
    }"""


def _isolate_crop_group_script(groups: list[str]) -> str:
    """Temporarily hide everything outside the tagged DOM group(s) and strip embedded media charts/infographics from text blocks."""
    selectors = ", ".join(
        f'[data-citeline-keep="{g}"], [data-citeline-keep="{g}"] *' for g in groups
    )
    media_suppress_groups = [g for g in groups if g in ("quote", "clean")]
    media_suppress_css = ""
    if media_suppress_groups:
        media_sels = ", ".join(
            f'[data-citeline-keep="{g}"] figure, '
            f'[data-citeline-keep="{g}"] figure *, '
            f'[data-citeline-keep="{g}"] img, '
            f'[data-citeline-keep="{g}"] svg, '
            f'[data-citeline-keep="{g}"] canvas, '
            f'[data-citeline-keep="{g}"] [class*="chart"], '
            f'[data-citeline-keep="{g}"] [class*="infographic"], '
            f'[data-citeline-keep="{g}"] [class*="echarts"]'
            for g in media_suppress_groups
        )
        media_suppress_css = f"""
        {media_sels} {{
          visibility: hidden !important;
          display: none !important;
        }}"""
    return f"""() => {{
      const prev = document.getElementById('citeline-isolate');
      if (prev) prev.remove();
      const st = document.createElement('style');
      st.id = 'citeline-isolate';
      st.textContent = `
        html, body {{ background: #ffffff !important; background-image: none !important; }}
        body * {{ visibility: hidden !important; }}
        {selectors} {{ visibility: visible !important; }}{media_suppress_css}
      `;
      document.head.appendChild(st);
    }}"""


def _clear_isolation_script() -> str:
    return """() => {
      const prev = document.getElementById('citeline-isolate');
      if (prev) prev.remove();
    }"""


def _locate_bilibili_crop_box_script() -> str:
    """Compute a clean crop rectangle around Bilibili's title + player + UP主 avatar card + toolbar (excluding top nav & bottom ads)."""
    return """() => {
      const docY = window.scrollY || document.documentElement.scrollTop || 0;
      const docX = window.scrollX || document.documentElement.scrollLeft || 0;
      const sels = [
        'h1.video-title', '.video-title', '.video-info-detail',
        '#bilibili-player', '.bpx-player-container',
        '.video-toolbar-container', '.arc_toolbar_report',
        '.up-panel-container', '.up-info-container', '.membersinfo-upcard'
      ];
      let minX = Infinity, minY = Infinity, maxX = 0, maxY = 0;
      let count = 0;
      for (const s of sels) {
        const el = document.querySelector(s);
        if (!el) continue;
        const r = el.getBoundingClientRect();
        if (r.width < 40 || r.height < 16) continue;
        minX = Math.min(minX, r.left + docX);
        minY = Math.min(minY, r.top + docY);
        maxX = Math.max(maxX, r.right + docX);
        maxY = Math.max(maxY, r.bottom + docY);
        count++;
      }
      if (!count || maxX <= minX || maxY <= minY) return null;
      return {
        box: { x: minX, y: minY, w: maxX - minX, h: maxY - minY },
        pageW: document.documentElement.scrollWidth || window.innerWidth,
        pageH: document.documentElement.scrollHeight || window.innerHeight,
      };
    }"""


def _load_footer_font(size: int = 21):
    from PIL import ImageFont

    for candidate in (
        "C:/Windows/Fonts/msyh.ttc",
        "C:/Windows/Fonts/simhei.ttf",
        "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
    ):
        if Path(candidate).is_file():
            try:
                return ImageFont.truetype(candidate, size=size)
            except Exception:
                pass
    return ImageFont.load_default()


def compose_spliced_card(
    crops: list[bytes],
    out_path: Path,
    *,
    width: int = 1320,
    height: int = 660,
    source_footer: str = "",
) -> Path:
    """Fit 1 or 2 real webpage PNG crops cleanly onto a crisp 1320x660 white broadcast card with source attribution."""
    from PIL import Image, ImageDraw

    imgs = [Image.open(io.BytesIO(raw)).convert("RGB") for raw in crops if raw]
    if not imgs:
        raise ValueError("No crops provided to compose_spliced_card")

    canvas = Image.new("RGB", (width, height), (255, 255, 255))
    pad_x = 44
    pad_top = 30
    pad_bottom = 64 if source_footer else 32
    avail_w = width - pad_x * 2
    avail_h = height - pad_top - pad_bottom

    if len(imgs) == 1:
        im = imgs[0]
        # Scale up gently (capped at 1.45x so 2x retina crops stay tack-sharp on 1080p)
        scale = min(avail_w / max(1, im.width), avail_h / max(1, im.height), 1.45)
        nw = max(1, int(round(im.width * scale)))
        nh = max(1, int(round(im.height * scale)))
        resized = im.resize((nw, nh), Image.Resampling.LANCZOS)
        paste_x = (width - nw) // 2
        paste_y = pad_top + (avail_h - nh) // 2
        canvas.paste(resized, (paste_x, paste_y))
    else:
        top_im, bot_im = imgs[0], imgs[1]
        gap = 30
        target_w = max(top_im.width, bot_im.width)
        # Normalize both crops to the same visual column width before fitting vertically
        top_norm_h = int(round(top_im.height * (target_w / max(1, top_im.width))))
        bot_norm_h = int(round(bot_im.height * (target_w / max(1, bot_im.width))))
        total_h = top_norm_h + gap + bot_norm_h

        scale = min(avail_w / max(1, target_w), avail_h / max(1, total_h), 1.35)
        tw = max(1, int(round(target_w * scale)))
        th1 = max(1, int(round(top_norm_h * scale)))
        th2 = max(1, int(round(bot_norm_h * scale)))
        scaled_gap = max(18, int(round(gap * scale)))

        r1 = top_im.resize((tw, th1), Image.Resampling.LANCZOS)
        r2 = bot_im.resize((tw, th2), Image.Resampling.LANCZOS)
        start_y = pad_top + (avail_h - (th1 + scaled_gap + th2)) // 2
        start_x = (width - tw) // 2
        canvas.paste(r1, (start_x, start_y))

        # Subtle dashed horizontal ellipsis rule showing real vertical splice
        draw = ImageDraw.Draw(canvas)
        line_y = start_y + th1 + scaled_gap // 2
        for dx in range(start_x + 12, start_x + tw - 12, 18):
            draw.line([(dx, line_y), (min(dx + 9, start_x + tw - 12), line_y)], fill=(205, 208, 216), width=2)

        canvas.paste(r2, (start_x, start_y + th1 + scaled_gap))

    if source_footer:
        draw = ImageDraw.Draw(canvas)
        font = _load_footer_font(21)
        bbox = draw.textbbox((0, 0), source_footer, font=font)
        tw_txt = bbox[2] - bbox[0]
        th_txt = bbox[3] - bbox[1]
        draw.text(
            (width - 48 - tw_txt, height - 22 - th_txt),
            source_footer,
            fill=(132, 124, 114),
            font=font,
        )

    out_path.parent.mkdir(parents=True, exist_ok=True)
    canvas.save(out_path, format="PNG")
    return out_path


def _clip_rect(box: dict[str, float], page_w: float, page_h: float, pad_x: int = 20, pad_y: int = 16) -> dict[str, float]:
    x = max(0.0, float(box["x"]) - pad_x)
    y = max(0.0, float(box["y"]) - pad_y)
    w = min(max(60.0, float(box["w"]) + pad_x * 2), max(60.0, page_w - x))
    h = min(max(40.0, float(box["h"]) + pad_y * 2), max(40.0, page_h - y))
    return {"x": x, "y": y, "width": w, "height": h}


def _load_card_overrides(out_dir: Path, overrides: Optional[dict[str, str]] = None) -> dict[str, str]:
    if overrides is not None:
        return dict(overrides)
    for candidate in (out_dir.parent / "card_overrides.json", out_dir / "card_overrides.json"):
        if candidate.is_file():
            try:
                import json

                raw = json.loads(candidate.read_text(encoding="utf-8"))
                if isinstance(raw, dict):
                    return {str(k): str(v) for k, v in raw.items()}
            except Exception:
                pass
    return {}


def capture_evidence_cards(
    brief: InvestigationBrief,
    store: ArchiveStore,
    out_dir: Path,
    *,
    prefer_live_webpage: bool = True,
    prefer_snapshot: bool = False,
    use_playwright: bool = True,
    timeout_ms: int = 15000,
    force_recapture: bool = False,
    card_overrides: Optional[dict[str, str]] = None,
    profile: Optional[Any] = None,
    script: Optional[Any] = None,
) -> dict[str, EvidenceCardAsset]:
    """Capture 2x-retina real-webpage (or local anti-deletion snapshot) cropped/spliced evidence cards."""
    out_dir.mkdir(parents=True, exist_ok=True)
    overrides = _load_card_overrides(out_dir, card_overrides)
    snap_store = SnapshotStore(store.root_dir)

    # Deduplicate (item_id, quote) pairs in script order
    targets: dict[str, tuple[str, str, str, str]] = {}
    for claim in brief.claims:
        for cit in claim.citations:
            key = make_asset_key(cit.item_id, cit.quote)
            if key not in targets:
                targets[key] = (cit.item_id, cit.quote, claim.depth_level.value, claim.statement)
    # Also capture any exact verbatim highlight_quote re-anchored directly on script lines
    extra_clean_items: dict[str, str] = {}
    if script is not None and getattr(script, "lines", None):
        for ln in script.lines:
            it_id = getattr(ln, "evidence_item_id", None)
            if not it_id or store.get(it_id) is None:
                continue
            depth_lv = getattr(ln, "depth_level", None) or "L1_timeline"
            extra_clean_items.setdefault(it_id, depth_lv)
            hq = getattr(ln, "highlight_quote", None)
            if not hq:
                continue
            key = make_asset_key(it_id, hq)
            if key not in targets:
                targets[key] = (
                    it_id,
                    hq,
                    depth_lv,
                    getattr(ln, "display_text", "") or hq,
                )

    assets: dict[str, EvidenceCardAsset] = {}
    if not targets and not extra_clean_items:
        return assets

    if not use_playwright:
        seen_clean_items: dict[str, str] = {}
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
            seen_clean_items.setdefault(item_id, depth_level)
        for it_id, d_lv in extra_clean_items.items():
            seen_clean_items.setdefault(it_id, d_lv)
        for item_id, depth_level in seen_clean_items.items():
            item = store.get(item_id)
            c_key = make_clean_card_key(item_id)
            c_png = out_dir / f"{c_key}.png"
            src_name = item.source_name if item else "公开信源"
            _render_clean_card_pillow(item, c_png, source_name=src_name)
            assets[c_key] = EvidenceCardAsset(
                asset_key=c_key,
                item_id=item_id,
                source_name=src_name,
                source_url=item.url if item else "",
                depth_level=depth_level,
                quote="",
                image_path=str(c_png),
                capture_mode="rendered_card",
            )
        if brief.visual_cards:
            from citeline.produce.data_cards import make_visual_card_asset_key, render_data_card_png

            for vspec in brief.visual_cards:
                vkey = make_visual_card_asset_key(vspec.card_id)
                vpng = out_dir / f"{vkey}.png"
                render_data_card_png(vspec, vpng, profile=profile, card_page=None)
                assets[vkey] = EvidenceCardAsset(
                    asset_key=vkey,
                    item_id=vspec.card_id,
                    source_name=vspec.source_attribution,
                    source_url="",
                    depth_level="L3_public_data",
                    quote=vspec.title,
                    image_path=str(vpng),
                    capture_mode="rendered_card",
                )
        return assets

    import httpx
    from playwright.sync_api import sync_playwright

    # Group targets by item_id so each live webpage is loaded ONCE across all its quotes
    order_keys = list(targets.keys())
    by_item: dict[str, list[str]] = {}
    for k in order_keys:
        by_item.setdefault(targets[k][0], []).append(k)
    for it_id in extra_clean_items:
        by_item.setdefault(it_id, [])

    with sync_playwright() as pw:
        browser = pw.chromium.launch(channel="msedge", headless=True)
        # 2x retina scale factor for tack-sharp real webpage typography on mobile & 1080p
        live_ctx = browser.new_context(viewport={"width": 1280, "height": 900}, device_scale_factor=2)
        live_page = live_ctx.new_page()
        card_ctx = browser.new_context(viewport={"width": 1320, "height": 660}, device_scale_factor=1)
        card_page = card_ctx.new_page()

        for item_id, keys_for_item in by_item.items():
            item = store.get(item_id)
            url = item.url if item else ""
            source_name = item.source_name if item else "公开信源"
            is_bili = _is_bilibili_video(url)
            is_web = prefer_live_webpage and _is_article_screenshot_candidate(url)

            # Check if all cards + clean contextual card + optional photo for this item are already cached
            uncached_keys = [
                k for k in keys_for_item
                if force_recapture
                or k in overrides
                or not (out_dir / f"{k}.png").is_file()
                or (out_dir / f"{k}.png").stat().st_size <= 1024
            ]
            c_key = make_clean_card_key(item_id)
            c_png = out_dir / f"{c_key}.png"
            want_clean = force_recapture or not c_png.is_file() or c_png.stat().st_size <= 1024
            p_key = make_photo_asset_key(item_id)
            p_png = out_dir / f"{p_key}.png"
            want_photo = (
                is_web
                and not is_bili
                and item is not None
                and not is_commercial_stock_photo(item.raw_text or "", url)
                and (force_recapture or not p_png.is_file() or p_png.stat().st_size <= 2048)
            )

            snap_uri = snap_store.resolve_snapshot_uri(item_id)
            use_snap_first = prefer_snapshot or any(overrides.get(k) == "use_snapshot" for k in keys_for_item)
            load_candidates = [u for u in ([snap_uri, url] if use_snap_first else [url, snap_uri]) if u]

            page_loaded = False
            if (is_web or snap_uri) and (uncached_keys or want_photo or want_clean):
                for target_url in load_candidates:
                    try:
                        resp = live_page.goto(target_url, wait_until="domcontentloaded", timeout=timeout_ms)
                        if resp is not None and target_url.startswith("http") and resp.status >= 400:
                            continue
                        live_page.wait_for_timeout(2000 if (is_bili and target_url.startswith("http")) else 1200)
                        live_page.evaluate(_cleanup_webpage_script(is_bilibili=is_bili))
                        live_page.wait_for_timeout(250)
                        page_loaded = True
                        break
                    except Exception:
                        page_loaded = False

            # Capture each quote card for this article
            for q_idx, key in enumerate(keys_for_item):
                _, quote, depth_level, statement = targets[key]
                png_path = out_dir / f"{key}.png"
                override_mode = overrides.get(key, "")
                is_first_for_item = (q_idx == 0)
                if override_mode == "header_quote":
                    is_first_for_item = True
                elif override_mode == "quote_only":
                    is_first_for_item = False

                if key not in uncached_keys:
                    assets[key] = EvidenceCardAsset(
                        asset_key=key,
                        item_id=item_id,
                        source_name=source_name,
                        source_url=url,
                        depth_level=depth_level,
                        quote=quote,
                        image_path=str(png_path),
                        capture_mode="live_webpage" if is_web else "rendered_card",
                    )
                    continue

                mode: Literal["live_webpage", "rendered_card"] = "rendered_card"
                footer_text = _format_source_footer(item, source_name)
                if page_loaded and override_mode != "fallback":
                    try:
                        found = live_page.evaluate(_highlight_live_page_script(quote, is_bilibili=is_bili))
                        live_page.wait_for_timeout(200)
                        if is_bili:
                            if found:
                                binfo = live_page.evaluate(_locate_bilibili_crop_box_script())
                                if binfo and binfo.get("box"):
                                    raw_bili = live_page.screenshot(
                                        full_page=True,
                                        clip=_clip_rect(
                                            binfo["box"],
                                            float(binfo.get("pageW") or 1280),
                                            float(binfo.get("pageH") or 900),
                                            pad_x=18,
                                            pad_y=14,
                                        ),
                                    )
                                else:
                                    raw_bili = live_page.screenshot()
                                compose_spliced_card(
                                    [raw_bili],
                                    png_path,
                                    width=1320,
                                    height=660,
                                    source_footer=footer_text,
                                )
                                mode = "live_webpage"
                        else:
                            boxes = live_page.evaluate(_locate_crop_boxes_script())
                            hdr = boxes.get("headerBox")
                            qbox = boxes.get("quoteBox") if found else None
                            pw_doc = float(boxes.get("pageW") or 1280)
                            ph_doc = float(boxes.get("pageH") or 900)

                            def _snap_isolated(groups: list[str], box: dict[str, float]) -> bytes:
                                live_page.evaluate(_isolate_crop_group_script(groups))
                                try:
                                    return live_page.screenshot(
                                        full_page=True,
                                        clip=_clip_rect(box, pw_doc, ph_doc, pad_x=16, pad_y=12),
                                    )
                                finally:
                                    live_page.evaluate(_clear_isolation_script())

                            crops: list[bytes] = []
                            if is_first_for_item:
                                if hdr and qbox:
                                    gap_y = float(qbox["y"]) - (float(hdr["y"]) + float(hdr["h"]))
                                    if 0 <= gap_y <= 180 and (float(qbox["y"]) + float(qbox["h"]) - float(hdr["y"])) <= 640:
                                        # Header and lead quote are adjacent: crop one continuous isolated real block
                                        merged = {
                                            "x": min(float(hdr["x"]), float(qbox["x"])),
                                            "y": float(hdr["y"]),
                                            "w": max(float(hdr["x"]) + float(hdr["w"]), float(qbox["x"]) + float(qbox["w"]))
                                            - min(float(hdr["x"]), float(qbox["x"])),
                                            "h": float(qbox["y"]) + float(qbox["h"]) - float(hdr["y"]),
                                        }
                                        crops.append(_snap_isolated(["header", "quote"], merged))
                                    else:
                                        # Quote is further down: splice isolated real header + isolated real quoted paragraph vertically
                                        crops.append(_snap_isolated(["header"], hdr))
                                        crops.append(_snap_isolated(["quote"], qbox))
                                elif hdr:
                                    # Paywall/truncated body: still keep isolated real webpage headline + publisher header!
                                    crops.append(_snap_isolated(["header"], hdr))
                                elif qbox:
                                    crops.append(_snap_isolated(["quote"], qbox))
                            else:
                                # Subsequent quotes in the same article: isolated tight crop of real paragraph + in-place red underline
                                if qbox:
                                    crops.append(_snap_isolated(["quote"], qbox))

                            if crops:
                                compose_spliced_card(
                                    crops,
                                    png_path,
                                    width=1320,
                                    height=660,
                                    source_footer=footer_text,
                                )
                                mode = "live_webpage"
                    except Exception:
                        try:
                            live_page.evaluate(_clear_isolation_script())
                        except Exception:
                            pass
                        mode = "rendered_card"

                if mode == "rendered_card":
                    card_html = build_evidence_card_html(
                        item,
                        quote,
                        depth_level,
                        claim_statement=statement,
                    )
                    card_page.set_content(card_html, wait_until="load")
                    card_page.screenshot(path=str(png_path))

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

            # Generate/cache one clean contextual card (no red underline) per unique item
            first_depth = (
                targets[keys_for_item[0]][2]
                if keys_for_item
                else extra_clean_items.get(item_id, "L1_timeline")
            )
            if not want_clean:
                assets[c_key] = EvidenceCardAsset(
                    asset_key=c_key,
                    item_id=item_id,
                    source_name=source_name,
                    source_url=url,
                    depth_level=first_depth,
                    quote="",
                    image_path=str(c_png),
                    capture_mode="live_webpage" if (is_web and not is_bili) else "rendered_card",
                )
            else:
                clean_mode: Literal["live_webpage", "rendered_card"] = "rendered_card"
                footer_text = _format_source_footer(item, source_name)
                if page_loaded and not is_bili:
                    try:
                        cboxes = live_page.evaluate(_locate_clean_card_box_script())
                        chdr = cboxes.get("headerBox")
                        clead = cboxes.get("leadBox")
                        cpw = float(cboxes.get("pageW") or 1280)
                        cph = float(cboxes.get("pageH") or 900)

                        def _snap_clean(groups: list[str], box: dict[str, float]) -> bytes:
                            live_page.evaluate(_isolate_crop_group_script(groups))
                            try:
                                return live_page.screenshot(
                                    full_page=True,
                                    clip=_clip_rect(box, cpw, cph, pad_x=16, pad_y=12),
                                )
                            finally:
                                live_page.evaluate(_clear_isolation_script())

                        clean_crops: list[bytes] = []
                        if chdr and clead:
                            gap_y = float(clead["y"]) - (float(chdr["y"]) + float(chdr["h"]))
                            if 0 <= gap_y <= 180 and (float(clead["y"]) + float(clead["h"]) - float(chdr["y"])) <= 620:
                                merged = {
                                    "x": min(float(chdr["x"]), float(clead["x"])),
                                    "y": float(chdr["y"]),
                                    "w": max(float(chdr["x"]) + float(chdr["w"]), float(clead["x"]) + float(clead["w"]))
                                    - min(float(chdr["x"]), float(clead["x"])),
                                    "h": float(clead["y"]) + float(clead["h"]) - float(chdr["y"]),
                                }
                                clean_crops.append(_snap_clean(["header", "clean"], merged))
                            else:
                                clean_crops.append(_snap_clean(["header"], chdr))
                                clean_crops.append(_snap_clean(["clean"], clead))
                        elif chdr:
                            clean_crops.append(_snap_clean(["header"], chdr))
                        elif clead:
                            clean_crops.append(_snap_clean(["clean"], clead))

                        if clean_crops:
                            compose_spliced_card(
                                clean_crops,
                                c_png,
                                width=1320,
                                height=660,
                                source_footer=footer_text,
                            )
                            clean_mode = "live_webpage"
                    except Exception:
                        try:
                            live_page.evaluate(_clear_isolation_script())
                        except Exception:
                            pass
                        clean_mode = "rendered_card"

                if clean_mode == "rendered_card":
                    clean_html = build_clean_card_html(item, source_name=source_name)
                    card_page.set_content(clean_html, wait_until="load")
                    card_page.screenshot(path=str(c_png))

                assets[c_key] = EvidenceCardAsset(
                    asset_key=c_key,
                    item_id=item_id,
                    source_name=source_name,
                    source_url=url,
                    depth_level=first_depth,
                    quote="",
                    image_path=str(c_png),
                    capture_mode=clean_mode,
                )

            # Extract one clean non-stock lead photo per article (reusing the already-loaded live_page)
            if is_web and not is_bili and item is not None and not is_commercial_stock_photo(item.raw_text or "", url):
                first_quote = targets[keys_for_item[0]][1] if keys_for_item else ""
                if not force_recapture and p_png.is_file() and p_png.stat().st_size > 2048:
                    assets[p_key] = EvidenceCardAsset(
                        asset_key=p_key,
                        item_id=item_id,
                        source_name=source_name,
                        source_url=url,
                        depth_level=first_depth,
                        quote=first_quote,
                        image_path=str(p_png),
                        capture_mode="live_webpage",
                    )
                elif page_loaded:
                    try:
                        photo_url = live_page.evaluate(_extract_lead_photo_url_script())
                        if photo_url and not is_commercial_stock_photo("", photo_url):
                            resp = httpx.get(
                                photo_url,
                                timeout=8.0,
                                follow_redirects=True,
                                headers={"Referer": url, "User-Agent": "Mozilla/5.0"},
                            )
                            ctype = (resp.headers.get("content-type") or "image/jpeg").split(";")[0].strip()
                            if resp.status_code == 200 and len(resp.content) >= 8000 and ctype.startswith("image/"):
                                data_uri = f"data:{ctype};base64,{base64.b64encode(resp.content).decode('ascii')}"
                                pub_str = item.published_at.strftime("%Y-%m-%d") if item.published_at else ""
                                photo_html = build_photo_card_html(data_uri, source_name, pub_str)
                                card_page.set_content(photo_html, wait_until="load")
                                card_page.screenshot(path=str(p_png))
                                assets[p_key] = EvidenceCardAsset(
                                    asset_key=p_key,
                                    item_id=item_id,
                                    source_name=source_name,
                                    source_url=url,
                                    depth_level=first_depth,
                                    quote=first_quote,
                                    image_path=str(p_png),
                                    capture_mode="live_webpage",
                                )
                    except Exception:
                        pass

        if brief.visual_cards:
            from citeline.produce.data_cards import make_visual_card_asset_key, render_data_card_png

            for vspec in brief.visual_cards:
                vkey = make_visual_card_asset_key(vspec.card_id)
                vpng = out_dir / f"{vkey}.png"
                if force_recapture or not vpng.is_file() or vpng.stat().st_size <= 1024:
                    render_data_card_png(vspec, vpng, profile=profile, card_page=card_page)
                assets[vkey] = EvidenceCardAsset(
                    asset_key=vkey,
                    item_id=vspec.card_id,
                    source_name=vspec.source_attribution,
                    source_url="",
                    depth_level="L3_public_data",
                    quote=vspec.title,
                    image_path=str(vpng),
                    capture_mode="rendered_card",
                )

        browser.close()

    return assets


def capture_episode_evidence_cards(
    briefs_and_stores: list[tuple[InvestigationBrief, ArchiveStore]],
    out_dir: Path,
    *,
    prefer_live_webpage: bool = True,
    prefer_snapshot: bool = False,
    use_playwright: bool = True,
    timeout_ms: int = 15000,
    force_recapture: bool = False,
    card_overrides: Optional[dict[str, str]] = None,
    profile: Optional[Any] = None,
    script: Optional[Any] = None,
) -> dict[str, EvidenceCardAsset]:
    """Capture and merge deduplicated evidence cards across all topics in an episode."""
    merged: dict[str, EvidenceCardAsset] = {}
    for brief, store in briefs_and_stores:
        sub = capture_evidence_cards(
            brief,
            store,
            out_dir,
            prefer_live_webpage=prefer_live_webpage,
            prefer_snapshot=prefer_snapshot,
            use_playwright=use_playwright,
            timeout_ms=timeout_ms,
            force_recapture=force_recapture,
            card_overrides=card_overrides,
            profile=profile,
            script=script,
        )
        merged.update(sub)
    return merged
