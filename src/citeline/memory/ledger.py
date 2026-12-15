"""Prediction & baseline ledger exporter for quarterly/annual 《引线观察·合订本》 reviews."""
from __future__ import annotations

from typing import Any

from .store import ChannelMemoryStore


def export_prediction_ledger(
    store: ChannelMemoryStore,
    *,
    status: str = "open",
) -> str:
    """Export bi-temporal predictions/warnings/judgments as a clean Markdown ledger."""
    claims = store.list_claims(status=status)
    stats = store.stats()
    lines = [
        f"# 《引线观察 / 引线简报》合订本追踪台账（status={status}）",
        "",
        f"> **记忆库统计**：共 `{stats['episodes']}` 期 ｜ `{stats['entities']}` 个实体 ｜ "
        f"`{stats['claims_open']}/{stats['claims_total']}` 条待核验判断/预测 ｜ `{stats['metrics']}` 条基线数据",
        "",
    ]
    if not claims:
        lines.append("当前筛选条件下暂无记录。")
        return "\n".join(lines) + "\n"

    lines.append("| ID | 期次 | 章节 | 类型 | 状态 | 核心判断 / 预测 | 核验进展 |")
    lines.append("| :--- | :--- | :--- | :--- | :--- | :--- | :--- |")
    for c in claims:
        show_cn = "引线观察" if c.get("show_type") == "guancha" else "引线简报"
        ep_tag = f"{show_cn}#{c['episode_num']}" if c.get("episode_num") else str(c["episode_id"])
        if c.get("bvid"):
            ep_tag += f" ({c['bvid']})"
        ts = c.get("chapter_ts") or "-"
        stmt = str(c.get("statement") or "").replace("|", "\\|")
        note = str(c.get("resolution_note") or "").replace("|", "\\|")
        if c.get("resolved_by_episode_id"):
            note = f"[{c['resolved_by_episode_id']}] {note}".strip()
        lines.append(
            f"| #{c['claim_id']} | {ep_tag} | {ts} | {c['kind']} | `{c['status']}` | {stmt} | {note or '-'} |"
        )
    lines.append("")
    return "\n".join(lines)
