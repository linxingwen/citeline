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

    def to_dict(self) -> dict[str, Any]:
        return {
            "passed": self.passed,
            "checked_quotes": self.checked_quotes,
            "checked_numbers": self.checked_numbers,
            "checked_assertions": self.checked_assertions,
            "fail_count": sum(1 for i in self.issues if i.severity == "FAIL"),
            "warn_count": sum(1 for i in self.issues if i.severity == "WARN"),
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
        host = parsed.netloc.lower()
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

    # 5c. Mechanical co-host name-calling check (e.g. calling '大维，' in >= 4 separate turns)
    dawei_calls = re.findall(r"大维[，,]", body_text)
    if len(dawei_calls) >= 4:
        issues.append(
            GateIssue(
                "WARN",
                "STYLE",
                f"副播机械呼唤主讲 `大维，` 达 {len(dawei_calls)} 次（建议全期 ≤ 2 次，其余回合自然接话）",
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
    cohost_turns = re.findall(r"\*\*小夏\*\*：(.*?)(?=\n\*\*(?:大维|小夏)\*\*：|\n---|\Z)", body_text, re.S)
    for idx, turn_body in enumerate(cohost_turns[1:], start=2):
        clean_len = len(re.sub(r"\[\d+\]|\s+", "", turn_body))
        if clean_len > 180:
            issues.append(
                GateIssue(
                    "WARN",
                    "STYLE",
                    f"小夏第 {idx} 次出场长达 {clean_len} 字（中段追问建议 ≤ 180 字短打，大段统计数据交由大维算账展开）",
                    turn_body.strip()[:48].replace("\n", " "),
                )
            )

    passed = all(i.severity != "FAIL" for i in issues)
    return GateReport(
        passed=passed,
        checked_quotes=checked_quotes,
        checked_numbers=checked_numbers,
        checked_assertions=len(assertions),
        issues=issues,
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
