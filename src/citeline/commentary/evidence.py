"""Reusable Playwright 2x DOM-isolated official webpage red-underline evidence card
capture for Citeline commentary (《引线观察》).

Produces crisp 1920x1080 framed editorial evidence cards directly from official
webpages (or local ``file://`` HTML fixtures for offline tests) with in-place
crimson red underline on the cited clause, automatic sidebar/footer/ad filtering,
and safe margins compliant with ``visual_gate.py``.
"""
from __future__ import annotations

from pathlib import Path
from typing import Sequence

from PIL import Image, ImageDraw, ImageFont

DEFAULT_FONT_PATH = Path("C:/Windows/Fonts/msyh.ttc")
DEFAULT_STAGE_SIZE = (1920, 1080)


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
        draw.text((pad_x, 56), title_hint, font=f_title, fill=(20, 22, 34))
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
        context = browser.new_context(
            viewport={"width": 1360, "height": 960},
            device_scale_factor=2,
            locale="zh-CN",
        )
        page = context.new_page()
        try:
            wait_ms = 200 if url.lower().startswith("file://") else 1500
            page.goto(url, wait_until="domcontentloaded", timeout=timeout_ms)
            page.wait_for_timeout(wait_ms)
        except Exception:
            browser.close()
            return False

        res = page.evaluate(build_evidence_extract_js(), list(quote_substrings))
        if not res.get("ok"):
            browser.close()
            return False

        page.locator("#__citeline_evidence_box").screenshot(path=str(raw_shot))
        browser.close()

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
