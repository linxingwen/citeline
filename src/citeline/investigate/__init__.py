"""Investigation layer exports."""

from citeline.investigate.factgate import FactGate, GateResult, GateViolation, score_source_authority
from citeline.investigate.funnel import (
    ResonanceCluster,
    RuleBasedTopicScorer,
    TopicScorer,
    detect_resonance,
    prefilter_items,
)
from citeline.investigate.investigator import InvestigationOutcome, Investigator
from citeline.investigate.llm import LLMClient, OpenAICompatibleClient
from citeline.investigate.renderer import render_brief_markdown

__all__ = [
    "FactGate",
    "GateResult",
    "GateViolation",
    "InvestigationOutcome",
    "Investigator",
    "LLMClient",
    "OpenAICompatibleClient",
    "ResonanceCluster",
    "RuleBasedTopicScorer",
    "TopicScorer",
    "detect_resonance",
    "prefilter_items",
    "render_brief_markdown",
    "score_source_authority",
]
