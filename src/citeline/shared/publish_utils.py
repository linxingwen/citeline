"""Stateless publishing helpers shared by 《引线简报》 and 《引线观察》.

Provides:
- Source media name & article title cleaning (removes `-全文`, wire prefixes, WeChat tails)
- Long colon-separated topic stem extraction (prevents double punctuation & mid-word hard chops)
- Clean Bilibili tag extraction (filters stopwords & dangling particles, enforces length bounds)
- Unified 7-block ``publish_ready.md`` markdown renderer
"""

from __future__ import annotations

import re
from typing import Any, Optional, Sequence

TRAILING_PARTICLES: frozenset[str] = frozenset("与和及的在被把从为了着过于向对等或而但却也都就还遭")

TAG_STOPWORDS: frozenset[str] = frozenset(
    {
        "问题", "情况", "部门", "有关", "方面", "工作", "制度", "机制", "事件", "报道",
        "新闻", "消息", "通知", "公告", "文件", "内容", "时间", "方式", "地方", "人员",
        "企业", "公司", "中国", "全国", "社会", "进行", "开展", "出现", "发生", "导致",
        "通道", "变成", "如何", "为何", "什么", "穿透", "背后", "真实", "全面", "最新",
        "今年", "明年", "我国", "发布", "揭晓", "上调", "提高",
    }
)


def clean_source_name(name: str, *, source_url: str = "") -> str:
    """Normalize media source name and strip noisy `-全文` / `(全文)` suffixes."""
    from citeline.produce.evidence_shot import clean_media_source_name

    cleaned = clean_media_source_name(name, source_url=source_url)
    cleaned = re.sub(r"[-_（(]全文[)）]?$", "", cleaned).strip()
    return cleaned or "公开信源"


def clean_article_title(raw: str, *, max_len: int = 42) -> str:
    """Clean wire prefixes, accidentally glued WeChat/body-lead tails, and dangling punctuation."""
    s = re.sub(r"\s+", " ", (raw or "").strip())
    if not s:
        return ""
    s = re.sub(r"^(?:新华社权威快报|新华述评|界面早报|央视新闻消息)\s*[｜|丨：:]\s*", "", s).strip()
    for marker in ("本文来自微信公众号", "中国官方通报", "新华社星期", "由国家语言资源", "内需，包括投资", "群众身边风腐问题"):
        idx = s.find(marker)
        if idx >= 6:
            s = s[:idx].strip()
    parts = s.split(" ")
    if len(parts) >= 2 and len(parts[0]) >= 6 and parts[1].startswith(parts[0][:6]):
        s = parts[0]
    s = s.rstrip("，,、：:… ")
    if len(s) > max_len:
        s = s[: max_len - 1].rstrip("，,、：: ") + "…"
    return s


def extract_main_title_stem(topic: str, *, max_len: int = 20, fallback: str = "本期深度观察") -> str:
    """Extract a clean topic stem without trailing punctuation or colon-glued clauses."""
    core = re.sub(r"^《[^》]+》\s*", "", (topic or "").strip())
    core = re.sub(r"\s+", " ", core).strip()
    if "：" in core:
        stem = core.split("：", 1)[0].strip()
    elif ":" in core:
        stem = core.split(":", 1)[0].strip()
    else:
        stem = core
    stem = re.split(r"[？?！!。；;]", stem, maxsplit=1)[0].strip()
    stem = stem.rstrip("，,、：: ")
    if len(stem) > max_len:
        if "，" in stem[:max_len]:
            stem = stem.split("，", 1)[0].strip()
        else:
            stem = stem[: max(2, max_len - 2)].rstrip("".join(TRAILING_PARTICLES) + "，,、 ")
    return stem or fallback


def extract_clean_tags(
    *,
    show_name: str,
    corpus: str,
    domain_keywords: Sequence[tuple[str, str]],
    default_seeds: Sequence[str],
    fallback_tags: Sequence[str],
    chapters: Optional[Sequence[dict[str, Any]]] = None,
    jieba_text: str = "",
    use_jieba: bool = False,
    min_len: int = 2,
    max_len: int = 8,
    max_tags: int = 10,
    strip_ascii_digits: bool = False,
    filter_particles: bool = True,
) -> list[str]:
    """Extract 8–10 clean short Bilibili tags (no long chapter sentences, no dangling particles)."""
    tags: list[str] = []
    strip_re = (
        re.compile(r"[\s#【】《》“”\"'：:，,。！？?!0-9A-Za-z._-]+")
        if strip_ascii_digits
        else re.compile(r"[\s#【】《》“”\"'：:，,。！？?!]+")
    )

    def _add(t: str, limit: Optional[int] = None) -> None:
        s = strip_re.sub("", (t or "").strip())
        eff_max = limit if limit is not None else max_len
        if not (min_len <= len(s) <= eff_max):
            return
        if s in TAG_STOPWORDS:
            return
        if filter_particles and (s[-1] in TRAILING_PARTICLES or s[0] in TRAILING_PARTICLES):
            return
        if s not in tags:
            tags.append(s)

    for seed in (show_name, *default_seeds):
        _add(seed)

    for kw, tag in domain_keywords:
        if kw in corpus:
            _add(tag)
        if len(tags) >= max_tags:
            return tags[:max_tags]

    if use_jieba and jieba_text:
        try:
            import jieba.posseg as pseg

            for word, flag in pseg.cut(jieba_text):
                if flag in ("ns", "nt", "nz", "n", "vn") and min_len <= len(word) <= min(5, max_len):
                    _add(word)
                if len(tags) >= max_tags:
                    break
        except Exception:
            pass

    if chapters and len(tags) < 8:
        for ch in chapters:
            raw = str(ch.get("label") or ch.get("title") or "").strip()
            clean = re.sub(r"^[一二三四五六七八九十\d]+[·、.．\s-]+", "", raw).strip()
            if min_len <= len(clean) <= max(max_len, 10):
                _add(clean, limit=max(max_len, 10))
            else:
                for tok in re.findall(r"[A-Za-z0-9\u4e00-\u9fa5]{2,10}", clean):
                    if tok not in TAG_STOPWORDS:
                        _add(tok[:10], limit=max(max_len, 10))
                        break
            if len(tags) >= max_tags:
                break

    for fb in fallback_tags:
        if len(tags) >= 8:
            break
        _add(fb)

    return tags[: min(max_tags, 10)]


def extract_episode_num(topic_id: str) -> str:
    m = re.search(r"(\d+)$", (topic_id or "").strip())
    return m.group(1) if m else "<N>"


def render_publish_ready_md(
    *,
    show_type: str,
    show_name: str,
    topic_id: str,
    title_options: list[dict[str, Any]],
    recommended_zone: str,
    recommended_tags: list[str],
    description_text: str,
    chapters: list[dict[str, Any]],
    mp4_path: str = "",
    cover_path: str = "",
    cover_4x3_path: str = "",
    cover_warning: str = "",
    episode_num: Optional[int] = None,
    duration_sec: float = 0.0,
) -> str:
    """Render unified 7-block one-click copyable ``publish_ready.md`` for both shows."""
    ep_num_str = str(episode_num) if episode_num is not None else extract_episode_num(topic_id)
    ch_names = [
        str(c.get("label") or c.get("title") or "").strip()
        for c in chapters
        if (c.get("label") or c.get("title"))
    ]
    lead_topic = ch_names[0] if ch_names else topic_id
    second_topic = ch_names[1] if len(ch_names) > 1 else ""

    if show_type == "guancha":
        pinned_comment = (
            f"看完本期对「{lead_topic}」的拆解，你觉得最难落地的是哪个环节？欢迎在评论区聊聊你身边的真实观察。\n"
            "注：本期全部数字、法条与案例均来自公开一手信源，原始直达链接已附在视频简介区，欢迎核对指正。"
        )
        dynamic_text = (
            f"新片上线！本期《{show_name}》深挖「{lead_topic}」：不靠情绪站队，逐条核对一手通报、法规条文与真实账本，"
            f"把背后的利益链条和可行改良边界一次讲透。完整章节时间轴与直达参考链接见简介，欢迎一起讨论。"
        )
    else:
        highlights = "、".join(ch_names[:3]) if ch_names else lead_topic
        pinned_comment = (
            f"本期 {len(ch_names)} 条读报里，你最关注「{lead_topic}」"
            + (f"还是「{second_topic}」" if second_topic else "")
            + "？欢迎评论区补充一线体感。\n"
            "注：本期全部数据与引文均对照公开一手报道核验，原文直达链接与章节时间轴已放在视频简介。"
        )
        dur_min = max(1, round(duration_sec / 60.0)) if duration_sec and duration_sec > 0 else 10
        dynamic_text = (
            f"本期《{show_name}》已更新！{dur_min} 分钟快速读完 {len(ch_names)} 条重点公共新闻：{highlights}等。"
            "纯干声读报、逐条附一手原文出处与章节跳转，通勤或午休刷完刚好，欢迎留言聊聊你最关心哪一条。"
        )

    lines: list[str] = [
        f"# {show_name} · 一键发布包（`{topic_id}`）",
        "",
        "## 1. 备选标题（3 选 1）",
    ]
    for idx, opt in enumerate(title_options, start=1):
        lines.append(f"{idx}. **[{opt['style']}]**（{opt['chars']} 字）：`{opt['title']}`")

    lines.extend(
        [
            "",
            "## 2. 推荐分区",
            f"- `{recommended_zone}`",
            "",
            "## 3. 一键复制标签（Tags）",
            f"- 单行复制：`{', '.join(recommended_tags)}`",
            "- 逐项清单：" + " / ".join(f"`{t}`" for t in recommended_tags),
            "",
            "## 4. 视频简介（严格 ≤1950 字）",
            "```text",
            description_text.strip(),
            "```",
            "",
            "## 5. 置顶评论草稿",
            "```text",
            pinned_comment,
            "```",
            "",
            "## 6. B 站动态文案",
            "```text",
            dynamic_text,
            "```",
            "",
            "## 7. 交付资产与发片后一键命令",
            f"- **成片**：`{mp4_path or '（未指定）'}`",
            f"- **16:9 封面**：`{cover_path or '（未生成）'}`",
            f"- **4:3 封面**：`{cover_4x3_path or '（未生成）'}`",
        ]
    )
    if cover_warning:
        lines.append(f"- **封面选图告警**：{cover_warning}")
    lines.extend(
        [
            "- **发片后补录 BV 号（直接复制执行）**：",
            "```powershell",
            f".venv\\Scripts\\python.exe -m citeline memory set-bvid --show {show_type} --episode-num {ep_num_str} --bvid <BV...>",
            "```",
            "",
        ]
    )
    return "\n".join(lines)
