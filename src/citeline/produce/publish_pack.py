"""04_publish: Generate ready-to-publish Bilibili package (description with chapter timestamps & source URLs, audit table, metadata)."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, Optional

from pydantic import BaseModel, Field

from citeline.produce.evidence_shot import clean_media_source_name
from citeline.produce.scriptwriter import VideoScript
from citeline.schema.models import InvestigationBrief, UnifiedItem
from citeline.storage.archive import ArchiveStore
from citeline.storage.snapshots import SnapshotRecord, SnapshotStore


class PublishedSourceEntry(BaseModel):
    """One deduplicated primary source actually cited inside a chapter of the final video."""

    chapter_id: str
    chapter_label: str
    item_id: str
    source_name: str
    title: str
    url: str
    published_date: str = ""
    collected_date: str = ""
    snapshot_path: str = ""
    snapshot_sha256: str = ""
    paywalled: bool = False


class PublishPackResult(BaseModel):
    """Paths and summary stats of the generated Bilibili publish package."""

    publish_dir: str
    description_path: str
    sources_audit_path: str
    meta_path: str
    publish_ready_path: str = ""
    description_chars: int
    chapter_count: int
    source_count: int
    recommended_tags: list[str] = Field(default_factory=list)
    title_options: list[str] = Field(default_factory=list)
    sources: list[PublishedSourceEntry] = Field(default_factory=list)


def _fmt_mmss(seconds: float) -> str:
    total = max(0, int(round(seconds)))
    return f"{total // 60:02d}:{total % 60:02d}"


def _clean_source_name(name: str) -> str:
    cleaned = clean_media_source_name(name)
    cleaned = re.sub(r"[-_（(]全文[)）]?$", "", cleaned).strip()
    return cleaned or "公开信源"


def _clean_article_title(raw: str) -> str:
    s = re.sub(r"\s+", " ", (raw or "").strip())
    if not s:
        return ""
    # Remove leading wire prefixes like "新华社权威快报｜"
    s = re.sub(r"^(?:新华社权威快报|新华述评|界面早报|央视新闻消息)\s*[｜|丨：:]\s*", "", s).strip()
    # Cut trailing WeChat / body-lead tails accidentally glued onto titles
    for marker in ("本文来自微信公众号", "中国官方通报", "新华社星期", "由国家语言资源", "内需，包括投资", "群众身边风腐问题"):
        idx = s.find(marker)
        if idx >= 6:
            s = s[:idx].strip()
    # If title contains a duplicated lead separated by space (e.g. "世界银行上调... 世界银行上调...")
    parts = s.split(" ")
    if len(parts) >= 2 and len(parts[0]) >= 6 and parts[1].startswith(parts[0][:6]):
        s = parts[0]
    # Trim trailing dangling punctuation or ellipsis
    s = s.rstrip("，,、：:… ")
    if len(s) > 42:
        s = s[:41].rstrip("，,、：: ") + "…"
    return s


def _derive_article_title(item: UnifiedItem, snap: Optional[SnapshotRecord]) -> str:
    raw = (item.title or "").strip()
    if not raw and snap and snap.page_title and "\ufffd" not in snap.page_title:
        raw = snap.page_title.strip()
        # Strip trailing site/channel suffixes like " - 澎湃新闻", "_直击现场_澎湃新闻", "_财新mini+"
        for _ in range(2):
            raw = re.split(r"\s*[-_|—–]\s*(?=[^-_|—–]{2,18}$)", raw, maxsplit=1)[0].strip()
    if not raw or "\ufffd" in raw:
        txt = re.sub(r"【[^】]{1,16}】", "", item.raw_text or "")
        txt = re.sub(r"\s+", " ", txt).strip()
        first = re.split(r"[。！？\n]", txt, maxsplit=1)[0].strip()
        raw = first[:42]
    return _clean_article_title(raw)


def _extract_chapter_timestamps(manifest: dict[str, Any]) -> list[dict[str, Any]]:
    chapters = list(manifest.get("chapters") or [])
    sentences = list(manifest.get("sentences") or [])
    first_start: dict[str, float] = {}
    for s in sentences:
        cid = str(s.get("chapter_id") or "")
        if cid and cid not in first_start:
            first_start[cid] = float(s.get("a") or 0.0)
    out: list[dict[str, Any]] = []
    for idx, ch in enumerate(chapters):
        cid = str(ch.get("chapter_id") or "")
        sec = 0.0 if idx == 0 else first_start.get(cid, 0.0)
        out.append(
            {
                "chapter_id": cid,
                "label": str(ch.get("label") or ch.get("title") or cid),
                "title": str(ch.get("title") or ch.get("label") or cid),
                "start_sec": round(sec, 2),
                "timestamp": _fmt_mmss(sec),
            }
        )
    return out


def _collect_cited_sources(
    script: VideoScript,
    manifest: dict[str, Any],
    stores: list[ArchiveStore],
) -> list[PublishedSourceEntry]:
    chapter_labels = {
        str(c.get("chapter_id") or ""): str(c.get("label") or c.get("title") or c.get("chapter_id") or "")
        for c in (manifest.get("chapters") or [])
    }
    snap_stores = [SnapshotStore(st.root_dir) for st in stores]

    def _lookup(item_id: str) -> tuple[Optional[UnifiedItem], Optional[SnapshotRecord], Optional[Path]]:
        for st, sst in zip(stores, snap_stores):
            it = st.get(item_id)
            if it is not None:
                snap = sst.get_snapshot(item_id)
                spath = sst.snapshot_path(item_id)
                return it, snap, spath
        return None, None, None

    seen: set[tuple[str, str]] = set()
    entries: list[PublishedSourceEntry] = []
    for ln in script.lines:
        item_id = (ln.evidence_item_id or "").strip()
        if not item_id:
            continue
        cid = ln.chapter_id or "main"
        item, snap, spath = _lookup(item_id)
        if item is None:
            continue
        dedup_key = (cid, item.url.strip() or item.item_id)
        if dedup_key in seen:
            continue
        seen.add(dedup_key)
        entries.append(
            PublishedSourceEntry(
                chapter_id=cid,
                chapter_label=chapter_labels.get(cid, cid),
                item_id=item.item_id,
                source_name=_clean_source_name(item.source_name),
                title=_derive_article_title(item, snap),
                url=item.url,
                published_date=item.published_at.strftime("%Y-%m-%d") if item.published_at else "",
                collected_date=item.collected_at.strftime("%Y-%m-%d") if item.collected_at else "",
                snapshot_path=str(spath) if spath else "",
                snapshot_sha256=(snap.sha256[:12] if snap else ""),
                paywalled=bool(snap.paywalled) if snap else False,
            )
        )
    return entries


def _render_bilibili_description(
    *,
    show_name: str,
    title: str,
    chapters: list[dict[str, Any]],
    sources: list[PublishedSourceEntry],
    related_prior_episodes: Optional[list[dict[str, str]]] = None,
    max_chars: int = 1950,
) -> str:
    def _build(title_limit: int) -> str:
        lines: list[str] = []
        clean_title = title[len(show_name) :].lstrip(" ：:|-") if title.startswith(show_name) else title
        lines.append(f"【{show_name}】{clean_title}")
        lines.append("本期所有事实陈述均对应公开一手信源，以下为精确章节时间轴与逐条原始出处链接：")
        lines.append("")
        if chapters:
            lines.append("【章节导航】")
            for ch in chapters:
                lines.append(f"{ch['timestamp']} {ch['label']}")
            lines.append("")

        lines.append("【本期信源与原始链接】")
        by_ch: dict[str, list[PublishedSourceEntry]] = {}
        for src in sources:
            by_ch.setdefault(src.chapter_id, []).append(src)

        ch_order = [c["chapter_id"] for c in chapters] or list(by_ch.keys())
        label_map = {c["chapter_id"]: c["label"] for c in chapters}
        for cid in ch_order:
            group = by_ch.get(cid) or []
            if not group:
                continue
            lines.append(f"[{label_map.get(cid, cid)}]")
            for src in group:
                date_tag = f" (抓取:{src.collected_date})" if src.collected_date else ""
                if title_limit > 0 and src.title:
                    t = src.title if len(src.title) <= title_limit else (src.title[: title_limit - 1] + "…")
                    lines.append(f"- {src.source_name}《{t}》 {src.url}{date_tag}")
                else:
                    lines.append(f"- {src.source_name}: {src.url}")
        if related_prior_episodes:
            lines.append("")
            lines.append("【相关往期回顾】")
            for ref in related_prior_episodes[:3]:
                ep_t = ref.get("episode_title") or ref.get("episode_id") or ""
                pr_t = ref.get("prior_topic_title") or ""
                if ep_t and pr_t:
                    lines.append(f"- 《{ep_t}》：{pr_t[:28]}")
        return "\n".join(lines).strip() + "\n"

    for limit in (34, 18, 0):
        candidate = _build(limit)
        if len(candidate) <= max_chars:
            return candidate
    # Hard safety cap so it never exceeds Bilibili's 2000-char limit
    return _build(0)[: max_chars - 24].rstrip() + "\n（完整信源见本地留档）\n"


def _render_sources_audit_md(
    *,
    title: str,
    chapters: list[dict[str, Any]],
    sources: list[PublishedSourceEntry],
) -> str:
    lines: list[str] = [
        f"# 本期一手信源与防删稿留档清单 — {title}",
        "",
        "## 章节时间轴",
        "",
    ]
    for ch in chapters:
        lines.append(f"- `{ch['timestamp']}` **{ch['label']}** — {ch['title']}")
    lines.extend(
        [
            "",
            "## 逐条信源审计表",
            "",
            "| 章节 | 媒体信源 | 标题 | 原始链接 | 发布日期 | 抓取日期 | 本地快照 | SHA-256 | 付费墙 |",
            "| :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- |",
        ]
    )
    for src in sources:
        snap_cell = Path(src.snapshot_path).name if src.snapshot_path else "未留档"
        pw_cell = "是" if src.paywalled else "否"
        safe_title = src.title.replace("|", "\\|")
        lines.append(
            f"| {src.chapter_label} | {src.source_name} | {safe_title} | {src.url} | "
            f"{src.published_date} | {src.collected_date} | `{snap_cell}` | `{src.snapshot_sha256}` | {pw_cell} |"
        )
    return "\n".join(lines).strip() + "\n"


_TOPIC_KEYWORD_DICT: tuple[tuple[str, str], ...] = (
    ("养老金", "养老金"),
    ("世行", "世界银行"),
    ("世界银行", "世界银行"),
    ("增速", "宏观经济"),
    ("经济", "宏观经济"),
    ("基层", "基层治理"),
    ("整治", "反腐整治"),
    ("腐败", "反腐整治"),
    ("京津冀", "京津冀"),
    ("创新联合体", "科技创新"),
    ("汉语盘点", "汉语盘点"),
    ("人工智能", "人工智能"),
    ("病猪", "食品安全"),
    ("屠宰", "食品安全"),
    ("食安", "食品安全"),
    ("消费税", "财税改革"),
    ("医保", "医疗保障"),
    ("坠亡", "公共安全"),
    ("商场", "公共安全"),
    ("补贴", "财政补贴"),
    ("监管", "行业监管"),
    ("司法", "法治社会"),
    ("楼市", "房地产"),
    ("房地产", "房地产"),
)


def _build_recommended_tags(
    *,
    show_name: str,
    chapters: list[dict[str, Any]],
    extra_texts: Optional[list[str]] = None,
    default_seeds: tuple[str, ...] = ("资讯", "社会热点", "新闻解读"),
    max_tags: int = 10,
) -> list[str]:
    """Generate 8-10 crisp Bilibili tags (all <=8 chars; never dump >=8-char chapter sentences)."""
    tags: list[str] = []

    def _add(t: str) -> None:
        s = re.sub(r"[\s#【】《》“”\"'：:，,。！？?!]+", "", (t or "").strip())
        if 2 <= len(s) <= 8 and s not in tags:
            tags.append(s)

    for seed in (show_name, *default_seeds):
        _add(seed)

    corpus = " ".join(
        [str(ch.get("label") or "") + " " + str(ch.get("title") or "") for ch in chapters]
        + [str(t or "") for t in (extra_texts or [])]
    )
    for kw, tag in _TOPIC_KEYWORD_DICT:
        if kw in corpus:
            _add(tag)
        if len(tags) >= max_tags:
            break

    # Extract concise entity/noun chunks (2-6 chars) from chapter labels if still below 8 tags
    if len(tags) < 8:
        for ch in chapters:
            raw = str(ch.get("label") or ch.get("title") or "").strip()
            clean = re.sub(r"^[一二三四五六七八九十\d]+[·、.．\s-]+", "", raw).strip()
            if 2 <= len(clean) <= 7:
                _add(clean)
            else:
                for tok in re.findall(r"[\u4e00-\u9fa5]{2,5}", clean):
                    if tok not in ("今年", "明年", "我国", "全国", "有关", "进行", "发布", "揭晓", "上调", "提高"):
                        _add(tok)
                        break
            if len(tags) >= max_tags:
                break

    for fallback in ("时事评论", "财经观察", "民生政策", "公共治理", "深度解析"):
        if len(tags) >= 8:
            break
        _add(fallback)

    return tags[: min(max_tags, 10)]


def _build_title_options(
    *,
    show_name: str,
    base_title: str,
    chapters: list[dict[str, Any]],
    override_titles: Optional[list[str]] = None,
    is_commentary: bool = False,
) -> list[dict[str, Any]]:
    """Build 3 distinct Bilibili title options with character counts (never bare date)."""
    if override_titles:
        cleaned = [t.strip() for t in override_titles if t and t.strip()][:3]
        if cleaned:
            labels = ["精修主推", "备选风格二", "备选风格三"]
            return [
                {"style": labels[i] if i < len(labels) else f"备选{i+1}", "title": t, "chars": len(t)}
                for i, t in enumerate(cleaned)
            ]

    ch_labels = [str(c.get("label") or c.get("title") or "").strip() for c in chapters if (c.get("label") or c.get("title"))]
    if is_commentary:
        core = re.sub(r"^《[^》]+》\s*", "", base_title).strip() or (ch_labels[0] if ch_labels else "深度观察")
        t1 = f"【{show_name}】{core}"[:48]
        t2 = f"{core}：背后的真实账本与制度漏洞｜{show_name}"[:48]
        t3 = f"为什么{core[:18]}反复发生？一层层拆透背后机制｜{show_name}"[:48]
    else:
        p1 = ch_labels[0] if len(ch_labels) >= 1 else base_title
        p2 = ch_labels[1] if len(ch_labels) >= 2 else ""
        p3 = ch_labels[2] if len(ch_labels) >= 3 else ""
        p4 = ch_labels[3] if len(ch_labels) >= 4 else ""
        hot_pair = "；".join(x for x in (p3 or p1, p4 or p2, p1 if p3 else "") if x)
        t1 = f"【{show_name}】{hot_pair}"[:48]
        macro_pair = "，".join(x for x in (p1, p2, p3) if x)
        t2 = f"{macro_pair}｜{show_name}"[:48]
        q_lead = p3 or p1
        q_sub = p4 or p2 or "背后有何信号"
        t3 = f"{q_lead}之后，{q_sub}？本期硬核读报一次说清｜{show_name}"[:48]

    return [
        {"style": "核心反差 / 热点直击", "title": t1, "chars": len(t1)},
        {"style": "宏观 + 民生组合", "title": t2, "chars": len(t2)},
        {"style": "悬念提问式", "title": t3, "chars": len(t3)},
    ]


def _extract_episode_num(topic_id: str) -> str:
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
) -> str:
    """Render unified 7-block one-click copyable publish_ready.md for both 《引线简报》 and 《引线观察》."""
    ep_num_str = str(episode_num) if episode_num is not None else _extract_episode_num(topic_id)
    ch_names = [str(c.get("label") or c.get("title") or "").strip() for c in chapters if (c.get("label") or c.get("title"))]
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
        dynamic_text = (
            f"本期《{show_name}》已更新！5 分钟快速读完 {len(ch_names)} 条重点公共新闻：{highlights}等。"
            "纯干声读报、逐条附一手原文出处与章节跳转，通勤或午休刷完刚好，欢迎留言聊聊你最关心哪一条。"
        )

    lines: list[str] = [
        f"# {show_name} · 一键发布包（`{topic_id}`）",
        "",
        "## 1. 备选标题（3 选 1）",
    ]
    for idx, opt in enumerate(title_options, start=1):
        lines.append(f"{idx}. **[{opt['style']}]**（{opt['chars']} 字）：`{opt['title']}`")

    lines.extend([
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
    ])
    if cover_warning:
        lines.append(f"- **封面选图告警**：{cover_warning}")
    lines.extend([
        "- **发片后补录 BV 号（直接复制执行）**：",
        "```powershell",
        f".venv\\Scripts\\python.exe -m citeline memory set-bvid --show {show_type} --episode-num {ep_num_str} --bvid <BV...>",
        "```",
        "",
    ])
    return "\n".join(lines)


def generate_publish_pack(
    *,
    script: VideoScript,
    manifest: dict[str, Any],
    briefs_and_stores: list[tuple[InvestigationBrief, ArchiveStore]],
    out_dir: Path,
    mp4_path: Optional[Path] = None,
    cover_path: Optional[Path] = None,
    cover_4x3_path: Optional[Path] = None,
    cover_warning: Optional[str] = None,
    title_options_override: Optional[list[str]] = None,
    max_description_chars: int = 1950,
) -> PublishPackResult:
    """Build ready-to-publish Bilibili description, full source audit table, publish_ready.md, and publish metadata JSON."""
    publish_dir = out_dir / "publish_pack"
    publish_dir.mkdir(parents=True, exist_ok=True)

    # Deduplicate stores by resolved root_dir
    seen_roots: set[Path] = set()
    stores: list[ArchiveStore] = []
    for _, st in briefs_and_stores:
        rp = st.root_dir.resolve()
        if rp not in seen_roots:
            seen_roots.add(rp)
            stores.append(st)

    chapters = _extract_chapter_timestamps(manifest)
    sources = _collect_cited_sources(script, manifest, stores)
    show_name = str(manifest.get("show_name") or "引线简报")
    title = str(manifest.get("title") or script.title)

    related_prior: list[dict[str, str]] = []
    try:
        from citeline.investigate.continuity import collect_related_prior_episodes

        if out_dir.parent.parent.name == "studio_episodes":
            related_prior = collect_related_prior_episodes(
                [b for b, _ in briefs_and_stores],
                episodes_root=out_dir.parent.parent,
                exclude_episode_id=out_dir.parent.name,
            )
    except Exception:
        related_prior = []

    desc_text = _render_bilibili_description(
        show_name=show_name,
        title=title,
        chapters=chapters,
        sources=sources,
        related_prior_episodes=related_prior,
        max_chars=max_description_chars,
    )
    desc_path = publish_dir / "bilibili_description.txt"
    desc_path.write_text(desc_text, encoding="utf-8")

    audit_md = _render_sources_audit_md(title=title, chapters=chapters, sources=sources)
    audit_path = publish_dir / "sources_audit.md"
    audit_path.write_text(audit_md, encoding="utf-8")

    recommended_zone = "资讯 · 社会"
    recommended_tags = _build_recommended_tags(
        show_name=show_name,
        chapters=chapters,
        extra_texts=[b.title for b, _ in briefs_and_stores],
    )
    title_opts = _build_title_options(
        show_name=show_name,
        base_title=title,
        chapters=chapters,
        override_titles=title_options_override,
        is_commentary=False,
    )
    ready_md = render_publish_ready_md(
        show_type="jianbao",
        show_name=show_name,
        topic_id=script.topic_id,
        title_options=title_opts,
        recommended_zone=recommended_zone,
        recommended_tags=recommended_tags,
        description_text=desc_text,
        chapters=chapters,
        mp4_path=str(mp4_path) if mp4_path else "",
        cover_path=str(cover_path) if cover_path else "",
        cover_4x3_path=str(cover_4x3_path) if cover_4x3_path else "",
        cover_warning=cover_warning or "",
    )
    ready_path = publish_dir / "publish_ready.md"
    ready_path.write_text(ready_md, encoding="utf-8")

    meta_payload = {
        "topic_id": script.topic_id,
        "show_name": show_name,
        "title": title,
        "title_options": title_opts,
        "recommended_zone": "资讯",
        "recommended_subzone": recommended_zone,
        "recommended_tags": recommended_tags,
        "duration": manifest.get("duration"),
        "mp4_path": str(mp4_path) if mp4_path else "",
        "cover_path": str(cover_path) if cover_path else "",
        "cover_4x3_path": str(cover_4x3_path) if cover_4x3_path else "",
        "cover_warning": cover_warning or "",
        "description_path": str(desc_path),
        "publish_ready_path": str(ready_path),
        "sources_audit_path": str(audit_path),
        "description_chars": len(desc_text),
        "chapters": chapters,
        "source_count": len(sources),
        "sources": [s.model_dump() for s in sources],
    }
    meta_path = publish_dir / "publish_meta.json"
    meta_path.write_text(json.dumps(meta_payload, ensure_ascii=False, indent=2), encoding="utf-8")

    return PublishPackResult(
        publish_dir=str(publish_dir),
        description_path=str(desc_path),
        sources_audit_path=str(audit_path),
        meta_path=str(meta_path),
        publish_ready_path=str(ready_path),
        description_chars=len(desc_text),
        chapter_count=len(chapters),
        source_count=len(sources),
        recommended_tags=recommended_tags,
        title_options=[o["title"] for o in title_opts],
        sources=sources,
    )
