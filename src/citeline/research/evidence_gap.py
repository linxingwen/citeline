"""Deterministic pre-drafting evidence gap checker for Citeline commentary research.

Scans an episode's ``research_brief.md`` and ``verified_facts.json`` before drafting
and outputs a compact 《证据缺口清单》 covering:
  1. Missing / unchecked items in the 6-dimension full-stack self-check.
  2. Non-article-level, homepage, section-index, redirect-wrapper, aggregator, or invalid URLs.
  3. Factual numbers lacking source attribution or denominator/scope definition.
"""

from __future__ import annotations

import argparse
import json
import re
import urllib.parse
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from citeline.research.fact_gate import AGGREGATOR_DOMAINS, WIKIPEDIA_DOMAINS, _norm_num_str
from citeline.research.url_resolver import is_redirect_wrapper_url

# 6-dimension full-stack intelligence self-check definitions
SIX_DIMENSIONS: tuple[tuple[int, str, str, tuple[str, ...]], ...] = (
    (1, "china_hard_ledger", "中国硬底账", ("中国硬底账", "硬底账", "官方底账")),
    (2, "global_academic", "全球学术/跨国对照", ("全球学术", "全球严肃学术", "国际学术", "跨国对照")),
    (3, "chinese_social_science", "中文社科/纵轴", ("中文社科", "社科/纵轴", "社科与田野")),
    (4, "serious_media", "严肃媒体", ("严肃媒体", "媒体调查")),
    (5, "online_fieldwork", "线上活田野", ("线上活田野", "活田野")),
    (
        6,
        "storm_python_boundary",
        "STORM 红蓝对抗 + Python 算账 + 口径边界",
        ("storm", "红蓝对抗", "python 算账", "python算账", "公开边界", "口径边界"),
    ),
)

_CHECKBOX_ITEM_RE = re.compile(
    r"(?:`?\[([ xX✓✔])\]`?|([✅☑⬜☐❌]))\s*([^|\n｜]+)"
)

_MD_LINK_RE = re.compile(r"\[([^\]]+)\]\(([^)\n]*)\)")
_BARE_URL_RE = re.compile(r"https?://[^\s<>\"'\]\)]+")

_PLACEHOLDER_URL_VALUES: frozenset[str] = frozenset(
    {"", "<url>", "url", "tbd", "todo", "n/a", "na", "none", "null", "无", "待补", "待填", "待核验", "...", "-"}
)

_HOMEPAGE_PATHS: frozenset[str] = frozenset(
    {
        "",
        "/",
        "/index.html",
        "/index.htm",
        "/index.shtml",
        "/index.php",
        "/default.htm",
        "/default.html",
        "/home",
        "/home/",
        "/main",
        "/main/",
    }
)

_SECTION_SEGMENT_NAMES: frozenset[str] = frozenset(
    {
        "news",
        "politics",
        "finance",
        "economy",
        "policy",
        "data",
        "stats",
        "articles",
        "article",
        "list",
        "search",
        "channel",
        "category",
        "topic",
        "topics",
        "zhengce",
        "zhengcefabu",
        "zhengcejiedu",
        "tongjishuju",
        "xinwen",
        "index",
    }
)

_EXTRA_REDIRECT_FRAGMENTS: tuple[str, ...] = (
    "baidu.com/link?",
    "sogou.com/link?",
    "t.cn/",
    "bit.ly/",
    "tinyurl.com/",
)

_PLACEHOLDER_HOSTS: frozenset[str] = frozenset(
    {"example.com", "example.org", "example.net", "localhost", "127.0.0.1", "xxx.com"}
)

# Factual metrics with units (excludes dates/ordinals and editorial outline budgets)
FACTUAL_NUMBER_RE = re.compile(
    r"(?<![A-Za-z0-9_.,])"
    r"((?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?)"
    r"\s*"
    r"(亿元|万元|万件|万人|万所|万辆|万头|万吨|万|亿|元|块钱|块|%|‰|倍|名|例|起|家|"
    r"美元|欧元|港元|日元|平方米|公顷|亩|吨|台|辆|座|份|项|户|"
    r"千卡|kcal|大卡|克|斤|公斤|kg|头)"
)

_RATIO_UNITS: frozenset[str] = frozenset({"%", "‰", "倍"})
_MACRO_AMOUNT_UNITS: frozenset[str] = frozenset(
    {"亿元", "万元", "万件", "万人", "万所", "万辆", "万头", "万吨", "亿", "吨", "美元", "欧元"}
)

_EDITORIAL_WEIGHT_CONTEXT_RE = re.compile(
    r"(?:篇幅|权重|主线|占规划|轮次|第\s*\d+\s*幕|开场反差|降级|出局|背景交代|铺垫|幸存|大维|小夏|85[:：]15|静音测试)"
)

_INLINE_SOURCE_CUE_RE = re.compile(
    r"(?:\[\d+\]|\bF\d+\b|https?://|来源|据|通报|公告|决定|条例|公报|年鉴|研报|报告|实证|统计局|财政部|税务|国务院|测算|监测|调查|平台记录)"
)

_RATIO_SCOPE_CUE_RE = re.compile(
    r"(?:占|分母|口径|同比|环比|比上年|较上年|较|从[^，。；\n]{1,12}(?:到|至|跌到|降至|升至)|→|vs|VS|"
    r"其中|当中|中|全部|总|每|人均|日均|单|按|样本|区间|范围|仅限|基准|基数|对冲|相比|"
    r"19\d\d|20\d\d|全国|全省|全市|全县|地方|城市|经销商|企业|家庭|人口|税率|毛利|渗透率|亏损|倒挂|罚)"
)

_MACRO_SCOPE_CUE_RE = re.compile(
    r"(?:19\d\d|20\d\d|年|月|季|天|全国|全省|全市|全县|地方|首批|全部|累计|总|日均|人均|每|"
    r"口径|分母|该时段|涉案|其中|区间|按|参考|平台|公报|决算|预算|同比|环比)"
)

_TABLE_PLACEHOLDER_CELLS: frozenset[str] = frozenset(
    {"", "-", "--", "—", "...", "…", "待补", "待核验", "待填", "tbd", "todo", "n/a", "na", "无", "none"}
)

_MICRO_ANCHOR_CUE_RE = re.compile(
    r"(?:一顿|一碗|一斤|一升|一袋|一辆|一张(?:账单|发票|小票|收据|工资条|保单|门票)|一户|一个家庭|一家(?:店|口|工厂|企业)|一个人|人均|月薪|日薪|"
    r"学费|餐费|补贴|差价|账单|发票|小票|毛利|成本|单价|元/人|元/月|元/年|元/斤|元/吨|块/斤)"
)
_SCOPE_BOUNDARY_CUE_RE = re.compile(
    r"(?:口径|分母|基期|基准|仅限|不含|不包含|不包括|截至|样本|统计范围|区间|暂未披露|公开边界|口径边界)"
)

_SENTENCE_SPLIT_RE = re.compile(r"[。！？；\n]+")


@dataclass
class SixDimStatus:
    index: int
    key: str
    label: str
    checked: bool
    present: bool

    def to_dict(self) -> dict[str, Any]:
        return {
            "index": self.index,
            "key": self.key,
            "label": self.label,
            "checked": self.checked,
            "present": self.present,
        }


@dataclass
class EvidenceGapItem:
    severity: str  # "FAIL" | "WARN"
    category: str  # "SIX_DIM" | "URL" | "NUMBER_SOURCE" | "NUMBER_SCOPE"
    code: str
    message: str
    location: str = ""
    snippet: str = ""
    suggestion: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "severity": self.severity,
            "category": self.category,
            "code": self.code,
            "message": self.message,
            "location": self.location,
            "snippet": self.snippet,
            "suggestion": self.suggestion,
        }


@dataclass
class EvidenceGapReport:
    passed: bool
    episode_dir: str | None = None
    six_dim_found: bool = False
    six_dim_status: list[SixDimStatus] = field(default_factory=list)
    checked_urls: int = 0
    checked_numbers: int = 0
    gaps: list[EvidenceGapItem] = field(default_factory=list)

    @property
    def fail_count(self) -> int:
        return sum(1 for g in self.gaps if g.severity == "FAIL")

    @property
    def warn_count(self) -> int:
        return sum(1 for g in self.gaps if g.severity == "WARN")

    def to_dict(self) -> dict[str, Any]:
        checked_dims = sum(1 for d in self.six_dim_status if d.checked)
        return {
            "passed": self.passed,
            "episode_dir": self.episode_dir,
            "fail_count": self.fail_count,
            "warn_count": self.warn_count,
            "six_dim_found": self.six_dim_found,
            "six_dim_checked": checked_dims,
            "six_dim_total": len(SIX_DIMENSIONS),
            "six_dim_status": [d.to_dict() for d in self.six_dim_status],
            "checked_urls": self.checked_urls,
            "checked_numbers": self.checked_numbers,
            "gaps": [g.to_dict() for g in self.gaps],
        }

    def to_markdown(self) -> str:
        status_label = "PASS" if self.passed else "FAIL"
        checked_dims = sum(1 for d in self.six_dim_status if d.checked)
        lines: list[str] = [
            "# 证据缺口清单",
            "",
            (
                f"- **结论**：**{status_label}**"
                f"（FAIL: {self.fail_count} ｜ WARN: {self.warn_count}"
                f" ｜ 6维自检: {checked_dims}/{len(SIX_DIMENSIONS)}"
                f" ｜ 核验URL: {self.checked_urls}"
                f" ｜ 核验数字: {self.checked_numbers}）"
            ),
        ]
        if self.episode_dir:
            lines.append(f"- **目录**：`{self.episode_dir}`")
        lines.append("")

        sections = [
            ("1. 6 维自检缺失项", ("SIX_DIM",)),
            ("2. 非文章级直达 URL", ("URL",)),
            ("3. 无来源 / 无分母口径数字", ("NUMBER_SOURCE", "NUMBER_SCOPE")),
        ]
        if any(g.category == "SCOPE_BOUNDARY" for g in self.gaps):
            sections.append(("4. 微观账单锚点与口径边界提示", ("SCOPE_BOUNDARY",)))
        for title, cats in sections:
            lines.append(f"## {title}")
            matched = [g for g in self.gaps if g.category in cats]
            if not matched:
                lines.append("- （无缺口）")
            else:
                for g in matched:
                    loc = f"`{g.location}` — " if g.location else ""
                    snip = f"（片段：`{g.snippet}`）" if g.snippet else ""
                    sug = f" → {g.suggestion}" if g.suggestion else ""
                    lines.append(f"- `[{g.severity}]` {loc}{g.message}{snip}{sug}")
            lines.append("")

        return "\n".join(lines).rstrip() + "\n"


def _check_six_dimensions(brief_text: str) -> tuple[bool, list[SixDimStatus], list[EvidenceGapItem]]:
    """Inspect 6-dimension full-stack self-check checkboxes in research_brief.md."""
    matched_state: dict[int, bool] = {}

    for m in _CHECKBOX_ITEM_RE.finditer(brief_text):
        bracket_mark, emoji_mark, raw_label = m.group(1), m.group(2), m.group(3)
        label_low = raw_label.strip().lower()
        if bracket_mark is not None:
            is_checked = bracket_mark.strip().lower() in ("x", "✓", "✔")
        else:
            is_checked = emoji_mark in ("✅", "☑")

        for idx, _key, _label, aliases in SIX_DIMENSIONS:
            if any(alias in label_low for alias in aliases):
                # Prefer checked=True if duplicated
                matched_state[idx] = matched_state.get(idx, False) or is_checked
                break

    found_any = len(matched_state) > 0
    statuses: list[SixDimStatus] = []
    gaps: list[EvidenceGapItem] = []

    for idx, key, label, _aliases in SIX_DIMENSIONS:
        present = idx in matched_state
        checked = matched_state.get(idx, False)
        statuses.append(SixDimStatus(index=idx, key=key, label=label, checked=checked, present=present))

    if not found_any:
        gaps.append(
            EvidenceGapItem(
                severity="FAIL",
                category="SIX_DIM",
                code="SIX_DIM_SECTION_MISSING",
                message="research_brief.md 顶部缺少「6 维全栈情报完成度自检表」（全部 6 维未登记）",
                location="research_brief.md",
                suggestion="补齐 6 维勾选表，缺项须显式汇报制片人",
            )
        )
        return False, statuses, gaps

    for st in statuses:
        if not st.present:
            gaps.append(
                EvidenceGapItem(
                    severity="FAIL",
                    category="SIX_DIM",
                    code="SIX_DIM_MISSING_ITEM",
                    message=f"6 维自检缺少第 {st.index} 维：{st.label}",
                    location="research_brief.md",
                    suggestion="补充该维度调研并勾选，或向制片人书面说明缺口原因",
                )
            )
        elif not st.checked:
            gaps.append(
                EvidenceGapItem(
                    severity="FAIL",
                    category="SIX_DIM",
                    code="SIX_DIM_UNCHECKED",
                    message=f"6 维自检未完成第 {st.index} 维：{st.label}",
                    location="research_brief.md",
                    suggestion="补采该维度一手信源后勾选 `[x]`，或显式汇报制片人确认豁免",
                )
            )

    return True, statuses, gaps


def _inspect_single_url(raw_url: str, *, location: str, label: str = "") -> EvidenceGapItem | None:
    """Validate a single URL for article-level directness and source quality."""
    cleaned = (raw_url or "").strip()
    prefix = f"{label} " if label else ""

    if cleaned.lower() in _PLACEHOLDER_URL_VALUES:
        return EvidenceGapItem(
            severity="FAIL",
            category="URL",
            code="URL_MISSING",
            message=f"{prefix}缺少文章级直达 URL",
            location=location,
            snippet=cleaned[:80],
            suggestion="补全具体文章/公告/论文的直达链接",
        )

    low = cleaned.lower()
    if is_redirect_wrapper_url(cleaned) or any(frag in low for frag in _EXTRA_REDIRECT_FRAGMENTS):
        return EvidenceGapItem(
            severity="FAIL",
            category="URL",
            code="URL_REDIRECT",
            message=f"{prefix}仍为临时跳转/短链包装地址，非永久直达 URL",
            location=location,
            snippet=cleaned[:100],
            suggestion="先还原为最终文章直达链接（如 `citeline commentary resolve-urls`）",
        )

    if any(ch.isspace() for ch in cleaned) or "..." in cleaned:
        return EvidenceGapItem(
            severity="FAIL",
            category="URL",
            code="URL_INVALID",
            message=f"{prefix}URL 格式无效或包含省略占位符",
            location=location,
            snippet=cleaned[:100],
            suggestion="检查并替换为完整可访问的直达链接",
        )

    parsed = urllib.parse.urlparse(cleaned)
    host = (parsed.hostname or "").lower()
    if parsed.scheme not in ("http", "https") or not host or "." not in host or host in _PLACEHOLDER_HOSTS:
        return EvidenceGapItem(
            severity="FAIL",
            category="URL",
            code="URL_INVALID",
            message=f"{prefix}URL 协议或域名无效",
            location=location,
            snippet=cleaned[:100],
            suggestion="提供以 http/https 开头且域名真实的直达链接",
        )

    norm_path = (parsed.path or "").strip().lower()
    if norm_path in _HOMEPAGE_PATHS and not parsed.query and not parsed.fragment:
        return EvidenceGapItem(
            severity="FAIL",
            category="URL",
            code="URL_HOMEPAGE",
            message=f"{prefix}仅填写了域名首页，非文章级直达 URL",
            location=location,
            snippet=cleaned[:100],
            suggestion="替换为具体文章/公告/统计公报/论文的精确页面链接",
        )

    segments = [seg for seg in norm_path.split("/") if seg]
    if (
        len(segments) == 1
        and not parsed.query
        and not parsed.fragment
        and segments[0] in _SECTION_SEGMENT_NAMES
    ):
        return EvidenceGapItem(
            severity="FAIL",
            category="URL",
            code="URL_SECTION_PAGE",
            message=f"{prefix}仅为频道/栏目列表页，非具体文章直达 URL",
            location=location,
            snippet=cleaned[:100],
            suggestion="定位到具体条目正文页面 URL",
        )

    if any(host == dom or host.endswith("." + dom) for dom in WIKIPEDIA_DOMAINS):
        return EvidenceGapItem(
            severity="FAIL",
            category="URL",
            code="URL_WIKIPEDIA_ENDPOINT",
            message=f"{prefix}不得以 wikipedia.org 作为最终 L1/L2 一手引用源（{host}）",
            location=location,
            snippet=cleaned[:100],
            suggestion="请回溯官方统计机构 / OECD / 学术原件并替换直达链接",
        )

    if any(host == dom or host.endswith("." + dom) for dom in AGGREGATOR_DOMAINS):
        return EvidenceGapItem(
            severity="WARN",
            category="URL",
            code="URL_AGGREGATOR",
            message=f"{prefix}使用了二手聚合站域名（{host}）",
            location=location,
            snippet=cleaned[:100],
            suggestion="建议替换为官网/期刊/白名单严肃媒体一手原链",
        )

    return None


def _check_urls(
    brief_text: str,
    facts_bundle: dict[str, Any] | None,
) -> tuple[int, list[EvidenceGapItem]]:
    """Audit URLs in verified_facts.json and research_brief.md."""
    gaps: list[EvidenceGapItem] = []
    checked = 0
    seen_urls: set[str] = set()

    if facts_bundle is not None:
        for idx, fact in enumerate(facts_bundle.get("facts", []), start=1):
            fid = str(fact.get("id") or f"F{idx}")
            fsrc = str(fact.get("source") or "").strip()
            raw_url = str(fact.get("url") or "").strip()
            checked += 1
            if raw_url:
                seen_urls.add(raw_url)
            label = f"事实条目 {fid} ({fsrc})" if fsrc else f"事实条目 {fid}"
            issue = _inspect_single_url(raw_url, location=f"verified_facts.json:{fid}", label=label)
            if issue is not None:
                gaps.append(issue)

    # Scan research_brief.md for markdown links, bare URLs, and placeholder URL table cells
    in_url_table = False
    url_col_idx: int | None = None
    for line_no, raw_ln in enumerate(brief_text.splitlines(), start=1):
        stripped = raw_ln.strip()

        # Detect markdown tables with a URL column
        if stripped.startswith("|") and stripped.endswith("|"):
            cells = [c.strip() for c in stripped.strip("|").split("|")]
            if not in_url_table:
                for col_i, header in enumerate(cells):
                    if "url" in header.lower() or "直达" in header or "链接" in header:
                        in_url_table = True
                        url_col_idx = col_i
                        break
                continue
            # Skip separator row like | :--- | :--- |
            if all(re.fullmatch(r"[:\-\s]+", c or "-") for c in cells):
                continue
            if url_col_idx is not None and url_col_idx < len(cells):
                cell_val = cells[url_col_idx].strip("` ")
                # If cell contains a markdown link, let the link scanner below handle it
                if not _MD_LINK_RE.search(cell_val) and not _BARE_URL_RE.search(cell_val):
                    if cell_val.lower() in _PLACEHOLDER_URL_VALUES:
                        checked += 1
                        row_id = cells[0] if cells else f"L{line_no}"
                        gaps.append(
                            EvidenceGapItem(
                                severity="FAIL",
                                category="URL",
                                code="URL_MISSING",
                                message=f"底稿事实表条目 {row_id} 缺少文章级直达 URL",
                                location=f"research_brief.md:L{line_no}",
                                snippet=cell_val[:80],
                                suggestion="补全文章级直达 URL 并同步写入 verified_facts.json",
                            )
                        )
        else:
            in_url_table = False
            url_col_idx = None

        # Check markdown links [text](target)
        md_urls_on_line: set[str] = set()
        for lm in _MD_LINK_RE.finditer(stripped):
            link_text = lm.group(1).strip()
            target = lm.group(2).strip()
            # Ignore local repo doc/file links (e.g. docs/..., file:///...)
            if target.startswith(("file://", "./", "../", "#")) or (
                not target.startswith(("http://", "https://"))
                and target.lower() not in _PLACEHOLDER_URL_VALUES
                and ("/" in target or target.endswith((".md", ".py", ".json", ".yaml", ".png")))
            ):
                continue
            md_urls_on_line.add(target)
            if target in seen_urls:
                continue
            seen_urls.add(target)
            checked += 1
            issue = _inspect_single_url(
                target,
                location=f"research_brief.md:L{line_no}",
                label=f"底稿链接 [{link_text[:24]}]",
            )
            if issue is not None:
                gaps.append(issue)

        # Check bare URLs not already covered by markdown links or verified_facts.json
        for um in _BARE_URL_RE.finditer(stripped):
            url = um.group(0).rstrip(".,;，。；)）")
            if url in seen_urls or url in md_urls_on_line:
                continue
            seen_urls.add(url)
            checked += 1
            issue = _inspect_single_url(url, location=f"research_brief.md:L{line_no}", label="底稿链接")
            if issue is not None:
                gaps.append(issue)

    return checked, gaps


def _build_allowed_numbers(facts_bundle: dict[str, Any]) -> tuple[set[str], list[EvidenceGapItem]]:
    """Build normalized number pool from verified_facts.json and flag facts missing source."""
    allowed: set[str] = set()
    gaps: list[EvidenceGapItem] = []

    for idx, fact in enumerate(facts_bundle.get("facts", []), start=1):
        fid = str(fact.get("id") or f"F{idx}")
        src = str(fact.get("source") or "").strip()
        nums = fact.get("numbers", []) or []
        quotes = fact.get("exact_quotes", []) or []

        if (nums or quotes) and not src:
            gaps.append(
                EvidenceGapItem(
                    severity="FAIL",
                    category="NUMBER_SOURCE",
                    code="FACT_MISSING_SOURCE",
                    message=f"事实条目 {fid} 登记了数字/引文但缺少 `source` 来源说明",
                    location=f"verified_facts.json:{fid}",
                    suggestion="补充明确的一手机构/文献/报道名称与发布日期",
                )
            )

        for n in nums:
            allowed.add(_norm_num_str(str(n)))
        for q in quotes:
            for m in re.finditer(r"\d+(?:\.\d+)?", str(q)):
                allowed.add(_norm_num_str(m.group(0)))

    for n in facts_bundle.get("allowed_spoken_numbers", []) or []:
        allowed.add(_norm_num_str(str(n)))

    return allowed, gaps


def _check_numbers(
    brief_text: str,
    facts_bundle: dict[str, Any] | None,
) -> tuple[int, list[EvidenceGapItem]]:
    """Audit factual numbers in research_brief.md for source attribution and denominator/scope."""
    gaps: list[EvidenceGapItem] = []
    allowed_numbers: set[str] = set()
    if facts_bundle is not None:
        allowed_numbers, fact_src_gaps = _build_allowed_numbers(facts_bundle)
        gaps.extend(fact_src_gaps)

    checked_numbers = 0
    seen_unregistered: set[str] = set()
    seen_scope_missing: set[str] = set()

    in_scope_table = False
    scope_col_idx: int | None = None

    for line_no, raw_ln in enumerate(brief_text.splitlines(), start=1):
        stripped = raw_ln.strip()
        if not stripped or stripped.startswith("#") or stripped.startswith("<!--") or stripped.startswith("---"):
            in_scope_table = False
            scope_col_idx = None
            continue

        # Skip checkbox lines
        if _CHECKBOX_ITEM_RE.search(stripped):
            continue

        # Track markdown table with explicit 口径 / 分母 column
        if stripped.startswith("|") and stripped.endswith("|"):
            cells = [c.strip() for c in stripped.strip("|").split("|")]
            if not in_scope_table:
                for col_i, header in enumerate(cells):
                    if "口径" in header or "分母" in header:
                        in_scope_table = True
                        scope_col_idx = col_i
                        break
                # Skip table header row from numeric scan
                if in_scope_table:
                    continue
            elif all(re.fullmatch(r"[:\-\s]+", c or "-") for c in cells):
                continue
            elif scope_col_idx is not None and scope_col_idx < len(cells):
                scope_cell = cells[scope_col_idx].strip()
                row_label = cells[0] if cells else f"L{line_no}"
                if scope_cell.lower() in _TABLE_PLACEHOLDER_CELLS:
                    gaps.append(
                        EvidenceGapItem(
                            severity="FAIL",
                            category="NUMBER_SCOPE",
                            code="TABLE_MISSING_SCOPE",
                            message=f"算账表行 `{row_label[:30]}` 缺少分母口径与来源说明",
                            location=f"research_brief.md:L{line_no}",
                            snippet=stripped[:80],
                            suggestion="写明统计时间、分母口径及对应事实编号",
                        )
                    )
        else:
            in_scope_table = False
            scope_col_idx = None

        # Strip URLs & markdown link targets before scanning numbers
        scan_line = _MD_LINK_RE.sub(r"\1", stripped)
        scan_line = _BARE_URL_RE.sub("", scan_line)

        for sent in _SENTENCE_SPLIT_RE.split(scan_line):
            sent = sent.strip()
            if not sent:
                continue

            for m in FACTUAL_NUMBER_RE.finditer(sent):
                raw_num, unit = m.group(1), m.group(2)
                token = f"{raw_num}{unit}"

                # Skip editorial outline weights (e.g. "篇幅权重 35%", "占规划篇幅 60%–70%", "≤10%")
                local_ctx = sent[max(0, m.start() - 18) : min(len(sent), m.end() + 18)]
                if unit == "%" and _EDITORIAL_WEIGHT_CONTEXT_RE.search(local_ctx):
                    continue

                checked_numbers += 1
                norm_num = _norm_num_str(raw_num)

                # 1) Source attribution check
                if facts_bundle is not None:
                    if norm_num not in allowed_numbers and token not in seen_unregistered:
                        seen_unregistered.add(token)
                        gaps.append(
                            EvidenceGapItem(
                                severity="FAIL",
                                category="NUMBER_SOURCE",
                                code="NUMBER_UNREGISTERED",
                                message=f"数字 `{token}` 未在 verified_facts.json 中登记核验来源",
                                location=f"research_brief.md:L{line_no}",
                                snippet=local_ctx.strip()[:60],
                                suggestion="核实一手来源后补录入 verified_facts.json，否则删去",
                            )
                        )
                else:
                    if not _INLINE_SOURCE_CUE_RE.search(sent) and token not in seen_unregistered:
                        seen_unregistered.add(token)
                        gaps.append(
                            EvidenceGapItem(
                                severity="WARN",
                                category="NUMBER_SOURCE",
                                code="NUMBER_MISSING_SOURCE",
                                message=f"数字 `{token}` 所在句缺少显式来源标注（且未提供 verified_facts.json）",
                                location=f"research_brief.md:L{line_no}",
                                snippet=local_ctx.strip()[:60],
                                suggestion="标注来源编号或提供 verified_facts.json 进行对账",
                            )
                        )

                # 2) Denominator / scope check
                if unit in _RATIO_UNITS:
                    if not _RATIO_SCOPE_CUE_RE.search(sent) and token not in seen_scope_missing:
                        seen_scope_missing.add(token)
                        gaps.append(
                            EvidenceGapItem(
                                severity="WARN",
                                category="NUMBER_SCOPE",
                                code="NUMBER_MISSING_SCOPE",
                                message=f"比例/倍数 `{token}` 缺少分母口径、比较基期或适用范围说明",
                                location=f"research_brief.md:L{line_no}",
                                snippet=local_ctx.strip()[:60],
                                suggestion="补齐分母对象、时间锚点或对比基线",
                            )
                        )
                elif unit in _MACRO_AMOUNT_UNITS:
                    if not _MACRO_SCOPE_CUE_RE.search(sent) and token not in seen_scope_missing:
                        seen_scope_missing.add(token)
                        gaps.append(
                            EvidenceGapItem(
                                severity="WARN",
                                category="NUMBER_SCOPE",
                                code="NUMBER_MISSING_SCOPE",
                                message=f"宏观数值 `{token}` 缺少时间锚点或统计口径/地域范围说明",
                                location=f"research_brief.md:L{line_no}",
                                snippet=local_ctx.strip()[:60],
                                suggestion="写明具体年份/时段、统计口径与覆盖范围",
                            )
                        )

    return checked_numbers, gaps


def _check_micro_anchor_and_boundary(brief_text: str) -> list[EvidenceGapItem]:
    """Lightweight non-blocking WARN hook checking micro-bill anchors and scope boundaries."""
    gaps: list[EvidenceGapItem] = []
    seen_macro: set[tuple[str, str]] = set()
    for m in FACTUAL_NUMBER_RE.finditer(brief_text):
        raw_num, unit = m.group(1), m.group(2)
        if unit in _MACRO_AMOUNT_UNITS:
            seen_macro.add((_norm_num_str(raw_num), unit))
    if len(seen_macro) < 3:
        return gaps

    macro_count = len(seen_macro)
    if not _MICRO_ANCHOR_CUE_RE.search(brief_text):
        gaps.append(
            EvidenceGapItem(
                severity="WARN",
                category="SCOPE_BOUNDARY",
                code="MISSING_MICRO_ANCHOR",
                message=f"底稿含 {macro_count} 处宏观体量指标，但未检出微观账单/个体成本锚点",
                location="research_brief.md",
                suggestion="建议补一条单人/单户/单件可核验账目（如单价、月账单、小票或人均成本）",
            )
        )
    if not _SCOPE_BOUNDARY_CUE_RE.search(brief_text):
        gaps.append(
            EvidenceGapItem(
                severity="WARN",
                category="SCOPE_BOUNDARY",
                code="MISSING_SCOPE_BOUNDARY",
                message=f"底稿含 {macro_count} 处宏观体量指标，但未检出显式口径边界/分母说明",
                location="research_brief.md",
                suggestion="建议补充统计口径、分母对象、时间截至点及排除项（不含/仅限/公开边界）",
            )
        )
    return gaps


def check_evidence_gaps(
    brief_text: str,
    facts_bundle: dict[str, Any] | None = None,
    *,
    episode_dir: str | Path | None = None,
) -> EvidenceGapReport:
    """Run deterministic evidence gap audit on research_brief.md text and verified_facts.json dict."""
    six_dim_found, six_dim_status, six_dim_gaps = _check_six_dimensions(brief_text)
    checked_urls, url_gaps = _check_urls(brief_text, facts_bundle)
    checked_numbers, number_gaps = _check_numbers(brief_text, facts_bundle)
    boundary_gaps = _check_micro_anchor_and_boundary(brief_text)

    gaps = [*six_dim_gaps, *url_gaps, *number_gaps, *boundary_gaps]
    passed = all(g.severity != "FAIL" for g in gaps)
    return EvidenceGapReport(
        passed=passed,
        episode_dir=str(episode_dir) if episode_dir is not None else None,
        six_dim_found=six_dim_found,
        six_dim_status=six_dim_status,
        checked_urls=checked_urls,
        checked_numbers=checked_numbers,
        gaps=gaps,
    )


def audit_episode_evidence_gaps(
    *,
    episode_dir: str | Path | None = None,
    brief_path: str | Path | None = None,
    facts_path: str | Path | None = None,
) -> EvidenceGapReport:
    """Load an episode's research_brief.md + verified_facts.json from disk and audit evidence gaps."""
    ep_path = Path(episode_dir) if episode_dir is not None else None
    b_path = Path(brief_path) if brief_path is not None else (ep_path / "research_brief.md" if ep_path else None)
    f_path = Path(facts_path) if facts_path is not None else (ep_path / "verified_facts.json" if ep_path else None)

    if b_path is None or not b_path.exists():
        raise FileNotFoundError(f"research_brief.md not found: {b_path}")

    brief_text = b_path.read_text(encoding="utf-8-sig")
    facts_bundle: dict[str, Any] | None = None
    if f_path is not None and f_path.exists():
        facts_bundle = json.loads(f_path.read_text(encoding="utf-8-sig"))
    elif facts_path is not None:
        raise FileNotFoundError(f"verified_facts.json not found: {f_path}")

    return check_evidence_gaps(
        brief_text,
        facts_bundle,
        episode_dir=ep_path or b_path.parent,
    )


def _cli(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Deterministic pre-drafting evidence gap checker (《证据缺口清单》)"
    )
    parser.add_argument("--episode-dir", default=None, help="Episode directory containing research_brief.md & verified_facts.json")
    parser.add_argument("--brief", default=None, help="Explicit path to research_brief.md")
    parser.add_argument("--facts", default=None, help="Explicit path to verified_facts.json")
    parser.add_argument("--format", choices=["markdown", "json"], default="markdown", help="Output format")
    parser.add_argument("--out", default=None, help="Optional file path to write the report")
    parser.add_argument("--strict", action="store_true", help="Return exit code 2 if any FAIL gap exists")
    args = parser.parse_args(argv)

    if not args.episode_dir and not args.brief:
        parser.error("Either --episode-dir or --brief is required.")

    report = audit_episode_evidence_gaps(
        episode_dir=args.episode_dir,
        brief_path=args.brief,
        facts_path=args.facts,
    )
    rendered = (
        json.dumps(report.to_dict(), ensure_ascii=False, indent=2)
        if args.format == "json"
        else report.to_markdown()
    )
    if args.out:
        out_path = Path(args.out)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(rendered, encoding="utf-8")
    print(rendered)
    return 2 if (args.strict and not report.passed) else 0


if __name__ == "__main__":
    raise SystemExit(_cli())
