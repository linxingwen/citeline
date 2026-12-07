"""Markdown renderer for the 15-minute human review gate."""

from __future__ import annotations

from citeline.investigate.factgate import GateResult
from citeline.schema.models import InvestigationBrief, InvestigationDepth
from citeline.storage.archive import ArchiveStore

_DEPTH_LABELS = {
    InvestigationDepth.L1_TIMELINE: "L1 事实时间轴与演变",
    InvestigationDepth.L2_RULES: "L2 显性规则对照",
    InvestigationDepth.L3_PUBLIC_DATA: "L3 公开结构数据关联",
}


def render_brief_markdown(
    brief: InvestigationBrief,
    store: ArchiveStore,
    gate_result: GateResult | None = None,
) -> str:
    """Render a verified InvestigationBrief into a human-reviewable Markdown dossier."""
    lines: list[str] = [
        f"# 调查简报：{brief.title}",
        "",
        f"- **Topic ID**: `{brief.topic_id}`",
        f"- **停止条件**: {brief.stop_reason}",
    ]
    if gate_result is not None:
        status = "PASSED" if gate_result.passed else "BLOCKED"
        lines.append(
            f"- **FactGate 状态**: `{status}` "
            f"(已核验陈述 {gate_result.verified_claims}/{len(brief.claims)}，平均信源权重 `{gate_result.average_authority}`)"
        )
    lines.append("")

    for depth in (
        InvestigationDepth.L1_TIMELINE,
        InvestigationDepth.L2_RULES,
        InvestigationDepth.L3_PUBLIC_DATA,
    ):
        scoped = [c for c in brief.claims if c.depth_level == depth]
        if not scoped:
            continue
        lines.append(f"## {_DEPTH_LABELS[depth]}")
        lines.append("")
        for claim in scoped:
            time_prefix = f"[{claim.event_time.date().isoformat()}] " if claim.event_time else ""
            actor_suffix = f"（主体：{claim.actor}）" if claim.actor else ""
            lines.append(f"- **{claim.claim_id}** {time_prefix}{claim.statement}{actor_suffix}")
            for cit in claim.citations:
                item = store.get(cit.item_id)
                source_info = f"{item.source_name} | {item.url}" if item else cit.item_id
                lines.append(
                    f"  - 引文 `{cit.item_id[:12]}... [{cit.char_start}:{cit.char_end}]` "
                    f"({source_info}): 「{cit.quote}」"
                )
        lines.append("")

    if brief.stance_shifts:
        claim_map = {c.claim_id: c for c in brief.claims}
        lines.append("## L1 口径演变对比（前后对照）")
        lines.append("")
        for shift in brief.stance_shifts:
            early = claim_map.get(shift.early_claim_id)
            later = claim_map.get(shift.later_claim_id)
            lines.append(f"- **{shift.shift_id}**（{shift.actor}）：{shift.shift_summary}")
            if early:
                lines.append(f"  - 早期说法 `{early.claim_id}`：{early.statement}")
            if later:
                lines.append(f"  - 后续回应 `{later.claim_id}`：{later.statement}")
        lines.append("")

    if brief.inquiry_points:
        axis_names = {
            "historical": "历史纵深对照",
            "comparative": "跨国/跨区域对照",
            "fiscal_incentive": "财政与利益链核查",
        }
        lines.append("## 深度三问核查进度")
        lines.append("")
        for pt in brief.inquiry_points:
            tag = "已覆盖" if pt.status == "covered" else "待补证"
            cids = f"（支撑声明：{', '.join(pt.supporting_claim_ids)}）" if pt.supporting_claim_ids else ""
            lines.append(f"- **[{tag}] {axis_names.get(pt.axis, pt.axis)}**：{pt.question}{cids}")
        lines.append("")

    if brief.visual_cards:
        lines.append("## 可视化图表与对比表规格")
        lines.append("")
        for vc in brief.visual_cards:
            lines.append(f"- **`{vc.card_id}`**（`{vc.card_type}`）：{vc.title} — {vc.source_attribution}")
        lines.append("")

    if brief.evidence_gaps:
        lines.append("## 待补充核查缺口")
        lines.append("")
        for gap in brief.evidence_gaps:
            lines.append(f"- {gap}")
        lines.append("")

    return "\n".join(lines).rstrip() + "\n"
