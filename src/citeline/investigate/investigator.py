"""L1-L3 investigation orchestrator wired directly to FactGate verification."""

from __future__ import annotations

import copy
import inspect
import json
import re
from dataclasses import dataclass
from typing import Any, Literal, Protocol

from pydantic import BaseModel, Field

from citeline.investigate.factgate import FactGate, GateResult


class LLMClient(Protocol):
    """Minimal protocol for optional pluggable JSON-completion clients (e.g. test doubles)."""

    def complete_json(self, *, system_prompt: str, user_prompt: str) -> dict[str, Any]: ...
from citeline.schema.models import (
    ActorLevel,
    FactClaim,
    InvestigationBrief,
    InvestigationDepth,
    StanceShift,
    UnifiedItem,
)
from citeline.storage.archive import ArchiveStore
from citeline.storage.snapshots import SnapshotStore, detect_paywall_text


def prefer_non_paywalled_items(items: list[UnifiedItem], store: ArchiveStore) -> list[UnifiedItem]:
    """Rank free authoritative sources ahead of paywalled items so briefs rely less on paywall fallbacks."""
    snap_store = SnapshotStore(store.root_dir)
    tier_rank = {
        ActorLevel.CENTRAL_GOV: 0,
        ActorLevel.LOCAL_GOV: 1,
        ActorLevel.CENTRAL_MEDIA: 2,
        ActorLevel.LOCAL_MEDIA: 3,
        ActorLevel.COMMERCIAL_MEDIA: 4,
        ActorLevel.INDIVIDUAL: 5,
    }

    def _sort_key(it: UnifiedItem) -> tuple[int, int, str]:
        snap = snap_store.get_snapshot(it.item_id)
        is_pw = (snap.paywalled if snap is not None else False) or detect_paywall_text(it.raw_text)
        return (1 if is_pw else 0, tier_rank.get(it.actor_level, 9), it.published_at.isoformat())

    return sorted(items, key=_sort_key)


def normalize_claims_timeline(
    claims: list[FactClaim],
    *,
    dedup_threshold: float = 0.45,
) -> list[FactClaim]:
    """Deduplicate overlapping claims and sort chronologically (L1 -> L2 -> L3)."""
    depth_rank = {
        InvestigationDepth.L1_TIMELINE: 0,
        InvestigationDepth.L2_RULES: 1,
        InvestigationDepth.L3_PUBLIC_DATA: 2,
    }

    def _bigrams(text: str) -> set[str]:
        return {text[i : i + 2] for i in range(max(0, len(text) - 1))}

    deduped: list[FactClaim] = []
    for cand in claims:
        bg1 = _bigrams(cand.statement)
        duplicate = False
        for i, prev in enumerate(deduped):
            if cand.depth_level != prev.depth_level or not bg1:
                continue
            bg2 = _bigrams(prev.statement)
            if not bg2:
                continue
            if len(bg1 & bg2) / len(bg1 | bg2) >= dedup_threshold:
                if len(cand.statement) > len(prev.statement):
                    deduped[i] = cand
                duplicate = True
                break
        if not duplicate:
            deduped.append(cand)

    deduped.sort(
        key=lambda c: (
            depth_rank.get(c.depth_level, 9),
            c.event_time.strftime("%Y-%m-%dT%H:%M:%S") if c.event_time else "9999-12-31T23:59:59",
            c.claim_id,
        )
    )
    return [c.model_copy(update={"claim_id": f"C{idx}"}) for idx, c in enumerate(deduped, start=1)]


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
    evidence_role: str | None = None


class _LLMBriefDraft(BaseModel):
    topic_id: str
    title: str
    claims: list[_LLMClaimDraft] = Field(..., min_length=1)
    stop_reason: str


_DRAFT_JSON_SCHEMA = _LLMBriefDraft.model_json_schema()


class _ShiftItemDraft(BaseModel):
    shift_id: str
    actor: str
    early_claim_id: str
    later_claim_id: str
    shift_summary: str


class _ShiftSynthesisDraft(BaseModel):
    stance_shifts: list[_ShiftItemDraft] = Field(default_factory=list)


_SHIFT_JSON_SCHEMA = _ShiftSynthesisDraft.model_json_schema()

_SHIFT_PROMPT = """You are comparing verified factual claims in chronological order to identify explicit stance/policy/narrative shifts (e.g. an earlier promise or rumor vs a later official response or reversal).
Rules:
1. Only output a shift when two distinct claim_ids clearly show an earlier statement/promise/rumor and a later response/reversal/clarification.
2. Never invent claim_ids; use ONLY the exact claim_ids provided.
3. Keep shift_summary strictly objective (no speculation on motives).
4. Output JSON matching {"stance_shifts": [{"shift_id": "S1", "actor": str, "early_claim_id": str, "later_claim_id": str, "shift_summary": str}]}.
"""


class EvidenceRetriever(Protocol):
    """Proactive retriever for missing L2 rules or L3 public structural data."""

    def retrieve(self, *, query_hints: list[str], exclude_ids: set[str]) -> list[UnifiedItem]: ...


_GENERIC_RULE_HINTS = frozenset(
    {"条例", "规定", "办法", "公告", "通报", "预算", "决算", "细则", "意见", "通知", "方案", "标准", "国务院", "政府", "部门", "调查"}
)


class ArchiveRuleRetriever:
    """Retrieves topic-relevant L2/L3 authoritative items from ArchiveStore."""

    def __init__(self, store: ArchiveStore, *, max_results: int = 3) -> None:
        self.store = store
        self.max_results = max_results

    def retrieve(self, *, query_hints: list[str], exclude_ids: set[str]) -> list[UnifiedItem]:
        clean_hints = [h.strip() for h in query_hints if h and h.strip()]
        if not clean_hints:
            return []
        specific_hints = [h for h in clean_hints if h not in _GENERIC_RULE_HINTS]
        candidates: list[tuple[int, UnifiedItem]] = []
        for item in self.store.list_all():
            if item.item_id in exclude_ids:
                continue
            if item.actor_level not in (ActorLevel.CENTRAL_GOV, ActorLevel.LOCAL_GOV, ActorLevel.CENTRAL_MEDIA):
                continue
            hay = f"{item.title or ''}\n{item.raw_text}"
            specific_hits = sum(1 for hint in specific_hints if hint in hay)
            if specific_hints and specific_hits == 0:
                continue
            all_hits = sum(1 for hint in clean_hints if hint in hay)
            if all_hits > 0:
                candidates.append((specific_hits * 3 + all_hits, item))
        candidates.sort(key=lambda pair: pair[0], reverse=True)
        return [item for _, item in candidates[: self.max_results]]


_L3_DATA_RE = re.compile(r"(?:一般公共预算|财政自给率|生产总值|GDP|亿元|占比|决算|预算支出).*?(?:\d+(?:\.\d+)?%|\d+(?:\.\d+)?亿元)")
_L3_EXCLUDE_RE = re.compile(r"(?:补偿|赔偿)")
_L2_RULE_RE = re.compile(r"(?:《[^》]*(?:条例|规定|办法|法)》|聘用合同|公开招聘|解除聘用合同)")


def normalize_claim_depths(claims: list[FactClaim], store: ArchiveStore) -> list[FactClaim]:
    """Deterministically correct obvious 7B depth_level misclassifications (e.g. L3 fiscal stats tagged as L2)."""
    normalized: list[FactClaim] = []
    for claim in claims:
        cit = claim.citations[0]
        src = store.get(cit.item_id)
        combined = f"{claim.statement} {cit.quote}"
        new_depth = claim.depth_level

        if (
            src is not None
            and src.actor_level in (ActorLevel.CENTRAL_GOV, ActorLevel.LOCAL_GOV, ActorLevel.CENTRAL_MEDIA)
            and _L3_DATA_RE.search(combined)
            and not _L3_EXCLUDE_RE.search(combined)
        ):
            new_depth = InvestigationDepth.L3_PUBLIC_DATA
        elif (
            src is not None
            and src.actor_level in (ActorLevel.CENTRAL_GOV, ActorLevel.LOCAL_GOV)
            and claim.depth_level == InvestigationDepth.L1_TIMELINE
            and _L2_RULE_RE.search(combined)
        ):
            new_depth = InvestigationDepth.L2_RULES

        normalized.append(
            claim.model_copy(update={"depth_level": new_depth}) if new_depth != claim.depth_level else claim
        )
    # Ensure multi-claim statistical-release news briefs never lose all L1_timeline anchors when every claim has numbers
    if len(normalized) >= 2 and not any(c.depth_level == InvestigationDepth.L1_TIMELINE for c in normalized):
        dated_idx = max(
            range(len(normalized)),
            key=lambda i: (
                normalized[i].event_time.timestamp() if normalized[i].event_time else 0.0,
                -i,
            ),
        )
        normalized[dated_idx] = normalized[dated_idx].model_copy(
            update={"depth_level": InvestigationDepth.L1_TIMELINE}
        )
    return normalized


_VALID_EVIDENCE_ROLES = frozenset(
    {
        "core_fact",
        "rule_regulation",
        "historical_parallel",
        "media_commentary",
        "micro_account",
        "official_response",
    }
)

_ROLE_LABELS: dict[str, str] = {
    "rule_regulation": "制度/法规条款",
    "historical_parallel": "历史/同类对照",
    "media_commentary": "权威媒体评论切片",
    "micro_account": "微观当事人/算账",
}

_HIST_PARALLEL_RE = re.compile(
    r"(?:此前|去年|前年|两年前|三年前|早在|历史上|过去|同期|曾经|累计发生|(?:19|20)\d{2}年.*?(?:就曾|曾|脱钩|印发|上线|规定|出台|发生))"
)
_MEDIA_COMMENT_RE = re.compile(
    r"(?:评论|刊文|发文指出|专栏|社论|财新|澎湃|上观|新黄河|潮新闻|三联|经济观察报|南方周末|专家(?:表示|指出|认为)|研究人士|律师(?:表示|指出|认为))"
)
_MICRO_ACCOUNT_RE = re.compile(
    r"(?:受访|记者.*?(?:购买|暗访|走访|测验)|前员工|农户|骑手|家长|车主|消费者|市民|底薪|生活费|社保|每斤|每天|每月|收入|工资|学费|门票)"
)
_OFFICIAL_RESP_RE = re.compile(
    r"(?:通报|回应|声明|公告|联合调查组|已介入调查|立案|约谈|责令|撤回|解除.*劳动关系|成立专项组|答复)"
)


def enrich_claims_depth_ammo(
    claims: list[FactClaim],
    store: ArchiveStore,
) -> tuple[list[FactClaim], list[str]]:
    """Deterministically tag missing evidence_role values and summarize captured depth ammo."""
    enriched: list[FactClaim] = []
    ammo_seen: list[str] = []

    for claim in claims:
        role = claim.evidence_role if claim.evidence_role in _VALID_EVIDENCE_ROLES else None
        if role is None:
            combined = f"{claim.statement} {claim.citations[0].quote if claim.citations else ''}"
            if claim.depth_level == InvestigationDepth.L2_RULES or _L2_RULE_RE.search(combined):
                role = "rule_regulation"
            elif _MEDIA_COMMENT_RE.search(combined):
                role = "media_commentary"
            elif _MICRO_ACCOUNT_RE.search(combined):
                role = "micro_account"
            elif _HIST_PARALLEL_RE.search(combined):
                role = "historical_parallel"
            elif _OFFICIAL_RESP_RE.search(combined):
                role = "official_response"
            else:
                role = "core_fact"
        updated = claim.model_copy(update={"evidence_role": role}) if claim.evidence_role != role else claim
        enriched.append(updated)
        label = _ROLE_LABELS.get(role)
        if label and label not in ammo_seen:
            ammo_seen.append(label)

    return enriched, ammo_seen


def detect_evidence_gaps(claims: list[FactClaim]) -> list[str]:
    """Identify missing L2 (explicit rules) or L3 (public structural data) dimensions."""
    depths = {c.depth_level for c in claims}
    gaps: list[str] = []
    if InvestigationDepth.L2_RULES not in depths:
        gaps.append("缺少 L2 显性规则对照（官方原始公告/国家法律法规/国标原文）")
    if InvestigationDepth.L3_PUBLIC_DATA not in depths:
        gaps.append("缺少 L3 公开结构数据支撑（预决算公开/监管通报/工商或财报数据）")
    return gaps

_SYSTEM_PROMPT = """You are Citeline's factual investigation synthesizer.
Rules (strictly enforced by deterministic FactGate):
1. State ONLY objective facts directly supported by the provided archived items. Never speculate on motives.
2. Extract 6 to 10 distinct, high-information-density factual claims across all provided sources (do NOT repeat the same fact, do NOT copy news datelines, and NEVER extract hollow boilerplate sentences with zero concrete facts/numbers such as "某官员/统计师对某数据进行了解读" or "延续总体平稳、向新向优发展态势").
3. Title-core priority & Depth-Ammo Completeness: ALWAYS prioritize extracting the exact core numbers, sub-metrics, and direct trigger event mentioned in the investigation title FIRST (e.g., if the title is about "11月CPI同比上涨0.6%", extract the 11月 CPI/PPI breakdown and core drivers BEFORE any older prior-month macro figures). Whenever a source mentions an official announcement, bureau response, or joint investigation team ("联合调查组" / "情况通报"), extract it as an explicit "L1_timeline" claim. In addition, actively mine the provided sources for at least 1–2 "depth ammo" claims whenever present:
   - Explicit institutional rules / regulations / national standards (`evidence_role="rule_regulation"`, `L2_rules`)
   - Historical parallels, prior announcements/propaganda contrast ("合订本"), or multi-year trends (`evidence_role="historical_parallel"`)
   - Authoritative media commentary / named expert analysis with punchy verbatim quotes (`evidence_role="media_commentary"`)
   - First-hand interviewee accounts or micro-level cost/income/enforcement calculations (`evidence_role="micro_account"`)
4. Whenever a source contains first-hand interviewee accounts, affected-party stories, or concrete impact details (e.g. named/aliased interviewees like "梅子", signed agreements, lost opportunities, wage/class suspension), you MUST extract them as dedicated "L1_timeline" claims with `evidence_role="micro_account"` rather than omitting personal testimony.
5. Write "statement" in clear, concise, readable Chinese summarizing the concrete fact, date, number, obligation, or rule change. Set "event_time" to the actual date/time the event happened in the text (not the article publish date if different), or null if unspecified.
5. Classify each claim STRICTLY:
   - "L1_timeline": event milestones, promises, reversals, compensation changes, party responses, and official investigation notices.
   - "L2_rules": ONLY explicit legal articles, national regulations, or binding procedural rules (e.g.《条例》条文、招录程序规定). Do NOT put case-specific compensation amounts or individual disputes into "L2_rules".
   - "L3_public_data": public quantitative data (budgets, fiscal self-sufficiency ratios, inspection counts) when present in sources.
6. Every claim MUST use exact keys: "claim_id", "statement", "depth_level", "citations", "event_time", "actor", and optional "evidence_role" (`core_fact`|`rule_regulation`|`historical_parallel`|`media_commentary`|`micro_account`|`official_response`).
7. Journalistic objectivity: attribute claims to their speaker/source (e.g. "官方通报称", "受访者表示"). Before an official accident or legal conclusion is issued, NEVER use verbs implying intentional human agency (e.g. "引燃", "蓄意", "故意"); describe observable physical facts neutrally (e.g. "燃烧的物体").
8. Source credibility ladder & strict topic focus: NEVER rely on unverified personal UGC/repost accounts when official notices or licensed media reports exist for the same fact; NEVER merge two unrelated facts into one claim; if a source is a multi-story digest/roundup (e.g. "能源早报", "财经早报", "要闻速览"), extract ONLY facts strictly about the given investigation title and IGNORE all other unrelated company announcements or items in that digest.
9. Every citation MUST use exact keys: "item_id" and "quote", where "quote" is a single focused verbatim sentence (15-90 chars) copied character-for-character from raw_text (NEVER cite empty news wire datelines like "新华社北京X月X日电" or "本报讯").
10. Also output a concise "short_label" (4-7 Chinese characters, semantically complete without agency/year prefixes like "国家统计局：" or "2026年", e.g. "最高检金融反腐", "11月CPI与PPI", "医保基金预付", "国网招聘泄题").
11. Return ONLY a JSON object matching this structure:
{
  "topic_id": "example-topic",
  "title": "Concise Investigation Title",
  "short_label": "4到7字完整短标题",
  "claims": [
    {
      "claim_id": "C1",
      "statement": "2025年5月28日国务院签署第809号令公布《政务数据共享条例》，自2025年8月1日起施行。",
      "depth_level": "L1_timeline",
      "citations": [
        {
          "item_id": "S3",
          "quote": "《政务数据共享条例》已经2025年5月9日国务院第59次常务会议通过，现予公布，自2025年8月1日起施行。"
        }
      ],
      "event_time": "2025-05-28T00:00:00",
      "actor": "国务院"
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
        if "evidence_role" in claim and claim["evidence_role"] not in _VALID_EVIDENCE_ROLES:
            claim["evidence_role"] = None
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

            # If model swapped trailing punctuation (e.g. '，' -> '。'), trim only trailing punctuation and verify exact substring
            trimmed = quote.rstrip("。，；.,;")
            if len(trimmed) >= 12:
                t_idx = item.raw_text.find(trimmed)
                if t_idx >= 0:
                    cit["quote"] = trimmed
                    cit["char_start"] = t_idx
                    cit["char_end"] = t_idx + len(trimmed)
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
    def _is_cloud_llm(llm: Any) -> bool:
        """Detect cloud OpenAI-compatible endpoints (128K-1M context) vs local 8GB VRAM engines."""
        base = str(getattr(llm, "base_url", "") or "").lower().strip()
        if not base:
            return False
        return not any(h in base for h in ("127.0.0.1", "localhost", "0.0.0.0", "::1"))

    @staticmethod
    def _split_item_chunks(item: UnifiedItem, max_chars: int = 1800) -> list[str]:
        """Split a long raw_text into sentence-aligned chunks for focused 7B extraction."""
        text = item.raw_text
        if len(text) <= max_chars:
            return [text]
        chunks: list[str] = []
        start = 0
        while start < len(text):
            end = min(start + max_chars, len(text))
            if end < len(text):
                cut = max(text.rfind("。", start, end), text.rfind("\n", start, end))
                if cut > start + max_chars // 3:
                    end = cut + 1
            chunks.append(text[start:end])
            start = end
        return chunks

    @staticmethod
    def _build_user_prompt(
        topic_id: str,
        title: str,
        items: list[UnifiedItem],
        text_overrides: list[str] | None = None,
    ) -> tuple[str, dict[str, str]]:
        ref_map: dict[str, str] = {}
        serialized_items = []
        for idx, item in enumerate(items, start=1):
            ref_id = f"S{idx}"
            ref_map[ref_id] = item.item_id
            body = text_overrides[idx - 1] if text_overrides is not None else item.raw_text
            serialized_items.append(
                {
                    "item_id": ref_id,
                    "channel": item.channel.value,
                    "actor_level": item.actor_level.value,
                    "source_name": item.source_name,
                    "published_at": item.published_at.isoformat(),
                    "url": item.url,
                    "raw_text": body,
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
        retriever: EvidenceRetriever | None = None,
        detect_shifts: bool = False,
        supplemental_hints: list[str] | None = None,
        mode: Literal["reference", "deep_dive"] = "reference",
    ) -> InvestigationOutcome:
        if not items:
            return InvestigationOutcome(
                passed=False,
                brief=None,
                gate_result=None,
                attempts=0,
                error="No archived items provided for investigation.",
            )

        title_bg = {title[i : i + 2] for i in range(max(0, len(title) - 1))}
        latest_ts = max(x.published_at for x in items).timestamp()
        auth_rank = {
            ActorLevel.CENTRAL_GOV: 5,
            ActorLevel.LOCAL_GOV: 4,
            ActorLevel.CENTRAL_MEDIA: 3,
            ActorLevel.LOCAL_MEDIA: 2,
            ActorLevel.COMMERCIAL_MEDIA: 1,
            ActorLevel.INDIVIDUAL: 0,
        }

        def _item_relevance_key(x: UnifiedItem) -> tuple[float, int, float]:
            head = f"{x.title or ''}\n{x.raw_text[:200]}"
            hbg = {head[i : i + 2] for i in range(max(0, len(head) - 1))}
            overlap = (len(title_bg & hbg) / max(1, len(title_bg))) if title_bg else 0.0
            # Strongly prefer items matching the exact title/month and published within 7 days of latest
            fresh_bonus = 0.25 if (latest_ts - x.published_at.timestamp()) <= 7 * 86400 else 0.0
            return (round(overlap + fresh_bonus, 3), auth_rank.get(x.actor_level, 0), x.published_at.timestamp())

        ranked = sorted(items, key=_item_relevance_key, reverse=True)
        # Same-event isolation guard: keep the primary anchor item, drop unrelated items that only matched broad words
        if len(ranked) > 1 and len(title_bg) >= 4:
            filtered_ranked = [ranked[0]]
            for cand in ranked[1:]:
                head = f"{cand.title or ''}\n{cand.raw_text[:200]}"
                hbg = {head[i : i + 2] for i in range(max(0, len(head) - 1))}
                ov = len(title_bg & hbg) / max(1, len(title_bg))
                if ov >= 0.16:
                    filtered_ranked.append(cand)
            ranked = filtered_ranked
        if max_items > 0 and len(ranked) > max_items:
            scoped_items = ranked[:max_items]
        else:
            scoped_items = ranked
        total_chars = sum(len(it.raw_text) for it in scoped_items)
        chunk_threshold = 18000 if self._is_cloud_llm(self.llm) else 5000
        if total_chars > chunk_threshold:
            outcome = self._investigate_chunked(
                topic_id=topic_id,
                title=title,
                items=scoped_items,
                max_claims_target=12 if mode == "reference" else 16,
            )
        else:
            outcome = self._investigate_batch(topic_id=topic_id, title=title, items=scoped_items)

        if not outcome.passed or outcome.brief is None:
            return outcome

        claims = normalize_claim_depths(list(outcome.brief.claims), self.store)
        attempts = outcome.attempts
        gaps = detect_evidence_gaps(claims)

        # Proactive L2/L3 evidence retrieval when gaps exist and topic-specific hints are available
        if gaps and retriever is not None and supplemental_hints:
            hints = [h for h in supplemental_hints if h and h.strip()]
            extra_items = retriever.retrieve(
                query_hints=hints,
                exclude_ids={it.item_id for it in scoped_items},
            )
            for extra in extra_items:
                self.store.save(extra)
                extra_out = self._investigate_chunked(
                    topic_id=topic_id,
                    title=title,
                    items=[extra],
                )
                attempts += extra_out.attempts
                if extra_out.passed and extra_out.brief is not None:
                    seen_quotes = {c.citations[0].quote for c in claims}
                    for c in extra_out.brief.claims:
                        if c.citations[0].quote not in seen_quotes:
                            seen_quotes.add(c.citations[0].quote)
                            claims.append(c.model_copy(update={"claim_id": f"C{len(claims) + 1}"}))
            claims = normalize_claim_depths(claims, self.store)
            gaps = detect_evidence_gaps(claims)

        shifts: list[StanceShift] = list(outcome.brief.stance_shifts)
        if (detect_shifts or mode == "deep_dive") and len(claims) >= 2 and not shifts:
            shifts = self._synthesize_stance_shifts(claims)

        inquiry_points = list(outcome.brief.inquiry_points)
        visual_cards = list(outcome.brief.visual_cards)
        core_question = outcome.brief.core_question
        if mode == "deep_dive":
            from citeline.investigate.deep_inquiry import extract_visual_data_cards, run_deep_inquiry_loop

            claims, inquiry_points, deep_gaps = run_deep_inquiry_loop(
                self,
                topic_id=topic_id,
                title=title,
                base_claims=claims,
                retriever=retriever,
                existing_ids={it.item_id for it in scoped_items},
            )
            claims = normalize_claim_depths(claims, self.store)
            gaps = list(dict.fromkeys([*detect_evidence_gaps(claims), *deep_gaps]))
            if not visual_cards:
                visual_cards = extract_visual_data_cards(
                    title,
                    claims,
                    self.store,
                    stance_shifts=shifts,
                    llm=self.llm,
                )
            if not core_question and inquiry_points:
                core_question = inquiry_points[0].question

        claims, depth_ammo = enrich_claims_depth_ammo(claims, self.store)
        final_brief = outcome.brief.model_copy(
            update={
                "claims": claims,
                "stance_shifts": shifts,
                "evidence_gaps": gaps,
                "depth_ammo_summary": depth_ammo,
                "inquiry_points": inquiry_points,
                "visual_cards": visual_cards,
                "core_question": core_question,
            }
        )
        final_gate = self.gate.verify_brief(final_brief)
        if not final_gate.passed and shifts:
            # Drop invalid shift references rather than failing already verified claims
            valid_ids = {c.claim_id for c in claims}
            clean_shifts = [
                s for s in shifts
                if s.early_claim_id in valid_ids and s.later_claim_id in valid_ids and s.early_claim_id != s.later_claim_id
            ]
            final_brief = final_brief.model_copy(update={"stance_shifts": clean_shifts})
            final_gate = self.gate.verify_brief(final_brief)

        return InvestigationOutcome(
            passed=final_gate.passed,
            brief=final_brief,
            gate_result=final_gate,
            attempts=attempts,
            error=None if final_gate.passed else "Blocked by FactGate after synthesis.",
        )

    def _synthesize_stance_shifts(self, claims: list[FactClaim]) -> list[StanceShift]:
        payload = json.dumps(
            [
                {
                    "claim_id": c.claim_id,
                    "depth_level": c.depth_level.value,
                    "event_time": c.event_time.isoformat() if c.event_time else None,
                    "actor": c.actor,
                    "statement": c.statement,
                }
                for c in claims
            ],
            ensure_ascii=False,
        )
        supports_schema = "json_schema" in inspect.signature(self.llm.complete_json).parameters
        try:
            if supports_schema:
                raw = self.llm.complete_json(  # type: ignore[call-arg]
                    system_prompt=_SHIFT_PROMPT,
                    user_prompt=payload,
                    json_schema=_SHIFT_JSON_SCHEMA,
                )
            else:
                raw = self.llm.complete_json(system_prompt=_SHIFT_PROMPT, user_prompt=payload)
            draft = _ShiftSynthesisDraft.model_validate(raw)
            return [
                StanceShift(
                    shift_id=s.shift_id,
                    actor=s.actor,
                    early_claim_id=s.early_claim_id,
                    later_claim_id=s.later_claim_id,
                    shift_summary=s.shift_summary,
                )
                for s in draft.stance_shifts
            ]
        except Exception:  # noqa: BLE001 - non-fatal enhancement over verified claims
            return []

    def _investigate_chunked(
        self,
        *,
        topic_id: str,
        title: str,
        items: list[UnifiedItem],
        max_claims_target: int = 12,
    ) -> InvestigationOutcome:
        merged_claims = []
        seen_quotes: set[str] = set()
        total_attempts = 0

        chunk_size = 12000 if self._is_cloud_llm(self.llm) else 2400
        for item in items:
            if len(merged_claims) >= max_claims_target:
                break
            for chunk in self._split_item_chunks(item, max_chars=chunk_size):
                if len(merged_claims) >= max_claims_target:
                    break
                try:
                    outcome = self._investigate_batch(
                        topic_id=topic_id,
                        title=title,
                        items=[item],
                        text_overrides=[chunk],
                    )
                except Exception:
                    total_attempts += 1
                    continue
                total_attempts += outcome.attempts
                if outcome.passed and outcome.brief is not None:
                    for claim in outcome.brief.claims:
                        primary_quote = claim.citations[0].quote
                        if primary_quote in seen_quotes:
                            continue
                        seen_quotes.add(primary_quote)
                        merged_claims.append(
                            claim.model_copy(update={"claim_id": f"C{len(merged_claims) + 1}"})
                        )

        if not merged_claims:
            return InvestigationOutcome(
                passed=False,
                brief=None,
                gate_result=None,
                attempts=total_attempts,
                error="No verified claims could be extracted from chunked sources.",
            )

        normalized_claims = normalize_claims_timeline(merged_claims)
        merged_brief = InvestigationBrief(
            topic_id=topic_id,
            title=title,
            claims=normalized_claims,
            opening_hook=f"今天我们追踪的是一起引发广泛关注的事件：{title}。",
            stop_reason="L1-L3分块提取与FactGate全量逐字核验闭环。",
        )
        final_gate = self.gate.verify_brief(merged_brief)
        return InvestigationOutcome(
            passed=final_gate.passed,
            brief=merged_brief,
            gate_result=final_gate,
            attempts=total_attempts,
            error=None if final_gate.passed else "Blocked by FactGate after chunk merge.",
        )

    def _investigate_batch(
        self,
        *,
        topic_id: str,
        title: str,
        items: list[UnifiedItem],
        text_overrides: list[str] | None = None,
    ) -> InvestigationOutcome:
        base_prompt, ref_map = self._build_user_prompt(topic_id, title, items, text_overrides=text_overrides)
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
                scoped_items=items,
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
