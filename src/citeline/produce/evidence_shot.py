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
    motion_clip_path: Optional[str] = None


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
    r"(?:[\u4e00-\u9fff]{0,8}(?:记者|编辑|责编|责任编辑|实习生|特约记者|通讯员|视频来源))[\u4e00-\u9fff·]{2,5}(?:\s*(?:记者|编辑|责编|责任编辑|实习生|特约记者|通讯员|视频来源)[\u4e00-\u9fff·]{2,5})+\s*|"
    r"【(?:财新网|新华社|央视新闻|澎湃新闻|联合早报|凤凰网)】)"
)
_WIRE_PREFIX_RE = re.compile(r"^\s*\d{1,2}:\d{2}\s*【[^】]{4,64}】\s*")
_TRAILING_END_MARKER_RE = re.compile(
    r"(?:(?<=[。！？.!?”’」』\n])|^)\s*[（(【]\s*完\s*[）)】]\s*(?=$|\n)|[（(【]\s*完\s*[）)】]\s*$",
    re.MULTILINE,
)
_DANGLING_SECTION_TAIL_RE = re.compile(
    r"(?<=[。！？；”’」』])\s*(?:"
    r"[（(][一二三四五六七八九十\d]+[）)][^。！？，；]{0,12}[。]?"
    r"|(?:[一二三四五六七八九十]+是|[（(][一二三四五六七八九十\d]+[）)]|第[一二三四五六七八九十\d]+[、，,：:\s]?|[一二三四五六七八九十]+[、：:]|\d+[.、])[^。！？]{0,16}(?:……|\.{3,})"
    r")\s*$"
)
_STANDALONE_DANGLING_LEADIN_RE = re.compile(
    r"^\s*(?:[一二三四五六七八九十]+是|[（(][一二三四五六七八九十\d]+[）)]|第[一二三四五六七八九十\d]+[、，,：:\s]?|[一二三四五六七八九十]+[、：:]|\d+[.、])"
    r"[^。！？]{0,10}(?:……|\.{3,})\s*$"
)
_TITLE_KNOWN_MEDIA_SUFFIX_RE = re.compile(
    r"\s*(?:——|—|–|-|_|\||｜)\s*"
    r"(?:中新网|中国新闻网|新华网|新华社|人民网|人民日报|央视网|央视新闻|中国政府网|光明网|央广网|"
    r"中国日报|中国青年报|中青报|中新经纬|新京报|澎湃新闻|澎湃|界面新闻|界面|第一财经|一财|"
    r"财新网|财新|联合早报|南方都市报|南都|南方周末|每日经济新闻|每经网|证券时报|证券日报|"
    r"经济观察报|经济观察网|21世纪经济报道|红星新闻|极目新闻|上游新闻|封面新闻|九派新闻|"
    r"观察者网|虎嗅|36氪|钛媒体|新浪新闻|新浪财经|腾讯新闻|网易新闻|搜狐新闻|凤凰网|凤凰新闻|"
    r"财联社|华尔街见闻|北京日报|解放日报|上观新闻|潮新闻|川观新闻|大河报|扬子晚报|现代快报|"
    r"都市快报|南方日报|羊城晚报)"
    r"(?:\s*[·•\-_/|｜]\s*(?:快讯|要闻|深度|财经|国内|国际|社会|时政|法治|科技|评论|频道|官网|客户端|澎湃号|新闻中心|[\u4e00-\u9fff]{1,6}))*\s*$"
)
_TITLE_GENERIC_MEDIA_SUFFIX_RE = re.compile(
    r"\s*(?:——|—|–|-|_|\||｜)\s*"
    r"[\u4e00-\u9fff]{2,8}(?:新闻|日报|晚报|早报|时报|商报|都市报|周刊|财经|客户端|官网)"
    r"(?:\s*[·•\-_/|｜]\s*(?:快讯|要闻|深度|频道|官网|客户端|[\u4e00-\u9fff]{1,6}))*\s*$"
)
_TABLE_NUMERIC_TOKEN_RE = re.compile(r"^[+-]?\d+(?:,\d{3})*(?:\.\d+)?%?$")
_TABLE_HEADER_HINT_RE = re.compile(
    r"(?:(?:分类|指标|项目|行业|地区|产品)名称|"
    r"(?:增加值|生产总值|总额|总值|收入|产量|构成|比重|占比|同比|环比|增速|增长)\s*[（(][^）)]{1,8}[）)]|"
    r"绝对量|单位\s*[：:])"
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


def _install_public_route_guard(page: Any) -> None:
    """Register Playwright route guard rejecting non-http(s) and non-public targets.

    Allows ``data:`` and ``about:blank`` so offline ``set_content`` rendering is unaffected.
    """
    from citeline.shared.url_safety import UnsafeURLError, validate_public_http_url

    def _guard(route: Any) -> None:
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


def _extract_lead_photo_url_script() -> str:
    """JS helper that picks the best clean editorial lead photo STRICTLY inside the article body (never sidebars/related feeds)."""
    return """() => {
      const badRe = /(logo|icon|avatar|qrcode|qr_|banner|advert|ad_|loading|placeholder|emoji|watermark|share|btn|sprite|vcg|getty|shutterstock|alamy|icphoto|wechat|weixin|author|writer|reporter|columnist|editor|headshot|portrait|default_share|og_image|site_logo)/i;
      const stockRe = /(视觉中国|vcg|东方ic|ic\\s*photo|getty|cfp|图虫创意|全景视觉|shutterstock|alamy)/i;
      const bodySel = 'article, main, .article, .article-content, .article-main, .article-body, .article-img, .left_zw, .content_main, #artibody, .news_txt, .rich_media_content, .TRS_Editor, .pages_content, .m-txt, #multi-text, .detail-content';
      const skipAncestorSel = 'aside, footer, nav, header, .sidebar, .recommend, .related, .hot, .right, .right_ph, .news_list, .channel_list, .author, .writer, .reporter, .columnist, [class*="recommend"], [class*="related"], [class*="sidebar"], [class*="author"], [class*="avatar"]';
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
    """Validate real photo dimensions/aspect ratio and reject white-bg Logos/banners via Pillow."""
    if not raw_bytes or len(raw_bytes) < 8000:
        return None
    try:
        from PIL import Image
        import numpy as np

        with Image.open(io.BytesIO(raw_bytes)) as im:
            w, h = im.size
            if w < 480 or h < 260:
                return None
            ratio = w / max(1, h)
            if ratio < 0.75 or ratio > 2.8:
                return None
            rgb = im.convert("RGB")
            if rgb.width > 480:
                scale = 480.0 / rgb.width
                rgb = rgb.resize((480, max(1, int(rgb.height * scale))), Image.Resampling.BILINEAR)
            arr = np.asarray(rgb, dtype=np.float32)
            lum = 0.299 * arr[:, :, 0] + 0.587 * arr[:, :, 1] + 0.114 * arr[:, :, 2]
            hist, _ = np.histogram(lum, bins=32, range=(0, 256))
            probs = hist[hist > 0].astype(np.float64) / float(lum.size)
            entropy = float(-np.sum(probs * np.log2(probs)))
            near_white_ratio = float(
                np.mean((arr[:, :, 0] >= 242) & (arr[:, :, 1] >= 242) & (arr[:, :, 2] >= 242))
            )
            if near_white_ratio >= 0.72 and entropy < 3.0:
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


def _save_clean_photo_from_data_uri(data_uri: str, out_path: Path) -> bool:
    """Persist the caption-free raw photo decoded from a data URI as a standard PNG for cover backgrounds."""
    if not data_uri or not data_uri.startswith("data:") or "," not in data_uri:
        return False
    try:
        from PIL import Image

        _, b64_payload = data_uri.split(",", 1)
        raw = base64.b64decode(b64_payload)
        if len(raw) < 512:
            return False
        out_path.parent.mkdir(parents=True, exist_ok=True)
        try:
            with Image.open(io.BytesIO(raw)) as im:
                im.convert("RGB").save(out_path, format="PNG")
        except Exception:
            out_path.write_bytes(raw)
        return True
    except Exception:
        return False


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


_NUMERIC_UNIT_RE = re.compile(
    r"(?<![&#\d.])\d+(?:,\d{3})*(?:\.\d+)?(?:"
    r"个百分点|个基点|万亿元|千亿元|百亿元|十亿元|"
    r"亿千瓦时|万千瓦时|千瓦时|平方公里|平方米|立方米|"
    r"亿美元|万美元|亿欧元|万欧元|亿港元|万港元|亿人次|万人次|亿用户|万用户|"
    r"亿元|万元|亿个|万个|亿人|万人|亿吨|万吨|亿桶|万桶|亿件|万件|亿台|万台|亿辆|万辆|亿股|万股|亿米|万米|亿度|万度|"
    r"个工作日|个季度|个小时|个月|"
    r"百分比|百分点|基点|人民币|美元|欧元|港元|日元|英镑|"
    r"公里|千米|毫米|厘米|分钟|小时|秒钟|周年|"
    r"%|％|元|亿|万|倍|年|月|日|天|周|时|分|秒|人|个|家|项|条|次|名|岁|件|台|辆|股|吨|桶|米|度|例|起|座|户|套|笔|单|位|款|种|类|成|折"
    r")"
)


def _protect_numeric_units_html(escaped_text: str) -> str:
    """Wrap numeric+unit tokens in nowrap spans so headlines never split e.g. '50' / '个基点'."""
    if not escaped_text:
        return escaped_text
    return _NUMERIC_UNIT_RE.sub(r'<span class="nowrap">\g<0></span>', escaped_text)


def build_chapter_title_card_html(
    label: str,
    title: str,
    chapter_num: int,
    total_chapters: int,
    palette: Optional[dict[str, str]] = None,
) -> str:
    """Build a crisp minimal editorial-paper chapter transition card (1320x660) when no real news_photo exists."""
    pal = palette or {}
    accent = str(pal.get("accent_color") or "#e68a3e").strip()
    primary = str(pal.get("chapter_active_bg") or "#393c70").strip()

    safe_total = max(1, int(total_chapters))
    safe_num = max(1, min(safe_total, int(chapter_num)))
    idx_text = f"{safe_num:02d} / {safe_total:02d}"

    clean_label = (label or "").strip() or f"第 {safe_num} 章"
    clean_title = (title or "").strip() or clean_label

    if len(clean_title) <= 18:
        title_px = 58
    elif len(clean_title) <= 28:
        title_px = 48
    elif len(clean_title) <= 42:
        title_px = 40
    else:
        title_px = 34

    segments_html = "".join(
        f'<span class="ch-seg{" active" if i == safe_num else ""}"></span>'
        for i in range(1, safe_total + 1)
    )
    pill_html = (
        f'<span class="chapter-index-pill">'
        f'<span class="idx-num">{html.escape(idx_text)}</span>'
        f'<span class="idx-sep">·</span>'
        f'<span>{html.escape(clean_label)}</span>'
        f"</span>"
    )
    title_html = _protect_numeric_units_html(html.escape(clean_title))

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
  .chapter-card {{
    position: relative;
    width: 100%;
    height: 100%;
    border-radius: 4px;
    border: 1px solid #e6e2dc;
    background-color: #fcfbf8;
    display: flex;
    flex-direction: column;
    justify-content: space-between;
    padding: 58px 76px 48px;
    overflow: hidden;
  }}
  .chapter-card::before {{
    content: "";
    position: absolute;
    left: 0;
    top: 0;
    bottom: 0;
    width: 10px;
    background: {html.escape(primary)};
  }}
  .eyebrow {{
    display: flex;
    align-items: center;
    justify-content: flex-start;
  }}
  .chapter-index-pill {{
    display: inline-flex;
    align-items: center;
    gap: 10px;
    background: {html.escape(primary)};
    color: #fffdf9;
    font-size: 20px;
    font-weight: 700;
    letter-spacing: 1px;
    padding: 7px 16px;
    border-radius: 4px;
    line-height: 1.1;
  }}
  .chapter-index-pill .idx-num {{
    font-family: Consolas, "SFMono-Regular", Menlo, monospace;
    font-weight: 800;
    letter-spacing: 1.5px;
  }}
  .chapter-index-pill .idx-sep {{
    opacity: 0.65;
  }}
  .nowrap {{
    white-space: nowrap;
  }}
  .main {{
    display: flex;
    flex-direction: column;
    gap: 24px;
    padding: 12px 0;
  }}
  .chapter-title {{
    font-size: {title_px}px;
    font-weight: 800;
    line-height: 1.28;
    color: #18181b;
    letter-spacing: 0.5px;
    max-width: 1080px;
    word-break: break-word;
  }}
  .accent-rule {{
    width: 108px;
    height: 6px;
    background: {html.escape(accent)};
    border-radius: 1px;
  }}
  .footer {{
    display: flex;
    align-items: center;
    gap: 10px;
  }}
  .ch-seg {{
    flex: 1;
    height: 5px;
    background: rgba(24, 24, 27, 0.14);
    border-radius: 2px;
  }}
  .ch-seg.active {{
    background: {html.escape(primary)};
  }}
</style>
</head>
<body>
  <div class="chapter-card">
    <div class="eyebrow">
      {pill_html}
    </div>
    <div class="main">
      <h1 class="chapter-title">{title_html}</h1>
      <div class="accent-rule"></div>
    </div>
    <div class="footer">
      {segments_html}
    </div>
  </div>
</body>
</html>"""


def build_photo_card_html(
    img_data_uri: str,
    source_name: str,
    pub_time: str = "",
    *,
    fit_mode: Optional[Literal["contain", "cover"]] = None,
    headline: str = "",
    topic_label: str = "",
    chapter_index: int = 0,
    chapter_total: int = 0,
    accent_color: str = "#393c70",
) -> str:
    """Build a crisp 1320x660 framed news photo card (contain mat for notices/docs, cover for photos).

    When `headline` is provided, overlays a broadcast lower-third graphic slug bar
    anchored by a left brand accent bar matching the warm-white chapter title card.
    When `chapter_index` and `chapter_total` are positive, renders a fixed top-left
    Chapter Index Pill (`01 / 08 · 话题标签`) and keeps source credit separated in
    a subtle top-right corner pill.
    """
    clean_source = clean_media_source_name(source_name)
    meta_text = f"图源：{html.escape(clean_source)}" + (f" · {html.escape(pub_time)}" if pub_time else "")
    clean_headline = (headline or "").strip()
    clean_label = (topic_label or "").strip()
    safe_accent = html.escape(str(accent_color or "#393c70").strip() or "#393c70")
    has_chapter_opener = int(chapter_index or 0) > 0 and int(chapter_total or 0) > 0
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

    overlay_parts: list[str] = []
    if has_chapter_opener:
        safe_total = max(1, int(chapter_total))
        safe_num = max(1, min(safe_total, int(chapter_index)))
        idx_text = f"{safe_num:02d} / {safe_total:02d}"
        pill_inner = f'<span class="idx-num">{html.escape(idx_text)}</span>'
        if clean_label:
            pill_inner += f'<span class="idx-sep">·</span><span>{html.escape(clean_label)}</span>'
        overlay_parts.append(f'<div class="chapter-index-pill">{pill_inner}</div>')

    if clean_headline or has_chapter_opener:
        overlay_parts.append(f'<div class="photo-credit-top">{meta_text}</div>')

    if clean_headline:
        eyebrow_html = ""
        if not has_chapter_opener and clean_label:
            eyebrow_html = f'<div class="photo-eyebrow"><span class="photo-tag">{html.escape(clean_label)}</span></div>'
        headline_html = _protect_numeric_units_html(html.escape(clean_headline))
        overlay_parts.append(
            '<div class="photo-caption-bar">'
            f"{eyebrow_html}"
            f'<div class="photo-headline">{headline_html}</div>'
            "</div>"
        )
    elif not has_chapter_opener:
        overlay_parts.append(f'<div class="photo-credit">{meta_text}</div>')

    overlay_html = "\n    ".join(overlay_parts)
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
  .chapter-index-pill {{
    position: absolute;
    top: 18px;
    left: 18px;
    z-index: 3;
    display: inline-flex;
    align-items: center;
    gap: 10px;
    background: {safe_accent};
    color: #fffdf9;
    font-size: 20px;
    font-weight: 700;
    letter-spacing: 1px;
    padding: 7px 16px;
    border-radius: 4px;
    line-height: 1.1;
    box-shadow: 0 4px 12px rgba(15, 23, 42, 0.28);
  }}
  .chapter-index-pill .idx-num {{
    font-family: Consolas, "SFMono-Regular", Menlo, monospace;
    font-weight: 800;
    letter-spacing: 1.5px;
  }}
  .chapter-index-pill .idx-sep {{
    opacity: 0.65;
  }}
  .photo-credit-top {{
    position: absolute;
    top: 18px;
    right: 18px;
    z-index: 3;
    background: rgba(17, 24, 39, 0.68);
    color: #f8fafc;
    font-size: 16px;
    font-weight: 500;
    padding: 6px 12px;
    border-radius: 4px;
    letter-spacing: 0.3px;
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
  .photo-caption-bar {{
    position: absolute;
    left: 0;
    right: 0;
    bottom: 0;
    border-left: 6px solid {safe_accent};
    padding: 64px 30px 22px 26px;
    background: linear-gradient(
      to top,
      rgba(12, 16, 26, 0.90) 0%,
      rgba(12, 16, 26, 0.66) 52%,
      rgba(12, 16, 26, 0.0) 100%
    );
    display: flex;
    flex-direction: column;
    gap: 8px;
  }}
  .photo-eyebrow {{
    display: flex;
    align-items: center;
    gap: 10px;
    font-size: 18px;
    color: rgba(241, 245, 249, 0.92);
    letter-spacing: 0.4px;
    text-shadow: 0 1px 4px rgba(0, 0, 0, 0.55);
  }}
  .photo-tag {{
    display: inline-block;
    background: {safe_accent};
    color: #ffffff;
    font-size: 16px;
    font-weight: 700;
    padding: 2px 10px;
    border-radius: 4px;
    letter-spacing: 0.5px;
  }}
  .photo-headline {{
    font-size: 32px;
    font-weight: 700;
    line-height: 1.3;
    color: #ffffff;
    text-shadow: 0 2px 8px rgba(0, 0, 0, 0.65);
    display: -webkit-box;
    -webkit-line-clamp: 2;
    -webkit-box-orient: vertical;
    overflow: hidden;
  }}
  .nowrap {{
    white-space: nowrap;
  }}
</style>
</head>
<body>
  <div class="photo-wrap">
    <img src="{img_data_uri}" alt="news photo" />
    {overlay_html}
  </div>
</body>
</html>"""


_ZHCONV_FUNC = None
_ZHCONV_CHECKED = False

_PHOTO_CREDIT_RE = re.compile(
    r"(?:圖像來源|图像来源|图片来源|图源)\s*[，,：:]?\s*(?:Getty\s*Images|Reuters|AP|AFP|VCG|视觉中国|[^\s，。！？；：\n]{1,16})"
)

_EDITORIAL_CLUTTER_RE = re.compile(
    r"(?:A\+|A-|大字体|小字体|默认字体|字号\s*[：:])"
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


def _strip_dangling_section_leadin(text: str) -> str:
    """Remove dangling next-section lead-ins at truncation boundaries (e.g. '...标准。二是关于……')."""
    s = (text or "").strip()
    if not s:
        return ""
    if _STANDALONE_DANGLING_LEADIN_RE.match(s):
        return ""
    cleaned = _DANGLING_SECTION_TAIL_RE.sub("", s).strip()
    return cleaned if cleaned else s


_ROUNDUP_HEADLINE_MARKER_RE = re.compile(r"T早报|早报|晚报|盘前必读")
_ROUNDUP_HEADLINE_PREFIX_RE = re.compile(
    r"^\s*[\u4e00-\u9fffA-Za-z0-9]{0,8}(?:T早报|早报|晚报|盘前必读)\s*[｜|：:·•—–-]\s*"
)


def _clean_editorial_headline(raw_title: str, *, clean_source: str = "") -> str:
    """Strip leading Markdown/Weibo `# ` prefixes, roundup tail items, and trailing media suffixes."""
    s = re.sub(r"\s+", " ", raw_title or "").strip()
    if not s:
        return ""
    # Strip leading Markdown heading markers (`# `, `## `, `### `) or unclosed single `#` prefix
    s = re.sub(r"^\s*#{1,6}\s+", "", s).strip()
    if s.startswith("#") and "#" not in s[1:]:
        s = s.lstrip("#").strip()

    if _ROUNDUP_HEADLINE_MARKER_RE.search(s) and "；" in s:
        trimmed = _ROUNDUP_HEADLINE_PREFIX_RE.sub("", s).strip()
        first_part = trimmed.split("；", 1)[0].strip()
        if len(first_part) >= 6:
            s = first_part

    src_clean = (clean_source or "").strip()
    for _ in range(3):
        prev = s
        if src_clean and len(src_clean) >= 2:
            src_re = re.compile(
                r"\s*(?:——|—|–|-|_|\||｜)\s*"
                + re.escape(src_clean)
                + r"(?:\s*[·•\-_/|｜]\s*(?:快讯|要闻|深度|财经|国内|国际|社会|时政|法治|科技|评论|频道|官网|客户端|澎湃号|新闻中心|[\u4e00-\u9fff]{1,6}))*\s*$"
            )
            cand = src_re.sub("", s).strip()
            if cand != s and len(cand) >= 6:
                s = cand
        cand = _TITLE_KNOWN_MEDIA_SUFFIX_RE.sub("", s).strip()
        if cand != s and len(cand) >= 6:
            s = cand
        cand = _TITLE_GENERIC_MEDIA_SUFFIX_RE.sub("", s).strip()
        if cand != s and len(cand) >= 8:
            s = cand
        if s == prev:
            break
    return s


_MULTI_COL_NUM_RUN_RE = re.compile(
    r"(?:[+-]?\d+(?:,\d{3})*(?:\.\d+)?%?\s+){2,}[+-]?\d+(?:,\d{3})*(?:\.\d+)?%?"
)
_TIMESTAMP_ONLY_BOILERPLATE_RE = re.compile(
    r"^\s*(?:发布时间|更新时间|日期|时间|来源)?\s*[：:]?\s*"
    r"(?:\d{4}[-/年.]\d{1,2}[-/月.]\d{1,2}日?)?\s*"
    r"(?:\d{1,2}:\d{2}(?::\d{2})?)?\s*"
    r"(?:星期[一二三四五六日天]|周[一二三四五六日天]|北京时间|UTC[+-]?\d*)?\s*$"
)
_BARE_DOMAIN_RE = re.compile(
    r"^(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+(?:cn|com|net|org|gov|edu|io|co|uk|us|jp|hk|sg|info|biz|tv|news|media|ai|app)(?:\.(?:cn|uk|hk|jp|sg|au))?$",
    flags=re.IGNORECASE,
)


def _is_bare_domain_name(name: str) -> bool:
    """Return True when a masthead/source_name looks like a raw hostname (e.g. 'm.cls.cn')."""
    s = (name or "").strip().lower()
    if not s or " " in s or any("\u4e00" <= ch <= "\u9fff" for ch in s):
        return False
    return bool(_BARE_DOMAIN_RE.match(s))


def _is_timestamp_only_boilerplate(text: str) -> bool:
    """Return True when a paragraph/card body contains only a date/time/weekday stamp."""
    s = (text or "").strip()
    if not s:
        return False
    if len(s) <= 48 and _TIMESTAMP_ONLY_BOILERPLATE_RE.match(s):
        return True
    # Also catch very short date+time+weekday crumbs with zero substantive text
    if len(s) <= 40:
        stripped = re.sub(
            r"\d{4}[-/年.]\d{1,2}[-/月.]\d{1,2}日?|\d{1,2}:\d{2}(?::\d{2})?|星期[一二三四五六日天]|周[一二三四五六日天]|[\s·|｜\-—,:：/()（）]+",
            "",
            s,
        )
        if not stripped:
            return True
    return False


def _is_flattened_table_wall(text: str) -> bool:
    """Return True when a paragraph is a flattened raw statistics table dump rather than readable prose."""
    s = (text or "").strip()
    if len(s) < 20:
        return False
    tokens = s.split()
    num_tokens = sum(1 for tok in tokens if _TABLE_NUMERIC_TOKEN_RE.match(tok))
    sent_ends = sum(s.count(ch) for ch in "。！？")
    # Case 0: single-line headerless multi-column stat row (e.g. "体育用品及相关产品销售、出租与贸易代理 6122 14.6 3660 20.9")
    if (
        len(tokens) >= 4
        and num_tokens >= 3
        and (num_tokens / len(tokens)) >= 0.50
        and sent_ends == 0
        and "，" not in s
    ):
        return True
    if len(s) < 35 or len(tokens) < 6 or num_tokens < 3:
        return False
    commas = s.count("，") + s.count("、") + s.count("；")
    header_hits = len(_TABLE_HEADER_HINT_RE.findall(s))

    # Case 1: explicit statistical table header columns + numeric cells without normal prose sentences
    if header_hits >= 2 and num_tokens >= 3 and sent_ends <= 1:
        return True
    # Case 2: space-delimited multi-column numeric dump with minimal prose punctuation
    if len(tokens) >= 8 and num_tokens >= 4 and (num_tokens / len(tokens)) >= 0.25 and sent_ends <= 1 and commas <= 2:
        return True
    # Case 3: very dense multi-row numeric table wall even with minor trailing notes
    if len(tokens) >= 14 and num_tokens >= 8 and (commas + sent_ends) <= len(tokens) * 0.15:
        return True
    # Case 4: headerless multi-column numeric cell runs (e.g. NBS table tail appended after 1 prose sentence)
    if num_tokens >= 6 and len(_MULTI_COL_NUM_RUN_RE.findall(s)) >= 2:
        return True
    return False


_MD_LINKED_IMAGE_RE = re.compile(r"\[!\[[^\]]*\]\([^)]*\)\]\([^)]*\)")
_MD_IMAGE_RE = re.compile(r"!\[[^\]]*\]\([^)]*\)")
_MD_EMPTY_LINK_RE = re.compile(r"\[\s*\]\([^)]*\)")
_MD_JS_LINK_RE = re.compile(r"\[[^\]]*\]\(javascript:[^)]*\)")
_MD_HTTP_LINK_RE = re.compile(r"\[([^\]]+)\]\(https?://[^)]*\)")
_MD_NAV_LIST_LINE_RE = re.compile(r"^\s*(?:[*+-]\s+)?(?:\[[^\]]{1,20}\]\([^)]*\)\s*){2,}$")
_MD_SINGLE_NAV_LINE_RE = re.compile(r"^\s*[*+-]\s+\[[^\]]{1,20}\]\([^)]*\)\s*$")
_MD_PIPE_NAV_LINE_RE = re.compile(r"^\s*(?:[*+-]\s+)?(?:各地)?(?:[^\s|｜]{1,10}\s*[_]*[|｜][_]*\s*)+[^\s|｜]{1,10}\s*[_]*$")
_MD_BOLD_NAV_LINE_RE = re.compile(r"^\s*\*\*[^*。！？，；：]{2,20}\*\*\s*$")
_MD_BREADCRUMB_LINE_RE = re.compile(
    r"^\s*(?:当前位置\s*[：:]\s*)?首页\s*(?:→|->|>|&gt;|»)\s*[\u4e00-\u9fffA-Za-z0-9\s→>&gt;»\-]{1,36}\s*$"
)
_MD_DATELINE_META_RE = re.compile(
    r"^\s*\d{4}[-年]\d{1,2}[-月]\d{1,2}日?\s+\d{1,2}:\d{2}(?::\d{2})?\s*来源[：:].*$"
)
_MD_RULE_OR_HDR_NOISE_RE = re.compile(r"^\s*(?:\*\s*\*\s*\*|-{3,}|#{1,6}\s*(?:[\u4e00-\u9fffA-Za-z0-9]{1,8}(?:微信|视频号|抖音号?|客户端|微博)))\s*$")


def _strip_scraped_markdown_noise(text: str) -> str:
    """Strip scraped raw Markdown images, empty anchor links, and header nav clutter while keeping body text."""
    s = text or ""
    s = _MD_LINKED_IMAGE_RE.sub("", s)
    s = _MD_IMAGE_RE.sub("", s)
    s = _MD_EMPTY_LINK_RE.sub("", s)
    s = _MD_JS_LINK_RE.sub("", s)
    cleaned_lines: list[str] = []
    for ln in s.splitlines():
        if _MD_RULE_OR_HDR_NOISE_RE.match(ln):
            continue
        if _MD_NAV_LIST_LINE_RE.match(ln) or _MD_SINGLE_NAV_LINE_RE.match(ln):
            continue
        ln = _MD_HTTP_LINK_RE.sub(r"\1", ln)
        if _MD_PIPE_NAV_LINE_RE.match(ln) or _MD_BOLD_NAV_LINE_RE.match(ln) or _MD_BREADCRUMB_LINE_RE.match(ln) or _MD_DATELINE_META_RE.match(ln):
            continue
        ln = re.sub(r"^\s*#{1,6}\s+", "", ln)
        cleaned_lines.append(ln)
    return "\n".join(cleaned_lines)


def _clean_editorial_text(text: str) -> str:
    """Remove scraped webpage UI clutter, raw Markdown artifacts, duplicate leads, bylines, stock credits, wire prefixes, and stray CJK spaces."""
    s = _strip_scraped_markdown_noise(text or "")
    s = _PHOTO_CREDIT_RE.sub("", s)
    s = _clean_caption_noise(s)
    s = _EDITORIAL_CLUTTER_RE.sub("", s)
    s = _WIRE_PREFIX_RE.sub("", s)
    s = _TRAILING_END_MARKER_RE.sub("", s.rstrip())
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
    s = _TRAILING_END_MARKER_RE.sub("", s.rstrip())
    return _strip_dangling_section_leadin(s.strip())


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
    clean_title = re.sub(r"^\s*#{1,6}\s+", "", (title or "").strip())
    norm_title = _RELAXED_STRIP_RE.sub("", clean_title)
    raw_lines = [ln.strip() for ln in re.split(r"[\r\n]+", cleaned) if ln.strip()]
    paras: list[str] = []
    for ln in raw_lines:
        if len(ln) < 8:
            continue
        norm_ln = _RELAXED_STRIP_RE.sub("", ln)
        if not paras:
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
    prose_paras = [p for p in paras if not _is_flattened_table_wall(p)]
    candidates = prose_paras if prose_paras else paras
    bg_idf, num_idf = compute_paragraph_idf(candidates)
    best_para: Optional[str] = None
    best_score = 0.0
    for para in candidates:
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
    if after:
        after = _strip_dangling_section_leadin(after)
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
    if _is_flattened_table_wall(c):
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


_CLOSING_QUOTE_CHARS = "”’）」』》】\"'"
_SENTENCE_SPLIT_RE = re.compile(
    r"(?:(?<=[。！？])(?![”’）」』》】\"'])|(?<=[。！？][”’）」』》】\"']))"
    r"|(?<![\d.])(?<=[.!?])(?![”’）」』》】\"'A-Za-z0-9.])\s+"
)


def _is_sentence_end_punct(text: str, idx: int) -> bool:
    """Return True if text[idx] is sentence-ending punctuation (。！？； or non-decimal .!?;)."""
    if idx < 0 or idx >= len(text):
        return False
    ch = text[idx]
    if ch in "。！？；!?;":
        return True
    if ch == ".":
        # Ignore decimal numbers (5.8), ellipses (...), and domain/version tokens (v1.2, bbc.com)
        if idx > 0 and text[idx - 1].isdigit() and idx + 1 < len(text) and text[idx + 1].isdigit():
            return False
        if (idx > 0 and text[idx - 1] == ".") or (idx + 1 < len(text) and text[idx + 1] == "."):
            return False
        if idx + 1 < len(text) and text[idx + 1].isascii() and text[idx + 1].isalnum():
            return False
        return True
    return False


def _short_context_excerpt(para: str, *, from_end: bool, max_chars: int = 68) -> str:
    """Take one concise lead or tail sentence from an adjacent paragraph, snapping preferentially to sentence-ending punctuation."""
    p = (para or "").strip()
    if not p:
        return ""
    sents = [s.strip() for s in _SENTENCE_SPLIT_RE.split(p) if s.strip()]
    chosen = (sents[-1] if from_end else sents[0]) if sents else p
    if len(chosen) <= max_chars:
        return chosen
    budget = max(12, max_chars - 2)
    if from_end:
        raw_start = len(chosen) - budget
        # 1. Preferentially snap to the nearest sentence-ending punctuation (。！？； / .!?;)
        best_sent_cand: Optional[tuple[int, bool]] = None  # (new_start, needs_ellipsis)
        for idx in range(0, len(chosen) - 8):
            if not _is_sentence_end_punct(chosen, idx):
                continue
            new_start = idx + 1
            while new_start < len(chosen) and chosen[new_start] in (_CLOSING_QUOTE_CHARS + " \t"):
                new_start += 1
            rem_len = len(chosen) - new_start
            if rem_len < 8:
                continue
            is_semicolon = chosen[idx] in "；;"
            limit = budget if is_semicolon else max_chars
            if rem_len <= limit:
                best_sent_cand = (new_start, is_semicolon)
                break  # Earliest valid boundary preserves the most context within max_chars
        if best_sent_cand is not None:
            new_start, needs_ellipsis = best_sent_cand
            tail = chosen[new_start:].lstrip("，、；：,; ")
            return ("……" + tail) if needs_ellipsis else tail

        start = raw_start
        # 2. Step past a partially sliced ASCII/numeric token (never start mid-year like "26年")
        while start < len(chosen) - 8 and start > 0 and re.match(r"[A-Za-z0-9.%]", chosen[start]) and re.match(r"[A-Za-z0-9.%]", chosen[start - 1]):
            start += 1
        # 3. Fallback: snap to clause punctuation near the start edge when it keeps enough context
        for idx in range(start, min(len(chosen) - 8, start + 16)):
            if chosen[idx] in "，：、,:":
                new_start = idx + 1
                while new_start < len(chosen) and chosen[new_start] in (_CLOSING_QUOTE_CHARS + " \t"):
                    new_start += 1
                if len(chosen) - new_start >= 8:
                    start = new_start
                break
        return "……" + chosen[start:].lstrip("，、；：,; ")

    end = budget
    # 1. Preferentially snap to the nearest sentence-ending punctuation (。！？； / .!?;)
    min_sent_pos = max(8, budget // 3)
    for idx in range(min(len(chosen) - 1, max_chars - 1), min_sent_pos - 1, -1):
        if not _is_sentence_end_punct(chosen, idx):
            continue
        end_pos = idx + 1
        while end_pos < len(chosen) and end_pos < max_chars and chosen[end_pos] in _CLOSING_QUOTE_CHARS:
            end_pos += 1
        if chosen[idx] in "；;":
            if idx <= budget:
                return chosen[:idx].rstrip("，、；：,; ") + ("……" if end_pos < len(chosen) else chosen[idx:end_pos])
        else:
            if end_pos <= max_chars:
                return chosen[:end_pos]

    # 2. Fallback: cut cleanly at clause punctuation near the tail budget
    best_clause = max(
        (chosen.rfind(sep, max(10, budget // 2), end + 1) for sep in ("，", "、", "：", ",", ":")),
        default=-1,
    )
    if best_clause >= max(10, budget // 2):
        return _strip_dangling_section_leadin(chosen[:best_clause].rstrip("，、；：,; ") + "……")

    # 3. Never cut mid-word/mid-number (e.g. "20……" from "2026")
    while end > 10 and end < len(chosen) and re.match(r"[A-Za-z0-9.%]", chosen[end - 1]) and re.match(r"[A-Za-z0-9.%]", chosen[end]):
        end -= 1
    return _strip_dangling_section_leadin(chosen[:end].rstrip("，、；：,; ") + "……")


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
        if _is_flattened_table_wall(focus_para):
            before = ""
            match = _clean_editorial_text(focus_para[matched_span[0] : matched_span[1]])
            after = ""
        else:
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
        if (
            matched_p_idx > 0
            and not _is_flattened_table_wall(paras[matched_p_idx - 1])
            and not _is_timestamp_only_boilerplate(paras[matched_p_idx - 1])
            and _is_related_neighbor_paragraph(focus_txt, paras[matched_p_idx - 1])
        ):
            prev_ctx = _short_context_excerpt(paras[matched_p_idx - 1], from_end=True, max_chars=56)
        if (
            focus_len + len(prev_ctx) < 160
            and matched_p_idx + 1 < len(paras)
            and not _is_flattened_table_wall(paras[matched_p_idx + 1])
            and not _is_timestamp_only_boilerplate(paras[matched_p_idx + 1])
            and _is_related_neighbor_paragraph(focus_txt, paras[matched_p_idx + 1])
        ):
            next_ctx = _short_context_excerpt(paras[matched_p_idx + 1], from_end=False, max_chars=56)
    after_clean = _strip_dangling_section_leadin(after)
    next_ctx_clean = _strip_dangling_section_leadin(next_ctx)
    return (prev_ctx, before, match, after_clean, next_ctx_clean)


def _derive_editorial_headline(
    item: Optional[UnifiedItem],
    *,
    normalize_to_simplified: bool = True,
    clean_source: str = "",
) -> str:
    """Extract a crisp <=2-line article headline for editorial newspaper cards.

    Falls back to the first regulation/document title ``《...》`` or first meaningful body sentence
    when ``item.title`` duplicates the agency/source name (e.g. ``国家金融监督管理总局``).
    """
    raw_title = (getattr(item, "title", None) or "").strip() if item else ""
    src_norm = _to_simplified_zh((clean_source or "").strip(), enabled=normalize_to_simplified)
    raw_title = _clean_editorial_headline(raw_title, clean_source=src_norm)
    title_norm = _to_simplified_zh(raw_title, enabled=normalize_to_simplified)
    is_dup_agency = bool(
        title_norm
        and src_norm
        and (title_norm == src_norm or (len(title_norm) <= 12 and title_norm in src_norm))
    )
    if (not raw_title or is_dup_agency) and item and (item.raw_text or "").strip():
        cleaned_body = _clean_editorial_text(item.raw_text)
        m_doc = re.search(r"《[^》]{4,40}》", cleaned_body)
        if is_dup_agency and m_doc:
            raw_title = m_doc.group(0)
        else:
            lines = [ln.strip() for ln in re.split(r"[\r\n]+", cleaned_body) if ln.strip()]
            picked = ""
            for ln in lines:
                ln_norm = _to_simplified_zh(ln, enabled=normalize_to_simplified)
                if src_norm and (ln_norm == src_norm or re.fullmatch(r"发布(?:时间|日期)[：:\s\d\-/.年月日]+", ln)):
                    continue
                if 8 <= len(ln) <= 56:
                    picked = ln
                    break
                if len(ln) > 56:
                    first_sent = re.split(r"[。！？]", ln, maxsplit=1)[0].strip()
                    if len(first_sent) >= 8:
                        picked = first_sent[:44]
                        break
            raw_title = picked or raw_title
    raw_title = _clean_editorial_headline(raw_title, clean_source=src_norm)
    return _to_simplified_zh(raw_title, enabled=normalize_to_simplified)


def _resolve_item_pub_date(item: Optional[UnifiedItem]) -> str:
    """Prefer explicit in-body official '发布时间：YYYY-MM-DD' over noisy crawler timestamps."""
    if item is None:
        return ""
    head = (item.raw_text or "")[:500]
    m = re.search(r"发布(?:时间|日期)[：:\s]*(20\d{2})[-/.年](\d{1,2})[-/.月](\d{1,2})", head)
    if m:
        y, mo, d = int(m.group(1)), int(m.group(2)), int(m.group(3))
        if 1 <= mo <= 12 and 1 <= d <= 31:
            return f"{y:04d}-{mo:02d}-{d:02d}"
    return item.published_at.strftime("%Y-%m-%d") if item.published_at else ""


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
    clean_source = clean_media_source_name(raw_source, source_url=(item.url if item else ""))
    source_name = html.escape(_to_simplified_zh(clean_source, enabled=normalize_to_simplified))
    pub_time = _resolve_item_pub_date(item)
    meta_text = f"信源：{source_name}" + (f" · {html.escape(pub_time)}" if pub_time else "")

    headline = _derive_editorial_headline(
        item,
        normalize_to_simplified=normalize_to_simplified,
        clean_source=clean_source,
    )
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
    background: rgba(255, 255, 255, 0.96);
    backdrop-filter: blur(6px);
    border-radius: 8px;
    border: 1px solid rgba(255, 255, 255, 0.55);
    box-shadow: 0 14px 36px rgba(15, 23, 42, 0.14), 0 3px 10px rgba(15, 23, 42, 0.08);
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
    clean_source = clean_media_source_name(raw_source, source_url=(item.url if item else ""), fallback_name=source_name)
    outlet_label = html.escape(_to_simplified_zh(clean_source, enabled=normalize_to_simplified))
    pub_time = _resolve_item_pub_date(item)
    meta_text = f"信源：{outlet_label}" + (f" · {html.escape(pub_time)}" if pub_time else "")

    title_text = _derive_editorial_headline(
        item,
        normalize_to_simplified=normalize_to_simplified,
        clean_source=clean_source,
    )
    raw_body = _to_simplified_zh(item.raw_text if item else "", enabled=normalize_to_simplified)
    paras = _split_article_paragraphs(raw_body, title_text)

    prev_ctx = ""
    next_ctx = ""
    focus_raw = _to_simplified_zh(focus_paragraph or "", enabled=normalize_to_simplified).strip()
    if focus_raw and (_is_flattened_table_wall(focus_raw) or _is_timestamp_only_boilerplate(focus_raw)):
        prose_fallback = [p for p in paras if not _is_flattened_table_wall(p) and not _is_timestamp_only_boilerplate(p)]
        if prose_fallback:
            focus_raw = prose_fallback[0]
        else:
            focus_raw = ""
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
        lead_raw = _strip_dangling_section_leadin(lead_raw)
        ctx_limit = 85 if continuation else 135
        ctx_chars = 42 if continuation else 56
        if p_idx is not None and len(lead_raw) < ctx_limit:
            if (
                p_idx > 0
                and not _is_flattened_table_wall(paras[p_idx - 1])
                and not _is_timestamp_only_boilerplate(paras[p_idx - 1])
                and _is_related_neighbor_paragraph(lead_raw, paras[p_idx - 1])
            ):
                prev_ctx = _short_context_excerpt(paras[p_idx - 1], from_end=True, max_chars=ctx_chars)
            if (
                not continuation
                and len(lead_raw) + len(prev_ctx) < 160
                and p_idx + 1 < len(paras)
                and not _is_flattened_table_wall(paras[p_idx + 1])
                and not _is_timestamp_only_boilerplate(paras[p_idx + 1])
                and _is_related_neighbor_paragraph(lead_raw, paras[p_idx + 1])
            ):
                next_ctx = _short_context_excerpt(paras[p_idx + 1], from_end=False, max_chars=ctx_chars)
    else:
        prose_paras = [p for p in paras if not _is_flattened_table_wall(p) and not _is_timestamp_only_boilerplate(p)]
        lead_idx = paras.index(prose_paras[0]) if prose_paras else 0
        lead_raw = prose_paras[0] if prose_paras else (paras[0] if paras else _clean_editorial_text(raw_body))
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
        lead_raw = _strip_dangling_section_leadin(lead_raw)
        if (
            not continuation
            and len(lead_raw) < 135
            and lead_idx + 1 < len(paras)
            and not _is_flattened_table_wall(paras[lead_idx + 1])
            and not _is_timestamp_only_boilerplate(paras[lead_idx + 1])
            and _is_related_neighbor_paragraph(lead_raw, paras[lead_idx + 1])
        ):
            next_ctx = _short_context_excerpt(paras[lead_idx + 1], from_end=False, max_chars=56)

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
    background: rgba(255, 255, 255, 0.96);
    backdrop-filter: blur(6px);
    border-radius: 8px;
    border: 1px solid rgba(255, 255, 255, 0.55);
    box-shadow: 0 14px 36px rgba(15, 23, 42, 0.14), 0 3px 10px rgba(15, 23, 42, 0.08);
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

        clean_src_p = clean_media_source_name(
            (item.source_name if item and item.source_name else source_name) or "公开信源",
            source_url=(item.url if item else ""),
            fallback_name=source_name,
        )
        title_text = (
            ""
            if continuation
            else _derive_editorial_headline(
                item,
                normalize_to_simplified=normalize_to_simplified,
                clean_source=clean_src_p,
            )
        )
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
            draw.rounded_rectangle([(cx0, cy0), (cx1, cy1)], radius=8, fill=(255, 255, 255, 245), outline=(255, 255, 255, 220), width=1)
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


_DOMAIN_SOURCE_MAP: tuple[tuple[str, str], ...] = (
    ("nfra.gov.cn", "国家金融监督管理总局"),
    ("court.gov.cn", "最高人民法院"),
    ("spp.gov.cn", "最高人民检察院"),
    ("pbc.gov.cn", "中国人民银行"),
    ("csrc.gov.cn", "中国证监会"),
    ("stats.gov.cn", "国家统计局"),
    ("ndrc.gov.cn", "国家发改委"),
    ("mof.gov.cn", "财政部"),
    ("miit.gov.cn", "工信部"),
    ("ccdi.gov.cn", "中央纪委国家监委"),
    ("nhsa.gov.cn", "国家医保局"),
    ("nmpa.gov.cn", "国家药监局"),
    ("samr.gov.cn", "市场监管总局"),
    ("chinatax.gov.cn", "国家税务总局"),
    ("customs.gov.cn", "海关总署"),
    ("gov.cn", "中国政府网"),
    ("thepaper.cn", "澎湃新闻"),
    ("cls.cn", "财联社"),
    ("wallstreetcn.com", "华尔街见闻"),
    ("eastmoney.com", "东方财富"),
    ("stcn.com", "证券时报"),
    ("cs.com.cn", "中证网"),
    ("cnstock.com", "上海证券报"),
    ("yicai.com", "第一财经"),
    ("caixin.com", "财新"),
    ("jiemian.com", "界面新闻"),
    ("bjnews.com.cn", "新京报"),
    ("chinanews.com.cn", "中国新闻网"),
    ("zaobao.com", "联合早报"),
    ("xinhuanet.com", "新华社"),
    ("news.cn", "新华社"),
    ("people.com.cn", "人民网"),
    ("cctv.com", "央视新闻"),
    ("cnr.cn", "央广网"),
    ("gmw.cn", "光明网"),
    ("ce.cn", "经济日报"),
    ("36kr.com", "36氪"),
    ("sina.com.cn", "新浪新闻"),
    ("qq.com", "腾讯新闻"),
    ("163.com", "网易新闻"),
    ("mfa.gov.cn", "外交部"),
    ("fmprc.gov.cn", "外交部"),
    ("mofcom.gov.cn", "商务部"),
    ("mot.gov.cn", "交通运输部"),
    ("mem.gov.cn", "应急管理部"),
    ("sport.gov.cn", "国家体育总局"),
    ("mohurd.gov.cn", "住建部"),
    ("whitehouse.gov", "白宫"),
    ("reuters.com", "路透社"),
    ("bloomberg.com", "彭博社"),
    ("ft.com", "英国金融时报"),
    ("cnbc.com", "CNBC"),
    ("wsj.com", "华尔街日报"),
    ("worldbank.org", "World Bank"),
    ("sec.gov", "SEC EDGAR"),
    ("imf.org", "IMF"),
)


def resolve_source_name_from_url(url: str) -> str:
    """Resolve a human-readable institution or media name from a source URL."""
    from urllib.parse import urlparse

    raw_u = (url or "").strip()
    if not raw_u:
        return ""
    host = (urlparse(raw_u).hostname or "").lower()
    if host.startswith("www."):
        host = host[4:]
    if not host:
        return ""
    for suffix, label in sorted(_DOMAIN_SOURCE_MAP, key=lambda kv: len(kv[0]), reverse=True):
        if host == suffix or host.endswith(f".{suffix}"):
            return label
    return host


def clean_media_source_name(
    raw_source: str,
    *,
    source_url: str = "",
    fallback_name: str = "",
) -> str:
    """Normalize internal feed/crawler names into clean public media or institution names."""
    s = (raw_source or "").strip()
    if not s:
        resolved = resolve_source_name_from_url(source_url)
        return resolved or "公开信源"

    # 0. Never expose internal AgentReach-* transport labels as media/institution names
    if re.match(r"^AgentReach(?:[-_:：/].*)?$", s, flags=re.IGNORECASE):
        resolved = resolve_source_name_from_url(source_url)
        if resolved:
            return resolved
        fb = (fallback_name or "").strip()
        if fb and not re.match(r"^AgentReach(?:[-_:：/].*)?$", fb, flags=re.IGNORECASE):
            return clean_media_source_name(fb)
        stripped = re.sub(r"^AgentReach\s*[-_:：/]\s*", "", s, flags=re.IGNORECASE).strip()
        if stripped.lower() in ("", "web", "rss", "feed", "html"):
            return "公开信源"
        return stripped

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
    if _is_bare_domain_name(s):
        mapped = resolve_source_name_from_url(f"https://{s}")
        if mapped and not _is_bare_domain_name(mapped):
            return mapped
        mapped_url = resolve_source_name_from_url(source_url)
        if mapped_url and not _is_bare_domain_name(mapped_url):
            return mapped_url
    return s or "公开信源"


def _format_source_footer(item: Optional[UnifiedItem], source_name: str = "") -> str:
    """Format a clean bottom-right attribution string like '信源：澎湃新闻 · 2026-12-05'."""
    raw_source = (item.source_name if item and item.source_name else source_name) or "公开信源"
    clean_source = clean_media_source_name(raw_source, source_url=(item.url if item else ""), fallback_name=source_name)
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
) -> Literal["editorial_html"]:
    """Always use offline 2x-retina editorial_html cards (legacy live_web retired in Phase 4)."""
    return "editorial_html"


EDITORIAL_CARD_RENDER_VERSION = 11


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
        if (/[\\s，。！？；：、…“”‘’（）《》【】.!?,;:"'()\\[\\]]/.test(ch)) continue;
        const r = document.createRange();
        r.setStart(node, i);
        r.setEnd(node, i + 1);
        const rect = r.getBoundingClientRect();
        if (!rect || rect.width === 0 || rect.height === 0) continue;
        const key = Math.round(rect.top / 8);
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
    orphan_steps = 0
    try:
        dom_res = dict(card_page_2x.evaluate(_DOM_AUDIT_JS) or {})
        for step in range(5):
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
            elif dom_res.get("orphan_last_line") and orphan_steps < 3:
                card_page_2x.evaluate(
                    """(ostep) => {
                      const el = document.querySelector('.clipping-text, .clean-lead');
                      if (!el) return;
                      if (ostep === 0) {
                        el.style.letterSpacing = '-0.3px';
                      } else if (ostep === 1) {
                        const cur = parseFloat(getComputedStyle(el).fontSize || '24');
                        el.style.letterSpacing = '-0.6px';
                        el.style.fontSize = Math.max(18, cur - 1) + 'px';
                      } else {
                        const cur = parseFloat(getComputedStyle(el).fontSize || '24');
                        el.style.letterSpacing = '-0.8px';
                        el.style.fontSize = Math.max(18, cur - 2) + 'px';
                      }
                    }""",
                    orphan_steps,
                )
                autofit_steps += 1
                orphan_steps += 1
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
    clean_src = clean_media_source_name(item.source_name or "", source_url=(item.url or ""))
    headline = _derive_editorial_headline(
        item,
        normalize_to_simplified=normalize_to_simplified,
        clean_source=clean_src,
    )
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
    clean_src = clean_media_source_name(item.source_name or "", source_url=(item.url or ""))
    title = _derive_editorial_headline(
        item,
        normalize_to_simplified=normalize_to_simplified,
        clean_source=clean_src,
    )
    paras = _split_article_paragraphs(_to_simplified_zh(item.raw_text or "", enabled=normalize_to_simplified), title)
    focus_raw = _to_simplified_zh(focus_paragraph or "", enabled=normalize_to_simplified).strip()
    if focus_raw and (_is_flattened_table_wall(focus_raw) or _is_timestamp_only_boilerplate(focus_raw)):
        prose_fallback = [p for p in paras if not _is_flattened_table_wall(p) and not _is_timestamp_only_boilerplate(p)]
        focus_raw = prose_fallback[0] if prose_fallback else ""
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
            if (
                p_idx > 0
                and not _is_flattened_table_wall(paras[p_idx - 1])
                and not _is_timestamp_only_boilerplate(paras[p_idx - 1])
                and _is_related_neighbor_paragraph(lead_raw, paras[p_idx - 1])
            ):
                prev_ctx = _short_context_excerpt(paras[p_idx - 1], from_end=True, max_chars=56)
            if (
                len(lead_raw) + len(prev_ctx) < 160
                and p_idx + 1 < len(paras)
                and not _is_flattened_table_wall(paras[p_idx + 1])
                and not _is_timestamp_only_boilerplate(paras[p_idx + 1])
                and _is_related_neighbor_paragraph(lead_raw, paras[p_idx + 1])
            ):
                next_ctx = _short_context_excerpt(paras[p_idx + 1], from_end=False, max_chars=56)
        return " ".join(x for x in (prev_ctx, lead_raw, next_ctx) if x).strip()
    prose_paras = [p for p in paras if not _is_flattened_table_wall(p) and not _is_timestamp_only_boilerplate(p)]
    lead_idx = paras.index(prose_paras[0]) if prose_paras else 0
    lead_raw = prose_paras[0] if prose_paras else (paras[0] if paras else _clean_editorial_text(item.raw_text or ""))
    if (
        len(lead_raw) < 135
        and lead_idx + 1 < len(paras)
        and not _is_flattened_table_wall(paras[lead_idx + 1])
        and not _is_timestamp_only_boilerplate(paras[lead_idx + 1])
        and _is_related_neighbor_paragraph(lead_raw, paras[lead_idx + 1])
    ):
        next_ctx = _short_context_excerpt(paras[lead_idx + 1], from_end=False, max_chars=56)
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
    photo_meta_by_item: dict[str, tuple[str, str, int, int]] = {}
    chapters_list = list(getattr(script, "chapters", None) or [])
    ch_total = len(chapters_list)
    chapters_by_id = {
        str(getattr(ch, "chapter_id", "") or ""): (ch, idx)
        for idx, ch in enumerate(chapters_list, start=1)
    }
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
                if it_id not in photo_meta_by_item:
                    ch_entry = chapters_by_id.get(str(getattr(ln, "chapter_id", "") or ""))
                    if ch_entry is not None:
                        ch_obj, ch_idx = ch_entry
                        ch_title = str(getattr(ch_obj, "title", "") or getattr(ch_obj, "label", "") or "").strip()
                        ch_label = str(getattr(ch_obj, "label", "") or "").strip()
                        photo_meta_by_item[it_id] = (ch_title, ch_label, ch_idx, ch_total)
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
                source_name=clean_media_source_name(item.source_name if item else "公开信源", source_url=item.url if item else ""),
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
                source_name=clean_media_source_name(src_name, source_url=item.url if item else ""),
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
            source_name = clean_media_source_name(item.source_name if item else "公开信源", source_url=url)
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
            c_url = item.url if item else ""
            assets[ck] = EvidenceCardAsset(
                asset_key=ck,
                item_id=item_id,
                source_name=clean_media_source_name(item.source_name if item else "公开信源", source_url=c_url),
                source_url=c_url,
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
        route_guard_installed = False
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
                p_headline, p_label, p_ch_idx, p_ch_total = photo_meta_by_item.get(item_id, ("", "", 0, 0))
                data_uri = _resolve_archive_photo_data_uri(item)
                if data_uri:
                    _save_clean_photo_from_data_uri(data_uri, out_dir / f"{p_key}_clean.png")
                    photo_html = build_photo_card_html(
                        data_uri,
                        source_name,
                        pub_str,
                        headline=p_headline,
                        topic_label=p_label,
                        chapter_index=p_ch_idx,
                        chapter_total=p_ch_total,
                    )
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
                                if not target_url.lower().startswith("file://") and not route_guard_installed:
                                    _install_public_route_guard(live_page)
                                    route_guard_installed = True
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
                                _save_clean_photo_from_data_uri(data_uri, out_dir / f"{p_key}_clean.png")
                                photo_html = build_photo_card_html(
                                    data_uri,
                                    clean_media_source_name(source_name, source_url=url),
                                    pub_str,
                                    headline=p_headline,
                                    topic_label=p_label,
                                    chapter_index=p_ch_idx,
                                    chapter_total=p_ch_total,
                                )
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
                    source_name=clean_media_source_name(source_name, source_url=url),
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
                    source_name=clean_media_source_name(source_name, source_url=url),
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
