"""L1-L3 investigation orchestrator wired directly to FactGate verification."""

from __future__ import annotations

import copy
import inspect
import json
from dataclasses import dataclass
from typing import Any

from pydantic import BaseModel, Field

from citeline.investigate.factgate import FactGate, GateResult
from citeline.investigate.llm import LLMClient
from citeline.schema.models import InvestigationBrief, InvestigationDepth, UnifiedItem
from citeline.storage.archive import ArchiveStore


class _LLMCitationDraft(BaseModel):
    item_id: str
    quote: str = Field(..., min_length=1)


class _LLMClaimDraft(BaseModel):
    claim_id: str
    statement: str
    depth_level: InvestigationDepth
    citations: list[_LLMCitationDraft] = Field(..., min_length=1)
    event_time: str | None = None
    actor: str | None = None


class _LLMBriefDraft(BaseModel):
    topic_id: str
    title: str
    claims: list[_LLMClaimDraft] = Field(..., min_length=1)
    stop_reason: str


_DRAFT_JSON_SCHEMA = _LLMBriefDraft.model_json_schema()

_SYSTEM_PROMPT = """You are Citeline's factual investigation synthesizer.
Rules (strictly enforced by deterministic FactGate):
1. State ONLY objective facts directly supported by the provided archived items. Never speculate on motives.
2. Cover L1_timeline, L2_rules, and L3_public_data when present in sources.
3. Every item in "claims" MUST use these exact keys: "claim_id", "statement", "depth_level", "citations", "event_time", "actor".
4. Every object in "citations" MUST use exact keys: "item_id" and "quote" (copied verbatim from raw_text).
5. Return ONLY a JSON object strictly matching this exact example structure:
{
  "topic_id": "example-topic",
  "title": "Example Title",
  "claims": [
    {
      "claim_id": "C1",
      "statement": "Objective factual sentence supported by the source.",
      "depth_level": "L1_timeline",
      "citations": [
        {
          "item_id": "<exact item_id from archived_items>",
          "quote": "<exact verbatim substring from raw_text>"
        }
      ],
      "event_time": null,
      "actor": "Source Actor"
    }
  ],
  "stop_reason": "L1-L3 fact loop closed with archived sources."
}
"""


def resolve_citation_offsets(
    raw_json: dict[str, Any],
    store: ArchiveStore,
    ref_map: dict[str, str] | None = None,
    scoped_items: list[UnifiedItem] | None = None,
) -> dict[str, Any]:
    """Deterministically resolve ref aliases (S1 -> sha256) and char_start/char_end via raw_text.find().

    If the model misattributed an exact verbatim quote to the wrong ref_id among
    scoped_items, deterministically re-anchor it to the matching archived item.
    Never fabricates or fuzzy-matches quotes: non-verbatim quotes remain blocked by FactGate.
    """
    resolved = copy.deepcopy(raw_json)
    claims = resolved.get("claims")
    if not isinstance(claims, list):
        return resolved

    for claim in claims:
        if not isinstance(claim, dict):
            continue
        citations = claim.get("citations")
        if not isinstance(citations, list):
            continue
        for cit in citations:
            if not isinstance(cit, dict):
                continue
            item_id = cit.get("item_id")
            if isinstance(item_id, str) and ref_map and item_id in ref_map:
                item_id = ref_map[item_id]
                cit["item_id"] = item_id
            quote = cit.get("quote")
            if not isinstance(item_id, str) or not isinstance(quote, str) or not quote:
                continue
            item = store.get(item_id)
            if item is None:
                continue

            cs = cit.get("char_start")
            ce = cit.get("char_end")
            if (
                isinstance(cs, int)
                and isinstance(ce, int)
                and 0 <= cs < ce <= len(item.raw_text)
                and item.raw_text[cs:ce] == quote
            ):
                continue

            idx = item.raw_text.find(quote)
            if idx >= 0:
                cit["char_start"] = idx
                cit["char_end"] = idx + len(quote)
                continue

            # Exact verbatim quote exists in another scoped item -> re-anchor deterministically
            reanchored = False
            if scoped_items:
                for candidate in scoped_items:
                    c_idx = candidate.raw_text.find(quote)
                    if c_idx >= 0:
                        cit["item_id"] = candidate.item_id
                        cit["char_start"] = c_idx
                        cit["char_end"] = c_idx + len(quote)
                        reanchored = True
                        break

            if not reanchored and ("char_start" not in cit or "char_end" not in cit):
                # Let CitationSpan validate and FactGate report exact quote mismatch
                cit["char_start"] = 0
                cit["char_end"] = len(quote)

    return resolved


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
    def _build_user_prompt(topic_id: str, title: str, items: list[UnifiedItem]) -> tuple[str, dict[str, str]]:
        ref_map: dict[str, str] = {}
        serialized_items = []
        for idx, item in enumerate(items, start=1):
            ref_id = f"S{idx}"
            ref_map[ref_id] = item.item_id
            serialized_items.append(
                {
                    "item_id": ref_id,
                    "channel": item.channel.value,
                    "actor_level": item.actor_level.value,
                    "source_name": item.source_name,
                    "published_at": item.published_at.isoformat(),
                    "url": item.url,
                    "raw_text": item.raw_text,
                }
            )
        prompt = json.dumps(
            {
                "topic_id": topic_id,
                "title": title,
                "archived_items": serialized_items,
            },
            ensure_ascii=False,
        )
        return prompt, ref_map

    def investigate(
        self,
        *,
        topic_id: str,
        title: str,
        items: list[UnifiedItem],
        max_items: int = 5,
    ) -> InvestigationOutcome:
        if not items:
            return InvestigationOutcome(
                passed=False,
                brief=None,
                gate_result=None,
                attempts=0,
                error="No archived items provided for investigation.",
            )

        scoped_items = items[:max_items] if max_items > 0 else items
        base_prompt, ref_map = self._build_user_prompt(topic_id, title, scoped_items)
        current_prompt = base_prompt
        last_brief: InvestigationBrief | None = None
        last_gate: GateResult | None = None

        supports_schema = "json_schema" in inspect.signature(self.llm.complete_json).parameters

        for attempt in range(1, self.max_retries + 2):
            if supports_schema:
                raw_json = self.llm.complete_json(  # type: ignore[call-arg]
                    system_prompt=_SYSTEM_PROMPT,
                    user_prompt=current_prompt,
                    json_schema=_DRAFT_JSON_SCHEMA,
                )
            else:
                raw_json = self.llm.complete_json(system_prompt=_SYSTEM_PROMPT, user_prompt=current_prompt)
            aligned_json = resolve_citation_offsets(
                raw_json,
                self.store,
                ref_map=ref_map,
                scoped_items=scoped_items,
            )
            try:
                brief = InvestigationBrief.model_validate(aligned_json)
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
