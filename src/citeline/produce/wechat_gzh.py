"""WeChat Official Account (公众号) deterministic pack & inline-HTML renderer.

Designed for cloud-agent workflows (e.g. Google Agent / Muse running on isolated
cloud hosts without local disk access):
1. `export_gzh_source_pack()` packs verified local archive items into ONE clean
   Markdown file ready to upload to any cloud agent.
2. `render_gzh_article()` compiles the cloud agent's Markdown + optional
   ```citeline-chart``` JSON blocks into:
   - crisp 1320x660 editorial chart PNGs (via `data_cards.py`)
   - 100% inline-styled WeChat Official Account HTML (`wechat_body.html`)
   - standalone preview page with one-click rich-text copy (`wechat_preview.html`)
"""

from __future__ import annotations

import base64
import html
import json
import re
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Optional

from citeline.produce.data_cards import render_data_card_png
from citeline.produce.evidence_shot import _clean_editorial_text, _derive_editorial_headline
from citeline.produce.profiles import REFERENCE_PROFILE
from citeline.schema.models import UnifiedItem, VisualDataCardSpec
from citeline.storage.archive import ArchiveStore

_RESTRICTED_DISPLAY_SOURCES = (
    "BBC中文",
    "NYT中文",
    "纽约时报",
    "VOA",
    "美国之音",
    "自由亚洲",
)

_CHART_FENCE_RE = re.compile(
    r"```citeline-chart\s*\n(.*?)\n```",
    re.DOTALL,
)


@dataclass
class GzhRenderResult:
    title: str
    digest: str
    author: str
    column: str
    date_str: str
    body_html_path: Path
    preview_html_path: Path
    meta_path: Path
    chart_paths: list[Path] = field(default_factory=list)


def _clean_display_source(source_name: str) -> str:
    s = re.sub(r"^(?:RSSHub|RSS)[-_:\s]+", "", (source_name or "").strip(), flags=re.IGNORECASE)
    s = re.sub(r"(?:直连|RSS|频道|中国|商业|科技|财经新闻)$", "", s, flags=re.IGNORECASE).strip(" -_·")
    return s or (source_name or "未知媒体").strip()


def _extract_item_headline(it: UnifiedItem) -> str:
    if it.title and it.title.strip():
        return it.title.strip()
    derived = _derive_editorial_headline(it)
    if derived and derived.strip():
        return derived.strip()
    first_ln = (it.raw_text or it.summary or "").strip().splitlines()[0].strip() if (it.raw_text or it.summary) else ""
    return first_ln[:60] or f"归档条目 {it.item_id[:8]}"


def _is_restricted_source(source_name: str) -> bool:
    s = (source_name or "").strip()
    return any(tok in s for tok in _RESTRICTED_DISPLAY_SOURCES)


def _load_brief_item_ids(brief_paths: list[Path]) -> list[str]:
    ids: list[str] = []
    seen: set[str] = set()
    for bp in brief_paths:
        if not bp.exists():
            continue
        data = json.loads(bp.read_text(encoding="utf-8"))
        for cl in data.get("claims") or []:
            for iid in cl.get("evidence_item_ids") or []:
                if iid and iid not in seen:
                    seen.add(iid)
                    ids.append(iid)
        for ev in data.get("evidence_items") or []:
            iid = ev.get("item_id") if isinstance(ev, dict) else None
            if iid and iid not in seen:
                seen.add(iid)
                ids.append(iid)
    return ids


def export_gzh_source_pack(
    *,
    data_dir: Path,
    out_path: Path,
    limit: int = 15,
    min_chars: int = 180,
    brief_paths: Optional[list[Path]] = None,
    date_label: Optional[str] = None,
) -> dict[str, Any]:
    """Export verified archive items into a single Markdown pack for cloud agents."""
    store = ArchiveStore(data_dir)
    all_items = store.list_all()
    by_id = {it.item_id: it for it in all_items}

    selected: list[UnifiedItem] = []
    seen_titles: set[str] = set()

    if brief_paths:
        for iid in _load_brief_item_ids(brief_paths):
            it = by_id.get(iid)
            if it is None:
                continue
            selected.append(it)
    else:
        # Sort by published_at desc, then raw_text richness
        def _sort_key(it: UnifiedItem) -> tuple[str, int]:
            ts = it.published_at.isoformat() if it.published_at else ""
            raw = (it.raw_text or it.summary or "").strip()
            return (ts, len(raw))

        for it in sorted(all_items, key=_sort_key, reverse=True):
            raw = _clean_editorial_text(it.raw_text or it.summary or "")
            if len(raw) < min_chars:
                continue
            headline = _extract_item_headline(it)
            norm_title = re.sub(r"\s+", "", headline)
            if not norm_title or norm_title in seen_titles:
                continue
            seen_titles.add(norm_title)
            selected.append(it)
            if len(selected) >= max(1, limit):
                break

    day_str = date_label or datetime.now().strftime("%Y-%m-%d")
    lines: list[str] = [
        f"# Citeline 公众号写作一手素材包（{day_str}）",
        "",
        f"- 归档目录：`{data_dir}`",
        f"- 收录条数：{len(selected)} 条",
        "- 严格闭卷红线：只使用本素材包内的一手事实、数字与原话，严禁编造库外细节；标有 `[仅限交叉核验]` 的境外源不得作为公众号展示信源。",
        "",
        "---",
        "",
    ]

    for idx, it in enumerate(selected, start=1):
        raw_src = (it.source_name or "未知媒体").strip()
        src = _clean_display_source(raw_src)
        pub = it.published_at.strftime("%Y-%m-%d") if it.published_at else day_str
        title = _extract_item_headline(it)
        cleaned = _clean_editorial_text(it.raw_text or it.summary or "")
        if len(cleaned) > 3600:
            cleaned = cleaned[:3600].rstrip() + "……（正文已截断）"
        flag = " [仅限交叉核验，勿作展示信源]" if _is_restricted_source(raw_src) else ""
        lines.extend(
            [
                f"## 素材 {idx:02d}｜{title}",
                f"- **信源**：{src}{flag}",
                f"- **发布日期**：{pub}",
                f"- **链接**：{it.url or '无'}",
                f"- **归档ID**：`{it.item_id[:12]}`",
                "",
                cleaned,
                "",
                "---",
                "",
            ]
        )

    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text("\n".join(lines), encoding="utf-8")
    return {
        "out_path": str(out_path),
        "item_count": len(selected),
        "date": day_str,
    }


def _parse_frontmatter(md_text: str) -> tuple[dict[str, str], str]:
    text = md_text.lstrip("\ufeff")
    if not text.startswith("---\n") and not text.startswith("---\r\n"):
        return {}, text
    m = re.match(r"^---\r?\n(.*?)\r?\n---\r?\n?", text, flags=re.DOTALL)
    if not m:
        return {}, text
    meta: dict[str, str] = {}
    for raw_line in m.group(1).splitlines():
        if ":" not in raw_line:
            continue
        k, v = raw_line.split(":", 1)
        key = k.strip().lower()
        val = v.strip().strip('"').strip("'")
        if key:
            meta[key] = val
    return meta, text[m.end() :]


def _render_inline_md(text: str) -> str:
    """Convert inline markdown (**bold**, *italic*, `code`, [label](url)) to WeChat inline HTML."""
    escaped = html.escape(text, quote=False)

    # Inline code first using placeholder tokens
    code_tokens: list[str] = []

    def _sub_code(m: re.Match[str]) -> str:
        code_tokens.append(
            f'<code style="background:#f1f5f9;color:#0f172a;padding:1px 5px;border-radius:3px;'
            f'font-size:13.5px;font-family:Consolas,Menlo,monospace;">{m.group(1)}</code>'
        )
        return f"@@CODE{len(code_tokens) - 1}@@"

    escaped = re.sub(r"`([^`]+)`", _sub_code, escaped)

    # Links: WeChat strips external href in many accounts; render crisp underlined text + subtle host
    def _sub_link(m: re.Match[str]) -> str:
        label, url = m.group(1), m.group(2)
        return (
            f'<span style="color:#1d4ed8;border-bottom:1px solid #93c5fd;">{label}</span>'
            f'<span style="color:#64748b;font-size:12px;">（{url}）</span>'
        )

    escaped = re.sub(r"\[([^\]]+)\]\((https?://[^)\s]+)\)", _sub_link, escaped)

    # Bold (**text**) -> crisp dark emphasis
    escaped = re.sub(
        r"\*\*([^*]+)\*\*",
        r'<strong style="color:#111827;font-weight:700;">\1</strong>',
        escaped,
    )
    # Italic (*text*)
    escaped = re.sub(
        r"(?<!\*)\*([^*]+)\*(?!\*)",
        r'<em style="color:#334155;font-style:italic;">\1</em>',
        escaped,
    )

    for idx, tok in enumerate(code_tokens):
        escaped = escaped.replace(f"@@CODE{idx}@@", tok)
    return escaped


def _render_md_table(table_lines: list[str]) -> str:
    rows: list[list[str]] = []
    for ln in table_lines:
        stripped = ln.strip().strip("|")
        cells = [c.strip() for c in stripped.split("|")]
        rows.append(cells)
    if len(rows) < 2:
        return ""
    header = rows[0]
    body = [r for r in rows[2:] if any(c for c in r)]

    th_cells = "".join(
        f'<th style="padding:10px 10px;text-align:left;font-size:13.5px;font-weight:700;'
        f'color:#111827;background:#f8fafc;border-top:2px solid #1e293b;border-bottom:1.5px solid #1e293b;">'
        f"{_render_inline_md(c)}</th>"
        for c in header
    )
    tr_html_list: list[str] = []
    for r_idx, row in enumerate(body):
        bg = "#ffffff" if r_idx % 2 == 0 else "#f8fafc"
        td_cells = []
        for c_idx in range(len(header)):
            val = row[c_idx] if c_idx < len(row) else ""
            weight = "600" if c_idx == 0 else "400"
            td_cells.append(
                f'<td style="padding:9px 10px;font-size:13.5px;line-height:1.55;color:#1f2937;'
                f'font-weight:{weight};background:{bg};border-bottom:1px solid #e2e8f0;vertical-align:top;">'
                f"{_render_inline_md(val)}</td>"
            )
        tr_html_list.append("<tr>" + "".join(td_cells) + "</tr>")

    return (
        '<section style="margin:18px 0;overflow-x:auto;">'
        '<table style="width:100%;border-collapse:collapse;border-bottom:2px solid #1e293b;">'
        f"<thead><tr>{th_cells}</tr></thead>"
        f"<tbody>{''.join(tr_html_list)}</tbody>"
        "</table></section>"
    )


def _render_chart_figure_html(
    spec: VisualDataCardSpec,
    img_src: str,
) -> str:
    caption = html.escape(spec.title or "数据图表")
    source_attr = html.escape(spec.source_attribution or "")
    cap_line = f"{caption}（{source_attr}）" if source_attr else caption
    return (
        '<section style="margin:20px 0 22px 0;text-align:center;">'
        f'<img src="{img_src}" alt="{caption}" '
        'style="width:100%;max-width:100%;height:auto;display:block;margin:0 auto;'
        'border:1px solid #e2e8f0;border-radius:4px;" />'
        f'<p style="margin:8px 0 0 0;font-size:12.5px;line-height:1.5;color:#64748b;text-align:center;">'
        f"{cap_line}</p>"
        "</section>"
    )


def _render_markdown_blocks(
    md_body: str,
    chart_map: dict[str, tuple[VisualDataCardSpec, str]],
    *,
    accent_color: str,
) -> str:
    """Convert Markdown body (with @@CHART_n@@ placeholders) into WeChat inline HTML."""
    lines = md_body.splitlines()
    out: list[str] = []
    i = 0
    n = len(lines)
    section_counter = 0

    while i < n:
        line = lines[i].rstrip()
        stripped = line.strip()

        if not stripped:
            i += 1
            continue

        # Chart placeholder
        cm = re.fullmatch(r"@@CHART_(\d+)@@", stripped)
        if cm:
            key = cm.group(0)
            if key in chart_map:
                spec, img_src = chart_map[key]
                out.append(_render_chart_figure_html(spec, img_src))
            i += 1
            continue

        # Horizontal rule
        if re.fullmatch(r"(-{3,}|\*{3,}|_{3,})", stripped):
            out.append(
                '<section style="margin:24px 0;border-top:1px solid #e2e8f0;height:1px;"></section>'
            )
            i += 1
            continue

        # H1 (skip if duplicated title, or render subtle lead)
        if stripped.startswith("# ") and not stripped.startswith("## "):
            h1_txt = stripped[2:].strip()
            out.append(
                f'<h1 style="margin:4px 0 18px 0;font-size:21px;line-height:1.4;font-weight:800;'
                f'color:#0f172a;letter-spacing:0.2px;">{_render_inline_md(h1_txt)}</h1>'
            )
            i += 1
            continue

        # H2 -> 《睡前消息编辑部》极客报刊风编号章节头
        if stripped.startswith("## "):
            h2_raw = stripped[3:].strip()
            num_m = re.match(r"^(\d{1,2})\s*[.、｜|：:\-]\s*(.+)$", h2_raw)
            if num_m:
                badge_num = f"{int(num_m.group(1)):02d}"
                h2_title = num_m.group(2).strip()
            elif any(k in h2_raw for k in ("参考资料", "信源", "延伸阅读", "资料来源")):
                badge_num = ""
                h2_title = h2_raw
            else:
                section_counter += 1
                badge_num = f"{section_counter:02d}"
                h2_title = h2_raw

            if badge_num:
                out.append(
                    '<section style="margin:28px 0 14px 0;padding-bottom:8px;border-bottom:1.5px solid #e2e8f0;">'
                    f'<span style="display:inline-block;background:{accent_color};color:#ffffff;'
                    'font-size:13px;font-weight:700;padding:2px 7px;border-radius:2px;'
                    f'margin-right:8px;vertical-align:middle;font-family:Consolas,Menlo,monospace;">{badge_num}</span>'
                    f'<span style="font-size:18px;font-weight:800;color:#0f172a;line-height:1.45;'
                    f'vertical-align:middle;">{_render_inline_md(h2_title)}</span>'
                    "</section>"
                )
            else:
                out.append(
                    '<section style="margin:28px 0 12px 0;padding-top:14px;border-top:1px dashed #cbd5e1;">'
                    f'<p style="margin:0;font-size:15px;font-weight:700;color:#475569;letter-spacing:0.5px;">'
                    f"{_render_inline_md(h2_title)}</p></section>"
                )
            i += 1
            continue

        # H3 -> 靛蓝/绛红左竖线小标题
        if stripped.startswith("### "):
            h3_txt = stripped[4:].strip()
            out.append(
                f'<p style="margin:20px 0 10px 0;padding-left:10px;border-left:3px solid {accent_color};'
                f'font-size:16px;font-weight:700;color:#1e293b;line-height:1.5;">'
                f"{_render_inline_md(h3_txt)}</p>"
            )
            i += 1
            continue

        # Blockquote (>) -> 《睡前消息》标志性靛蓝/深灰左竖线引用卡片（原话直引 / 静静插话）
        if stripped.startswith(">"):
            q_lines: list[str] = []
            while i < n and lines[i].strip().startswith(">"):
                q_lines.append(re.sub(r"^>\s?", "", lines[i].strip()))
                i += 1
            q_body = "<br/>".join(_render_inline_md(x) for x in q_lines if x)
            out.append(
                '<section style="margin:16px 0;padding:12px 15px;background:#f8fafc;'
                'border-left:3.5px solid #3730a3;border-radius:0 4px 4px 0;">'
                f'<p style="margin:0;font-size:14.5px;line-height:1.75;color:#334155;">{q_body}</p>'
                "</section>"
            )
            continue

        # Markdown Table
        if "|" in stripped and i + 1 < n and re.match(r"^\s*\|?[\s:\-|]+\|[\s:\-|]*$", lines[i + 1]):
            t_lines: list[str] = []
            while i < n and "|" in lines[i].strip():
                t_lines.append(lines[i])
                i += 1
            out.append(_render_md_table(t_lines))
            continue

        # Unordered list (- or *)
        if re.match(r"^[-*]\s+", stripped):
            li_items: list[str] = []
            while i < n and re.match(r"^[-*]\s+", lines[i].strip()):
                item_txt = re.sub(r"^[-*]\s+", "", lines[i].strip())
                li_items.append(
                    '<li style="margin:6px 0;font-size:15px;line-height:1.75;color:#1f2937;">'
                    f"{_render_inline_md(item_txt)}</li>"
                )
                i += 1
            out.append(
                f'<ul style="margin:12px 0 16px 0;padding-left:20px;">{"".join(li_items)}</ul>'
            )
            continue

        # Ordered list (1. 2.)
        if re.match(r"^\d+\.\s+", stripped):
            ol_items: list[str] = []
            while i < n and re.match(r"^\d+\.\s+", lines[i].strip()):
                item_txt = re.sub(r"^\d+\.\s+", "", lines[i].strip())
                ol_items.append(
                    '<li style="margin:6px 0;font-size:15px;line-height:1.75;color:#1f2937;">'
                    f"{_render_inline_md(item_txt)}</li>"
                )
                i += 1
            out.append(
                f'<ol style="margin:12px 0 16px 0;padding-left:22px;">{"".join(ol_items)}</ol>'
            )
            continue

        # Standard paragraph (join consecutive plain text lines)
        p_lines: list[str] = [stripped]
        i += 1
        while i < n:
            nxt = lines[i].strip()
            if (
                not nxt
                or nxt.startswith(("#", ">", "- ", "* ", "@@CHART_"))
                or re.match(r"^\d+\.\s+", nxt)
                or re.fullmatch(r"(-{3,}|\*{3,}|_{3,})", nxt)
            ):
                break
            p_lines.append(nxt)
            i += 1
        p_text = "".join(p_lines)
        out.append(
            '<p style="margin:0 0 15px 0;font-size:15.5px;line-height:1.82;color:#1f2937;'
            f'letter-spacing:0.35px;text-align:justify;">{_render_inline_md(p_text)}</p>'
        )

    return "\n".join(out)


def _wrap_wechat_article_section(
    inner_html: str,
    *,
    column_label: str,
    date_str: str,
    issue_str: str,
    subtitle: str,
    accent_color: str,
) -> str:
    issue_part = f" · {html.escape(issue_str)}" if issue_str else ""
    sub_block = (
        f'<p style="margin:10px 0 0 0;font-size:13.5px;line-height:1.65;color:#475569;">'
        f"{html.escape(subtitle)}</p>"
        if subtitle
        else ""
    )
    header = (
        f'<section style="margin:0 0 22px 0;padding:12px 14px;background:#f8fafc;'
        f'border-top:3px solid {accent_color};border-bottom:1px solid #cbd5e1;">'
        '<p style="margin:0;font-size:12.5px;color:#475569;letter-spacing:0.8px;">'
        f'<strong style="color:{accent_color};font-weight:800;">{html.escape(column_label)}</strong>'
        f'<span style="color:#94a3b8;"> ｜ </span>'
        f'<span>{html.escape(date_str)}{issue_part}</span>'
        "</p>"
        f"{sub_block}"
        "</section>"
    )
    footer = (
        '<section style="margin:28px 0 6px 0;padding-top:12px;border-top:1px solid #e2e8f0;">'
        '<p style="margin:0;font-size:12.5px;line-height:1.65;color:#94a3b8;text-align:center;">'
        "本文数据与引文均来自公开权威信源，仅供信息参考。"
        "</p></section>"
    )
    return (
        '<section style="font-family:-apple-system,BlinkMacSystemFont,\'PingFang SC\','
        '\'Hiragino Sans GB\',\'Microsoft YaHei\',sans-serif;color:#1f2937;padding:4px 2px;">'
        f"{header}\n{inner_html}\n{footer}"
        "</section>"
    )


def _build_preview_page_html(
    *,
    title: str,
    digest: str,
    body_html_embedded: str,
) -> str:
    return f"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>{html.escape(title)} - 微信公众号排版预览</title>
  <style>
    body {{
      margin: 0;
      padding: 0;
      background: #e2e8f0;
      font-family: -apple-system, BlinkMacSystemFont, "PingFang SC", "Microsoft YaHei", sans-serif;
    }}
    .toolbar {{
      position: sticky;
      top: 0;
      z-index: 99;
      background: #0f172a;
      color: #f8fafc;
      padding: 12px 20px;
      display: flex;
      align-items: center;
      justify-content: space-between;
      gap: 16px;
      box-shadow: 0 2px 10px rgba(15, 23, 42, 0.25);
    }}
    .toolbar-meta {{
      font-size: 13px;
      color: #cbd5e1;
      overflow: hidden;
      text-overflow: ellipsis;
      white-space: nowrap;
    }}
    .toolbar-meta strong {{
      color: #ffffff;
      margin-right: 8px;
    }}
    .copy-btn {{
      background: #c8102e;
      color: #ffffff;
      border: none;
      border-radius: 6px;
      padding: 9px 18px;
      font-size: 14px;
      font-weight: 700;
      cursor: pointer;
      white-space: nowrap;
    }}
    .copy-btn:hover {{
      background: #a50d26;
    }}
    .canvas {{
      max-width: 677px;
      margin: 24px auto 48px auto;
      background: #ffffff;
      padding: 28px 24px 36px 24px;
      border-radius: 8px;
      box-shadow: 0 4px 20px rgba(15, 23, 42, 0.08);
    }}
    .meta-box {{
      margin-bottom: 18px;
      padding: 10px 14px;
      background: #f1f5f9;
      border-radius: 6px;
      font-size: 13px;
      color: #334155;
      line-height: 1.6;
    }}
  </style>
</head>
<body>
  <div class="toolbar">
    <div class="toolbar-meta">
      <strong>微信排版预览</strong>
      <span>{html.escape(title)}</span>
    </div>
    <button id="copyBtn" class="copy-btn" onclick="copyWechatRichText()">一键复制富文本到微信公众号</button>
  </div>
  <div class="canvas">
    <div class="meta-box">
      <div><strong>建议标题：</strong>{html.escape(title)}</div>
      <div><strong>建议摘要：</strong>{html.escape(digest or "（无）")}</div>
    </div>
    <div id="wechat-article-root">
{body_html_embedded}
    </div>
  </div>
  <script>
    async function copyWechatRichText() {{
      const root = document.getElementById("wechat-article-root");
      const btn = document.getElementById("copyBtn");
      try {{
        if (navigator.clipboard && window.ClipboardItem) {{
          const htmlBlob = new Blob([root.innerHTML], {{ type: "text/html" }});
          const textBlob = new Blob([root.innerText], {{ type: "text/plain" }});
          await navigator.clipboard.write([
            new ClipboardItem({{ "text/html": htmlBlob, "text/plain": textBlob }})
          ]);
        }} else {{
          const range = document.createRange();
          range.selectNodeContents(root);
          const sel = window.getSelection();
          sel.removeAllRanges();
          sel.addRange(range);
          document.execCommand("copy");
          sel.removeAllRanges();
        }}
        btn.textContent = "已复制！直接去微信后台 Ctrl+V";
        setTimeout(() => {{ btn.textContent = "一键复制富文本到微信公众号"; }}, 2600);
      }} catch (err) {{
        alert("自动复制失败，请手动全选下方正文区域复制：" + err);
      }}
    }}
  </script>
</body>
</html>
"""


def render_gzh_article(
    *,
    md_path: Path,
    out_dir: Path,
    column: str = "brief",
    use_playwright: bool = True,
) -> GzhRenderResult:
    """Compile a cloud-agent Markdown article into WeChat inline HTML + charts."""
    raw_md = md_path.read_text(encoding="utf-8")
    meta, body_md = _parse_frontmatter(raw_md)

    # Extract embedded citeline-chart JSON specs
    chart_specs: list[tuple[str, VisualDataCardSpec]] = []

    def _replace_chart(m: re.Match[str]) -> str:
        idx = len(chart_specs)
        placeholder = f"@@CHART_{idx}@@"
        payload = json.loads(m.group(1).strip())
        if "card_id" not in payload:
            payload["card_id"] = f"gzh_chart_{idx + 1}"
        if "card_type" not in payload and "chart_type" in payload:
            payload["card_type"] = payload.pop("chart_type")
        spec = VisualDataCardSpec.model_validate(payload)
        chart_specs.append((placeholder, spec))
        return f"\n{placeholder}\n"

    body_with_placeholders = _CHART_FENCE_RE.sub(_replace_chart, body_md)

    # Derive title / digest / column metadata
    title = meta.get("title", "").strip()
    if not title:
        m_h1 = re.search(r"^#\s+(.+)$", body_with_placeholders, flags=re.MULTILINE)
        title = m_h1.group(1).strip() if m_h1 else md_path.stem
        if m_h1:
            body_with_placeholders = (
                body_with_placeholders[: m_h1.start()] + body_with_placeholders[m_h1.end() :]
            )

    col_key = (meta.get("column") or column or "brief").strip().lower()
    if col_key in ("guancha", "deep", "deep_dive", "观察"):
        column_label = "引线观察 · CITELINE"
        accent_color = "#1e3a8a"
    else:
        column_label = "引线简报 · CITELINE"
        accent_color = "#c8102e"

    date_str = meta.get("date") or datetime.now().strftime("%Y-%m-%d")
    issue_str = meta.get("issue", "")
    subtitle = meta.get("subtitle", "")
    author = meta.get("author") or "引线编辑部"
    digest = meta.get("digest", "").strip()
    if not digest:
        plain_first = re.sub(r"[#>*`\[\]()\-|]", "", body_with_placeholders)
        plain_first = re.sub(r"@@CHART_\d+@@", "", plain_first)
        plain_first = re.sub(r"\s+", " ", plain_first).strip()
        digest = plain_first[:100]

    # Render charts if present
    out_dir.mkdir(parents=True, exist_ok=True)
    charts_dir = out_dir / "charts"
    chart_paths: list[Path] = []
    rel_chart_map: dict[str, tuple[VisualDataCardSpec, str]] = {}
    b64_chart_map: dict[str, tuple[VisualDataCardSpec, str]] = {}

    if chart_specs:
        charts_dir.mkdir(parents=True, exist_ok=True)
        card_page = None
        pw_cm = None
        browser = None
        if use_playwright:
            try:
                from playwright.sync_api import sync_playwright

                pw_cm = sync_playwright().start()
                browser = pw_cm.chromium.launch(channel="msedge", headless=True)
                ctx = browser.new_context(viewport={"width": 1320, "height": 660}, device_scale_factor=2)
                card_page = ctx.new_page()
            except Exception:
                card_page = None

        try:
            for placeholder, spec in chart_specs:
                png_path = charts_dir / f"{spec.card_id}.png"
                render_data_card_png(
                    spec,
                    png_path,
                    profile=REFERENCE_PROFILE,
                    card_page=card_page,
                )
                chart_paths.append(png_path)
                rel_chart_map[placeholder] = (spec, f"charts/{png_path.name}")
                b64 = base64.b64encode(png_path.read_bytes()).decode("ascii")
                b64_chart_map[placeholder] = (spec, f"data:image/png;base64,{b64}")
        finally:
            if browser is not None:
                browser.close()
            if pw_cm is not None:
                pw_cm.stop()

    body_rel_inner = _render_markdown_blocks(
        body_with_placeholders, rel_chart_map, accent_color=accent_color
    )
    body_b64_inner = _render_markdown_blocks(
        body_with_placeholders, b64_chart_map, accent_color=accent_color
    )

    body_html = _wrap_wechat_article_section(
        body_rel_inner,
        column_label=column_label,
        date_str=date_str,
        issue_str=issue_str,
        subtitle=subtitle,
        accent_color=accent_color,
    )
    body_embedded = _wrap_wechat_article_section(
        body_b64_inner,
        column_label=column_label,
        date_str=date_str,
        issue_str=issue_str,
        subtitle=subtitle,
        accent_color=accent_color,
    )

    body_html_path = out_dir / "wechat_body.html"
    preview_html_path = out_dir / "wechat_preview.html"
    meta_path = out_dir / "meta.json"

    body_html_path.write_text(body_html, encoding="utf-8")
    preview_html_path.write_text(
        _build_preview_page_html(title=title, digest=digest, body_html_embedded=body_embedded),
        encoding="utf-8",
    )
    meta_payload = {
        "title": title,
        "digest": digest,
        "author": author,
        "column": col_key,
        "date": date_str,
        "issue": issue_str,
        "body_html": str(body_html_path),
        "preview_html": str(preview_html_path),
        "charts": [str(p) for p in chart_paths],
    }
    meta_path.write_text(json.dumps(meta_payload, ensure_ascii=False, indent=2), encoding="utf-8")

    return GzhRenderResult(
        title=title,
        digest=digest,
        author=author,
        column=col_key,
        date_str=date_str,
        body_html_path=body_html_path,
        preview_html_path=preview_html_path,
        meta_path=meta_path,
        chart_paths=chart_paths,
    )
