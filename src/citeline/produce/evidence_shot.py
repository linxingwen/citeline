"""Playwright 2x-retina real-webpage crop, in-place red underline, and vertical splice engine."""

from __future__ import annotations

import base64
import hashlib
import html
import io
import json
import math
import re
from pathlib import Path
from typing import Any, Literal, Optional

from pydantic import BaseModel, Field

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
    is_transparent: bool = False
    rendered_text: str = ""
    dom_audit: dict[str, Any] = Field(default_factory=dict)


def _load_card_dom_audit(png_path: Path) -> dict[str, Any]:
    """Load persisted `<png>.audit.json` DOM audit sidecar if present."""
    sidecar = png_path.with_suffix(".png.audit.json")
    if not sidecar.is_file():
        return {}
    try:
        data = json.loads(sidecar.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def is_png_transparent_floating(png_path: Path) -> bool:
    """Return True if PNG exists, is RGBA, and all four outer corners are fully transparent."""
    if not png_path.is_file() or png_path.stat().st_size <= 64:
        return False
    try:
        from PIL import Image

        with Image.open(png_path) as im:
            if im.mode != "RGBA":
                return False
            w, h = im.size
            if w < 16 or h < 16:
                return False
            corners = (
                im.getpixel((0, 0)),
                im.getpixel((w - 1, 0)),
                im.getpixel((0, h - 1)),
                im.getpixel((w - 1, h - 1)),
            )
            return all(int(px[3]) == 0 for px in corners)
    except Exception:
        return False


def make_asset_key(item_id: str, quote: str) -> str:
    """Stable short key for deduplicating evidence cards across script lines."""
    digest = hashlib.sha1(f"{item_id}::{quote}".encode("utf-8")).hexdigest()[:10]
    return f"{item_id[:10]}_{digest}"


def make_photo_asset_key(item_id: str) -> str:
    """Stable key for an article's extracted real lead news photo."""
    return f"photo_{item_id[:10]}"


def make_clean_card_key(item_id: str, para_text: str = "") -> str:
    """Stable key for an article's clean contextual card (optionally anchored to a specific paragraph)."""
    clean_p = (para_text or "").strip()
    if not clean_p:
        return f"clean_{item_id[:10]}"
    digest = hashlib.sha1(clean_p.encode("utf-8")).hexdigest()[:8]
    return f"clean_{item_id[:10]}_{digest}"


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
    r"(?:[\u4e00-\u9fff]{0,8}(?:记者|编辑|责编|责任编辑|实习生|特约记者|通讯员))\s*[｜|：:]\s*[\u4e00-\u9fff·]{2,6}(?:\s*[、,，]\s*[\u4e00-\u9fff·]{2,6})*\s*|"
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


def _extract_lead_photo_url_script() -> str:
    """JS helper that picks the best clean editorial lead photo STRICTLY inside the article body (never sidebars/related feeds)."""
    return """() => {
      const badRe = /(logo|icon|avatar|qrcode|qr_|banner|advert|ad_|loading|placeholder|emoji|watermark|share|btn|sprite|vcg|getty|shutterstock|alamy|icphoto|wechat|weixin)/i;
      const stockRe = /(视觉中国|vcg|东方ic|ic\\s*photo|getty|cfp|图虫创意|全景视觉|shutterstock|alamy)/i;
      const bodySel = 'article, main, .article, .article-content, .article-main, .article-body, .article-img, .left_zw, .content_main, #artibody, .news_txt, .rich_media_content, .TRS_Editor, .pages_content, .m-txt, #multi-text, .detail-content';
      const skipAncestorSel = 'aside, footer, nav, header, .sidebar, .recommend, .related, .hot, .right, .right_ph, .news_list, .channel_list, [class*="recommend"], [class*="related"], [class*="sidebar"]';
      const imgs = Array.from(document.querySelectorAll('img')).filter(
        img => img.closest(bodySel) && !img.closest(skipAncestorSel)
      );
      let best = null;
      let bestScore = 0;
      for (const img of imgs) {
        const src = img.currentSrc || img.src || img.getAttribute('data-src') || img.getAttribute('data-original') || '';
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
        if (ratio < 0.70 || ratio > 2.6) continue;
        const area = w * h;
        if (area > bestScore) {
          bestScore = area;
          best = src;
        }
      }
      if (best) return best;
      const ogMeta = document.querySelector('meta[property="og:image"], meta[name="twitter:image"]');
      const ogSrc = ogMeta ? (ogMeta.getAttribute('content') || '') : '';
      if (ogSrc && ogSrc.startsWith('http') && !badRe.test(ogSrc) && !stockRe.test(ogSrc)) {
        return ogSrc;
      }
      return '';
    }"""


def _verify_photo_bytes_to_data_uri(raw_bytes: bytes, content_type: str = "image/jpeg") -> Optional[str]:
    """Validate real photo dimensions/aspect ratio via Pillow and return base64 data URI."""
    if not raw_bytes or len(raw_bytes) < 8000:
        return None
    try:
        from PIL import Image

        with Image.open(io.BytesIO(raw_bytes)) as im:
            w, h = im.size
        if w < 480 or h < 260:
            return None
        ratio = w / max(1, h)
        if ratio < 0.75 or ratio > 2.8:
            return None
    except Exception:
        return None
    ctype = (content_type or "image/jpeg").split(";")[0].strip().lower()
    if not ctype.startswith("image/"):
        ctype = "image/jpeg"
    return f"data:{ctype};base64,{base64.b64encode(raw_bytes).decode('ascii')}"


def _download_verified_photo_data_uri(
    photo_url: str,
    referer_url: str,
    *,
    timeout: float = 6.0,
) -> Optional[str]:
    """Download an article photo and verify it is not stock/banner/thumbnail."""
    if not photo_url or is_commercial_stock_photo("", photo_url):
        return None
    try:
        import httpx

        resp = httpx.get(
            photo_url,
            timeout=timeout,
            follow_redirects=True,
            headers={"Referer": referer_url or photo_url, "User-Agent": "Mozilla/5.0"},
        )
        ctype = (resp.headers.get("content-type") or "image/jpeg").split(";")[0].strip().lower()
        if resp.status_code != 200 or not ctype.startswith("image/"):
            return None
        return _verify_photo_bytes_to_data_uri(resp.content, ctype)
    except Exception:
        return None


def _resolve_archive_photo_data_uri(item: Optional[UnifiedItem]) -> Optional[str]:
    """Resolve a clean non-stock lead photo from item.media_refs (local file or HTTP URL)."""
    if item is None:
        return None
    url = item.url or ""
    if is_commercial_stock_photo(item.raw_text or "", url):
        return None
    for ref in getattr(item, "media_refs", None) or []:
        ref_str = str(ref or "").strip()
        if not ref_str or is_commercial_stock_photo("", ref_str):
            continue
        if ref_str.startswith(("http://", "https://")):
            data_uri = _download_verified_photo_data_uri(ref_str, url)
            if data_uri:
                return data_uri
        else:
            cand = Path(ref_str)
            if cand.is_file():
                ext = cand.suffix.lower()
                mime = {
                    ".png": "image/png",
                    ".webp": "image/webp",
                    ".jpg": "image/jpeg",
                    ".jpeg": "image/jpeg",
                }.get(ext, "image/jpeg")
                data_uri = _verify_photo_bytes_to_data_uri(cand.read_bytes(), mime)
                if data_uri:
                    return data_uri
    return None


def _decode_image_source_bytes(image_source: str | bytes) -> Optional[bytes]:
    """Decode raw bytes from an image bytes buffer or data:image URI."""
    if isinstance(image_source, (bytes, bytearray)):
        return bytes(image_source)
    s = str(image_source or "").strip()
    if s.startswith("data:image/") and "," in s:
        try:
            return base64.b64decode(s.split(",", 1)[1])
        except Exception:
            return None
    return None


def _classify_photo_fit_mode(image_source: str | bytes) -> Literal["contain", "cover"]:
    """Choose 'contain' for square/portrait/document/announcement images so edge text is never cropped."""
    raw = _decode_image_source_bytes(image_source)
    if not raw:
        return "cover"
    try:
        from PIL import Image

        with Image.open(io.BytesIO(raw)) as src_im:
            w, h = src_im.size
            if w <= 0 or h <= 0:
                return "cover"
            ratio = w / float(h)
            if ratio < 1.15 or ratio > 2.50:
                return "contain"

            # Detect light-background documents, notices, tables, and announcements
            im_rgb = src_im.convert("RGB")
            im_rgb.thumbnail((160, 160), Image.Resampling.BILINEAR)
            tw, th = im_rgb.size
            pixels = list(im_rgb.getdata())
            if not pixels:
                return "cover"
            white_cnt = sum(1 for r, g, b in pixels if r >= 228 and g >= 228 and b >= 228)
            white_ratio = white_cnt / float(len(pixels))
            if white_ratio >= 0.48:
                return "contain"

            band_x = max(1, int(tw * 0.08))
            band_y = max(1, int(th * 0.08))
            border_pixels: list[tuple[int, int, int]] = []
            for y in range(th):
                for x in range(tw):
                    if x < band_x or x >= tw - band_x or y < band_y or y >= th - band_y:
                        border_pixels.append(pixels[y * tw + x])
            if border_pixels:
                bw_cnt = sum(1 for r, g, b in border_pixels if r >= 228 and g >= 228 and b >= 228)
                if (bw_cnt / float(len(border_pixels))) >= 0.65:
                    return "contain"
    except Exception:
        return "cover"
    return "cover"


def build_photo_card_html(
    img_data_uri: str,
    source_name: str,
    pub_time: str = "",
    *,
    fit_mode: Optional[Literal["contain", "cover"]] = None,
) -> str:
    """Build a crisp 1320x660 framed news photo card (contain mat for notices/docs, cover for photos)."""
    clean_source = clean_media_source_name(source_name)
    meta_text = f"图源：{html.escape(clean_source)}" + (f" · {html.escape(pub_time)}" if pub_time else "")
    eff_fit = fit_mode if fit_mode in ("contain", "cover") else _classify_photo_fit_mode(img_data_uri)
    if eff_fit == "contain":
        wrap_bg = "#f6f4ef"
        wrap_extra = "padding: 18px 28px; display: flex; align-items: center; justify-content: center;"
        img_css = (
            "max-width: 100%; max-height: 100%; width: auto; height: auto; "
            "object-fit: contain; display: block; border-radius: 4px; "
            "box-shadow: 0 6px 20px rgba(15, 23, 42, 0.14);"
        )
    else:
        wrap_bg = "#181a1f"
        wrap_extra = ""
        img_css = (
            "width: 100%; height: 100%; object-fit: cover; "
            "object-position: center 25%; display: block;"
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
    padding: 16px;
    font-family: "Microsoft YaHei", "PingFang SC", "Noto Sans CJK SC", sans-serif;
  }}
  .photo-wrap {{
    position: relative;
    width: 100%;
    height: 100%;
    border-radius: 4px;
    overflow: hidden;
    background: {wrap_bg};
    {wrap_extra}
  }}
  .photo-wrap img {{
    {img_css}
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


_ZHCONV_FUNC = None
_ZHCONV_CHECKED = False

_EDITORIAL_CLUTTER_RE = re.compile(
    r"(?:圖像來源|图像来源|图片来源|图源)\s*[，,：:]?\s*(?:Getty\s*Images|Reuters|AP|AFP|VCG|视觉中国|[^\n]{1,30})"
    r"|(?:A\+|A-|大字体|小字体|默认字体|字号\s*[：:])"
    r"|(?:订阅后继续阅读|本文共计\s*\d+\s*字|开通.{0,8}会员|登录.{0,8}继续阅读|扫码.{0,8}阅读|"
    r"展开全文|查看全文|相关报道|相关推荐|延伸阅读|猜你喜欢|责任编辑|版权声明|免责声明|上一篇|下一篇|分享到)"
    r"[^\n]{0,30}(?=\n|$)"
)
_RELAXED_STRIP_RE = re.compile(r"[\s，。；：、！？“”‘’\"'《》【】()（）\-—–·,.!?;:\[\]]+")
_CN_UNIT_NUM_RE = re.compile(
    r"([一二三四五六七八九十两百千万\d.]+)\s*(?=(?:%|个百分点|亿元|万元|元|小时|分钟|天|日|月|年|人|名|套|件|个|次|倍|级|起|家|项))"
)


def _to_simplified_zh(text: str, *, enabled: bool = True) -> str:
    """Convert Traditional Chinese to Simplified purely on render/comparison side (never mutates ArchiveStore)."""
    if not enabled or not text:
        return text or ""
    global _ZHCONV_FUNC, _ZHCONV_CHECKED
    if not _ZHCONV_CHECKED:
        _ZHCONV_CHECKED = True
        try:
            import warnings

            with warnings.catch_warnings():
                warnings.simplefilter("ignore")
                import zhconv  # type: ignore

            _ZHCONV_FUNC = zhconv.convert
        except Exception:
            _ZHCONV_FUNC = None
    if _ZHCONV_FUNC is not None:
        return _ZHCONV_FUNC(text, "zh-cn")
    return text


_DUP_LEAD_SENT_RE = re.compile(r"(?:^|(?<=[\n。！？]))([^\n。！？]{8,140}[。！？])\s*\1")


def _clean_editorial_text(text: str) -> str:
    """Remove scraped webpage UI clutter, duplicate leads, bylines, stock credits, and stray CJK spaces on render side."""
    s = _clean_caption_noise(text or "")
    s = _EDITORIAL_CLUTTER_RE.sub("", s)
    # Remove immediately repeated lead/summary sentences (e.g. "S。S。")
    for _ in range(3):
        nxt = _DUP_LEAD_SENT_RE.sub(r"\1", s)
        if nxt == s:
            break
        s = nxt
    # Collapse stray spaces between CJK characters or around CJK punctuation while keeping English word spacing intact
    s = re.sub(r"(?<=[\u4e00-\u9fff])[ \t]+(?=[\u4e00-\u9fff])", "", s)
    s = re.sub(r"(?<=[\u4e00-\u9fff])[ \t]+(?=[，。；：、！？）》”’])", "", s)
    s = re.sub(r"(?<=[，。；：、！？（《“‘])[ \t]+(?=[\u4e00-\u9fff\d])", "", s)
    s = re.sub(r"\n{3,}", "\n\n", s)
    s = re.sub(r"[ \t]{2,}", " ", s)
    return s.strip()


def _cn_num_token_to_digit(tok: str) -> str:
    """Normalize simple Chinese numerals (e.g. 五, 十八, 两百五十) into Arabic digits for matching."""
    t = (tok or "").strip()
    if not t:
        return ""
    if re.fullmatch(r"\d+(?:\.\d+)?", t):
        return t
    cmap = {"零": 0, "〇": 0, "一": 1, "二": 2, "两": 2, "三": 3, "四": 4, "五": 5, "六": 6, "七": 7, "八": 8, "九": 9}
    if all(ch in cmap for ch in t) and len(t) == 1:
        return str(cmap[t])
    if re.fullmatch(r"[零〇一二两三四五六七八九十百千]+", t):
        total = 0
        cur = 0
        unit_val = {"十": 10, "百": 100, "千": 1000}
        for ch in t:
            if ch in cmap:
                cur = cmap[ch]
            elif ch in unit_val:
                u = unit_val[ch]
                if cur == 0 and u == 10:
                    cur = 1
                total += cur * u
                cur = 0
        total += cur
        if total > 0:
            return str(total)
    return t


def _split_article_paragraphs(raw_text: str, title: str = "") -> list[str]:
    """Split an archived article into clean readable paragraphs (sliding sentence chunks for single-block bodies)."""
    cleaned = _clean_editorial_text(raw_text or "")
    if not cleaned:
        return []
    norm_title = _RELAXED_STRIP_RE.sub("", title or "")
    raw_lines = [ln.strip() for ln in re.split(r"[\r\n]+", cleaned) if ln.strip()]
    paras: list[str] = []
    for idx, ln in enumerate(raw_lines):
        if len(ln) < 8:
            continue
        norm_ln = _RELAXED_STRIP_RE.sub("", ln)
        if idx == 0:
            is_known_title = bool(
                norm_title
                and (
                    norm_ln == norm_title
                    or (len(norm_title) >= 8 and norm_ln.startswith(norm_title) and len(norm_ln) <= len(norm_title) + 12)
                )
            )
            is_implicit_headline = bool(
                not norm_title
                and len(raw_lines) >= 2
                and 8 <= len(ln) <= 64
                and not ln.endswith(("。", "！", "？"))
                and sum(len(x) for x in raw_lines[1:]) >= 100
            )
            if is_known_title or is_implicit_headline:
                continue
        paras.append(ln)
    if not paras:
        paras = [cleaned]

    expanded: list[str] = []
    for p in paras:
        if len(p) > 210:
            sents = [s.strip() for s in re.split(r"(?:(?<=[。！？])(?![”’）])|(?<=[。！？][”’）]))\s*", p) if s.strip()]
            if len(sents) >= 2:
                buf = ""
                for s in sents:
                    if buf and len(buf) + len(s) > 130:
                        expanded.append(buf)
                        buf = s
                    else:
                        buf = f"{buf}{s}" if buf else s
                if buf:
                    expanded.append(buf)
                continue
        expanded.append(p)
    return expanded or paras


_STANDALONE_NUM_RE = re.compile(r"(?<![A-Za-z0-9])\d+(?:\.\d+)?%?(?![A-Za-z0-9])")


def _extract_normalized_nums(text: str) -> set[str]:
    s = _to_simplified_zh(text or "", enabled=True)
    raw_nums = _CN_UNIT_NUM_RE.findall(s) + _STANDALONE_NUM_RE.findall(s)
    return {n for n in (_cn_num_token_to_digit(x.rstrip("%")) for x in raw_nums) if n}


def _longest_common_substring_len(a: str, b: str) -> int:
    """Return length of longest contiguous shared character span between cleaned strings."""
    if not a or not b:
        return 0
    if len(a) > len(b):
        a, b = b, a
    prev = [0] * (len(a) + 1)
    best = 0
    for ch_b in b:
        curr = [0] * (len(a) + 1)
        for i, ch_a in enumerate(a):
            if ch_a == ch_b:
                val = prev[i] + 1
                curr[i + 1] = val
                if val > best:
                    best = val
        prev = curr
    return best


def compute_paragraph_idf(paragraphs: list[str]) -> tuple[dict[str, float], dict[str, float]]:
    """Compute within-article IDF weights for bigrams and standalone numbers across paragraphs."""
    n_docs = len(paragraphs)
    if n_docs == 0:
        return ({}, {})
    bg_df: dict[str, int] = {}
    num_df: dict[str, int] = {}
    for para in paragraphs:
        p_s = _to_simplified_zh(para or "", enabled=True)
        p_clean = _RELAXED_STRIP_RE.sub("", p_s)
        for bg in {p_clean[i : i + 2] for i in range(max(0, len(p_clean) - 1))}:
            bg_df[bg] = bg_df.get(bg, 0) + 1
        for num in _extract_normalized_nums(p_s):
            num_df[num] = num_df.get(num, 0) + 1
    bg_idf = {k: math.log((n_docs + 1.0) / (df + 1.0)) + 0.35 for k, df in bg_df.items()}
    num_idf = {k: math.log((n_docs + 1.0) / (df + 1.0)) + 0.35 for k, df in num_df.items()}
    return (bg_idf, num_idf)


def score_paragraph_relevance(
    query_text: str,
    para_text: str,
    *,
    bigram_idf: Optional[dict[str, float]] = None,
    num_idf: Optional[dict[str, float]] = None,
) -> float:
    """Score relevance between a spoken query (or tts_group) and a paragraph using within-article IDF weights."""
    q_s = _to_simplified_zh(query_text or "", enabled=True)
    p_s = _to_simplified_zh(para_text or "", enabled=True)
    q_clean = _RELAXED_STRIP_RE.sub("", q_s)
    p_clean = _RELAXED_STRIP_RE.sub("", p_s)
    if len(q_clean) < 2 or len(p_clean) < 4:
        return 0.0

    bg_q = {q_clean[i : i + 2] for i in range(len(q_clean) - 1)}
    bg_p = {p_clean[i : i + 2] for i in range(len(p_clean) - 1)}
    if bigram_idf:
        default_bg_w = max(bigram_idf.values()) if bigram_idf else 1.0
        q_bg_total = sum(bigram_idf.get(t, default_bg_w) for t in bg_q)
        bg_overlap = (
            sum(bigram_idf.get(t, default_bg_w) for t in (bg_q & bg_p)) / q_bg_total
            if q_bg_total > 0
            else 0.0
        )
    else:
        bg_overlap = len(bg_q & bg_p) / max(1, len(bg_q))

    q_nums = _extract_normalized_nums(q_s)
    p_nums = _extract_normalized_nums(p_s)
    if q_nums:
        if num_idf:
            default_num_w = max(num_idf.values()) if num_idf else 1.0
            q_num_total = sum(num_idf.get(n, default_num_w) for n in q_nums)
            num_ratio = (
                sum(num_idf.get(n, default_num_w) for n in (q_nums & p_nums)) / q_num_total
                if q_num_total > 0
                else 0.0
            )
        else:
            num_ratio = len(q_nums & p_nums) / len(q_nums)
    else:
        num_ratio = 0.0

    q_ascii = {t.lower() for t in re.findall(r"[A-Za-z]{2,}|3[Cc]", q_s)}
    p_ascii = {t.lower() for t in re.findall(r"[A-Za-z]{2,}|3[Cc]", p_s)}
    ascii_ratio = (len(q_ascii & p_ascii) / len(q_ascii)) if q_ascii else 0.0

    lcs_len = _longest_common_substring_len(q_clean, p_clean)
    span_bonus = 0.30 * min(1.0, lcs_len / 8.0) if lcs_len >= 4 else 0.0

    return round(bg_overlap + 0.55 * num_ratio + 0.15 * ascii_ratio + span_bonus, 4)


def match_best_clean_paragraph(
    item: Optional[UnifiedItem],
    query_text: str,
    *,
    min_score: float = 0.14,
) -> Optional[str]:
    """Select the most relevant body paragraph from item.raw_text for a context_clean sentence."""
    if item is None or not (item.raw_text or "").strip() or not (query_text or "").strip():
        return None
    title_hint = _derive_editorial_headline(item, normalize_to_simplified=True)
    paras = _split_article_paragraphs(item.raw_text, title_hint)
    if not paras:
        return None
    bg_idf, num_idf = compute_paragraph_idf(paras)
    best_para: Optional[str] = None
    best_score = 0.0
    for para in paras:
        sc = score_paragraph_relevance(
            query_text,
            para,
            bigram_idf=bg_idf,
            num_idf=num_idf,
        )
        if sc > best_score:
            best_score = sc
            best_para = para
    if best_para is not None and best_score >= min_score:
        return best_para
    return None


def resolve_clean_card_target(
    item: Optional[UnifiedItem],
    query_text: str,
) -> tuple[str, Optional[str]]:
    """Return (clean_asset_key, matched_paragraph_or_None) for a context_clean line."""
    if item is None:
        return ("", None)
    best_para = match_best_clean_paragraph(item, query_text)
    if best_para:
        return (make_clean_card_key(item.item_id, best_para), best_para)
    return (make_clean_card_key(item.item_id), None)


def _find_relaxed_span(text: str, needle: str) -> Optional[tuple[int, int]]:
    """Find [start, end) of needle in text, tolerating punctuation/whitespace or tag splits."""
    if not text or not needle:
        return None
    idx = text.find(needle)
    if idx != -1:
        return (idx, idx + len(needle))

    norm_chars: list[str] = []
    idx_map: list[int] = []
    for i, ch in enumerate(text):
        if _RELAXED_STRIP_RE.fullmatch(ch):
            continue
        norm_chars.append(ch)
        idx_map.append(i)
    norm_text = "".join(norm_chars)

    candidates: list[str] = [needle]
    clauses = [c.strip() for c in re.split(r"[，。；：！？\n]+", needle) if len(c.strip()) >= 8]
    if len(clauses) >= 2:
        candidates.extend(sorted(clauses, key=len, reverse=True))
    if len(needle) > 28:
        candidates.append(needle[:28])
    if len(needle) > 16:
        candidates.append(needle[:16])

    for cand in candidates:
        c_idx = text.find(cand)
        if c_idx != -1:
            return (c_idx, c_idx + len(cand))
        norm_cand = _RELAXED_STRIP_RE.sub("", cand)
        if len(norm_cand) < 6:
            continue
        n_pos = norm_text.find(norm_cand)
        if n_pos != -1:
            orig_start = idx_map[n_pos]
            orig_end = idx_map[n_pos + len(norm_cand) - 1] + 1
            return (orig_start, orig_end)
    return None


def _extract_snippet_context(clean_text: str, quote: str, *, radius: int = 85) -> tuple[str, str, str]:
    """Return (before, match, after) around `quote` snapped to clean sentence boundaries."""
    if not clean_text:
        return ("", _clean_editorial_text(quote), "")
    clean = re.sub(r"[ \t]+", " ", clean_text).strip()
    span = _find_relaxed_span(clean, quote)
    if span is None:
        return ("", _clean_editorial_text(quote), "")
    idx, after_start = span
    match = clean[idx:after_start]

    raw_start = max(0, idx - radius)
    if raw_start > 0:
        for sep in ("\n", "。", "！", "？"):
            pos = clean.find(sep, raw_start, idx)
            if pos != -1 and idx - (pos + 1) >= 10:
                raw_start = pos + 1
                break
    before = _clean_editorial_text(clean[raw_start:idx].lstrip())

    raw_end = min(len(clean), after_start + radius)
    if raw_end < len(clean):
        for sep in ("。", "！", "？", "\n"):
            pos = clean.rfind(sep, after_start, raw_end + 25)
            if pos != -1 and pos >= after_start:
                raw_end = pos + 1
                break
    after = _clean_editorial_text(clean[after_start:raw_end].rstrip())
    return (before, match, after)


def _trim_paragraph_around_span(
    para: str,
    hl_start: int,
    hl_end: int,
    *,
    max_chars: int = 210,
) -> tuple[str, str, str]:
    """Trim an overly long paragraph to <= max_chars on sentence boundaries around [hl_start, hl_end)."""
    if len(para) <= max_chars:
        return (para[:hl_start], para[hl_start:hl_end], para[hl_end:])
    match_len = hl_end - hl_start
    budget = max(36, (max_chars - match_len) // 2)
    win_start = max(0, hl_start - budget)
    if win_start > 0:
        for sep in ("。", "！", "？", "；", "，"):
            pos = para.find(sep, win_start, hl_start)
            if pos != -1 and hl_start - (pos + 1) >= 8:
                win_start = pos + 1
                break
    win_end = min(len(para), hl_end + budget)
    if win_end < len(para):
        for sep in ("。", "！", "？", "；"):
            pos = para.rfind(sep, hl_end, win_end + 20)
            if pos != -1 and pos >= hl_end:
                win_end = pos + 1
                break
    before = para[win_start:hl_start].lstrip()
    match = para[hl_start:hl_end]
    after = para[hl_end:win_end].rstrip()
    if win_start > 0 and not before.startswith("……"):
        before = "……" + before
    if win_end < len(para) and not after.endswith(("。", "！", "？", "……")):
        after = after + "……"
    return (before, match, after)


_NEIGHBOR_TOPIC_SHIFT_RE = re.compile(
    r"^(?:同场发布会还|另据|此外|此前报道|相关新闻|延伸阅读|责编|责任编辑|记者[：:]|[一二三四五六七八九十]+、|\d+[.、])"
)
_NEIGHBOR_STOP_BIGRAMS = frozenset(
    {
        "记者", "报道", "表示", "指出", "显示", "相关", "部门", "方面", "同时",
        "其中", "目前", "已经", "进行", "工作", "情况", "问题", "人员", "信息",
        "新闻", "公司", "企业", "中国", "今年", "近日", "此前", "发布", "布会",
        "称，", "提出", "认为", "发现", "要求", "通报", "有关", "我们", "他们",
        "这一", "一个", "可以", "因为", "但是", "不过", "因此", "而且", "还是",
    }
)


def _is_related_neighbor_paragraph(focus_text: str, cand_para: str) -> bool:
    """Return True only when an adjacent paragraph continues the focus topic (blocks unrelated subtopics/headings)."""
    f = (focus_text or "").strip()
    c = (cand_para or "").strip()
    if not f or not c:
        return False
    # Reject short standalone subheadings lacking terminal punctuation
    if len(c) <= 26 and c[-1] not in "。！？”’」』":
        return False
    # Reject explicit topic-shift / unrelated-item markers
    if _NEIGHBOR_TOPIC_SHIFT_RE.search(c):
        return False
    # Check meaningful >=3-digit/decimal numbers or non-stopword 2-char CJK bigrams
    num_re = re.compile(r"\d{3,}(?:\.\d+)?|\d+\.\d+")
    f_nums = set(num_re.findall(f))
    c_nums = set(num_re.findall(c))
    if f_nums & c_nums:
        return True
    f_cjk = re.sub(r"[^\u4e00-\u9fff]", "", f)
    c_cjk = re.sub(r"[^\u4e00-\u9fff]", "", c)
    f_bi = {f_cjk[i : i + 2] for i in range(max(0, len(f_cjk) - 1))} - _NEIGHBOR_STOP_BIGRAMS
    c_bi = {c_cjk[i : i + 2] for i in range(max(0, len(c_cjk) - 1))} - _NEIGHBOR_STOP_BIGRAMS
    return len(f_bi & c_bi) >= 2


def _short_context_excerpt(para: str, *, from_end: bool, max_chars: int = 68) -> str:
    """Take one concise lead or tail sentence from an adjacent paragraph snapped away from numbers/ASCII."""
    p = (para or "").strip()
    if not p:
        return ""
    sents = [s.strip() for s in re.split(r"(?<=[。！？])(?![”’）」』》】\"'])", p) if s.strip()]
    chosen = (sents[-1] if from_end else sents[0]) if sents else p
    if len(chosen) <= max_chars:
        return chosen
    budget = max(12, max_chars - 2)
    if from_end:
        start = len(chosen) - budget
        # Step past a partially sliced ASCII/numeric token (never start mid-year like "26年")
        while start < len(chosen) - 8 and start > 0 and re.match(r"[A-Za-z0-9.%]", chosen[start]) and re.match(r"[A-Za-z0-9.%]", chosen[start - 1]):
            start += 1
        # Snap to punctuation near the start edge when it keeps enough context
        for idx in range(start, min(len(chosen) - 10, start + 14)):
            if chosen[idx] in "，；：、。！？":
                start = idx + 1
                break
        return "……" + chosen[start:].lstrip("，、；： ")

    end = budget
    # Prefer cutting cleanly at punctuation near the tail budget
    best_sep = max((chosen.rfind(sep, 10, end + 1) for sep in ("。", "！", "？", "；", "，", "、")), default=-1)
    if best_sep >= max(10, budget // 2):
        end = best_sep + 1
        return chosen[:end].rstrip("，、；： ") + ("……" if end < len(chosen) else "")
    # Never cut mid-word/mid-number (e.g. "20……" from "2026")
    while end > 10 and end < len(chosen) and re.match(r"[A-Za-z0-9.%]", chosen[end - 1]) and re.match(r"[A-Za-z0-9.%]", chosen[end]):
        end -= 1
    return chosen[:end].rstrip("，、；： ") + "……"


def _find_exact_span_only(text: str, needle: str) -> Optional[tuple[int, int]]:
    """Find a full (non-truncated) match of `needle` inside `text` (direct or relaxed-stripped)."""
    if not text or not needle:
        return None
    idx = text.find(needle)
    if idx != -1:
        return (idx, idx + len(needle))
    norm_needle = _RELAXED_STRIP_RE.sub("", needle)
    if len(norm_needle) < 6:
        return None
    norm_chars: list[str] = []
    idx_map: list[int] = []
    for i, ch in enumerate(text):
        if _RELAXED_STRIP_RE.fullmatch(ch):
            continue
        norm_chars.append(ch)
        idx_map.append(i)
    norm_text = "".join(norm_chars)
    pos = norm_text.find(norm_needle)
    if pos != -1:
        return (idx_map[pos], idx_map[pos + len(norm_needle) - 1] + 1)
    return None


def _extract_editorial_focus_and_context(
    raw_text: str,
    quote: str,
    title: str = "",
    *,
    normalize_to_simplified: bool = True,
) -> tuple[str, str, str, str, str]:
    """Return (prev_ctx, before_hl, matched_hl, after_hl, next_ctx), preferring full body matches over lead summaries."""
    raw_s = _to_simplified_zh(raw_text or "", enabled=normalize_to_simplified)
    q_s = _to_simplified_zh(quote or "", enabled=normalize_to_simplified).strip()
    title_s = _to_simplified_zh(title or "", enabled=normalize_to_simplified).strip()

    paras = _split_article_paragraphs(raw_s, title_s)
    if not paras:
        return ("", "", _clean_editorial_text(q_s), "", "")

    matched_p_idx: Optional[int] = None
    matched_span: Optional[tuple[int, int]] = None

    # Pass 1: full quote match across all paragraphs (prefer body idx > 0 over opener summary idx == 0)
    full_hits: list[tuple[int, tuple[int, int]]] = []
    for idx, p in enumerate(paras):
        sp = _find_exact_span_only(p, q_s)
        if sp is not None:
            full_hits.append((idx, sp))
    if full_hits:
        body_hits = [h for h in full_hits if h[0] > 0]
        matched_p_idx, matched_span = body_hits[0] if body_hits else full_hits[0]

    # Pass 2: check adjacent paragraph pairs if a 2-sentence quote spans a chunk boundary
    if matched_p_idx is None and len(paras) >= 2:
        for idx in range(len(paras) - 1):
            combined = f"{paras[idx]}{paras[idx + 1]}"
            sp = _find_exact_span_only(combined, q_s)
            if sp is not None:
                if sp[0] < len(paras[idx]):
                    matched_p_idx = idx
                    matched_span = (sp[0], min(len(paras[idx]), sp[1]))
                else:
                    matched_p_idx = idx + 1
                    matched_span = (sp[0] - len(paras[idx]), sp[1] - len(paras[idx]))
                break

    # Pass 3: relaxed clause fallback across ALL paragraphs (rank by matched span length + non-lead bonus)
    if matched_p_idx is None:
        best_rank = (-1, -1, -1)
        for idx, p in enumerate(paras):
            sp = _find_relaxed_span(p, q_s)
            if sp is not None:
                span_len = sp[1] - sp[0]
                is_body = 1 if idx > 0 else 0
                rank = (span_len, is_body, idx)
                if rank > best_rank:
                    best_rank = rank
                    matched_p_idx = idx
                    matched_span = sp

    if matched_p_idx is not None and matched_span is not None:
        focus_para = paras[matched_p_idx]
        before, match, after = _trim_paragraph_around_span(
            focus_para, matched_span[0], matched_span[1], max_chars=210
        )
    else:
        before, match, after = _extract_snippet_context(raw_s, q_s, radius=85)
        matched_p_idx = 0 if len(paras) > 1 else None
        if not before and not after and len(paras[0]) > len(match) + 20:
            matched_p_idx = 0

    focus_txt = f"{before}{match}{after}"
    focus_len = len(focus_txt)
    prev_ctx = ""
    next_ctx = ""
    if matched_p_idx is not None and focus_len < 135:
        if matched_p_idx > 0 and _is_related_neighbor_paragraph(focus_txt, paras[matched_p_idx - 1]):
            prev_ctx = _short_context_excerpt(paras[matched_p_idx - 1], from_end=True, max_chars=56)
        if (
            focus_len + len(prev_ctx) < 160
            and matched_p_idx + 1 < len(paras)
            and _is_related_neighbor_paragraph(focus_txt, paras[matched_p_idx + 1])
        ):
            next_ctx = _short_context_excerpt(paras[matched_p_idx + 1], from_end=False, max_chars=56)
    return (prev_ctx, before, match, after, next_ctx)


def _derive_editorial_headline(item: Optional[UnifiedItem], *, normalize_to_simplified: bool = True) -> str:
    """Extract a crisp <=2-line article headline for editorial newspaper cards."""
    raw_title = (getattr(item, "title", None) or "").strip() if item else ""
    if not raw_title and item and (item.raw_text or "").strip():
        lines = [ln.strip() for ln in re.split(r"[\r\n]+", _clean_editorial_text(item.raw_text)) if ln.strip()]
        if lines and 8 <= len(lines[0]) <= 56:
            raw_title = lines[0]
    raw_title = re.sub(r"\s+", " ", raw_title).strip()
    return _to_simplified_zh(raw_title, enabled=normalize_to_simplified)


def build_evidence_card_html(
    item: Optional[UnifiedItem],
    quote: str,
    depth_level: str,
    *,
    claim_statement: str = "",
    normalize_to_simplified: bool = True,
    continuation: bool = False,
) -> str:
    """Editorial newspaper-clipping HTML card (1320x660) — full header on first card, transparent floating card on continuations."""
    raw_source = item.source_name if item else "公开信源"
    clean_source = clean_media_source_name(raw_source)
    source_name = html.escape(_to_simplified_zh(clean_source, enabled=normalize_to_simplified))
    pub_time = (
        item.published_at.strftime("%Y-%m-%d")
        if (item and item.published_at)
        else ""
    )
    meta_text = f"信源：{source_name}" + (f" · {html.escape(pub_time)}" if pub_time else "")

    headline = _derive_editorial_headline(item, normalize_to_simplified=normalize_to_simplified)
    raw_text = item.raw_text if item else quote
    prev_ctx, before, match, after, next_ctx = _extract_editorial_focus_and_context(
        raw_text,
        quote,
        headline,
        normalize_to_simplified=normalize_to_simplified,
    )

    focus_chars = len(before) + len(match) + len(after)
    if continuation:
        if focus_chars >= 85:
            prev_ctx = ""
            next_ctx = ""
        else:
            prev_ctx = _short_context_excerpt(prev_ctx, from_end=True, max_chars=42) if prev_ctx else ""
            next_ctx = _short_context_excerpt(next_ctx, from_end=False, max_chars=42) if next_ctx else ""
    total_chars = focus_chars + len(prev_ctx) + len(next_ctx)
    has_title = bool(headline) and not continuation
    if continuation:
        if total_chars <= 105:
            font_size = 33
        elif total_chars <= 165:
            font_size = 29
        elif total_chars <= 225:
            font_size = 26
        else:
            font_size = 23
    else:
        if total_chars <= 110:
            font_size = 33 if has_title else 36
        elif total_chars <= 160:
            font_size = 29 if has_title else 33
        elif total_chars <= 220:
            font_size = 26 if has_title else 29
        elif total_chars <= 275:
            font_size = 23
        else:
            font_size = 21

    prev_html = f'<div class="ctx-line">{html.escape(prev_ctx)}</div>' if prev_ctx else ""
    next_html = f'<div class="ctx-line">{html.escape(next_ctx)}</div>' if next_ctx else ""
    before_esc = html.escape(before).replace("\n", "<br/>")
    match_esc = html.escape(match).replace("\n", "<br/>")
    after_esc = html.escape(after).replace("\n", "<br/>")

    if continuation:
        return f"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8" />
<style>
  * {{ box-sizing: border-box; margin: 0; padding: 0; }}
  html, body {{
    width: 1320px;
    height: 660px;
    background: transparent !important;
    color: #1f2329;
    font-family: "Microsoft YaHei", "PingFang SC", "Noto Sans CJK SC", sans-serif;
  }}
  body {{
    padding: 48px 52px;
    display: flex;
    align-items: center;
    justify-content: center;
  }}
  .floating-card {{
    width: 100%;
    height: fit-content;
    max-height: 560px;
    background: #ffffff;
    border-radius: 8px;
    border: 1px solid rgba(15, 23, 42, 0.08);
    box-shadow: 0 14px 36px rgba(15, 23, 42, 0.16), 0 3px 10px rgba(15, 23, 42, 0.08);
    padding: 34px 48px 26px 48px;
    display: flex;
    flex-direction: column;
    gap: 18px;
    overflow: hidden;
  }}
  .clipping-body {{
    display: flex;
    flex-direction: column;
    gap: 12px;
  }}
  .ctx-line {{
    font-size: 20px;
    line-height: 1.50;
    color: #9ca3af;
    word-break: break-word;
    text-wrap: pretty;
    line-break: strict;
  }}
  .clipping-text {{
    font-size: {font_size}px;
    line-height: 1.70;
    letter-spacing: 0.4px;
    color: #1f2937;
    word-break: break-word;
    text-wrap: pretty;
    line-break: strict;
  }}
  mark.hl {{
    background: rgba(225, 29, 72, 0.08);
    color: #111827;
    font-weight: 700;
    border-bottom: 5px solid #e11d48;
    padding: 1px 2px 2px 2px;
    box-decoration-break: clone;
    -webkit-box-decoration-break: clone;
  }}
  .clipping-footer {{
    display: flex;
    justify-content: flex-end;
    align-items: center;
    font-size: 18px;
    color: #8a8176;
    letter-spacing: 0.4px;
  }}
</style>
</head>
<body>
  <div class="floating-card">
    <div class="clipping-body">
      {prev_html}
      <div class="clipping-text">{before_esc}<mark class="hl">{match_esc}</mark>{after_esc}</div>
      {next_html}
    </div>
    <div class="clipping-footer">{meta_text}</div>
  </div>
</body>
</html>"""

    date_top_html = f'<span class="pub-date">{html.escape(pub_time)}</span>' if pub_time else ""
    title_block = (
        f'<div class="editorial-title">{html.escape(headline)}</div>'
        if headline
        else ""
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
    color: #1f2329;
    font-family: "Microsoft YaHei", "PingFang SC", "Noto Sans CJK SC", sans-serif;
    padding: 38px 64px 32px 64px;
    display: flex;
    flex-direction: column;
    justify-content: space-between;
  }}
  .editorial-header {{
    flex-shrink: 0;
    display: flex;
    flex-direction: column;
    gap: 10px;
  }}
  .header-meta {{
    display: flex;
    justify-content: space-between;
    align-items: center;
  }}
  .outlet-badge {{
    display: inline-block;
    padding: 4px 12px;
    border-radius: 4px;
    background: #f3f4f6;
    color: #374151;
    font-size: 20px;
    font-weight: 700;
    letter-spacing: 0.4px;
  }}
  .pub-date {{
    font-size: 20px;
    color: #6b7280;
    font-variant-numeric: tabular-nums;
  }}
  .editorial-title {{
    font-size: 32px;
    font-weight: 700;
    line-height: 1.36;
    color: #111827;
    letter-spacing: 0.3px;
    display: -webkit-box;
    -webkit-line-clamp: 2;
    -webkit-box-orient: vertical;
    overflow: hidden;
    text-wrap: pretty;
    line-break: strict;
  }}
  .editorial-rule {{
    width: 100%;
    height: 1px;
    background: #e5e7eb;
    margin-top: 4px;
  }}
  .clipping-body {{
    flex: 1;
    min-height: 0;
    overflow: hidden;
    display: flex;
    flex-direction: column;
    justify-content: safe center;
    gap: 12px;
    padding: 14px 0 8px 0;
  }}
  .ctx-line {{
    font-size: 20px;
    line-height: 1.50;
    color: #9ca3af;
    word-break: break-word;
    text-wrap: pretty;
    line-break: strict;
  }}
  .clipping-text {{
    font-size: {font_size}px;
    line-height: 1.72;
    letter-spacing: 0.4px;
    color: #1f2937;
    word-break: break-word;
    text-wrap: pretty;
    line-break: strict;
  }}
  mark.hl {{
    background: rgba(225, 29, 72, 0.08);
    color: #111827;
    font-weight: 700;
    border-bottom: 6px solid #e11d48;
    padding: 1px 2px 2px 2px;
    box-decoration-break: clone;
    -webkit-box-decoration-break: clone;
  }}
  .clipping-footer {{
    display: flex;
    justify-content: flex-end;
    align-items: center;
    font-size: 20px;
    color: #8a8176;
    letter-spacing: 0.4px;
  }}
</style>
</head>
<body>
  <div class="editorial-header">
    <div class="header-meta">
      <span class="outlet-badge">{source_name}</span>
      {date_top_html}
    </div>
    {title_block}
    <div class="editorial-rule"></div>
  </div>
  <div class="clipping-body">
    {prev_html}
    <div class="clipping-text">{before_esc}<mark class="hl">{match_esc}</mark>{after_esc}</div>
    {next_html}
  </div>
  <div class="clipping-footer">{meta_text}</div>
</body>
</html>"""


def build_clean_card_html(
    item: Optional[UnifiedItem],
    *,
    source_name: str = "",
    focus_paragraph: Optional[str] = None,
    normalize_to_simplified: bool = True,
    continuation: bool = False,
) -> str:
    """Newspaper-style clean contextual card — full header on first card, transparent floating card on continuations."""
    raw_source = (item.source_name if item and item.source_name else source_name) or "公开信源"
    clean_source = clean_media_source_name(raw_source)
    outlet_label = html.escape(_to_simplified_zh(clean_source, enabled=normalize_to_simplified))
    pub_time = (
        item.published_at.strftime("%Y-%m-%d")
        if (item and item.published_at)
        else ""
    )
    meta_text = f"信源：{outlet_label}" + (f" · {html.escape(pub_time)}" if pub_time else "")

    title_text = _derive_editorial_headline(item, normalize_to_simplified=normalize_to_simplified)
    raw_body = _to_simplified_zh(item.raw_text if item else "", enabled=normalize_to_simplified)
    paras = _split_article_paragraphs(raw_body, title_text)

    prev_ctx = ""
    next_ctx = ""
    focus_raw = _to_simplified_zh(focus_paragraph or "", enabled=normalize_to_simplified).strip()
    if focus_raw:
        p_idx: Optional[int] = None
        norm_focus = _RELAXED_STRIP_RE.sub("", focus_raw)
        for idx, p in enumerate(paras):
            if p == focus_raw or _RELAXED_STRIP_RE.sub("", p) == norm_focus:
                p_idx = idx
                break
        max_focus = 195 if continuation else 210
        if len(focus_raw) > max_focus:
            cut_idx = max_focus
            cut = focus_raw[:cut_idx]
            best_sep = max(cut.rfind("。"), cut.rfind("！"), cut.rfind("？"))
            if best_sep >= 60:
                end_pos = best_sep + 1
                while end_pos < len(focus_raw) and focus_raw[end_pos] in "”’）」』》】\"'":
                    end_pos += 1
                lead_raw = focus_raw[:end_pos]
            else:
                while cut_idx > 40 and cut_idx < len(focus_raw) and re.match(r"[A-Za-z0-9.%]", focus_raw[cut_idx - 1]) and re.match(r"[A-Za-z0-9.%]", focus_raw[cut_idx]):
                    cut_idx -= 1
                lead_raw = focus_raw[:cut_idx].rstrip("，、；： ") + "……"
        else:
            lead_raw = focus_raw
        ctx_limit = 85 if continuation else 135
        ctx_chars = 42 if continuation else 56
        if p_idx is not None and len(lead_raw) < ctx_limit:
            if p_idx > 0 and _is_related_neighbor_paragraph(lead_raw, paras[p_idx - 1]):
                prev_ctx = _short_context_excerpt(paras[p_idx - 1], from_end=True, max_chars=ctx_chars)
            if (
                not continuation
                and len(lead_raw) + len(prev_ctx) < 160
                and p_idx + 1 < len(paras)
                and _is_related_neighbor_paragraph(lead_raw, paras[p_idx + 1])
            ):
                next_ctx = _short_context_excerpt(paras[p_idx + 1], from_end=False, max_chars=ctx_chars)
    else:
        lead_raw = paras[0] if paras else _clean_editorial_text(raw_body)
        if len(lead_raw) > 210:
            cut_idx = 210
            cut = lead_raw[:cut_idx]
            best_sep = max(cut.rfind("。"), cut.rfind("！"), cut.rfind("？"))
            if best_sep >= 60:
                end_pos = best_sep + 1
                while end_pos < len(lead_raw) and lead_raw[end_pos] in "”’）」』》】\"'":
                    end_pos += 1
                lead_raw = lead_raw[:end_pos]
            else:
                while cut_idx > 40 and cut_idx < len(lead_raw) and re.match(r"[A-Za-z0-9.%]", lead_raw[cut_idx - 1]) and re.match(r"[A-Za-z0-9.%]", lead_raw[cut_idx]):
                    cut_idx -= 1
                lead_raw = lead_raw[:cut_idx].rstrip("，、；： ") + "……"
        if not continuation and len(lead_raw) < 135 and len(paras) >= 2 and _is_related_neighbor_paragraph(lead_raw, paras[1]):
            next_ctx = _short_context_excerpt(paras[1], from_end=False, max_chars=56)

    if not title_text and not lead_raw:
        lead_raw = (source_name or (item.source_name if item else "") or "公开报道").strip()

    total_chars = len(lead_raw) + len(prev_ctx) + len(next_ctx)
    has_title = bool(title_text) and not continuation
    if continuation:
        if total_chars <= 105:
            lead_font = 33
        elif total_chars <= 165:
            lead_font = 29
        elif total_chars <= 225:
            lead_font = 26
        else:
            lead_font = 23
    else:
        if total_chars <= 110:
            lead_font = 33 if has_title else 36
        elif total_chars <= 160:
            lead_font = 29 if has_title else 33
        elif total_chars <= 220:
            lead_font = 26 if has_title else 29
        elif total_chars <= 275:
            lead_font = 23
        else:
            lead_font = 21

    prev_html = f'<div class="ctx-line">{html.escape(prev_ctx)}</div>' if prev_ctx else ""
    lead_html = f'<div class="clean-lead">{html.escape(lead_raw)}</div>' if lead_raw else ""
    next_html = f'<div class="ctx-line">{html.escape(next_ctx)}</div>' if next_ctx else ""

    if continuation:
        return f"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8" />
<style>
  * {{ box-sizing: border-box; margin: 0; padding: 0; }}
  html, body {{
    width: 1320px;
    height: 660px;
    background: transparent !important;
    color: #1f2329;
    font-family: "Microsoft YaHei", "PingFang SC", "Noto Sans CJK SC", sans-serif;
  }}
  body {{
    padding: 48px 52px;
    display: flex;
    align-items: center;
    justify-content: center;
  }}
  .floating-card {{
    width: 100%;
    height: fit-content;
    max-height: 560px;
    background: #ffffff;
    border-radius: 8px;
    border: 1px solid rgba(15, 23, 42, 0.08);
    box-shadow: 0 14px 36px rgba(15, 23, 42, 0.16), 0 3px 10px rgba(15, 23, 42, 0.08);
    padding: 34px 48px 26px 48px;
    display: flex;
    flex-direction: column;
    gap: 18px;
    overflow: hidden;
  }}
  .clean-body {{
    display: flex;
    flex-direction: column;
    gap: 12px;
  }}
  .ctx-line {{
    font-size: 20px;
    line-height: 1.50;
    color: #9ca3af;
    word-break: break-word;
    text-wrap: pretty;
    line-break: strict;
  }}
  .clean-lead {{
    font-size: {lead_font}px;
    line-height: 1.70;
    letter-spacing: 0.4px;
    color: #1f2937;
    word-break: break-word;
    text-wrap: pretty;
    line-break: strict;
  }}
  .clean-footer {{
    display: flex;
    justify-content: flex-end;
    align-items: center;
    font-size: 18px;
    color: #8a8176;
    letter-spacing: 0.4px;
  }}
</style>
</head>
<body>
  <div class="floating-card">
    <div class="clean-body">
      {prev_html}
      {lead_html}
      {next_html}
    </div>
    <div class="clean-footer">{meta_text}</div>
  </div>
</body>
</html>"""

    date_top_html = f'<span class="pub-date">{html.escape(pub_time)}</span>' if pub_time else ""
    title_block = (
        f'<div class="clean-title">{html.escape(title_text)}</div>'
        if title_text
        else ""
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
    color: #1f2329;
    font-family: "Microsoft YaHei", "PingFang SC", "Noto Sans CJK SC", sans-serif;
    padding: 38px 64px 32px 64px;
    display: flex;
    flex-direction: column;
    justify-content: space-between;
  }}
  .editorial-header {{
    flex-shrink: 0;
    display: flex;
    flex-direction: column;
    gap: 10px;
  }}
  .header-meta {{
    display: flex;
    justify-content: space-between;
    align-items: center;
  }}
  .outlet-badge {{
    display: inline-block;
    padding: 4px 12px;
    border-radius: 4px;
    background: #f3f4f6;
    color: #374151;
    font-size: 20px;
    font-weight: 700;
    letter-spacing: 0.4px;
  }}
  .pub-date {{
    font-size: 20px;
    color: #6b7280;
    font-variant-numeric: tabular-nums;
  }}
  .clean-title {{
    font-size: 32px;
    font-weight: 700;
    line-height: 1.36;
    color: #111827;
    letter-spacing: 0.3px;
    display: -webkit-box;
    -webkit-line-clamp: 2;
    -webkit-box-orient: vertical;
    overflow: hidden;
    text-wrap: pretty;
    line-break: strict;
  }}
  .clean-divider {{
    width: 100%;
    height: 1px;
    background: #e5e7eb;
    margin-top: 4px;
  }}
  .clean-body {{
    flex: 1;
    min-height: 0;
    overflow: hidden;
    display: flex;
    flex-direction: column;
    justify-content: safe center;
    gap: 12px;
    padding: 14px 0 8px 0;
  }}
  .ctx-line {{
    font-size: 20px;
    line-height: 1.50;
    color: #9ca3af;
    word-break: break-word;
    text-wrap: pretty;
    line-break: strict;
  }}
  .clean-lead {{
    font-size: {lead_font}px;
    line-height: 1.72;
    letter-spacing: 0.4px;
    color: #1f2937;
    word-break: break-word;
    text-wrap: pretty;
    line-break: strict;
  }}
  .clean-footer {{
    display: flex;
    justify-content: flex-end;
    align-items: center;
    font-size: 20px;
    color: #8a8176;
    letter-spacing: 0.4px;
  }}
</style>
</head>
<body>
  <div class="editorial-header">
    <div class="header-meta">
      <span class="outlet-badge">{outlet_label}</span>
      {date_top_html}
    </div>
    {title_block}
    <div class="clean-divider"></div>
  </div>
  <div class="clean-body">
    {prev_html}
    {lead_html}
    {next_html}
  </div>
  <div class="clean-footer">{meta_text}</div>
</body>
</html>"""


def _render_clean_card_pillow(
    item: Optional[UnifiedItem],
    out_path: Path,
    *,
    source_name: str = "",
    focus_paragraph: Optional[str] = None,
    normalize_to_simplified: bool = True,
    continuation: bool = False,
    width: int = 1320,
    height: int = 660,
) -> Path:
    """Fast Pillow fallback for clean contextual cards (opaque header or transparent floating card)."""
    out_path.parent.mkdir(parents=True, exist_ok=True)
    try:
        from PIL import Image, ImageDraw

        title_font = _load_footer_font(34)
        body_font = _load_footer_font(28 if continuation else 26)
        footer_font = _load_footer_font(19 if continuation else 20)

        title_text = "" if continuation else _derive_editorial_headline(item, normalize_to_simplified=normalize_to_simplified)
        raw_body = _to_simplified_zh(focus_paragraph or (item.raw_text if item else ""), enabled=normalize_to_simplified)
        lead_text = _clean_editorial_text(raw_body)[:180].replace("\n", " ").strip()
        lines_wrapped = [lead_text[idx : idx + 34] for idx in range(0, min(len(lead_text), 170), 34)] or ["公开报道"]
        footer = _format_source_footer(item, source_name)

        if continuation:
            canvas = Image.new("RGBA", (width, height), (0, 0, 0, 0))
            draw = ImageDraw.Draw(canvas)
            card_h = min(460, max(240, 120 + len(lines_wrapped) * 48))
            cx0, cx1 = 52, width - 52
            cy0 = (height - card_h) // 2
            cy1 = cy0 + card_h
            draw.rounded_rectangle([(cx0, cy0 + 6), (cx1, cy1 + 6)], radius=10, fill=(15, 23, 42, 32))
            draw.rounded_rectangle([(cx0, cy0), (cx1, cy1)], radius=8, fill=(255, 255, 255, 255), outline=(226, 232, 240, 255), width=1)
            y = cy0 + 40
            for ln_txt in lines_wrapped:
                draw.text((cx0 + 48, y), ln_txt, fill=(31, 41, 55, 255), font=body_font)
                y += 48
            bbox = draw.textbbox((0, 0), footer, font=footer_font)
            tw_txt = bbox[2] - bbox[0]
            th_txt = bbox[3] - bbox[1]
            draw.text((cx1 - 48 - tw_txt, cy1 - 24 - th_txt), footer, fill=(138, 129, 118, 255), font=footer_font)
            canvas.save(out_path, format="PNG")
            return out_path

        canvas = Image.new("RGB", (width, height), (255, 255, 255))
        draw = ImageDraw.Draw(canvas)
        y = 64
        if title_text:
            draw.text((64, y), title_text[:36], fill=(17, 24, 39), font=title_font)
            y += 68
        for ln_txt in lines_wrapped:
            draw.text((64, y), ln_txt[:32], fill=(55, 65, 81), font=body_font)
            y += 46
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


def _render_highlight_card_pillow(
    item: Optional[UnifiedItem],
    quote: str,
    out_path: Path,
    *,
    normalize_to_simplified: bool = True,
    continuation: bool = False,
    width: int = 1320,
    height: int = 660,
) -> Path:
    """Fast Pillow fallback for redline cards when Playwright is disabled (supports RGBA continuation)."""
    return _render_clean_card_pillow(
        item,
        out_path,
        source_name=item.source_name if item else "公开信源",
        focus_paragraph=quote or (item.raw_text if item else ""),
        normalize_to_simplified=normalize_to_simplified,
        continuation=continuation,
        width=width,
        height=height,
    )


def clean_media_source_name(raw_source: str) -> str:
    """Normalize internal feed/crawler names into clean public media or institution names."""
    s = (raw_source or "").strip()
    if not s:
        return "公开信源"

    # 1. Strip internal crawler / aggregator prefixes
    s = re.sub(
        r"^(?:RSSHub|DailyHot|WeRss|WeMP|HTMLList|Direct|Feed|RSS)\s*[-_:：/]\s*",
        "",
        s,
        flags=re.IGNORECASE,
    ).strip()

    # 2. Strip technical transport / ingestion suffixes (may repeat)
    s = re.sub(
        r"(?:\s*[-_|/]\s*|\s*)?(?:官网直连|直连|RSS|ATOM|FEED|XML|JSON|API|抓取|采集)+$",
        "",
        s,
        flags=re.IGNORECASE,
    ).strip()

    # 3. Strip English section suffixes like "Bloomberg-Markets", "SCMP-China", "SCMP-Economy"
    s = re.sub(
        r"^([A-Za-z][A-Za-z0-9 &.+]{1,24})\s*[-_/]\s*(?:Markets|China|Economy|World|Business|Tech|Technology|News|Finance|Politics|Asia|US|UK|Global|Latest|Top|Feed)$",
        r"\1",
        s,
        flags=re.IGNORECASE,
    ).strip()

    # 4. Strip multi-char feed/column qualifiers while preserving brand names like "今日头条"
    column_suffixes = (
        r"最新政策|政策发布|政策文件|新闻发布|权威发布|财政新闻|政务新闻|社会法治|基层治理|"
        r"时政频道|财经频道|社会频道|国内频道|国际频道|法治频道|科技频道|"
        r"要闻|快讯|(?<!今日)头条|精选|深度|文章|频道|热榜|热搜|热门"
    )
    m = re.match(rf"^(.{{2,}}?)(?:{column_suffixes})$", s)
    if m and len(m.group(1).strip()) >= 2:
        s = m.group(1).strip()

    # 5. Strip trailing "新闻" ONLY when preceded by a complete gov/institution/finance outlet suffix
    #    (preserves brand names like "澎湃新闻", "界面新闻", "腾讯新闻", "潮新闻")
    m = re.match(r"^(.{2,}?(?:部|局|委|院|法|检|办|厅|署|会|财经|财新))新闻$", s)
    if m:
        s = m.group(1).strip()

    # 6. Strip trailing geo/vertical beat suffix after a complete outlet suffix
    m = re.match(
        r"^(.{2,}?(?:网|报|新闻|早报|周刊|杂志|财经|电视台))(?:中国|国内|国际|社会|财经|法治|天下|时政|科技)$",
        s,
    )
    if m:
        s = m.group(1).strip()

    s = s.rstrip("-_/:：| ").strip()
    return s or "公开信源"


def _format_source_footer(item: Optional[UnifiedItem], source_name: str = "") -> str:
    """Format a clean bottom-right attribution string like '信源：澎湃新闻 · 2026-12-05'."""
    raw_source = (item.source_name if item and item.source_name else source_name) or "公开信源"
    clean_source = clean_media_source_name(raw_source)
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
      // Add distinctive inner clauses (longest first) so body paragraphs match before falling back to short prefixes
      const rawClauses = full.split(/[，。；：！？]/).map(s => s.trim()).filter(s => s.length >= 8);
      if (rawClauses.length >= 2) {{
        // Prefer non-leading clauses first (often free of generic company/agency names that repeat in headlines)
        const inner = rawClauses.slice(1).sort((a, b) => b.length - a.length);
        for (const c of inner) {{
          if (!targets.includes(c)) targets.push(c);
        }}
      }}
      if (full.length > 28 && !targets.includes(full.slice(0, 28))) targets.push(full.slice(0, 28));
      if (full.length > 16 && !targets.includes(full.slice(0, 16))) targets.push(full.slice(0, 16));
      if (full.length > 10 && !targets.includes(full.slice(0, 10))) targets.push(full.slice(0, 10));

      const headlineSel = 'h1, h2, .art-title, .artTitle, .article-title, .index_title, [class*="art_title"], [class*="article_title"]';
      const isHeadline = (el) => !!(el && el.closest && el.closest(headlineSel));

      // Collect eligible text nodes once
      const textNodes = [];
      const walker = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
      let n;
      while ((n = walker.nextNode())) {{
        const p = n.parentElement;
        if (!p || ['SCRIPT','STYLE','NOSCRIPT','TITLE'].includes(p.tagName)) continue;
        if ((n.nodeValue || '').trim().length >= 4) textNodes.push(n);
      }}

      // Outer loop over targets (longest/exact first), skipping headlines in Pass 1 for body-length quotes
      let matchedEl = null;
      const skipHeadlinePasses = full.length >= 16 ? [true, false] : [false];
      for (const skipHeadline of skipHeadlinePasses) {{
        for (const t of targets) {{
          for (const node of textNodes) {{
            if (skipHeadline && isHeadline(node.parentElement)) continue;
            const val = node.nodeValue || '';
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
      const metaLineRe = /^(来源|发布时间|发布日期|时间|作者|编辑|类型|分类)[：:]/;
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
      const h1s = Array.from(document.querySelectorAll('h1, h2.art-title, .art-title, .artTitle, .article-title, .index_title, .title, [class*="art_title"], [class*="article_title"]'));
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
      const metaLineRe = /^(来源|发布时间|发布日期|时间|作者|编辑|类型|分类)[：:]/;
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
      const h1s = Array.from(document.querySelectorAll('h1, h2.art-title, .art-title, .artTitle, .article-title, .index_title, .title, [class*="art_title"], [class*="article_title"]'));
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
        if (metaLineRe.test(txt) && txt.length < 90 && !/[。！？]/.test(txt)) continue;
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


def _resolve_card_render_mode(
    card_render_mode: Optional[Literal["editorial_html", "live_web"]],
    profile: Optional[Any],
    *,
    prefer_live_webpage: bool,
    prefer_snapshot: bool,
) -> Literal["editorial_html", "live_web"]:
    """Resolve effective evidence card render mode with backwards compatibility."""
    if card_render_mode in ("editorial_html", "live_web"):
        return card_render_mode
    if profile is not None and getattr(profile, "card_render_mode", None) in ("editorial_html", "live_web"):
        if not prefer_live_webpage:
            return "editorial_html"
        return getattr(profile, "card_render_mode")
    if prefer_live_webpage or prefer_snapshot:
        return "live_web"
    return "editorial_html"


EDITORIAL_CARD_RENDER_VERSION = 3


def compute_editorial_card_hash(html_str: str, *, transparent: bool = False) -> str:
    """Compute a stable SHA-1 digest over render version, transparency mode, and HTML payload."""
    payload = f"v{EDITORIAL_CARD_RENDER_VERSION}|t={int(bool(transparent))}|{html_str}".encode("utf-8")
    return hashlib.sha1(payload).hexdigest()


def is_editorial_card_cache_fresh(
    png_path: Path,
    html_str: str,
    *,
    transparent: bool = False,
) -> bool:
    """Return True iff png_path exists, matches transparency mode, and matches its .png.sha1 sidecar."""
    if not png_path.is_file() or png_path.stat().st_size <= 1024:
        return False
    if is_png_transparent_floating(png_path) != bool(transparent):
        return False
    sidecar = png_path.with_suffix(".png.sha1")
    if not sidecar.is_file():
        return False
    try:
        recorded = sidecar.read_text(encoding="utf-8").strip()
    except OSError:
        return False
    return recorded == compute_editorial_card_hash(html_str, transparent=transparent)


_DOM_AUDIT_JS = """() => {
  const containers = ['.floating-card', '.clipping-body', '.clean-body'];
  let overflow = false;
  for (const sel of containers) {
    const el = document.querySelector(sel);
    if (el && el.scrollHeight > el.clientHeight + 2) overflow = true;
  }
  if (document.documentElement.scrollHeight > document.documentElement.clientHeight + 2) overflow = true;
  const hlNodes = Array.from(document.querySelectorAll('mark.hl'));
  const has_highlight = hlNodes.some(el => (el.innerText || '').trim().length > 0);
  const text_len = ((document.body && document.body.innerText) || '').trim().length;

  function checkOrphan(el) {
    if (!el) return false;
    const walker = document.createTreeWalker(el, NodeFilter.SHOW_TEXT);
    const lines = new Map();
    let node;
    while ((node = walker.nextNode())) {
      const val = node.nodeValue || '';
      for (let i = 0; i < val.length; i++) {
        const ch = val[i];
        if (/\\s/.test(ch)) continue;
        const r = document.createRange();
        r.setStart(node, i);
        r.setEnd(node, i + 1);
        const rect = r.getBoundingClientRect();
        if (!rect || rect.width === 0 || rect.height === 0) continue;
        const key = Math.round(rect.top / 6);
        lines.set(key, (lines.get(key) || 0) + 1);
      }
    }
    if (lines.size < 2) return false;
    const sorted = Array.from(lines.entries()).sort((a, b) => a[0] - b[0]);
    return sorted[sorted.length - 1][1] <= 2;
  }

  const mainEl = document.querySelector('.clipping-text, .clean-lead');
  const hlOrphan = hlNodes.some(el => checkOrphan(el));
  const orphan_last_line = checkOrphan(mainEl) || hlOrphan;
  const final_font_size = mainEl ? parseFloat(getComputedStyle(mainEl).fontSize || '0') : 0;
  return { overflow, has_highlight, orphan_last_line, text_len, final_font_size };
}"""


def _render_html_2x_png(
    card_page_2x: Any,
    html_str: str,
    out_png: Path,
    *,
    transparent: bool = False,
    expect_highlight: bool = False,
) -> dict[str, Any]:
    """Render 1320x660 HTML at 2x DPI with DOM overflow/orphan auto-fit and sidecar SHA-1 + audit JSON."""
    from PIL import Image

    card_page_2x.set_content(html_str, wait_until="load")
    dom_res: dict[str, Any] = {}
    autofit_steps = 0
    try:
        dom_res = dict(card_page_2x.evaluate(_DOM_AUDIT_JS) or {})
        for step in range(4):
            if dom_res.get("overflow"):
                card_page_2x.evaluate(
                    """(step) => {
                      const el = document.querySelector('.clipping-text, .clean-lead');
                      if (el) {
                        const cur = parseFloat(getComputedStyle(el).fontSize || '24');
                        el.style.fontSize = Math.max(18, cur - 2) + 'px';
                        el.style.lineHeight = '1.58';
                      }
                      if (step >= 2) {
                        document.querySelectorAll('.ctx-line').forEach(c => { c.style.display = 'none'; });
                      }
                    }""",
                    step,
                )
                autofit_steps += 1
                dom_res = dict(card_page_2x.evaluate(_DOM_AUDIT_JS) or {})
            elif dom_res.get("orphan_last_line") and autofit_steps < 2:
                card_page_2x.evaluate(
                    """(step) => {
                      const el = document.querySelector('.clipping-text, .clean-lead');
                      if (!el) return;
                      if (step === 0) {
                        el.style.letterSpacing = '-0.2px';
                      } else {
                        const cur = parseFloat(getComputedStyle(el).fontSize || '24');
                        el.style.letterSpacing = '-0.5px';
                        el.style.fontSize = Math.max(18, cur - 1) + 'px';
                      }
                    }""",
                    step,
                )
                autofit_steps += 1
                dom_res = dict(card_page_2x.evaluate(_DOM_AUDIT_JS) or {})
            else:
                break
    except Exception:
        dom_res = {}

    dom_audit: dict[str, Any] = {
        "overflow": bool(dom_res.get("overflow", False)),
        "missing_highlight": bool(expect_highlight and not dom_res.get("has_highlight", True)),
        "orphan_last_line": bool(dom_res.get("orphan_last_line", False)),
        "empty_card": bool(dom_res.get("text_len", 10) < 4),
        "final_font_size": dom_res.get("final_font_size", 0),
        "autofit_steps": autofit_steps,
    }

    raw = card_page_2x.screenshot(type="png", omit_background=bool(transparent))
    im = Image.open(io.BytesIO(raw)).convert("RGBA" if transparent else "RGB")
    if im.size != (1320, 660):
        im = im.resize((1320, 660), Image.Resampling.LANCZOS)
    out_png.parent.mkdir(parents=True, exist_ok=True)
    im.save(out_png, format="PNG")
    out_png.with_suffix(".png.sha1").write_text(
        compute_editorial_card_hash(html_str, transparent=transparent),
        encoding="utf-8",
    )
    out_png.with_suffix(".png.audit.json").write_text(
        json.dumps(dom_audit, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    return dom_audit


def _chapter_primary_item_map(
    script: Optional[Any],
    store: ArchiveStore,
) -> dict[str, str]:
    """Return mapping chapter_id -> richest valid archive item_id within that same chapter."""
    if script is None or not getattr(script, "lines", None):
        return {}
    by_ch: dict[str, dict[str, int]] = {}
    for ln in script.lines:
        ch_id = getattr(ln, "chapter_id", "") or ""
        it_id = getattr(ln, "evidence_item_id", None)
        if not ch_id or not it_id:
            continue
        item = store.get(it_id)
        if item is None:
            continue
        body_len = len(_clean_editorial_text(item.raw_text or ""))
        prev = by_ch.setdefault(ch_id, {}).get(it_id, -1)
        if body_len > prev:
            by_ch[ch_id][it_id] = body_len
    out: dict[str, str] = {}
    for ch_id, counts in by_ch.items():
        if counts:
            out[ch_id] = max(counts.items(), key=lambda kv: kv[1])[0]
    return out


def _is_stub_wire_item(item: Optional[UnifiedItem], primary_item: Optional[UnifiedItem]) -> bool:
    """Return True when item is a truncated/stub wire summary and the same chapter has a rich main article."""
    if item is None or primary_item is None or item.item_id == primary_item.item_id:
        return False
    own_body = _clean_editorial_text(item.raw_text or "")
    main_body = _clean_editorial_text(primary_item.raw_text or "")
    if len(main_body) < 250:
        return False
    return len(own_body) < 85 or own_body.rstrip().endswith(("....", "……"))


def _card_audit_text_for_quote(
    item: Optional[UnifiedItem],
    quote: str,
    *,
    normalize_to_simplified: bool = True,
) -> str:
    """Return the cleaned consumer-side text that actually appears on a quote card."""
    if item is None:
        return _clean_editorial_text(quote)
    headline = _derive_editorial_headline(item, normalize_to_simplified=normalize_to_simplified)
    prev_c, bef, m, aft, next_c = _extract_editorial_focus_and_context(
        item.raw_text or quote,
        quote,
        headline,
        normalize_to_simplified=normalize_to_simplified,
    )
    return " ".join(x for x in (prev_c, f"{bef}{m}{aft}", next_c) if x).strip()


def _card_audit_text_for_clean(
    item: Optional[UnifiedItem],
    focus_paragraph: Optional[str],
    *,
    normalize_to_simplified: bool = True,
) -> str:
    """Return the cleaned consumer-side text (focus + filtered prev/next neighbor ctx) appearing on a clean card."""
    if item is None:
        return _clean_editorial_text(focus_paragraph or "")
    title = _derive_editorial_headline(item, normalize_to_simplified=normalize_to_simplified)
    paras = _split_article_paragraphs(_to_simplified_zh(item.raw_text or "", enabled=normalize_to_simplified), title)
    focus_raw = _to_simplified_zh(focus_paragraph or "", enabled=normalize_to_simplified).strip()
    prev_ctx = ""
    next_ctx = ""
    if focus_raw:
        lead_raw = _clean_editorial_text(focus_raw)
        p_idx: Optional[int] = None
        norm_focus = _RELAXED_STRIP_RE.sub("", focus_raw)
        for idx, p in enumerate(paras):
            if p == focus_raw or _RELAXED_STRIP_RE.sub("", p) == norm_focus:
                p_idx = idx
                break
        if p_idx is not None and len(lead_raw) < 135:
            if p_idx > 0 and _is_related_neighbor_paragraph(lead_raw, paras[p_idx - 1]):
                prev_ctx = _short_context_excerpt(paras[p_idx - 1], from_end=True, max_chars=56)
            if len(lead_raw) + len(prev_ctx) < 160 and p_idx + 1 < len(paras) and _is_related_neighbor_paragraph(lead_raw, paras[p_idx + 1]):
                next_ctx = _short_context_excerpt(paras[p_idx + 1], from_end=False, max_chars=56)
        return " ".join(x for x in (prev_ctx, lead_raw, next_ctx) if x).strip()
    lead_raw = paras[0] if paras else _clean_editorial_text(item.raw_text or "")
    if len(lead_raw) < 135 and len(paras) >= 2 and _is_related_neighbor_paragraph(lead_raw, paras[1]):
        next_ctx = _short_context_excerpt(paras[1], from_end=False, max_chars=56)
    return " ".join(x for x in (lead_raw, next_ctx) if x).strip()


def _compute_continuation_card_keys(
    script: Optional[Any],
    store: ArchiveStore,
    *,
    resolved_photo_item_ids: Optional[set[str]] = None,
    chapter_primary_map: Optional[dict[str, str]] = None,
) -> set[str]:
    """Identify text-card asset_keys that are same-article continuation cards within a chapter.

    Tracks `(chapter_id, item_id)` first appearances (rather than outlet name) so:
    - Switching to a new article inside the same chapter gives the new article a full header card;
    - A `news_photo` opener that falls back to a clean text lead card counts as that article's first card,
      preventing back-to-back full-header cards.
    """
    if script is None or not getattr(script, "lines", None):
        return set()

    prim_map = chapter_primary_map if chapter_primary_map is not None else _chapter_primary_item_map(script, store)
    group_display: dict[tuple[str, Optional[int]], str] = {}
    for ln in script.lines:
        if getattr(ln, "claim_id", None) is None and getattr(ln, "shot_type", None) != "host_center":
            continue
        gkey = (getattr(ln, "chapter_id", "") or "", getattr(ln, "tts_group", None))
        txt = (getattr(ln, "display_text", "") or "").strip()
        if txt:
            group_display[gkey] = f"{group_display.get(gkey, '')}{txt}"

    seen_items_by_chapter: dict[str, set[str]] = {}
    header_keys: set[str] = set()
    continuation_keys: set[str] = set()

    for ln in script.lines:
        st = getattr(ln, "shot_type", None) or "editorial_clipping"
        if st == "host_center" or getattr(ln, "visual_card_id", None):
            continue
        it_id = getattr(ln, "evidence_item_id", None)
        if not it_id:
            continue
        item = store.get(it_id)
        if item is None:
            continue
        ch_id = getattr(ln, "chapter_id", "") or "ep_t1"

        # If news_photo actually has a real image on disk/rendered, it is NOT a text header card
        if st == "news_photo":
            if resolved_photo_item_ids is not None and it_id in resolved_photo_item_ids:
                continue
            # Missing news_photo falls back to clean card (possibly redirecting tiny stub to same-chapter main item)
            prim_id = prim_map.get(ch_id)
            prim_item = store.get(prim_id) if prim_id else None
            eff_item = prim_item if _is_stub_wire_item(item, prim_item) else item
            assert eff_item is not None
            eff_id = eff_item.item_id
            ak = make_clean_card_key(eff_id)
        else:
            eff_id = it_id
            hq = getattr(ln, "highlight_quote", None)
            if hq and st == "editorial_clipping":
                ak = make_asset_key(it_id, hq)
            elif getattr(ln, "claim_id", None) is None:
                ak = make_clean_card_key(it_id)
            else:
                gkey = (ch_id, getattr(ln, "tts_group", None))
                query_text = (
                    group_display.get(gkey)
                    if getattr(ln, "tts_group", None) is not None
                    else (getattr(ln, "display_text", "") or "")
                ) or ""
                ck, _ = resolve_clean_card_target(item, query_text)
                ak = ck or make_clean_card_key(it_id)

        seen_items = seen_items_by_chapter.setdefault(ch_id, set())
        if eff_id not in seen_items:
            seen_items.add(eff_id)
            header_keys.add(ak)
            continuation_keys.discard(ak)
        elif ak not in header_keys:
            continuation_keys.add(ak)

    return continuation_keys


def _collect_paragraph_clean_targets(
    script: Optional[Any],
    store: ArchiveStore,
    base_items: dict[str, str],
) -> dict[str, tuple[str, Optional[str], str]]:
    """Collect deduplicated clean_* targets (base lead cards + paragraph-anchored context_clean cards)."""
    clean_targets: dict[str, tuple[str, Optional[str], str]] = {}
    for item_id, depth_lv in base_items.items():
        clean_targets[make_clean_card_key(item_id)] = (item_id, None, depth_lv)

    if script is None or not getattr(script, "lines", None):
        return clean_targets

    group_display: dict[tuple[str, Optional[int]], str] = {}
    for ln in script.lines:
        # Chapter opener lines (claim_id is None and not host_center) MUST stay anchored to the article lead card
        if getattr(ln, "claim_id", None) is None and getattr(ln, "shot_type", None) != "host_center":
            continue

        gkey = (getattr(ln, "chapter_id", "") or "", getattr(ln, "tts_group", None))
        txt = (getattr(ln, "display_text", "") or "").strip()
        if txt:
            group_display[gkey] = f"{group_display.get(gkey, '')}{txt}"

    for ln in script.lines:
        it_id = getattr(ln, "evidence_item_id", None)
        if not it_id:
            continue
        item = store.get(it_id)
        if item is None:
            continue
        depth_lv = getattr(ln, "depth_level", None) or "L1_timeline"
        base_k = make_clean_card_key(it_id)
        if base_k not in clean_targets:
            clean_targets[base_k] = (it_id, None, depth_lv)

        # Chapter opener lines (claim_id is None and not host_center) MUST stay anchored to the article lead card
        if getattr(ln, "claim_id", None) is None and getattr(ln, "shot_type", None) != "host_center":
            continue

        gkey = (getattr(ln, "chapter_id", "") or "", getattr(ln, "tts_group", None))
        query_text = (
            group_display.get(gkey)
            if getattr(ln, "tts_group", None) is not None
            else (getattr(ln, "display_text", "") or "")
        ) or ""
        if not query_text.strip():
            continue
        ck, matched_para = resolve_clean_card_target(item, query_text)
        if ck and ck not in clean_targets:
            clean_targets[ck] = (it_id, matched_para, depth_lv)

    return clean_targets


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
    card_render_mode: Optional[Literal["editorial_html", "live_web"]] = None,
    normalize_to_simplified: Optional[bool] = None,
    fetch_news_photos: Optional[bool] = None,
    _shared_card_page: Any = None,
    _shared_live_page: Any = None,
    _rendered_keys: Optional[set[str]] = None,
) -> dict[str, EvidenceCardAsset]:
    """Capture 2x-retina editorial HTML cards (default) or live-webpage evidence cards."""
    out_dir.mkdir(parents=True, exist_ok=True)
    overrides = _load_card_overrides(out_dir, card_overrides)
    snap_store = SnapshotStore(store.root_dir)
    eff_mode = _resolve_card_render_mode(
        card_render_mode,
        profile,
        prefer_live_webpage=prefer_live_webpage,
        prefer_snapshot=prefer_snapshot,
    )
    eff_simp = (
        bool(normalize_to_simplified)
        if normalize_to_simplified is not None
        else bool(getattr(profile, "normalize_card_to_simplified", True))
    )
    eff_fetch_photos = (
        bool(fetch_news_photos)
        if fetch_news_photos is not None
        else (True if eff_mode == "editorial_html" else prefer_live_webpage)
    )

    # Deduplicate (item_id, quote) pairs in script order
    targets: dict[str, tuple[str, str, str, str]] = {}
    base_item_depths: dict[str, str] = {}
    brief_item_ids: set[str] = set()
    for claim in brief.claims:
        for cit in claim.citations:
            brief_item_ids.add(cit.item_id)
            key = make_asset_key(cit.item_id, cit.quote)
            if key not in targets:
                targets[key] = (cit.item_id, cit.quote, claim.depth_level.value, claim.statement)
            if store.get(cit.item_id) is not None:
                base_item_depths.setdefault(cit.item_id, claim.depth_level.value)

    news_photo_item_ids: set[str] = set()
    scoped_script = script
    if script is not None and getattr(script, "lines", None):
        valid_cids = {brief.topic_id, f"ep_{brief.topic_id}"}
        m_suffix = re.search(r"_(t\d+)$", str(brief.topic_id or ""))
        if m_suffix:
            suf = m_suffix.group(1)
            valid_cids.update({suf, f"ep_{suf}"})
        if getattr(script, "chapters", None):
            b_title = (getattr(brief, "title", "") or "").strip()
            b_label = (getattr(brief, "short_label", "") or "").strip()
            for ch in script.chapters:
                ch_title = (getattr(ch, "title", "") or "").strip()
                ch_label = (getattr(ch, "label", "") or "").strip()
                if (b_title and ch_title and b_title == ch_title) or (b_label and ch_label and b_label == ch_label):
                    valid_cids.add(ch.chapter_id)
        scoped_lines = [
            ln
            for ln in script.lines
            if not brief_item_ids
            or (getattr(ln, "evidence_item_id", None) in brief_item_ids)
            or (getattr(ln, "chapter_id", "") in valid_cids)
        ]
        scoped_script = type(script).model_construct(lines=scoped_lines) if hasattr(type(script), "model_construct") else script
        for ln in scoped_lines:
            it_id = getattr(ln, "evidence_item_id", None)
            if not it_id or store.get(it_id) is None:
                continue
            depth_lv = getattr(ln, "depth_level", None) or "L1_timeline"
            base_item_depths.setdefault(it_id, depth_lv)
            if getattr(ln, "shot_type", None) == "news_photo":
                news_photo_item_ids.add(it_id)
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

    clean_targets = _collect_paragraph_clean_targets(scoped_script, store, base_item_depths)
    chapter_primary_map = _chapter_primary_item_map(scoped_script, store)
    pre_resolved_photos: set[str] = {
        item_id
        for item_id in base_item_depths
        if (out_dir / f"{make_photo_asset_key(item_id)}.png").is_file()
        and (out_dir / f"{make_photo_asset_key(item_id)}.png").stat().st_size > 2048
        and not force_recapture
    }
    continuation_keys = _compute_continuation_card_keys(
        scoped_script,
        store,
        resolved_photo_item_ids=pre_resolved_photos,
        chapter_primary_map=chapter_primary_map,
    )

    assets: dict[str, EvidenceCardAsset] = {}
    if not targets and not clean_targets:
        return assets

    if not use_playwright:
        resolved_photos: set[str] = set()
        if eff_fetch_photos:
            for item_id in news_photo_item_ids:
                item = store.get(item_id)
                if item is None or is_commercial_stock_photo(item.raw_text or "", item.url or ""):
                    continue
                p_key = make_photo_asset_key(item_id)
                p_png = out_dir / f"{p_key}.png"
                depth_lv = base_item_depths.get(item_id, "L1_timeline")
                if not force_recapture and p_png.is_file() and p_png.stat().st_size > 2048:
                    resolved_photos.add(item_id)
                    assets[p_key] = EvidenceCardAsset(
                        asset_key=p_key,
                        item_id=item_id,
                        source_name=item.source_name,
                        source_url=item.url,
                        depth_level=depth_lv,
                        quote="",
                        image_path=str(p_png),
                        capture_mode="live_webpage",
                    )
                    continue
                data_uri = _resolve_archive_photo_data_uri(item)
                if data_uri:
                    from PIL import Image

                    raw_b64 = data_uri.split(",", 1)[1]
                    raw_bytes = base64.b64decode(raw_b64)
                    fit_mode = _classify_photo_fit_mode(raw_bytes)
                    with Image.open(io.BytesIO(raw_bytes)) as src_im:
                        if fit_mode == "contain":
                            canvas_im = Image.new("RGB", (1320, 660), (246, 244, 239))
                            cp_im = src_im.convert("RGB")
                            cp_im.thumbnail((1264, 624), Image.Resampling.LANCZOS)
                            px = (1320 - cp_im.width) // 2
                            py = (660 - cp_im.height) // 2
                            canvas_im.paste(cp_im, (px, py))
                            canvas_im.save(p_png, format="PNG")
                        else:
                            framed = src_im.convert("RGB").resize((1320, 660), Image.Resampling.LANCZOS)
                            framed.save(p_png, format="PNG")
                    resolved_photos.add(item_id)
                    assets[p_key] = EvidenceCardAsset(
                        asset_key=p_key,
                        item_id=item_id,
                        source_name=item.source_name,
                        source_url=item.url,
                        depth_level=depth_lv,
                        quote="",
                        image_path=str(p_png),
                        capture_mode="live_webpage",
                    )
        continuation_keys = _compute_continuation_card_keys(
            scoped_script,
            store,
            resolved_photo_item_ids=resolved_photos,
            chapter_primary_map=chapter_primary_map,
        )
        for key, (item_id, quote, depth_level, statement) in targets.items():
            item = store.get(item_id)
            png_path = out_dir / f"{key}.png"
            is_cont = key in continuation_keys
            _render_highlight_card_pillow(
                item,
                quote,
                png_path,
                normalize_to_simplified=eff_simp,
                continuation=is_cont,
            )
            assets[key] = EvidenceCardAsset(
                asset_key=key,
                item_id=item_id,
                source_name=item.source_name if item else "公开信源",
                source_url=item.url if item else "",
                depth_level=depth_level,
                quote=quote,
                image_path=str(png_path),
                capture_mode="rendered_card",
                is_transparent=is_cont,
                rendered_text=_card_audit_text_for_quote(item, quote, normalize_to_simplified=eff_simp),
            )
        for ck, (item_id, matched_para, depth_level) in clean_targets.items():
            item = store.get(item_id)
            c_png = out_dir / f"{ck}.png"
            src_name = item.source_name if item else "公开信源"
            is_cont = ck in continuation_keys
            _render_clean_card_pillow(
                item,
                c_png,
                source_name=src_name,
                focus_paragraph=matched_para,
                normalize_to_simplified=eff_simp,
                continuation=is_cont,
            )
            assets[ck] = EvidenceCardAsset(
                asset_key=ck,
                item_id=item_id,
                source_name=src_name,
                source_url=item.url if item else "",
                depth_level=depth_level,
                quote=matched_para or "",
                image_path=str(c_png),
                capture_mode="rendered_card",
                is_transparent=is_cont,
                rendered_text=_card_audit_text_for_clean(item, matched_para, normalize_to_simplified=eff_simp),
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

    # Group targets by item_id so each live webpage (when enabled) is loaded ONCE across all its quotes
    order_keys = list(targets.keys())
    by_item: dict[str, list[str]] = {}
    for k in order_keys:
        by_item.setdefault(targets[k][0], []).append(k)
    for it_id in base_item_depths:
        by_item.setdefault(it_id, [])

    # Fast-path: if every required evidence card, clean card, and visual card is already cached on disk
    # AND its sidecar SHA-1 + transparency state match, skip launching Playwright/msedge completely.
    pre_target_html: dict[str, str] = {}
    pre_clean_html: dict[str, str] = {}
    need_browser = force_recapture or bool(overrides)
    if not need_browser:
        for k, (item_id, quote, depth_level, statement) in targets.items():
            p = out_dir / f"{k}.png"
            if eff_mode == "editorial_html":
                is_cont = k in continuation_keys
                item = store.get(item_id)
                card_html = build_evidence_card_html(
                    item,
                    quote,
                    depth_level,
                    claim_statement=statement,
                    normalize_to_simplified=eff_simp,
                    continuation=is_cont,
                )
                pre_target_html[k] = card_html
                if not is_editorial_card_cache_fresh(p, card_html, transparent=is_cont):
                    need_browser = True
                    break
            else:
                if not p.is_file() or p.stat().st_size <= 1024:
                    need_browser = True
                    break
    if not need_browser:
        for ck, (item_id, matched_para, _depth_level) in clean_targets.items():
            c_png = out_dir / f"{ck}.png"
            if eff_mode == "editorial_html":
                is_cont = ck in continuation_keys
                item = store.get(item_id)
                src_name = item.source_name if item else "公开信源"
                clean_html = build_clean_card_html(
                    item,
                    source_name=src_name,
                    focus_paragraph=matched_para,
                    normalize_to_simplified=eff_simp,
                    continuation=is_cont,
                )
                pre_clean_html[ck] = clean_html
                if not is_editorial_card_cache_fresh(c_png, clean_html, transparent=is_cont):
                    need_browser = True
                    break
            else:
                if not c_png.is_file() or c_png.stat().st_size <= 1024:
                    need_browser = True
                    break
    if not need_browser and eff_fetch_photos:
        for item_id in news_photo_item_ids:
            item = store.get(item_id)
            if item is None:
                continue
            url = item.url or ""
            if is_commercial_stock_photo(item.raw_text or "", url):
                continue
            if not (_is_article_screenshot_candidate(url) and not _is_bilibili_video(url)) and not getattr(item, "media_refs", None):
                continue
            p_png = out_dir / f"{make_photo_asset_key(item_id)}.png"
            if not p_png.is_file() or p_png.stat().st_size <= 2048:
                need_browser = True
                break
    if not need_browser and brief.visual_cards:
        from citeline.produce.data_cards import is_visual_card_cache_fresh, make_visual_card_asset_key

        for vspec in brief.visual_cards:
            vpng = out_dir / f"{make_visual_card_asset_key(vspec.card_id)}.png"
            if not is_visual_card_cache_fresh(vpng, vspec, profile=profile):
                need_browser = True
                break

    default_cached_mode: Literal["live_webpage", "rendered_card"] = (
        "rendered_card" if eff_mode == "editorial_html" else "live_webpage"
    )
    if not need_browser:
        for k, (item_id, quote, depth_level, _) in targets.items():
            item = store.get(item_id)
            url = item.url if item else ""
            source_name = item.source_name if item else "公开信源"
            p = out_dir / f"{k}.png"
            assets[k] = EvidenceCardAsset(
                asset_key=k,
                item_id=item_id,
                source_name=source_name,
                source_url=url,
                depth_level=depth_level,
                quote=quote,
                image_path=str(p),
                capture_mode=default_cached_mode,
                is_transparent=is_png_transparent_floating(p),
                rendered_text=_card_audit_text_for_quote(item, quote, normalize_to_simplified=eff_simp),
                dom_audit=_load_card_dom_audit(p),
            )
        for ck, (item_id, matched_para, depth_level) in clean_targets.items():
            item = store.get(item_id)
            c_png = out_dir / f"{ck}.png"
            assets[ck] = EvidenceCardAsset(
                asset_key=ck,
                item_id=item_id,
                source_name=item.source_name if item else "公开信源",
                source_url=item.url if item else "",
                depth_level=depth_level,
                quote=matched_para or "",
                image_path=str(c_png),
                capture_mode=default_cached_mode,
                is_transparent=is_png_transparent_floating(c_png),
                rendered_text=_card_audit_text_for_clean(item, matched_para, normalize_to_simplified=eff_simp),
                dom_audit=_load_card_dom_audit(c_png),
            )
        for item_id, depth_level in base_item_depths.items():
            item = store.get(item_id)
            if item is not None and is_commercial_stock_photo(item.raw_text or "", item.url or ""):
                continue
            p_key = make_photo_asset_key(item_id)
            p_png = out_dir / f"{p_key}.png"
            if p_png.is_file() and p_png.stat().st_size > 2048:
                assets[p_key] = EvidenceCardAsset(
                    asset_key=p_key,
                    item_id=item_id,
                    source_name=item.source_name if item else "公开信源",
                    source_url=item.url if item else "",
                    depth_level=depth_level,
                    quote="",
                    image_path=str(p_png),
                    capture_mode="live_webpage",
                )
        if brief.visual_cards:
            from citeline.produce.data_cards import make_visual_card_asset_key

            for vspec in brief.visual_cards:
                vkey = make_visual_card_asset_key(vspec.card_id)
                assets[vkey] = EvidenceCardAsset(
                    asset_key=vkey,
                    item_id=vspec.card_id,
                    source_name=vspec.source_attribution,
                    source_url="",
                    depth_level="L3_public_data",
                    quote=vspec.title,
                    image_path=str(out_dir / f"{vkey}.png"),
                    capture_mode="rendered_card",
                )
        return assets

    import httpx
    from playwright.sync_api import sync_playwright

    def _run_with_pages(live_page: Any, card_page: Any) -> None:
        if eff_mode == "editorial_html":
            # Resolve/extract news_photo assets FIRST so continuation_keys accurately knows which openers actually show photos vs fell back to text headers
            resolved_photos_pw: set[str] = set()
            for item_id, depth_level in base_item_depths.items():
                item = store.get(item_id)
                url = item.url if item else ""
                source_name = item.source_name if item else "公开信源"
                if item is not None and is_commercial_stock_photo(item.raw_text or "", url):
                    continue
                p_key = make_photo_asset_key(item_id)
                p_png = out_dir / f"{p_key}.png"
                if not force_recapture and p_png.is_file() and p_png.stat().st_size > 2048:
                    resolved_photos_pw.add(item_id)
                    assets[p_key] = EvidenceCardAsset(
                        asset_key=p_key,
                        item_id=item_id,
                        source_name=source_name,
                        source_url=url,
                        depth_level=depth_level,
                        quote="",
                        image_path=str(p_png),
                        capture_mode="live_webpage",
                    )
                    continue
                already_photo_done = _rendered_keys is not None and p_key in _rendered_keys
                if already_photo_done or not eff_fetch_photos or item_id not in news_photo_item_ids or item is None:
                    if p_key in assets:
                        resolved_photos_pw.add(item_id)
                    continue
                if _rendered_keys is not None:
                    _rendered_keys.add(p_key)
                pub_str = item.published_at.strftime("%Y-%m-%d") if item.published_at else ""
                data_uri = _resolve_archive_photo_data_uri(item)
                if data_uri:
                    photo_html = build_photo_card_html(data_uri, source_name, pub_str)
                    _render_html_2x_png(card_page, photo_html, p_png)
                    resolved_photos_pw.add(item_id)
                    assets[p_key] = EvidenceCardAsset(
                        asset_key=p_key,
                        item_id=item_id,
                        source_name=source_name,
                        source_url=url,
                        depth_level=depth_level,
                        quote="",
                        image_path=str(p_png),
                        capture_mode="live_webpage",
                    )
                    continue
                if _is_article_screenshot_candidate(url) and not _is_bilibili_video(url):
                    snap_uri = snap_store.resolve_snapshot_uri(item_id)
                    load_candidates = [u for u in ([snap_uri, url] if prefer_snapshot else [url, snap_uri]) if u]
                    for target_url in load_candidates:
                        try:
                            resp = None
                            try:
                                resp = live_page.goto(target_url, wait_until="load", timeout=min(timeout_ms, 9000))
                            except Exception:
                                if not (live_page.url or "").startswith(("http", "file", "mhtml")):
                                    raise
                            if resp is not None and target_url.startswith("http") and resp.status >= 400:
                                continue
                            live_page.wait_for_timeout(800)
                            photo_url = live_page.evaluate(_extract_lead_photo_url_script())
                            data_uri = _download_verified_photo_data_uri(photo_url, url, timeout=6.0)
                            if data_uri:
                                photo_html = build_photo_card_html(data_uri, source_name, pub_str)
                                _render_html_2x_png(card_page, photo_html, p_png)
                                resolved_photos_pw.add(item_id)
                                assets[p_key] = EvidenceCardAsset(
                                    asset_key=p_key,
                                    item_id=item_id,
                                    source_name=source_name,
                                    source_url=url,
                                    depth_level=depth_level,
                                    quote="",
                                    image_path=str(p_png),
                                    capture_mode="live_webpage",
                                )
                                break
                        except Exception:
                            continue

            eff_continuation_keys = _compute_continuation_card_keys(
                scoped_script,
                store,
                resolved_photo_item_ids=resolved_photos_pw,
                chapter_primary_map=chapter_primary_map,
            )

            for key, (item_id, quote, depth_level, statement) in targets.items():
                item = store.get(item_id)
                url = item.url if item else ""
                source_name = item.source_name if item else "公开信源"
                png_path = out_dir / f"{key}.png"
                is_cont = key in eff_continuation_keys
                already_done = _rendered_keys is not None and key in _rendered_keys
                card_html = pre_target_html.get(key) if is_cont == (key in continuation_keys) else None
                if card_html is None:
                    card_html = build_evidence_card_html(
                        item,
                        quote,
                        depth_level,
                        claim_statement=statement,
                        normalize_to_simplified=eff_simp,
                        continuation=is_cont,
                    )
                dom_audit: dict[str, Any] = {}
                if not already_done and (
                    force_recapture
                    or key in overrides
                    or not is_editorial_card_cache_fresh(png_path, card_html, transparent=is_cont)
                ):
                    dom_audit = _render_html_2x_png(
                        card_page,
                        card_html,
                        png_path,
                        transparent=is_cont,
                        expect_highlight=bool((quote or "").strip()),
                    )
                else:
                    dom_audit = _load_card_dom_audit(png_path)
                if _rendered_keys is not None:
                    _rendered_keys.add(key)
                assets[key] = EvidenceCardAsset(
                    asset_key=key,
                    item_id=item_id,
                    source_name=source_name,
                    source_url=url,
                    depth_level=depth_level,
                    quote=quote,
                    image_path=str(png_path),
                    capture_mode="rendered_card",
                    is_transparent=is_cont,
                    rendered_text=_card_audit_text_for_quote(item, quote, normalize_to_simplified=eff_simp),
                    dom_audit=dom_audit,
                )

            for ck, (item_id, matched_para, depth_level) in clean_targets.items():
                item = store.get(item_id)
                url = item.url if item else ""
                source_name = item.source_name if item else "公开信源"
                c_png = out_dir / f"{ck}.png"
                is_cont = ck in eff_continuation_keys
                already_done = _rendered_keys is not None and ck in _rendered_keys
                clean_html = pre_clean_html.get(ck) if is_cont == (ck in continuation_keys) else None
                if clean_html is None:
                    clean_html = build_clean_card_html(
                        item,
                        source_name=source_name,
                        focus_paragraph=matched_para,
                        normalize_to_simplified=eff_simp,
                        continuation=is_cont,
                    )
                c_dom_audit: dict[str, Any] = {}
                if not already_done and (
                    force_recapture
                    or not is_editorial_card_cache_fresh(c_png, clean_html, transparent=is_cont)
                ):
                    c_dom_audit = _render_html_2x_png(card_page, clean_html, c_png, transparent=is_cont)
                else:
                    c_dom_audit = _load_card_dom_audit(c_png)
                if _rendered_keys is not None:
                    _rendered_keys.add(ck)
                assets[ck] = EvidenceCardAsset(
                    asset_key=ck,
                    item_id=item_id,
                    source_name=source_name,
                    source_url=url,
                    depth_level=depth_level,
                    quote=matched_para or "",
                    image_path=str(c_png),
                    capture_mode="rendered_card",
                    is_transparent=is_cont,
                    rendered_text=_card_audit_text_for_clean(item, matched_para, normalize_to_simplified=eff_simp),
                    dom_audit=c_dom_audit,
                )

            if brief.visual_cards:
                from citeline.produce.data_cards import (
                    is_visual_card_cache_fresh,
                    make_visual_card_asset_key,
                    render_data_card_png,
                )

                for vspec in brief.visual_cards:
                    vkey = make_visual_card_asset_key(vspec.card_id)
                    vpng = out_dir / f"{vkey}.png"
                    if force_recapture or not is_visual_card_cache_fresh(vpng, vspec, profile=profile):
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
            return

        # Legacy live_web path (kept intact when card_render_mode == "live_web")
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
                        normalize_to_simplified=eff_simp,
                    )
                    _render_html_2x_png(card_page, card_html, png_path)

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
                else base_item_depths.get(item_id, "L1_timeline")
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
                    clean_html = build_clean_card_html(
                        item,
                        source_name=source_name,
                        normalize_to_simplified=eff_simp,
                    )
                    _render_html_2x_png(card_page, clean_html, c_png)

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
                                _render_html_2x_png(card_page, photo_html, p_png)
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
            from citeline.produce.data_cards import (
                is_visual_card_cache_fresh,
                make_visual_card_asset_key,
                render_data_card_png,
            )

            for vspec in brief.visual_cards:
                vkey = make_visual_card_asset_key(vspec.card_id)
                vpng = out_dir / f"{vkey}.png"
                if force_recapture or not is_visual_card_cache_fresh(vpng, vspec, profile=profile):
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

    if _shared_card_page is not None and _shared_live_page is not None:
        _run_with_pages(_shared_live_page, _shared_card_page)
    else:
        with sync_playwright() as pw:
            browser = pw.chromium.launch(channel="msedge", headless=True)
            # 2x retina scale factor for tack-sharp editorial typography on mobile & 1080p
            live_ctx = browser.new_context(viewport={"width": 1280, "height": 900}, device_scale_factor=2)
            live_page = live_ctx.new_page()
            card_ctx = browser.new_context(viewport={"width": 1320, "height": 660}, device_scale_factor=2)
            card_page = card_ctx.new_page()
            _run_with_pages(live_page, card_page)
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
    card_render_mode: Optional[Literal["editorial_html", "live_web"]] = None,
    normalize_to_simplified: Optional[bool] = None,
    fetch_news_photos: Optional[bool] = None,
) -> dict[str, EvidenceCardAsset]:
    """Capture and merge deduplicated evidence cards across all topics in an episode (sharing 1 browser)."""
    merged: dict[str, EvidenceCardAsset] = {}
    if not briefs_and_stores:
        return merged

    if not use_playwright:
        for brief, store in briefs_and_stores:
            merged.update(
                capture_evidence_cards(
                    brief,
                    store,
                    out_dir,
                    prefer_live_webpage=prefer_live_webpage,
                    prefer_snapshot=prefer_snapshot,
                    use_playwright=False,
                    timeout_ms=timeout_ms,
                    force_recapture=force_recapture,
                    card_overrides=card_overrides,
                    profile=profile,
                    script=script,
                    card_render_mode=card_render_mode,
                    normalize_to_simplified=normalize_to_simplified,
                    fetch_news_photos=fetch_news_photos,
                )
            )
        return merged

    from playwright.sync_api import sync_playwright

    with sync_playwright() as pw:
        browser = pw.chromium.launch(channel="msedge", headless=True)
        live_ctx = browser.new_context(viewport={"width": 1280, "height": 900}, device_scale_factor=2)
        live_page = live_ctx.new_page()
        card_ctx = browser.new_context(viewport={"width": 1320, "height": 660}, device_scale_factor=2)
        card_page = card_ctx.new_page()
        rendered_keys: set[str] = set()
        for brief, store in briefs_and_stores:
            sub = capture_evidence_cards(
                brief,
                store,
                out_dir,
                prefer_live_webpage=prefer_live_webpage,
                prefer_snapshot=prefer_snapshot,
                use_playwright=True,
                timeout_ms=timeout_ms,
                force_recapture=force_recapture,
                card_overrides=card_overrides,
                profile=profile,
                script=script,
                card_render_mode=card_render_mode,
                normalize_to_simplified=normalize_to_simplified,
                fetch_news_photos=fetch_news_photos,
                _shared_card_page=card_page,
                _shared_live_page=live_page,
                _rendered_keys=rendered_keys,
            )
            merged.update(sub)
        browser.close()
    return merged
