"""Reusable Playwright 2x DOM-isolated official webpage red-underline evidence card
capture for Citeline commentary (《引线观察》).

Produces crisp 1920x1080 framed editorial evidence cards directly from official
webpages (or local ``file://`` HTML fixtures for offline tests) with in-place
crimson red underline on the cited clause, automatic sidebar/footer/ad filtering,
and safe margins compliant with ``visual_gate.py``.
"""
from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from typing import Sequence


def compute_evidence_fingerprint(url: str, quotes: Sequence[str]) -> str:
    """Return a stable short SHA-256 fingerprint for `(url, quotes)` to detect stale evidence cards."""
    payload = json.dumps(
        {"url": str(url or "").strip(), "quotes": [str(q or "").strip() for q in (quotes or [])]},
        ensure_ascii=False,
        sort_keys=True,
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16]

from PIL import Image, ImageDraw, ImageFont

DEFAULT_FONT_PATH = Path("C:/Windows/Fonts/msyh.ttc")
DEFAULT_STAGE_SIZE = (1920, 1080)


def _install_public_route_guard(page) -> None:
    """Register Playwright route guard rejecting non-http(s) and non-public targets.

    Allows ``data:`` and ``about:blank`` so offline ``set_content`` rendering is unaffected.
    """
    from citeline.shared.url_safety import UnsafeURLError, validate_public_http_url

    def _guard(route) -> None:
        req_url = str(getattr(getattr(route, "request", None), "url", "") or "").strip()
        low = req_url.lower()
        if low.startswith("data:") or low.startswith("about:blank"):
            route.continue_()
            return
        try:
            validate_public_http_url(req_url)
        except UnsafeURLError:
            route.abort()
            return
        route.continue_()

    page.route("**/*", _guard)

DIRTY_TITLE_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"安全验证"),
    re.compile(r"访问受限"),
    re.compile(r"人机验证"),
    re.compile(r"页面不存在"),
    re.compile(r"\b403\b"),
    re.compile(r"\b404\b"),
    re.compile(r"Access\s*Denied", re.IGNORECASE),
    re.compile(r"Just\s+a\s+moment", re.IGNORECASE),
    re.compile(r"Forbidden", re.IGNORECASE),
    re.compile(r"Captcha", re.IGNORECASE),
)


def is_dirty_page_title(title: str) -> bool:
    """Return True if a webpage title looks like an anti-bot, error, or gate page."""
    txt = " ".join(str(title or "").split())
    if not txt:
        return False
    return any(pat.search(txt) for pat in DIRTY_TITLE_PATTERNS)


def build_evidence_extract_js() -> str:
    """Return DOM-isolation JS that finds `quotes`, filters sidebars/footers/ads, and builds a clean box."""
    return r"""
    (quotes) => {
      const NOISE_SEL = 'aside, nav, footer, header, script, style, iframe, form, .ad, .ads, .sidebar, .right, .hot, .recommend, .copyright, .footer, .share, .download, .qrcode, [class*="sidebar"], [class*="footer"], [class*="ad-"], [class*="advert"], [id*="sidebar"], [id*="footer"]';
      const CONTENT_SELS = ['article', 'main', '.rm_txt_con', '.TRS_Editor', '#detail', '.content', '.article-content', '.news_txt', '#p-detail', '#detailContent', '.main-aticle'];

      const isInsideNoise = (el) => {
        try { return !!(el && el.closest && el.closest(NOISE_SEL)); } catch (_) { return false; }
      };

      const findTargetIn = (root) => {
        const els = Array.from(root.querySelectorAll('p, div, li, span'));
        for (const q of quotes) {
          for (const el of els) {
            if (isInsideNoise(el)) continue;
            if (el.children.length > 4) continue;
            const txt = (el.innerText || '').trim();
            if (txt.includes(q) && txt.length < 1400) {
              return { el, matchedQuote: q };
            }
          }
        }
        return null;
      };

      let found = null;
      let scopeRoot = null;
      for (const sel of CONTENT_SELS) {
        const container = document.querySelector(sel);
        if (!container) continue;
        const hit = findTargetIn(container);
        if (hit) {
          found = hit;
          scopeRoot = container;
          break;
        }
      }
      if (!found) {
        found = findTargetIn(document);
        scopeRoot = found ? found.el.parentElement : null;
      }
      if (!found) return { ok: false, reason: 'quote_not_found' };

      const targetEl = found.el;
      const matchedQuote = found.matchedQuote;

      const h1 = document.querySelector('h1, .title, .arti_title, #title, .content_title, .xl_tit');
      const titleText = h1 ? h1.innerText.trim() : document.title.trim();

      const buildHighlightHtml = (rawHtml, q) => {
        const esc = q.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
        return rawHtml.replace(
          new RegExp(esc),
          `<mark style="background: rgba(254, 226, 226, 0.78); color: #111827; border-bottom: 4px solid #dc2626; padding: 1px 4px; border-radius: 2px; font-weight: 700;">${q}</mark>`
        );
      };

      const rawChildren = (scopeRoot ? Array.from(scopeRoot.children) : [targetEl]).filter(
        (c) => !isInsideNoise(c) && (c.innerText || '').trim().length > 8
      );
      const hasDirtyNested = rawChildren.some(
        (c) => c.querySelector && c.querySelector(NOISE_SEL)
      );

      let keepNodes = [];
      if (!hasDirtyNested && rawChildren.length > 0 && rawChildren.includes(targetEl)) {
        const idx = rawChildren.indexOf(targetEl);
        if (idx > 0) keepNodes.push(rawChildren[idx - 1]);
        keepNodes.push(targetEl);
        if (idx + 1 < rawChildren.length) keepNodes.push(rawChildren[idx + 1]);
      } else {
        // Fallback: extract clean <p> nodes only (zero sidebar/footer leakage)
        const pRoot = scopeRoot || document;
        const ps = Array.from(pRoot.querySelectorAll('p')).filter(
          (p) => !isInsideNoise(p) && (p.innerText || '').trim().length > 8
        );
        const tIdx = ps.findIndex((p) => p === targetEl || (p.innerText || '').includes(matchedQuote));
        if (tIdx >= 0) {
          if (tIdx > 0) keepNodes.push(ps[tIdx - 1]);
          keepNodes.push(ps[tIdx]);
          if (tIdx + 1 < ps.length) keepNodes.push(ps[tIdx + 1]);
        } else {
          keepNodes = [targetEl];
        }
      }

      const box = document.createElement('div');
      box.id = '__citeline_evidence_box';
      box.style.cssText = 'position:fixed;left:0;top:0;width:1280px;background:#ffffff;color:#111827;padding:44px 56px 38px 56px;z-index:9999999;font-family:"Microsoft YaHei","PingFang SC",sans-serif;line-height:1.85;box-sizing:border-box;';

      const hEl = document.createElement('div');
      hEl.style.cssText = 'font-size:30px;font-weight:800;color:#0f172a;line-height:1.38;margin-bottom:14px;padding-bottom:14px;border-bottom:2px solid #e2e8f0;';
      hEl.textContent = titleText;
      box.appendChild(hEl);

      const urlEl = document.createElement('div');
      urlEl.style.cssText = 'font-size:15px;color:#64748b;margin-bottom:22px;font-family:Consolas,monospace;word-break:break-all;';
      urlEl.textContent = window.location.href;
      box.appendChild(urlEl);

      for (const el of keepNodes) {
        const clone = document.createElement('p');
        clone.style.cssText = 'font-size:24px;line-height:1.82;color:#1e293b;margin:0 0 16px 0;text-indent:2em;';
        const txt = (el.innerText || '').trim();
        clone.textContent = txt;
        if (txt.includes(matchedQuote)) {
          clone.innerHTML = buildHighlightHtml(clone.innerHTML, matchedQuote);
        }
        box.appendChild(clone);
      }

      document.body.appendChild(box);
      return {
        ok: true,
        matchedQuote,
        titleText,
        keptCount: keepNodes.length,
        fallbackPureP: hasDirtyNested || !rawChildren.includes(targetEl),
      };
    }
    """


def mount_evidence_card(
    raw_shot: Image.Image,
    source_footer: str,
    *,
    stage_size: tuple[int, int] = DEFAULT_STAGE_SIZE,
    kicker: str = "OFFICIAL EVIDENCE · 一手信源原文",
    title_hint: str = "",
    font_path: Path = DEFAULT_FONT_PATH,
) -> Image.Image:
    """Mount a cropped webpage screenshot onto a clean 1920x1080 editorial frame.

    Guarantees safe margins (`edge_clipped == False`), high fill ratio (`>= 75%`),
    and high text contrast (`>= 7.0:1`) without relaxing `visual_gate.py`.
    """
    stage_w, stage_h = stage_size
    bg = (247, 246, 251)
    canvas = Image.new("RGB", (stage_w, stage_h), bg)
    draw = ImageDraw.Draw(canvas)

    def _load_font(size: int) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
        if font_path.is_file():
            return ImageFont.truetype(str(font_path), size)
        return ImageFont.load_default()

    # Keep all strokes strictly inside safe margins (no full-bleed edge bar touching L=0..10 / R=w-10..w)
    pad_x = 72
    draw.rectangle((pad_x, 30, pad_x + 116, 36), fill=(185, 28, 28))
    f_kicker = _load_font(22)
    f_title = _load_font(34)
    f_foot = _load_font(22)

    draw.text((pad_x + 132, 20), kicker, font=f_kicker, fill=(84, 74, 118))
    if title_hint:
        # Collapse newlines and truncate to fit cleanly on a single line above the panel
        clean_title = " ".join(str(title_hint).split())
        max_tw = stage_w - pad_x * 2
        while len(clean_title) > 1 and draw.textlength(clean_title, font=f_title) > max_tw:
            clean_title = clean_title[:-2] + "…"
        draw.text((pad_x, 56), clean_title, font=f_title, fill=(20, 22, 34))
        panel_top = 116
    else:
        panel_top = 66

    px0, py0, px1, py1 = pad_x, panel_top, stage_w - pad_x, stage_h - 76
    draw.rounded_rectangle(
        (px0, py0, px1, py1),
        radius=16,
        fill=(255, 255, 255),
        outline=(208, 204, 224),
        width=2,
    )

    shot = raw_shot.convert("RGB")
    max_w = (px1 - px0) - 56
    max_h = (py1 - py0) - 44
    scale = min(max_w / max(1, shot.width), max_h / max(1, shot.height))
    nw = max(1, int(round(shot.width * scale)))
    nh = max(1, int(round(shot.height * scale)))
    shot_resized = shot.resize((nw, nh), Image.Resampling.LANCZOS)
    ox = px0 + (px1 - px0 - nw) // 2
    oy = py0 + (py1 - py0 - nh) // 2
    canvas.paste(shot_resized, (ox, oy))

    draw.text((pad_x, stage_h - 56), source_footer, font=f_foot, fill=(58, 54, 74))
    return canvas


def capture_official_redline_card(
    url: str,
    quote_substrings: Sequence[str],
    source_footer: str,
    out_path: Path,
    *,
    stage_size: tuple[int, int] = DEFAULT_STAGE_SIZE,
    timeout_ms: int = 25000,
    font_path: Path = DEFAULT_FONT_PATH,
    title_hint: str = "",
) -> bool:
    """Capture a real official webpage (or `file://` HTML fixture) clause with red underline onto a 1920x1080 card."""
    from playwright.sync_api import sync_playwright

    raw_shot = out_path.with_suffix(".raw.png")
    with sync_playwright() as pw:
        browser = pw.chromium.launch(
            channel="msedge",
            headless=True,
            args=["--no-proxy-server"],
        )
        context = None
        try:
            context = browser.new_context(
                viewport={"width": 1360, "height": 960},
                device_scale_factor=2,
                locale="zh-CN",
            )
            page = context.new_page()
            if not url.lower().startswith("file://"):
                _install_public_route_guard(page)
            wait_ms = 200 if url.lower().startswith("file://") else 1500
            page.goto(url, wait_until="domcontentloaded", timeout=timeout_ms)
            page.wait_for_timeout(wait_ms)

            res = page.evaluate(build_evidence_extract_js(), list(quote_substrings))
            if not res.get("ok"):
                return False

            page.locator("#__citeline_evidence_box").screenshot(path=str(raw_shot))
        except Exception:
            return False
        finally:
            if context is not None:
                try:
                    context.close()
                except Exception:
                    pass
            try:
                browser.close()
            except Exception:
                pass

    with Image.open(raw_shot) as shot_im:
        mounted = mount_evidence_card(
            shot_im,
            source_footer,
            stage_size=stage_size,
            title_hint=title_hint or str(res.get("titleText") or "")[:38],
            font_path=font_path,
        )

    out_path.parent.mkdir(parents=True, exist_ok=True)
    mounted.save(out_path)
    raw_shot.unlink(missing_ok=True)
    return True


def build_webpage_context_highlight_js() -> str:
    """Return JS that preserves the real webpage layout/masthead while highlighting the cited quote."""
    return r"""
    (quotes) => {
      // Dismiss common floating popups/banners without removing real page masthead or navigation
      const POPUP_SEL = '[class*="cookie"], [id*="cookie"], [class*="modal"], [class*="popup"], [class*="mask"], [class*="qrcode-float"], [class*="fixed-bottom"]';
      try {
        document.querySelectorAll(POPUP_SEL).forEach((el) => {
          const st = window.getComputedStyle(el);
          if (st.position === 'fixed' || st.position === 'sticky') {
            el.style.display = 'none';
          }
        });
      } catch (_) {}

      const BLOCK_TAGS = new Set(['P', 'LI', 'TD', 'TH', 'DIV', 'H1', 'H2', 'H3', 'BLOCKQUOTE']);
      const allEls = Array.from(document.querySelectorAll('p, li, td, th, div, h1, h2, h3, blockquote'));
      let found = null;
      for (const q of (quotes || [])) {
        if (!q || !String(q).trim()) continue;
        const needle = String(q).trim();
        for (const el of allEls) {
          if (!BLOCK_TAGS.has(el.tagName)) continue;
          if (el.children.length > 6) continue;
          const txt = (el.innerText || '').trim();
          if (txt.includes(needle) && txt.length < 1800) {
            found = { el, matchedQuote: needle };
            break;
          }
        }
        if (found) break;
      }
      if (!found) {
        return { ok: false, reason: 'quote_not_found', titleText: (document.querySelector('h1')?.innerText || document.title || '').trim() };
      }

      const { el, matchedQuote } = found;
      try {
        const walker = document.createTreeWalker(el, NodeFilter.SHOW_TEXT);
        let node;
        let highlighted = false;
        while ((node = walker.nextNode())) {
          const text = node.nodeValue || '';
          const idx = text.indexOf(matchedQuote);
          if (idx !== -1) {
            node.splitText(idx + matchedQuote.length);
            const matchNode = node.splitText(idx);
            const mark = document.createElement('mark');
            mark.id = '__citeline_hl';
            mark.setAttribute(
              'style',
              'background: rgba(254, 240, 138, 0.90); color: #111827; border-bottom: 4px solid #dc2626; padding: 1px 4px; border-radius: 3px; font-weight: 700; box-shadow: 0 2px 10px rgba(220,38,38,0.18);'
            );
            mark.textContent = matchNode.nodeValue || '';
            matchNode.parentNode.replaceChild(mark, matchNode);
            highlighted = true;
            break;
          }
        }
        if (!highlighted && (el.textContent || '').includes(matchedQuote)) {
          el.setAttribute('data-citeline-hl', '1');
          el.style.outline = '3px solid #dc2626';
          el.style.background = 'rgba(254, 240, 138, 0.35)';
        }
      } catch (_) {}

      // Softly dim sibling paragraphs in the same container to focus viewer attention without hiding context
      const parent = el.parentElement;
      if (parent && parent.children.length > 1) {
        Array.from(parent.children).forEach((sib) => {
          if (sib === el) {
            sib.style.opacity = '1';
            sib.style.position = 'relative';
            sib.style.zIndex = '2';
          } else if (sib.tagName === 'P' || sib.tagName === 'LI') {
            sib.style.opacity = '0.48';
            sib.style.transition = 'none';
          }
        });
      }

      const hl = document.getElementById('__citeline_hl') || el;
      try {
        hl.scrollIntoView({ behavior: 'instant', block: 'center' });
      } catch (_) {
        el.scrollIntoView();
      }
      const titleText = (document.querySelector('h1, .title, .arti_title, #title')?.innerText || document.title || '').trim();
      return { ok: true, matchedQuote, titleText, url: window.location.href };
    }
    """


def build_fullbleed_evidence_extract_js() -> str:
    """Return JS that strips page noise, renders a clean full-bleed 1920x1080 warm-paper sheet, and measures highlight rects."""
    return r"""
    ({ quotes, sourceFooter, kicker }) => {
      const NOISE_SEL = 'aside, nav, footer, header, iframe, video, audio, form, script, style, .ad, .ads, .sidebar, .right, .hot, .recommend, .copyright, .footer, .share, .download, .qrcode, .player, [class*="sidebar"], [class*="footer"], [class*="ad-"], [class*="advert"], [class*="banner"], [class*="recommend"], [class*="video"], [class*="player"], [id*="player"], [id*="sidebar"], [id*="footer"], [class*="qrcode"], [class*="share"]';
      const CONTENT_SELS = ['article', 'main', '.rm_txt_con', '.TRS_Editor', '#detail', '.content', '.article-content', '.news_txt', '#p-detail', '#detailContent', '.main-aticle', '.news_part_limit', '.news_txt'];

      const h1 = document.querySelector('h1')
        || document.querySelector('.arti_title, #title, .content_title, .xl_tit')
        || document.querySelector('.title');
      const rawTitle = (h1 ? h1.innerText : document.title || '').replace(/\s+/g, ' ').replace(/\[\d{1,3}\]/g, '').trim();
      const pageTitle = document.title || '';

      const isInsideNoise = (el) => {
        try { return !!(el && el.closest && el.closest(NOISE_SEL)); } catch (_) { return false; }
      };

      const findQuoteIn = (root, allowHeading) => {
        const sel = allowHeading ? 'p, li, td, th, blockquote, div, h1, h2' : 'p, li, td, th, blockquote, div';
        const els = Array.from(root.querySelectorAll(sel));
        for (const q of (quotes || [])) {
          const needle = String(q || '').trim();
          if (!needle) continue;
          for (const el of els) {
            if (isInsideNoise(el)) continue;
            if (el.children.length > 6) continue;
            const txt = (el.innerText || '').trim();
            if (txt.includes(needle) && txt.length < 1800) {
              return { el, matchedQuote: needle };
            }
          }
        }
        return null;
      };

      let found = null;
      let scopeRoot = null;
      // Prefer real body paragraphs over H1 titles so news cards scroll straight into the cited clause.
      for (const sel of CONTENT_SELS) {
        const container = document.querySelector(sel);
        if (!container) continue;
        const hit = findQuoteIn(container, false);
        if (hit) {
          found = hit;
          scopeRoot = container;
          break;
        }
      }
      if (!found) {
        found = findQuoteIn(document, false);
        scopeRoot = found ? found.el.parentElement : null;
      }
      if (!found) {
        found = findQuoteIn(document, true);
        scopeRoot = found ? found.el.parentElement : null;
      }
      if (!found) {
        return { ok: false, reason: 'quote_not_found', titleText: rawTitle, pageTitle };
      }

      // Clean raw webpage footnote markers like <sup>[1]</sup> so body excerpts read crisply
      const stripSupText = (node) => {
        const clone = node.cloneNode(true);
        clone.querySelectorAll('sup').forEach((s) => s.remove());
        return (clone.innerText || '').trim().replace(/\[\d{1,3}\]/g, '');
      };

      const targetEl = found.el;
      const matchedQuote = found.matchedQuote;
      const pRoot = scopeRoot || document;
      const candidateNodes = Array.from(pRoot.querySelectorAll('p, blockquote, li')).filter(
        (n) => !isInsideNoise(n) && stripSupText(n).length > 6
      );
      let keepNodes = [];
      const tIdx = candidateNodes.findIndex((n) => n === targetEl || (n.innerText || '').includes(matchedQuote));
      if (tIdx >= 0) {
        if (tIdx > 0) keepNodes.push({ text: stripSupText(candidateNodes[tIdx - 1]), isTarget: false });
        keepNodes.push({ text: stripSupText(candidateNodes[tIdx]), isTarget: true });
        if (tIdx + 1 < candidateNodes.length) keepNodes.push({ text: stripSupText(candidateNodes[tIdx + 1]), isTarget: false });
      } else {
        keepNodes = [{ text: stripSupText(targetEl), isTarget: true }];
      }

      // Clamp overly long surrounding paragraphs so target clause always stays spacious and >= 34px readable.
      keepNodes = keepNodes.map((item) => {
        if (item.isTarget) return item;
        const t = item.text;
        return { ...item, text: t.length > 160 ? t.slice(0, 158) + '…' : t };
      });

      // Remove original page clutter inside our Midnight Indigo dark-desk + crisp cold-white paper viewport.
      const old = document.getElementById('__citeline_fullbleed_stage');
      if (old) old.remove();

      const stage = document.createElement('div');
      stage.id = '__citeline_fullbleed_stage';
      stage.style.cssText = 'position:fixed;inset:0;width:1920px;height:1080px;background-color:#16182C;background-image:linear-gradient(to right,#1E213B 1px,transparent 1px),linear-gradient(to bottom,#1E213B 1px,transparent 1px);background-size:48px 48px;color:#F1F5F9;z-index:2147483647;box-sizing:border-box;overflow:hidden;font-family:"Microsoft YaHei","PingFang SC","Noto Sans SC",sans-serif;';

      const paper = document.createElement('div');
      paper.style.cssText = 'position:absolute;left:152px;right:152px;top:44px;height:794px;background:#F6F7F9;color:#151C26;border-top:3px solid #2A2D4A;box-shadow:0 28px 68px rgba(7,8,22,0.56),0 6px 18px rgba(7,8,22,0.34);padding:44px 86px 40px 86px;box-sizing:border-box;display:flex;flex-direction:column;overflow:hidden;';

      const header = document.createElement('div');
      header.style.cssText = 'padding-bottom:16px;border-bottom:2px solid #D8DFE8;flex-shrink:0;';

      const kickerEl = document.createElement('div');
      kickerEl.style.cssText = 'font-size:19px;font-weight:700;color:#475569;letter-spacing:0.06em;margin-bottom:10px;';
      kickerEl.textContent = kicker || '一手信源原件 · 正文摘录';
      header.appendChild(kickerEl);

      const titleEl = document.createElement('div');
      titleEl.style.cssText = 'font-size:35px;font-weight:800;color:#0F172A;line-height:1.26;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;';
      titleEl.textContent = rawTitle || sourceFooter || pageTitle;
      header.appendChild(titleEl);

      const urlEl = document.createElement('div');
      urlEl.style.cssText = 'font-size:15px;color:#5C6B7F;margin-top:8px;font-family:Consolas,"Courier New",monospace;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;';
      urlEl.textContent = window.location.href;
      header.appendChild(urlEl);

      paper.appendChild(header);

      const body = document.createElement('div');
      body.style.cssText = 'flex:1;display:flex;flex-direction:column;justify-content:center;gap:24px;padding:14px 0 6px 0;overflow:hidden;';

      const targetLen = (keepNodes.find((n) => n.isTarget)?.text || '').length;
      const bodyFontPx = targetLen > 240 ? 30 : (targetLen > 140 ? 34 : 38);
      const ctxFontPx = Math.max(22, Math.round(bodyFontPx * 0.72));

      for (const item of keepNodes) {
        const p = document.createElement('p');
        if (item.isTarget) {
          p.style.cssText = `font-size:${bodyFontPx}px;line-height:1.66;color:#111827;margin:0;opacity:1;font-weight:500;letter-spacing:0.01em;`;
          const idx = item.text.indexOf(matchedQuote);
          if (idx >= 0) {
            p.appendChild(document.createTextNode(item.text.slice(0, idx)));
            const span = document.createElement('span');
            span.id = '__citeline_hl_target';
            span.style.cssText = 'background:transparent;color:#111827;font-weight:700;';
            span.textContent = matchedQuote;
            p.appendChild(span);
            p.appendChild(document.createTextNode(item.text.slice(idx + matchedQuote.length)));
          } else {
            p.textContent = item.text;
          }
        } else {
          p.style.cssText = `font-size:${ctxFontPx}px;line-height:1.58;color:#4A5568;margin:0;opacity:0.46;font-weight:400;`;
          p.textContent = item.text;
        }
        body.appendChild(p);
      }
      paper.appendChild(body);
      stage.appendChild(paper);

      const foot = document.createElement('div');
      foot.style.cssText = 'position:absolute;left:152px;right:152px;top:858px;height:26px;font-size:18px;color:#A6A8C6;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;';
      foot.textContent = sourceFooter || '';
      stage.appendChild(foot);

      document.body.appendChild(stage);

      const hlSpan = document.getElementById('__citeline_hl_target');
      let rects = [];
      if (hlSpan) {
        const range = document.createRange();
        range.selectNodeContents(hlSpan);
        const rawRects = Array.from(range.getClientRects());
        // Merge adjacent fragments on the same visual line
        const merged = [];
        for (const r of rawRects) {
          if (r.width < 2 || r.height < 6) continue;
          const obj = {
            x: Math.round(r.left),
            y: Math.round(r.top),
            w: Math.round(r.width),
            h: Math.round(r.height),
          };
          const prev = merged.length > 0 ? merged[merged.length - 1] : null;
          if (prev && Math.abs(prev.y - obj.y) < 12) {
            const x1 = Math.max(prev.x + prev.w, obj.x + obj.w);
            const y1 = Math.max(prev.y + prev.h, obj.y + obj.h);
            prev.x = Math.min(prev.x, obj.x);
            prev.y = Math.min(prev.y, obj.y);
            prev.w = x1 - prev.x;
            prev.h = y1 - prev.y;
          } else {
            merged.push(obj);
          }
        }
        rects = merged;
      }

      return {
        ok: true,
        matchedQuote,
        titleText: rawTitle,
        pageTitle,
        url: window.location.href,
        rects,
        minRectHeight: rects.length ? Math.min(...rects.map((r) => r.h)) : 0,
      };
    }
    """


def capture_webpage_context_card(
    url: str,
    quote_substrings: Sequence[str],
    source_footer: str,
    out_path: Path,
    *,
    stage_size: tuple[int, int] = DEFAULT_STAGE_SIZE,
    timeout_ms: int = 25000,
    font_path: Path = DEFAULT_FONT_PATH,
    title_hint: str = "",
    kicker: str = "一手信源原件 · 正文摘录",
    proxy: str | None = None,
    fallback_to_redline: bool = True,
    fullbleed: bool = True,
    dynamic_highlight: bool = True,
    emit_highlight_meta: bool = True,
) -> bool:
    """Capture an authentic webpage evidence card.

    By default (``fullbleed=True, dynamic_highlight=True``), renders a clean
    1920x1080 warm-paper full-bleed sheet with zero nav/ad/video clutter and
    writes sibling ``.hl.json`` highlight line rects for word-synced sweep in
    ``renderer.py``. Rejects anti-bot/error titles via ``DIRTY_TITLE_PATTERNS``.
    """
    from playwright.sync_api import sync_playwright

    raw_shot = out_path.with_suffix(".ctx.raw.png")
    launch_args = ["--no-proxy-server"] if not proxy else []
    launch_kw: dict = {"channel": "msedge", "headless": True, "args": launch_args}
    if proxy:
        launch_kw["proxy"] = {"server": proxy}

    title_found = ""
    ok_ctx = False
    hl_meta: dict | None = None
    vp_w, vp_h = (stage_size[0], stage_size[1]) if fullbleed else (1280, 760)
    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch(**launch_kw)
            context = browser.new_context(
                viewport={"width": vp_w, "height": vp_h},
                device_scale_factor=2,
                locale="zh-CN",
            )
            page = context.new_page()
            if not url.lower().startswith("file://"):
                _install_public_route_guard(page)
            wait_ms = 250 if url.lower().startswith("file://") else 1800
            page.goto(url, wait_until="domcontentloaded", timeout=timeout_ms)
            page.wait_for_timeout(wait_ms)
            raw_doc_title = str(page.title() or "")
            if is_dirty_page_title(raw_doc_title):
                browser.close()
                raise ValueError(f"dirty_page_title: {raw_doc_title}")

            if fullbleed and quote_substrings:
                res = page.evaluate(
                    build_fullbleed_evidence_extract_js(),
                    {
                        "quotes": list(quote_substrings),
                        "sourceFooter": source_footer,
                        "kicker": kicker,
                    },
                )
                title_found = str(res.get("titleText") or res.get("pageTitle") or raw_doc_title)
                if is_dirty_page_title(title_found):
                    browser.close()
                    raise ValueError(f"dirty_page_title: {title_found}")
                ok_ctx = bool(res.get("ok"))
                if ok_ctx:
                    page.wait_for_timeout(180)
                    try:
                        # Re-measure highlight rects after webfonts finish loading so highlight never shifts vertically
                        re_rects = page.evaluate(
                            """async () => {
                              try { await document.fonts.ready; } catch (_) {}
                              const hlSpan = document.getElementById('__citeline_hl_target');
                              if (!hlSpan) return null;
                              const range = document.createRange();
                              range.selectNodeContents(hlSpan);
                              const rawRects = Array.from(range.getClientRects());
                              const merged = [];
                              for (const r of rawRects) {
                                if (r.width < 2 || r.height < 6) continue;
                                const obj = { x: Math.round(r.left), y: Math.round(r.top), w: Math.round(r.width), h: Math.round(r.height) };
                                const prev = merged.length > 0 ? merged[merged.length - 1] : null;
                                if (prev && Math.abs(prev.y - obj.y) < 12) {
                                  const x1 = Math.max(prev.x + prev.w, obj.x + obj.w);
                                  const y1 = Math.max(prev.y + prev.h, obj.y + obj.h);
                                  prev.x = Math.min(prev.x, obj.x);
                                  prev.y = Math.min(prev.y, obj.y);
                                  prev.w = x1 - prev.x;
                                  prev.h = y1 - prev.y;
                                } else {
                                  merged.push(obj);
                                }
                              }
                              return merged;
                            }"""
                        )
                        if isinstance(re_rects, list) and re_rects:
                            res["rects"] = re_rects
                            res["minRectHeight"] = min(int(r["h"]) for r in re_rects)
                    except Exception:
                        pass
                    rects = list(res.get("rects") or [])
                    if emit_highlight_meta and dynamic_highlight:
                        hl_meta = {
                            "version": 2,
                            "schema_version": 2,
                            "content_fingerprint": compute_evidence_fingerprint(url, quote_substrings),
                            "stage_size": [stage_size[0], stage_size[1]],
                            "matched_quote": str(res.get("matchedQuote") or ""),
                            "title": title_found,
                            "source_footer": source_footer,
                            "url": str(res.get("url") or url),
                            "rects": rects,
                            "min_rect_height": int(res.get("minRectHeight") or 0),
                        }
            elif quote_substrings:
                res = page.evaluate(build_webpage_context_highlight_js(), list(quote_substrings))
                title_found = str(res.get("titleText") or "")
                ok_ctx = bool(res.get("ok"))
                if ok_ctx:
                    page.wait_for_timeout(200)
            else:
                title_found = raw_doc_title
                ok_ctx = True
            if ok_ctx:
                page.screenshot(path=str(raw_shot), full_page=False)
            browser.close()
    except ValueError:
        raw_shot.unlink(missing_ok=True)
        raise
    except Exception:
        ok_ctx = False

    if ok_ctx and raw_shot.is_file():
        out_path.parent.mkdir(parents=True, exist_ok=True)
        with Image.open(raw_shot) as shot_im:
            if fullbleed:
                mounted = shot_im.convert("RGB")
                if mounted.size != stage_size:
                    mounted = mounted.resize(stage_size, Image.Resampling.LANCZOS)
            else:
                mounted = mount_evidence_card(
                    shot_im,
                    source_footer,
                    stage_size=stage_size,
                    kicker=kicker,
                    title_hint=title_hint or title_found[:96],
                    font_path=font_path,
                )
        mounted.save(out_path)
        raw_shot.unlink(missing_ok=True)
        if hl_meta is not None:
            hl_path = out_path.with_suffix(".hl.json")
            hl_path.write_text(json.dumps(hl_meta, ensure_ascii=False, indent=2), encoding="utf-8")
        return True

    raw_shot.unlink(missing_ok=True)
    if fallback_to_redline and quote_substrings:
        return capture_official_redline_card(
            url,
            quote_substrings,
            source_footer,
            out_path,
            stage_size=stage_size,
            timeout_ms=timeout_ms,
            font_path=font_path,
            title_hint=title_hint,
        )
    return False

