"""Deterministic fact, quote, number, and arithmetic gate for Citeline commentary scripts.

Bridges the strict closed-book grounding of Reference-Info (引线简报) into long-form
commentary scripts (大维 × 小夏):
  - Fact layer (direct quotes, hard numbers, arithmetic) is hard-locked by code.
  - Reasoning/editorial layer stays free for cross-source synthesis and AI 4-editor review.
"""

from __future__ import annotations

import argparse
import ast
import json
import operator
import re
import urllib.parse
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from citeline.research.url_resolver import is_redirect_wrapper_url

# Matches numeric tokens tied to factual units/metrics (excludes bare rhetorical ordinals like "第一", "三个老师").
NUMBER_WITH_UNIT_RE = re.compile(
    r"(?<![A-Za-z0-9_.,])"
    r"((?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?)"
    r"\s*"
    r"(亿元|万元|万件|万人|万所|万|亿|元|块钱|块|毛|分|%|‰|倍|岁半|岁|名|例|起|次|家|"
    r"美元|欧元|港元|日元|平方米|公顷|亩|吨|台|辆|座|份|项|户|"
    r"千卡|kcal|大卡|克|g|斤|公斤|kg|分钟|秒|小时|年|月|日|号令|号|条|所|件)"
)

# Secondary news-aggregator domains that should trigger a WARN urging primary-source replacement
AGGREGATOR_DOMAINS: tuple[str, ...] = (
    "sohu.com",
    "163.com",
    "donews.com",
    "baijiahao.baidu.com",
    "toutiao.com",
    "sina.cn",
)

# Encyclopedia endpoints disallowed as final L1/L2 primary citations (must trace back to primary sources)
WIKIPEDIA_DOMAINS: tuple[str, ...] = (
    "wikipedia.org",
)

# Micro-bill anchor & scope-boundary cues (lightweight non-blocking WARN hook for macro-heavy scripts)
_MICRO_ANCHOR_UNITS: frozenset[str] = frozenset(
    {"亿元", "万元", "万件", "万人", "万所", "万辆", "万头", "万吨", "亿", "万"}
)
_MICRO_ANCHOR_RE = re.compile(
    r"(?:一顿|一碗|一斤|一升|一袋|一辆|一张(?:账单|发票|小票|收据|工资条|保单|门票)|一户|一个家庭|一家(?:店|口|工厂|企业)|一个人|人均|月薪|日薪|"
    r"学费|餐费|补贴|差价|账单|发票|小票|毛利|成本|单价|元/人|元/月|元/年|元/斤|元/吨|块/斤)"
)
_SCOPE_BOUNDARY_RE = re.compile(
    r"(?:口径|分母|基期|基准|仅限|不含|不包含|不包括|截至|样本|统计范围|区间|暂未披露|公开边界|口径边界)"
)

# High-frequency Chinese AI-cliché / mechanical prose patterns (emits STYLE WARN for human/editor review).
# Synthesized from open-source Chinese De-AI guides (Humanizer-zh, plainspoken-writing, anti-vibe-writing)
# while strictly avoiding false positives on legitimate fiscal/legal/policy terminology.
AI_CLICHE_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "咨询/研报大词",
        re.compile(
            r"(?:底层逻辑|底层教训|赋能|组合拳|制度错位|安全冗余|生态约束|万能胶|"
            r"直接抓手|核心抓手|重要抓手|有力抓手|撬动|前置硬锁|票表比对闭环|计税基数|"
            r"里程碑式|深刻变革|生动写照|全方位|多维度|注入强劲动能|谱写[^，。！？]{0,4}篇章)"
        ),
    ),
    (
        "假深刻万能动词",
        re.compile(r"(?:折射出|深刻彰显|充分彰显|深刻体现)"),
    ),
    (
        "废话过渡/写稿自白腔",
        re.compile(
            r"(?:值得一提的是|不可否认的是|毫无疑问|总而言之|综上所述|归根结底|说到底|"
            r"先说结论|实事求是地说|这里不能一概而论|答案一目了然|这就有意思了|"
            r"背后有一条[^，。！？]{0,12}(?:规律|逻辑)|"
            r"补一句严谨的口径|严谨交代一个[^，。！？]{1,8}|先交代一个[^，。！？]{1,8})"
        ),
    ),
    (
        "人机开场/自媒体腔",
        re.compile(
            r"(?:撕掉滤镜|把[^，。！？]{0,14}摆上桌面|把时间轴拉回|下一盘什么棋|算一道账|看清了吗|"
            r"让我们拭目以待|共同见证|对此[^，。！？]{0,6}你怎么看)"
        ),
    ),
    (
        "机械对仗/假两难",
        re.compile(
            r"(?:从来不是[^。！？]{2,36}而是|不仅[是要]?[^。！？]{2,32}更是|"
            r"与其说[^。！？]{2,32}不如说|一方面[^。！？]{4,95}另一方面)"
        ),
    ),
    (
        "书面嵌套破折号",
        re.compile(r"——[^。！？\n]{4,40}——"),
    ),
)

# Chinese double-quoted spans
QUOTE_RE = re.compile(r"“([^”]+)”")

# Spoken-clarity STYLE WARN helpers (non-blocking, low false positive)
_REFERENCES_HEADING_RE = re.compile(r"^\s*#{1,6}\s*(?:参考(?:文献|资料|来源)|References)\b", re.IGNORECASE)
_SPEAKER_PREFIX_RE = re.compile(r"^\s*\*{0,2}(?:沈清|大维|小夏)\*{0,2}[：:]\s*")
_MD_LINK_RE = re.compile(r"\[([^\]]+)\]\([^)]+\)")
_CITATION_TAG_RE = re.compile(r"\[\d+\]")
_CLAUSE_SPLIT_RE = re.compile(r"[，。！？；：、…\n,.;:!?—]+")
_SENTENCE_SPLIT_RE = re.compile(r"[。！？\n]+")
_SPOKEN_PAREN_RE = re.compile(r"（([^（）\n]{6,})）")
_DATE_OR_ORDINAL_UNITS: frozenset[str] = frozenset({"年", "月", "日", "号令", "号", "条"})
_WRITTEN_ATTRIBUTION_RE = re.compile(
    r"(?:根据|数据显示|报告指出|报告显示|统计显示|资料显示|研究表明)"
)
_LONG_LEFT_MODIFIER_RE = re.compile(r"[^，。！？；：\n]{2,}的[^，。！？；：\n]{2,}的[^，。！？；：\n]{2,}的")

SPOKEN_MAX_UNPUNCTUATED_CLAUSE_CHARS = 38
SPOKEN_MAX_NUMBERS_PER_SENTENCE = 3
SPOKEN_MIN_CHARS_FOR_DENSITY_CHECK = 1500
SPOKEN_MAX_ATTRIBUTION_CUES_PER_1K = 1.5
SPOKEN_MAX_NUMBERS_PER_1K = 14.0


def _iter_spoken_lines(script_text: str) -> list[tuple[int, str]]:
    """Return (body_line_no, cleaned_spoken_line) pairs for spoken-clarity checks.

    Mirrors body_lines numbering while skipping headings, blockquotes, HTML comments,
    markdown tables/rules, URL-only/bibliography lines, and everything under a
    References heading.
    """
    spoken: list[tuple[int, str]] = []
    body_line_no = 0
    in_references = False
    for raw_ln in script_text.splitlines():
        stripped = raw_ln.strip()
        if _REFERENCES_HEADING_RE.match(stripped):
            in_references = True
            continue
        if stripped.startswith("#") or stripped.startswith(">"):
            continue
        body_line_no += 1
        if in_references or not stripped:
            continue
        if stripped.startswith("<!--") or stripped.startswith("---") or stripped.startswith("|"):
            continue
        if "http://" in stripped or "https://" in stripped:
            continue
        cleaned = _SPEAKER_PREFIX_RE.sub("", stripped)
        cleaned = _MD_LINK_RE.sub(r"\1", cleaned)
        cleaned = _CITATION_TAG_RE.sub("", cleaned)
        cleaned = cleaned.replace("**", "").strip()
        if cleaned:
            spoken.append((body_line_no, cleaned))
    return spoken

# Safe AST evaluator for arithmetic assertions
_SAFE_BINOPS: dict[type[ast.AST], Any] = {
    ast.Add: operator.add,
    ast.Sub: operator.sub,
    ast.Mult: operator.mul,
    ast.Div: operator.truediv,
    ast.FloorDiv: operator.floordiv,
    ast.Mod: operator.mod,
    ast.Pow: operator.pow,
}
_SAFE_CMPOPS: dict[type[ast.AST], Any] = {
    ast.Eq: operator.eq,
    ast.NotEq: operator.ne,
    ast.Lt: operator.lt,
    ast.LtE: operator.le,
    ast.Gt: operator.gt,
    ast.GtE: operator.ge,
}
_SAFE_FUNCS: dict[str, Any] = {
    "round": round,
    "abs": abs,
    "min": min,
    "max": max,
}


def _safe_eval(node: ast.AST) -> Any:
    if isinstance(node, ast.Expression):
        return _safe_eval(node.body)
    if isinstance(node, ast.Constant) and isinstance(node.value, (int, float, bool)):
        return node.value
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, (ast.UAdd, ast.USub)):
        val = _safe_eval(node.operand)
        return +val if isinstance(node.op, ast.UAdd) else -val
    if isinstance(node, ast.BinOp) and type(node.op) in _SAFE_BINOPS:
        return _SAFE_BINOPS[type(node.op)](_safe_eval(node.left), _safe_eval(node.right))
    if isinstance(node, ast.BoolOp):
        if isinstance(node.op, ast.And):
            return all(bool(_safe_eval(v)) for v in node.values)
        if isinstance(node.op, ast.Or):
            return any(bool(_safe_eval(v)) for v in node.values)
    if isinstance(node, ast.Compare):
        left = _safe_eval(node.left)
        for op, comp in zip(node.ops, node.comparators):
            if type(op) not in _SAFE_CMPOPS:
                raise ValueError(f"Unsupported comparison operator: {type(op).__name__}")
            right = _safe_eval(comp)
            if not _SAFE_CMPOPS[type(op)](left, right):
                return False
            left = right
        return True
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id in _SAFE_FUNCS:
        args = [_safe_eval(a) for a in node.args]
        return _SAFE_FUNCS[node.func.id](*args)
    raise ValueError(f"Unsupported expression node: {type(node).__name__}")


def eval_safe_assertion(expr: str) -> bool:
    """Safely evaluate a pure arithmetic/comparison assertion without exec/eval."""
    tree = ast.parse(expr, mode="eval")
    result = _safe_eval(tree)
    return bool(result)


def _norm_text(s: str) -> str:
    return re.sub(r"\s+", "", s).replace("，", ",").replace("。", ".").strip().rstrip(".")


def _norm_num_str(num_str: str) -> str:
    try:
        val = float(num_str.replace(",", ""))
        if val.is_integer():
            return str(int(val))
        return f"{val:g}"
    except ValueError:
        return num_str.replace(",", "").strip()


@dataclass
class GateIssue:
    severity: str  # "FAIL" | "WARN"
    category: str  # "QUOTE" | "NUMBER" | "ARITHMETIC" | "EVIDENCE"
    message: str
    snippet: str = ""


@dataclass
class GateReport:
    passed: bool
    checked_quotes: int = 0
    checked_numbers: int = 0
    checked_assertions: int = 0
    issues: list[GateIssue] = field(default_factory=list)
    style_metrics: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "passed": self.passed,
            "checked_quotes": self.checked_quotes,
            "checked_numbers": self.checked_numbers,
            "checked_assertions": self.checked_assertions,
            "fail_count": sum(1 for i in self.issues if i.severity == "FAIL"),
            "warn_count": sum(1 for i in self.issues if i.severity == "WARN"),
            "style_metrics": self.style_metrics,
            "issues": [
                {
                    "severity": i.severity,
                    "category": i.category,
                    "message": i.message,
                    "snippet": i.snippet,
                }
                for i in self.issues
            ],
        }


def compute_style_metrics(script_text: str, *, ai_cliche_count: int = 0, style_warn_count: int = 0) -> dict[str, Any]:
    """Compute quantitative spoken-style and De-AI metrics for a commentary script."""
    spoken_lines = _iter_spoken_lines(script_text)
    total_chars = 0
    clause_lens: list[int] = []
    sent_lens: list[int] = []
    written_attr_count = 0
    metric_count = 0
    long_left_mod_count = 0

    for _, ln in spoken_lines:
        non_quote = QUOTE_RE.sub("", ln)
        total_chars += len(re.sub(r"\s+", "", ln))
        written_attr_count += len(_WRITTEN_ATTRIBUTION_RE.findall(non_quote))
        long_left_mod_count += len(_LONG_LEFT_MODIFIER_RE.findall(non_quote))
        for seg in _CLAUSE_SPLIT_RE.split(non_quote):
            c = re.sub(r"\s+", "", seg)
            if len(c) >= 2:
                clause_lens.append(len(c))
        for sent in _SENTENCE_SPLIT_RE.split(ln):
            s_clean = re.sub(r"\s+", "", sent)
            if len(s_clean) >= 4:
                sent_lens.append(len(s_clean))
            metric_count += sum(
                1 for m in NUMBER_WITH_UNIT_RE.finditer(sent) if m.group(2) not in _DATE_OR_ORDINAL_UNITS
            )

    k_chars = max(0.001, total_chars / 1000.0)
    avg_clause = round(sum(clause_lens) / len(clause_lens), 2) if clause_lens else 0.0
    if clause_lens:
        s_clauses = sorted(clause_lens)
        p90_idx = min(len(s_clauses) - 1, int(round(0.9 * (len(s_clauses) - 1))))
        p90_clause = float(s_clauses[p90_idx])
    else:
        p90_clause = 0.0

    if len(sent_lens) >= 2:
        mean_s = sum(sent_lens) / len(sent_lens)
        var_s = sum((x - mean_s) ** 2 for x in sent_lens) / len(sent_lens)
        cv_s = round((var_s ** 0.5) / max(1e-6, mean_s), 3)
        avg_sent = round(mean_s, 2)
    else:
        cv_s = 0.0
        avg_sent = round(sent_lens[0], 2) if sent_lens else 0.0

    return {
        "total_spoken_chars": total_chars,
        "sentence_count": len(sent_lens),
        "avg_sentence_len": avg_sent,
        "sentence_len_cv": cv_s,
        "clause_count": len(clause_lens),
        "avg_clause_len": avg_clause,
        "p90_clause_len": p90_clause,
        "written_attribution_per_1k": round(written_attr_count / k_chars, 2),
        "metrics_per_1k": round(metric_count / k_chars, 2),
        "long_left_modifier_count": long_left_mod_count,
        "long_left_modifier_per_1k": round(long_left_mod_count / k_chars, 2),
        "ai_cliche_count": ai_cliche_count,
        "style_warn_count": style_warn_count,
    }


def compute_corpus_style_baseline(corpus_dir: Path, max_files: int = 144) -> dict[str, Any]:
    """Measure average spoken-style baseline metrics across reference transcripts (e.g. Bedtime News)."""
    cdir = Path(corpus_dir)
    if not cdir.is_dir():
        return {"files_analyzed": 0}
    files = sorted(cdir.glob("*.txt"))[:max_files]
    if not files:
        files = sorted(cdir.glob("*.md"))[:max_files]
    per_doc: list[dict[str, Any]] = []
    for fp in files:
        try:
            txt = fp.read_text(encoding="utf-8", errors="ignore")
        except Exception:
            continue
        m = compute_style_metrics(txt)
        if m["total_spoken_chars"] < 500:
            continue
        cliche_hits = sum(len(pat.findall(txt)) for _, pat in AI_CLICHE_PATTERNS)
        m["ai_cliche_per_1k"] = round(cliche_hits / max(0.001, m["total_spoken_chars"] / 1000.0), 2)
        per_doc.append(m)
    if not per_doc:
        return {"files_analyzed": 0}

    keys = (
        "avg_sentence_len",
        "sentence_len_cv",
        "avg_clause_len",
        "p90_clause_len",
        "written_attribution_per_1k",
        "metrics_per_1k",
        "long_left_modifier_per_1k",
        "ai_cliche_per_1k",
    )
    avg_out = {k: round(sum(d[k] for d in per_doc) / len(per_doc), 2) for k in keys}
    return {
        "corpus_dir": str(cdir),
        "files_analyzed": len(per_doc),
        "avg_spoken_chars": round(sum(d["total_spoken_chars"] for d in per_doc) / len(per_doc), 0),
        **avg_out,
    }


def run_fact_gate(
    script_text: str,
    facts_bundle: dict[str, Any],
    *,
    min_direct_quote_len: int = 10,
) -> GateReport:
    """Run deterministic fact, quote, number, and arithmetic checks on a script.

    Expected facts_bundle schema:
    {
      "topic": "...",
      "facts": [
        {
          "id": "F1",
          "source": "滑县教育局情况通报",
          "url": "https://...",
          "exact_quotes": ["..."],
          "numbers": ["2026", "12", "3", "5", "9"]
        }
      ],
      "allowed_spoken_numbers": ["15", "20", "30"],   # optional explicit rounded/spoken forms
      "rhetorical_quotes": ["..."],                   # optional non-verbatim editorial idioms/metaphors
      "assertions": [
        {"expr": "round(151.29 - 113.8, 2) == 37.49", "desc": "滑县人口净流出"}
      ]
    }
    """
    issues: list[GateIssue] = []
    facts = facts_bundle.get("facts", [])

    # Build lookup pools
    exact_quote_pool: list[str] = []
    norm_quote_pool: list[str] = []
    allowed_numbers: set[str] = set()

    for f in facts:
        for q in f.get("exact_quotes", []):
            exact_quote_pool.append(q)
            norm_quote_pool.append(_norm_text(q))
            # Also register numbers explicitly appearing inside verified exact quotes
            for m in re.finditer(r"\d+(?:\.\d+)?", q):
                allowed_numbers.add(_norm_num_str(m.group(0)))
        for n in f.get("numbers", []):
            allowed_numbers.add(_norm_num_str(str(n)))

    for n in facts_bundle.get("allowed_spoken_numbers", []):
        allowed_numbers.add(_norm_num_str(str(n)))

    rhetorical_norm = {_norm_text(r) for r in facts_bundle.get("rhetorical_quotes", [])}

    # Strip markdown metadata header lines (e.g., > **体量**：约 3,900 字...) before scanning prose
    body_lines = [
        ln
        for ln in script_text.splitlines()
        if not ln.strip().startswith("#") and not ln.strip().startswith(">")
    ]
    body_text = "\n".join(body_lines)

    # 1. Verify arithmetic assertions & weight_groups (sum == 100%)
    assertions = facts_bundle.get("assertions", [])
    for a in assertions:
        expr = a.get("expr", "")
        desc = a.get("desc", expr)
        try:
            ok = eval_safe_assertion(expr)
        except Exception as exc:
            issues.append(GateIssue("FAIL", "ARITHMETIC", f"算术断言解析失败 ({desc}): {exc}", expr))
            continue
        if not ok:
            issues.append(GateIssue("FAIL", "ARITHMETIC", f"算术断言未通过: {desc}", expr))

    for wg in facts_bundle.get("weight_groups", []):
        vals = [float(x) for x in wg.get("values", [])]
        desc = wg.get("desc", "权重组")
        total = round(sum(vals), 4)
        if abs(total - 100.0) > 0.5:
            issues.append(
                GateIssue(
                    "FAIL",
                    "ARITHMETIC",
                    f"权重/占比加总不等于 100%（{desc}：{vals} 合计 = {total}%）",
                    f"{vals} -> {total}%",
                )
            )

    # 2. Verify long direct quotes (>= min_direct_quote_len) against verified exact_quotes
    checked_quotes = 0
    for m in QUOTE_RE.finditer(body_text):
        q = m.group(1).strip()
        if len(q) < min_direct_quote_len:
            continue
        nq = _norm_text(q)
        if nq in rhetorical_norm:
            continue
        checked_quotes += 1
        if not any(nq in verified for verified in norm_quote_pool):
            issues.append(
                GateIssue(
                    "FAIL",
                    "QUOTE",
                    f"直接引文未在 verified_facts.json 的 exact_quotes 中逐字命中（疑似多字/少字或漏登记）",
                    f"“{q}”",
                )
            )

    # 3. Verify all hard numbers with units appear in verified registry
    checked_numbers = 0
    seen_missing: set[str] = set()
    for m in NUMBER_WITH_UNIT_RE.finditer(body_text):
        raw_num, unit = m.group(1), m.group(2)
        norm_num = _norm_num_str(raw_num)
        checked_numbers += 1
        if norm_num not in allowed_numbers:
            token = f"{raw_num}{unit}"
            if token not in seen_missing:
                seen_missing.add(token)
                start = max(0, m.start() - 12)
                end = min(len(body_text), m.end() + 12)
                issues.append(
                    GateIssue(
                        "FAIL",
                        "NUMBER",
                        f"文稿数字 `{token}` 未在 verified_facts.json 中登记核验",
                        body_text[start:end].replace("\n", " "),
                    )
                )

    # 4. Enforce article-level direct URL hard lock (blocks missing, redirect wrappers, and bare homepages)
    for f in facts:
        fid = f.get("id", "?")
        fsrc = f.get("source", "")
        raw_url = (f.get("url") or "").strip()
        if not raw_url:
            issues.append(
                GateIssue(
                    "FAIL",
                    "URL",
                    f"事实条目 {fid} ({fsrc}) 缺少一手文章级直达 URL",
                )
            )
            continue
        if is_redirect_wrapper_url(raw_url):
            issues.append(
                GateIssue(
                    "FAIL",
                    "URL",
                    f"事实条目 {fid} ({fsrc}) 仍为搜索临时跳转链接，请先运行 `citeline commentary resolve-urls` 还原",
                    raw_url[:100],
                )
            )
            continue
        parsed = urllib.parse.urlparse(raw_url)
        if parsed.scheme not in ("http", "https") or not parsed.netloc:
            issues.append(
                GateIssue(
                    "FAIL",
                    "URL",
                    f"事实条目 {fid} ({fsrc}) 的 URL 格式无效",
                    raw_url[:100],
                )
            )
            continue
        norm_path = (parsed.path or "").strip().lower()
        if norm_path in ("", "/", "/index.html", "/index.htm", "/default.htm") and not parsed.query:
            issues.append(
                GateIssue(
                    "FAIL",
                    "URL",
                    f"事实条目 {fid} ({fsrc}) 仅填写了域名首页，必须提供可直达具体文章/公告/论文的精确 URL",
                    raw_url,
                )
            )
            continue
        host = (parsed.hostname or parsed.netloc).lower()
        if any(host == dom or host.endswith("." + dom) for dom in WIKIPEDIA_DOMAINS):
            issues.append(
                GateIssue(
                    "FAIL",
                    "URL",
                    f"事实条目 {fid} ({fsrc}) 不得以 wikipedia.org 作为最终 L1/L2 一手引用源 ({host})，请回溯官方统计机构/OECD/学术原件",
                    raw_url[:100],
                )
            )
            continue
        if any(host == dom or host.endswith("." + dom) for dom in AGGREGATOR_DOMAINS):
            issues.append(
                GateIssue(
                    "WARN",
                    "URL",
                    f"事实条目 {fid} ({fsrc}) 使用了二手聚合站域名 ({host})，正式发布前建议替换为官网/权威一手链接",
                    raw_url[:100],
                )
            )

    # 5. Non-blocking AI-cliché / mechanical phrasing & repetition audit (WARN only)
    for label, pat in AI_CLICHE_PATTERNS:
        for m in pat.finditer(body_text):
            line_no = body_text.count("\n", 0, m.start()) + 1
            start = max(0, m.start() - 12)
            end = min(len(body_text), m.end() + 12)
            issues.append(
                GateIssue(
                    "WARN",
                    "STYLE",
                    f"L{line_no} 检测到疑似 AI 机械腔（{label}）：`{m.group(0)}`（局部微创改写，严禁降智或丢失专业口径）",
                    body_text[start:end].replace("\n", " "),
                )
            )

    # 5b. Repeated high-salience analogy/transition phrases (>= 2 occurrences in one script)
    for phrase in ("一模一样", "说得很直白", "非常直观", "本质上", "换句话说", "毫无疑问"):
        hits = list(re.finditer(re.escape(phrase), body_text))
        if len(hits) >= 2:
            line_nos = [body_text.count("\n", 0, h.start()) + 1 for h in hits]
            issues.append(
                GateIssue(
                    "WARN",
                    "STYLE",
                    f"重复模板词 `{phrase}` 在正文出现 {len(hits)} 次（行号 {line_nos}），建议更换其中一处避免撞句式",
                )
            )

    # 5c. Mechanical co-host name-calling check (e.g. calling '沈清，' or '大维，' in >= 4 separate turns)
    host_calls = re.findall(r"(?:沈清|大维)[，,]", body_text)
    if len(host_calls) >= 4:
        issues.append(
            GateIssue(
                "WARN",
                "STYLE",
                f"副播机械呼唤主讲 `沈清/大维，` 达 {len(host_calls)} 次（建议全期 ≤ 2 次，其余回合自然接话）",
            )
        )

    # 5d. Long verbatim legal/policy quote embedded mid-sentence inside 把“...”... (unbreathable TTS clause)
    for m in re.finditer(r"把“[^”]{16,}”[^，。！？]{1,10}", body_text):
        line_no = body_text.count("\n", 0, m.start()) + 1
        issues.append(
            GateIssue(
                "WARN",
                "STYLE",
                f"L{line_no} 检测到长法条直接嵌在“把……并入/纳入”句式中，口播极易断气，建议先用人话转述",
                m.group(0)[:48],
            )
        )

    # 5e. Non-opening co-host turn turning into a long data-reciting wall (> 180 chars)
    cohost_turns = re.findall(r"\*\*小夏\*\*：(.*?)(?=\n\*\*(?:沈清|大维|小夏)\*\*：|\n---|\Z)", body_text, re.S)
    for idx, turn_body in enumerate(cohost_turns[1:], start=2):
        clean_len = len(re.sub(r"\[\d+\]|\s+", "", turn_body))
        if clean_len > 180:
            issues.append(
                GateIssue(
                    "WARN",
                    "STYLE",
                    f"小夏第 {idx} 次出场长达 {clean_len} 字（中段追问建议 ≤ 180 字短打，大段统计数据交由主讲算账展开）",
                    turn_body.strip()[:48].replace("\n", " "),
                )
            )

    # 5f–5h. Spoken-clarity checks ("Writing for the Ear", WARN only, low false positive)
    spoken_lines = _iter_spoken_lines(script_text)
    total_spoken_chars = 0
    total_written_attributions = 0
    total_spoken_metrics = 0

    for line_no, spoken_ln in spoken_lines:
        # Strip verbatim quotes for clause-length & parenthetical checks so required legal quotes do not false-positive
        non_quote_ln = QUOTE_RE.sub("", spoken_ln)
        total_spoken_chars += len(re.sub(r"\s+", "", spoken_ln))
        total_written_attributions += len(_WRITTEN_ATTRIBUTION_RE.findall(non_quote_ln))

        # 5f. Overly long unpunctuated spoken clause (>= 38 chars without any pause punctuation)
        for seg in _CLAUSE_SPLIT_RE.split(non_quote_ln):
            compact = re.sub(r"\s+", "", seg)
            if len(compact) >= SPOKEN_MAX_UNPUNCTUATED_CLAUSE_CHARS:
                issues.append(
                    GateIssue(
                        "WARN",
                        "STYLE",
                        f"L{line_no} 检测到超长无停顿分句（{len(compact)} 字，建议单分句 ≤ 28–35 字），口播易断气且加重听觉记忆负担，请拆成短句或补停顿标点",
                        compact[:48],
                    )
                )

        # 5g. Print-style parenthetical aside in spoken prose (>= 6 chars inside Chinese parentheses)
        for pm in _SPOKEN_PAREN_RE.finditer(non_quote_ln):
            issues.append(
                GateIssue(
                    "WARN",
                    "STYLE",
                    f"L{line_no} 检测到书面括号插话：`{pm.group(0)}`（听众无法“听见”括号，建议拆成独立短句直说）",
                    pm.group(0)[:48],
                )
            )

        # 5h. Dense raw statistical numbers in a single sentence (>= 4 non-date/non-ordinal metrics)
        for sent in _SENTENCE_SPLIT_RE.split(spoken_ln):
            sent = sent.strip()
            if not sent:
                continue
            metric_tokens = [
                f"{m.group(1)}{m.group(2)}"
                for m in NUMBER_WITH_UNIT_RE.finditer(sent)
                if m.group(2) not in _DATE_OR_ORDINAL_UNITS
            ]
            total_spoken_metrics += len(metric_tokens)
            if len(metric_tokens) > SPOKEN_MAX_NUMBERS_PER_SENTENCE:
                issues.append(
                    GateIssue(
                        "WARN",
                        "STYLE",
                        f"L{line_no} 单句内连续堆砌 {len(metric_tokens)} 个统计数字（{'、'.join(metric_tokens[:5])}），超出听觉工作记忆负荷，建议拆句或保留 1–2 个核心数、其余移交视觉图卡",
                        sent[:48],
                    )
                )

    # 5i & 5j. Full-script spoken density calibration (calibrated against 144 BedtimeNews transcripts; non-blocking WARN)
    if total_spoken_chars >= SPOKEN_MIN_CHARS_FOR_DENSITY_CHECK:
        k_chars = total_spoken_chars / 1000.0
        attr_rate = total_written_attributions / k_chars
        if attr_rate > SPOKEN_MAX_ATTRIBUTION_CUES_PER_1K:
            issues.append(
                GateIssue(
                    "WARN",
                    "STYLE",
                    f"全篇书面引证词（根据/数据显示/报告指出等）密度偏高（{attr_rate:.2f} 次/千字，共 {total_written_attributions} 次；建议 ≤ 1.0 次/千字，改用主体+动作直叙并将出处交由画面证据卡）",
                )
            )
        num_rate = total_spoken_metrics / k_chars
        if num_rate > SPOKEN_MAX_NUMBERS_PER_1K:
            issues.append(
                GateIssue(
                    "WARN",
                    "STYLE",
                    f"全篇口播统计数字密度偏高（{num_rate:.2f} 个/千字，共 {total_spoken_metrics} 个；建议控制在 ~10 个/千字以内，细碎小数移交视觉图卡）",
                )
            )

    # 5k. Shared serious-news Chinese AI-ism Linter (reuses citeline.produce.script_eval.lint_chinese_ai_slop; WARN only)
    if spoken_lines:
        from citeline.produce.script_eval import lint_chinese_ai_slop

        spoken_joined = "\n".join(ln for _, ln in spoken_lines)
        slop_res = lint_chinese_ai_slop(spoken_joined, check_ending=True)
        existing_style_msgs = "\n".join(i.message for i in issues if i.category == "STYLE")
        # Emit new filler hits not already covered by AI_CLICHE_PATTERNS above
        extra_fillers = [
            h
            for h in slop_res["hits"]["filler_cliches"]
            if h["match"] not in existing_style_msgs
        ]
        if extra_fillers:
            preview = "、".join(
                f"「{h['match']}」" + (f"×{h['count']}" if h["count"] > 1 else "")
                for h in extra_fillers[:5]
            )
            issues.append(
                GateIssue(
                    "WARN",
                    "STYLE",
                    f"去AI味提醒（高频套话/悬浮词）：命中 {preview}，建议删去虚词并直陈事实与数据",
                )
            )
        if slop_res["hits"]["low_sentence_variance"] is not None:
            v = slop_res["hits"]["low_sentence_variance"]
            issues.append(
                GateIssue(
                    "WARN",
                    "STYLE",
                    f"去AI味提醒（句长方差过低）：共 {v['sentence_count']} 句，均长 {v['mean_len']} 字、"
                    f"变异系数 CV={v['cv']:.3f}（< {v['threshold']:.2f}），节奏过于均匀，建议混入短句断拍与长句展开",
                )
            )
        if slop_res["hits"]["four_char_stacking"]:
            preview_4c = "、".join(f"「{x}」" for x in slop_res["hits"]["four_char_stacking"][:3])
            issues.append(
                GateIssue(
                    "WARN",
                    "STYLE",
                    f"去AI味提醒（连续四字格堆砌）：命中 {preview_4c}，建议改用具体动词与数字直白陈述",
                )
            )
        for eh in slop_res["hits"]["ending_rhetorical_or_elevation"]:
            if eh["match"] not in existing_style_msgs:
                issues.append(
                    GateIssue(
                        "WARN",
                        "STYLE",
                        f"去AI味提醒（{eh['kind']}）：句尾含「{eh['match']}」，建议止步于硬事实、明确判断或一手回应",
                        eh["sentence"],
                    )
                )

    # 6. Lightweight non-blocking micro-bill anchor & scope-boundary hook (for macro-heavy scripts)
    macro_num_hits = [
        m.group(0)
        for m in NUMBER_WITH_UNIT_RE.finditer(body_text)
        if m.group(2) in _MICRO_ANCHOR_UNITS
    ]
    if total_spoken_chars >= 600 and len(macro_num_hits) >= 4:
        if not _MICRO_ANCHOR_RE.search(body_text):
            issues.append(
                GateIssue(
                    "WARN",
                    "EVIDENCE",
                    f"宏观数字密集（{len(macro_num_hits)} 处亿/万级指标）但未检出微观账单/个体体感锚点，建议补一笔单人/单户/单件可核验账目",
                )
            )
        if not _SCOPE_BOUNDARY_RE.search(body_text):
            issues.append(
                GateIssue(
                    "WARN",
                    "EVIDENCE",
                    f"宏观数字密集（{len(macro_num_hits)} 处亿/万级指标）但未检出显式口径边界/分母说明（如口径/分母/不含/截至），建议补齐边界提示",
                )
            )

    passed = all(i.severity != "FAIL" for i in issues)
    ai_cliche_count = sum(1 for i in issues if i.category == "STYLE" and "AI 机械腔" in i.message)
    style_warn_count = sum(1 for i in issues if i.category == "STYLE")
    style_metrics = compute_style_metrics(
        script_text,
        ai_cliche_count=ai_cliche_count,
        style_warn_count=style_warn_count,
    )
    return GateReport(
        passed=passed,
        checked_quotes=checked_quotes,
        checked_numbers=checked_numbers,
        checked_assertions=len(assertions),
        issues=issues,
        style_metrics=style_metrics,
    )


def _cli(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Deterministic fact & number gate for Citeline commentary scripts")
    parser.add_argument("--script", required=True, help="Path to markdown script file")
    parser.add_argument("--facts", required=True, help="Path to verified_facts.json")
    parser.add_argument("--min-quote-len", type=int, default=10, help="Min length for strict verbatim quote check")
    args = parser.parse_args(argv)

    script_text = Path(args.script).read_text(encoding="utf-8")
    facts_bundle = json.loads(Path(args.facts).read_text(encoding="utf-8"))
    report = run_fact_gate(script_text, facts_bundle, min_direct_quote_len=args.min_quote_len)
    print(json.dumps(report.to_dict(), ensure_ascii=False, indent=2))
    return 0 if report.passed else 2


if __name__ == "__main__":
    raise SystemExit(_cli())
