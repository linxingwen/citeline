"""Reusable Playwright 2x DOM-isolated official webpage red-underline evidence card
capture for Citeline commentary (《引线观察》).

Produces crisp 1260x708 white editorial evidence cards directly from live official
webpages (e.g. Ministry of Finance, State Taxation Administration, Supreme Court,
statistical bulletins) with in-place crimson red underline on the cited clause and
a uniform bottom-right source/date citation footer.
"""
from __future__ import annotations

from pathlib import Path
from typing import Sequence

from PIL import Image, ImageDraw, ImageFont

DEFAULT_FONT_PATH = Path("C:/Windows/Fonts/msyh.ttc")


def capture_official_redline_card(
    url: str,
    quote_substrings: Sequence[str],
    source_footer: str,
    out_path: Path,
    *,
    stage_size: tuple[int, int] = (1260, 708),
    timeout_ms: int = 25000,
    font_path: Path = DEFAULT_FONT_PATH,
) -> bool:
    """Capture a real official webpage clause with red underline onto a clean stage card."""
    from playwright.sync_api import sync_playwright

    raw_shot = out_path.with_suffix(".raw.png")
    with sync_playwright() as pw:
        browser = pw.chromium.launch(
            channel="msedge",
            headless=True,
            args=["--no-proxy-server"],
        )
        context = browser.new_context(
            viewport={"width": 1120, "height": 900},
            device_scale_factor=2,
            locale="zh-CN",
        )
        page = context.new_page()
        try:
            page.goto(url, wait_until="domcontentloaded", timeout=timeout_ms)
            page.wait_for_timeout(1500)
        except Exception:
            browser.close()
            return False

        js = """
        (quotes) => {
          const allPs = Array.from(document.querySelectorAll('p, div, li, span'));
          let targetEl = null;
          let matchedQuote = '';
          for (const q of quotes) {
            for (const el of allPs) {
              if (el.children.length > 4) continue;
              const txt = (el.innerText || '').trim();
              if (txt.includes(q) && txt.length < 1200) {
                targetEl = el;
                matchedQuote = q;
                break;
              }
            }
            if (targetEl) break;
          }
          if (!targetEl) return { ok: false, reason: 'quote_not_found' };

          const esc = matchedQuote.replace(/[.*+?^${}()|[\\]\\\\]/g, '\\\\$&');
          targetEl.innerHTML = targetEl.innerHTML.replace(
            new RegExp(esc),
            `<mark style="background: rgba(254, 226, 226, 0.72); color: #111827; border-bottom: 4px solid #dc2626; padding: 1px 3px; border-radius: 2px; font-weight: 700;">${matchedQuote}</mark>`
          );

          const h1 = document.querySelector('h1, .title, .arti_title, #title, .content_title, .xl_tit');
          const titleText = h1 ? h1.innerText.trim() : document.title.trim();

          const parent = targetEl.parentElement;
          const sibs = parent ? Array.from(parent.children).filter(c => (c.innerText || '').trim().length > 8) : [targetEl];
          const idx = sibs.indexOf(targetEl);
          const keep = new Set();
          if (idx > 0) keep.add(sibs[idx - 1]);
          keep.add(targetEl);
          if (idx >= 0 && idx + 1 < sibs.length) keep.add(sibs[idx + 1]);

          const box = document.createElement('div');
          box.id = '__citeline_evidence_box';
          box.style.cssText = 'position:fixed;left:0;top:0;width:1060px;background:#ffffff;color:#111827;padding:42px 52px 36px 52px;z-index:9999999;font-family:"Microsoft YaHei","PingFang SC",sans-serif;line-height:1.85;box-sizing:border-box;';

          const hEl = document.createElement('div');
          hEl.style.cssText = 'font-size:26px;font-weight:800;color:#0f172a;line-height:1.38;margin-bottom:14px;padding-bottom:14px;border-bottom:2px solid #e2e8f0;';
          hEl.textContent = titleText;
          box.appendChild(hEl);

          const urlEl = document.createElement('div');
          urlEl.style.cssText = 'font-size:14px;color:#64748b;margin-bottom:20px;font-family:Consolas,monospace;';
          urlEl.textContent = window.location.href;
          box.appendChild(urlEl);

          for (const el of sibs) {
            if (!keep.has(el)) continue;
            const clone = el.cloneNode(true);
            clone.style.cssText = 'font-size:21px;line-height:1.82;color:#1e293b;margin:0 0 14px 0;text-indent:2em;';
            box.appendChild(clone);
          }

          document.body.appendChild(box);
          return { ok: true, matchedQuote };
        }
        """
        res = page.evaluate(js, list(quote_substrings))
        if not res.get("ok"):
            browser.close()
            return False

        page.locator("#__citeline_evidence_box").screenshot(path=str(raw_shot))
        browser.close()

    stage_w, stage_h = stage_size
    canvas = Image.new("RGB", (stage_w, stage_h), (255, 255, 255))
    shot = Image.open(raw_shot).convert("RGB")
    max_w, max_h = stage_w - 64, stage_h - 84
    scale = min(max_w / shot.width, max_h / shot.height, 1.0)
    nw, nh = int(shot.width * scale), int(shot.height * scale)
    shot_resized = shot.resize((nw, nh), Image.Resampling.LANCZOS)
    ox = (stage_w - nw) // 2
    oy = max(24, (stage_h - 52 - nh) // 2)
    canvas.paste(shot_resized, (ox, oy))

    draw = ImageDraw.Draw(canvas)
    draw.rectangle([0, 0, stage_w, 6], fill=(185, 28, 28))
    font_ft = ImageFont.truetype(str(font_path), 20) if font_path.is_file() else ImageFont.load_default()
    bbox = draw.textbbox((0, 0), source_footer, font=font_ft)
    fw = bbox[2] - bbox[0]
    draw.text((stage_w - fw - 36, stage_h - 42), source_footer, fill=(100, 116, 139), font=font_ft)

    out_path.parent.mkdir(parents=True, exist_ok=True)
    canvas.save(out_path)
    raw_shot.unlink(missing_ok=True)
    return True
