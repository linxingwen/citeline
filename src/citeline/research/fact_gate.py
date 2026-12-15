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
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

# Matches numeric tokens tied to factual units/metrics (excludes bare rhetorical ordinals like "第一", "三个老师").
NUMBER_WITH_UNIT_RE = re.compile(
    r"(?<![A-Za-z0-9_.])"
    r"(\d+(?:\.\d+)?)"
    r"\s*"
    r"(亿元|万元|万件|万人|万所|万|亿|元|块钱|块|毛|分|%|千卡|kcal|大卡|克|g|斤|公斤|kg|分钟|秒|小时|年|月|日|号令|号|条|所|件)"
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
    return re.sub(r"\s+", "", s).replace("，", ",").replace("。", ".").strip()


def _norm_num_str(num_str: str) -> str:
    try:
        val = float(num_str)
        if val.is_integer():
            return str(int(val))
        return f"{val:g}"
    except ValueError:
        return num_str.strip()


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

    # 1. Verify arithmetic assertions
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

    # 4. Warn if any verified fact lacks URL (needed for downstream Playwright evidence cards)
    for f in facts:
        if not f.get("url"):
            issues.append(
                GateIssue(
                    "WARN",
                    "EVIDENCE",
                    f"事实条目 {f.get('id', '?')} ({f.get('source', '')}) 缺少一手 URL，后续视频证据卡需补齐",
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
