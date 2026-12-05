"""L1-L3 investigation orchestrator wired directly to FactGate verification."""

from __future__ import annotations

import json
from dataclasses import dataclass

from citeline.investigate.factgate import FactGate, GateResult
from citeline.investigate.llm import LLMClient
from citeline.schema.models import InvestigationBrief, UnifiedItem
from citeline.storage.archive import ArchiveStore

_SYSTEM_PROMPT = """You are Citeline's factual investigation synthesizer.
Rules (strictly enforced by deterministic FactGate):
1. State ONLY objective facts directly supported by the provided archived items. Never speculate on motives.
2. Cover L1 (chronological timeline & stance/reason shifts), L2 (explicit laws/regulations/official notices), and L3 (public structural data such as budgets or regulatory filings) when present in sources.
3. Every claim MUST include at least one citation with exact item_id, char_start, char_end, and verbatim quote such that raw_text[char_start:char_end] == quote.
4. Output valid JSON matching InvestigationBrief:
   {"topic_id": str, "title": str, "claims": [{"claim_id": str, "statement": str, "depth_level": "L1_timeline"|"L2_rules"|"L3_public_data", "citations": [{"item_id": str, "char_start": int, "char_end": int, "quote": str}], "event_time": ISO8601|null, "actor": str|null}], "stop_reason": str}
"""


@dataclass
class InvestigationOutcome:
    """Result of running Investigator + FactGate."""

    passed: bool
    brief: InvestigationBrief | None
    gate_result: GateResult | None
    attempts: int
    error: str | None = None


class Investigator:
    """Synthesizes an L1-L3 InvestigationBrief and enforces FactGate before promotion."""

    def __init__(self, *, store: ArchiveStore, llm: LLMClient, max_retries: int = 1) -> None:
        self.store = store
        self.llm = llm
        self.gate = FactGate(store)
        self.max_retries = max_retries

    @staticmethod
    def _build_user_prompt(topic_id: str, title: str, items: list[UnifiedItem]) -> str:
        serialized_items = [
            {
                "item_id": item.item_id,
                "channel": item.channel.value,
                "actor_level": item.actor_level.value,
                "source_name": item.source_name,
                "published_at": item.published_at.isoformat(),
                "url": item.url,
                "raw_text": item.raw_text,
            }
            for item in items
        ]
        return json.dumps(
            {
                "topic_id": topic_id,
                "title": title,
                "archived_items": serialized_items,
            },
            ensure_ascii=False,
        )

    def investigate(self, *, topic_id: str, title: str, items: list[UnifiedItem]) -> InvestigationOutcome:
        if not items:
            return InvestigationOutcome(
                passed=False,
                brief=None,
                gate_result=None,
                attempts=0,
                error="No archived items provided for investigation.",
            )

        base_prompt = self._build_user_prompt(topic_id, title, items)
        current_prompt = base_prompt
        last_brief: InvestigationBrief | None = None
        last_gate: GateResult | None = None

        for attempt in range(1, self.max_retries + 2):
            raw_json = self.llm.complete_json(system_prompt=_SYSTEM_PROMPT, user_prompt=current_prompt)
            try:
                brief = InvestigationBrief.model_validate(raw_json)
            except Exception as exc:  # noqa: BLE001
                last_brief = None
                last_gate = None
                if attempt <= self.max_retries:
                    current_prompt = (
                        f"{base_prompt}\n\n[PREVIOUS_SCHEMA_ERROR]: {exc}. "
                        "Fix JSON structure and exact quote offsets."
                    )
                    continue
                return InvestigationOutcome(
                    passed=False,
                    brief=None,
                    gate_result=None,
                    attempts=attempt,
                    error=f"Schema validation failed: {exc}",
                )

            gate_result = self.gate.verify_brief(brief)
            last_brief = brief
            last_gate = gate_result
            if gate_result.passed:
                return InvestigationOutcome(
                    passed=True,
                    brief=brief,
                    gate_result=gate_result,
                    attempts=attempt,
                )

            if attempt <= self.max_retries:
                violations_text = "; ".join(f"{v.claim_id}: {v.reason}" for v in gate_result.violations)
                current_prompt = (
                    f"{base_prompt}\n\n[FACTGATE_VIOLATIONS]: {violations_text}. "
                    "Correct all citations to match raw_text[char_start:char_end] verbatim."
                )

        return InvestigationOutcome(
            passed=False,
            brief=last_brief,
            gate_result=last_gate,
            attempts=self.max_retries + 1,
            error="Blocked by FactGate after retries.",
        )
