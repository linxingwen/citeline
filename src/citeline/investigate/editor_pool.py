"""Fast deterministic high-signal candidate pool exporter for 《引线观察》.

Purpose:
  Runs in O(N) time (<1s on 8k items) with zero external LLM calls:
  1. Applies hard veto rules (hollow meeting releases, memorials, gossip, roundups, high-risk officials);
  2. Scores concrete investigative/accountability/ledger/misconception signals;
  3. Outputs a compact Markdown digest (default top 40) ready for the main agent
     to evaluate with `docs/editorial_selection_principles.md` and pair into juxtaposed episodes.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Iterable, Optional

from citeline.investigate.funnel import (
    _CEREMONY_MEMORIAL_RE,
    _ROUNDUP_DIGEST_RE,
    _ROUTINE_MEETING_RE,
    _SHORTLIST_NOISE_RE,
    _clean_headline_text,
    detect_platform_compliance_warnings,
)
from citeline.schema.models import ActorLevel, UnifiedItem

_VETO_EXTRA_RE = re.compile(
    r"(?:学习贯彻|传达学习|工作会议在.{1,4}召开|联席会议在.{1,4}召开|出席.{0,12}(?:开幕式|闭幕式)|"
    r"致贺信|致慰问信|双开|审查调查|接受调查|落马|被查|被提起公诉.*受贿|私看问题书|搞迷信|"
    r"演唱会|综艺|绯闻|恋情|明星)"
)

_HIGH_SIGNAL_GROUPS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("问责调查", re.compile(r"(?:起底|暗访|调查组|立案调查|提级调查|挂牌督办|通报批评|约谈|问责|处罚|罚款|刑拘|批捕)")),
    ("造假灰产", re.compile(r"(?:造假|虚假|伪造|假货|假直邮|假冒|山寨|潜规则|黑幕|隐秘规则|灰色利益链|利益链|套路|骗保|冒领|欺骗)")),
    ("民生痛点", re.compile(r"(?:缺人|欠薪|欠款|拖欠|裁员|倒闭|关停|停暖|停水|停电|退费|乱收费|拒赔|物业费|法拍房|供暖|看病|大病筹款|善款)")),
    ("制度账本", re.compile(r"(?:集采|原研药|补贴|转移支付|预算|决算|财政|地方债|税收|反补贴|关税|招标|围标|外包|垄断|统一大市场|行政壁垒)")),
    ("考纪公平", re.compile(r"(?:泄题|撞题|重考|违规|冒名|作弊|招投标|公平竞争|检测报告|第三方报告)")),
    ("安全环保", re.compile(r"(?:中毒|污染|环保|停产令|爆炸|事故|遇难|伤亡|食品|病猪|农药|检测)")),
)

_QUANT_RE = re.compile(r"\d+(?:\.\d+)?\s*(?:%|％|亿元|万元|亿|万|元|倍|起|人|名|家|天)")

_PREFERRED_SOURCES = frozenset({
    "澎湃新闻", "界面新闻中国", "界面新闻", "第一财经新闻", "第一财经快讯",
    "新京报国内直连", "财新文章", "联合早报", "中新网国内RSS", "中新网财经RSS",
    "中新网法治RSS", "中新网社会RSS", "国家统计局", "国家医保局新闻直连",
    "商务部新闻发布直连", "市场监管总局", "应急管理部", "最高检", "最高法",
})


@dataclass(frozen=True)
class PoolEntry:
    published_at: str
    source_name: str
    title: str
    url: str
    signals: tuple[str, ...]
    score: float
    body_len: int


def _clean_source(name: str) -> str:
    return re.sub(r"^(?:RSSHub-|DailyHot-)", "", (name or "").strip()).strip()


def _extract_title(item: UnifiedItem) -> str:
    if item.title and item.title.strip():
        return _clean_headline_text(item.title)
    txt = (item.raw_text or "").strip()
    if not txt:
        return ""
    first = _clean_headline_text(txt.splitlines()[0])
    return first[:64]


def _normalize_dedup_key(title: str) -> str:
    cleaned = re.sub(r"^\d+\s+", "", title or "")
    cleaned = re.sub(r"[^\u4e00-\u9fffA-Za-z0-9]+", "", cleaned)
    return cleaned[:12]


def build_editor_pool(
    items: Iterable[UnifiedItem],
    *,
    max_age_days: int = 21,
    limit: int = 40,
    exclude_keywords: tuple[str, ...] = (),
    now: Optional[datetime] = None,
) -> list[PoolEntry]:
    """Deterministically veto fluff and surface top concrete, verifiable candidates in O(N)."""
    items_list = list(items)
    if not items_list:
        return []

    anchor = now
    if anchor is None:
        anchor = max(
            (it.published_at if it.published_at.tzinfo else it.published_at.replace(tzinfo=timezone.utc))
            for it in items_list
        )
    cutoff = anchor - timedelta(days=max_age_days) if max_age_days > 0 else None

    scored: list[PoolEntry] = []
    for it in items_list:
        pub_dt = it.published_at if it.published_at.tzinfo else it.published_at.replace(tzinfo=timezone.utc)
        if cutoff is not None and pub_dt < cutoff:
            continue

        title = _extract_title(it)
        body = (it.raw_text or "").strip()
        if not title or len(body) < 20:
            continue
        if _SHORTLIST_NOISE_RE.search(title) or _SHORTLIST_NOISE_RE.search(body[:200]):
            continue
        if _ROUNDUP_DIGEST_RE.search(title):
            continue
        if _CEREMONY_MEMORIAL_RE.search(title):
            continue
        if _ROUTINE_MEETING_RE.search(title) or _VETO_EXTRA_RE.search(title):
            continue
        if exclude_keywords and any(kw in title for kw in exclude_keywords if kw):
            continue

        comp_warns = detect_platform_compliance_warnings(title, body[:300])
        if any("落马官员" in w for w in comp_warns):
            continue

        probe_text = f"{title}\n{body[:360]}"
        matched_signals = [label for label, pat in _HIGH_SIGNAL_GROUPS if pat.search(probe_text)]
        if not matched_signals:
            continue

        src = _clean_source(it.source_name)
        sc = len(matched_signals) * 2.2
        if any(pat.search(title) for _, pat in _HIGH_SIGNAL_GROUPS):
            sc += 1.6  # Signal in headline itself is much sharper than buried body mention
        if _QUANT_RE.search(f"{title} {body[:260]}"):
            sc += 1.2
        if src in _PREFERRED_SOURCES:
            sc += 1.0
        if it.actor_level in (ActorLevel.CENTRAL_GOV, ActorLevel.LOCAL_GOV):
            sc += 0.6
        if len(body) >= 350:
            sc += 0.8
        # Slight freshness preference inside the 7-21 day fermentation window
        age_days = max(0.0, (anchor - pub_dt).total_seconds() / 86400.0)
        sc += max(0.0, 1.0 - age_days / max(max_age_days, 1))

        scored.append(
            PoolEntry(
                published_at=pub_dt.strftime("%Y-%m-%d"),
                source_name=src,
                title=title,
                url=(it.url or "").strip(),
                signals=tuple(matched_signals),
                score=round(sc, 2),
                body_len=len(body),
            )
        )

    scored.sort(key=lambda e: (e.score, e.published_at, e.body_len), reverse=True)

    deduped: list[PoolEntry] = []
    seen: set[str] = set()
    for entry in scored:
        key = _normalize_dedup_key(entry.title)
        if not key or key in seen:
            continue
        seen.add(key)
        deduped.append(entry)
        if len(deduped) >= limit:
            break
    return deduped


def render_editor_pool_markdown(entries: list[PoolEntry], *, max_age_days: int = 21) -> str:
    """Render compact Markdown pool digest for main-agent editorial selection & juxtaposition."""
    lines = [
        f"# 《引线观察》高信号待选池（近 {max_age_days} 天 · 共 {len(entries)} 条）",
        "",
        "> 已执行一票否决（空壳会议 / 公祭悼念 / 娱乐八卦 / 落马官员实名 / 多条早报合集）。",
        "> 请主模型按 `docs/editorial_selection_principles.md` 的 **7 条硬尺子** 精筛，输出 2–3 组单题或 **双题并置提案**。",
        "",
        "| # | 日期 | 分数 | 信号标签 | 来源 | 标题（直达链接） |",
        "| :---: | :---: | :---: | :--- | :--- | :--- |",
    ]
    for i, e in enumerate(entries, start=1):
        sig = "、".join(e.signals)
        link = f"[{e.title}]({e.url})" if e.url else e.title
        lines.append(f"| {i} | `{e.published_at}` | `{e.score}` | {sig} | {e.source_name} | {link} |")
    lines.append("")
    return "\n".join(lines)
