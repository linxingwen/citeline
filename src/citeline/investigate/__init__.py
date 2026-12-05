"""Investigation layer exports."""

from citeline.investigate.events import (
    EventCluster,
    build_propagation_matrix,
    cluster_events,
    detect_silence_gaps,
    extract_event_tokens,
)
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
from citeline.investigate.web_retriever import (
    BingHtmlSearchProvider,
    CompositeRetriever,
    GovWebRetriever,
    SearchProvider,
    SearchResult,
)

__all__ = [
    "ArchiveRuleRetriever",
    "BingHtmlSearchProvider",
    "CompositeRetriever",
    "EventCluster",
    "EvidenceRetriever",
    "build_propagation_matrix",
    "cluster_events",
    "detect_silence_gaps",
    "extract_event_tokens",
    "FactGate",
    "GateResult",
    "GateViolation",
    "GovWebRetriever",
    "InvestigationOutcome",
    "Investigator",
    "LLMClient",
    "OpenAICompatibleClient",
    "ResonanceCluster",
    "RuleBasedTopicScorer",
    "SearchProvider",
    "SearchResult",
    "TopicScorer",
    "detect_resonance",
    "prefilter_items",
    "render_brief_markdown",
    "score_source_authority",
]
