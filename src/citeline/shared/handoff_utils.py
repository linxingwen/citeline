"""Stateless handoff helpers shared by 《引线简报》 and 《引线观察》.

Provides:
- Template loading & safe literal placeholder rendering
- ``MM:SS`` timestamp formatting
- ``decisions.md`` locked-items parsing (supports both 4-column markdown tables and bullet/checkbox lists)
- ``difflib`` round-to-round script diff summary
"""

from __future__ import annotations

import difflib
import re
from pathlib import Path
from typing import Any, Optional

DEFAULT_TEMPLATE_DIR = Path(__file__).resolve().parents[3] / "config" / "handoff_templates"

_BULLET_LOCK_RE = re.compile(r"^\s*[-*]\s*(?:\[[xX ]\]\s*)?(.+)$")


def load_handoff_template(name: str, template_dir: Optional[Path] = None) -> str:
    """Read a handoff markdown template file from ``template_dir`` (or default directory)."""
    tdir = template_dir or DEFAULT_TEMPLATE_DIR
    return (tdir / name).read_text(encoding="utf-8")


def render_handoff_template(template: str, values: dict[str, Any]) -> str:
    """Safe literal placeholder substitution (never breaks on braces inside markdown/code)."""
    out = template
    for key, val in values.items():
        out = out.replace("{" + key + "}", str(val))
    return out


def format_mm_ss(seconds: float) -> str:
    """Format non-negative seconds as ``MM:SS``."""
    sec = max(0, int(round(seconds)))
    mm, ss = divmod(sec, 60)
    return f"{mm:02d}:{ss:02d}"


def load_locked_items_summary(decisions_path: Path) -> str:
    """Parse non-example lock entries from ``decisions.md`` (4-column table OR bullet/checkbox list)."""
    if not decisions_path.is_file():
        return ">   - （暂无已锁定项）"
    rows: list[str] = []
    for raw in decisions_path.read_text(encoding="utf-8", errors="replace").splitlines():
        line = raw.strip()
        if not line:
            continue
        if line.startswith("|") and line.endswith("|"):
            cells = [c.strip() for c in line.strip("|").split("|")]
            if len(cells) < 4:
                continue
            if cells[0] in ("ID", "---") or all(ch in "-: " for ch in cells[0]):
                continue
            if "示例" in cells[2] and "待按本期实际补充" in cells[2]:
                continue
            lock_id, stage, item, reason = cells[0], cells[1], cells[2], cells[3]
            if item:
                rows.append(f">   - `{lock_id}`（{stage}）{item} — {reason}")
            continue
        bm = _BULLET_LOCK_RE.match(raw)
        if bm:
            content = bm.group(1).strip()
            if not content or ("示例" in content and "待按本期实际补充" in content):
                continue
            rows.append(f">   - {content}")
    if not rows:
        return ">   - （暂无已锁定项）"
    return "\n".join(rows)


def compute_round_diff_summary(
    prev_snap: dict[str, Any],
    curr_snap: dict[str, Any],
    *,
    max_items: int = 12,
) -> str:
    """Compute a concise human-readable ``difflib`` summary of script edits between rounds."""
    prev_lines = prev_snap.get("lines") or []
    curr_lines = curr_snap.get("lines") or []
    diffs: list[str] = []

    if prev_snap.get("title") != curr_snap.get("title"):
        diffs.append(f">   - 标题变更：`{prev_snap.get('title', '')}` → `{curr_snap.get('title', '')}`")

    prev_keys = [(l.get("chapter_id") or "root", l.get("text") or "", l.get("spoken_text") or "") for l in prev_lines]
    curr_keys = [(l.get("chapter_id") or "root", l.get("text") or "", l.get("spoken_text") or "") for l in curr_lines]
    sm = difflib.SequenceMatcher(None, prev_keys, curr_keys)

    def _short(s: str, limit: int = 32) -> str:
        s = (s or "").strip().replace("\n", " ")
        return s if len(s) <= limit else s[: limit - 1] + "…"

    for tag, i1, i2, j1, j2 in sm.get_opcodes():
        if tag == "equal":
            continue
        if tag == "replace":
            span = max(i2 - i1, j2 - j1)
            for k in range(span):
                old_k = prev_keys[i1 + k] if (i1 + k) < i2 else None
                new_k = curr_keys[j1 + k] if (j1 + k) < j2 else None
                if old_k and new_k:
                    ch = new_k[0]
                    if old_k[1] != new_k[1]:
                        diffs.append(f">   - [修改 #{j1 + k} · {ch}] {_short(new_k[1], 44)}（原：{_short(old_k[1])}）")
                    else:
                        diffs.append(f">   - [口播改 #{j1 + k} · {ch}] {_short(new_k[2], 44)}（原：{_short(old_k[2])}）")
                elif new_k:
                    diffs.append(f">   - [新增 #{j1 + k} · {new_k[0]}] {_short(new_k[1], 48)}")
                elif old_k:
                    diffs.append(f">   - [删除 #{i1 + k} · {old_k[0]}] {_short(old_k[1], 48)}")
        elif tag == "insert":
            for j in range(j1, j2):
                ch, txt, _ = curr_keys[j]
                diffs.append(f">   - [新增 #{j} · {ch}] {_short(txt, 48)}")
        elif tag == "delete":
            for i in range(i1, i2):
                ch, txt, _ = prev_keys[i]
                diffs.append(f">   - [删除 #{i} · {ch}] {_short(txt, 48)}")

    if not diffs:
        return ">   - （内容与上一轮相同，无实质改动）"
    if len(diffs) > max_items:
        rest = len(diffs) - max_items
        diffs = diffs[:max_items] + [f">   - ……另有 {rest} 处改动"]
    return "\n".join(diffs)
