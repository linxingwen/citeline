"""Scriptwriter and OmniVoice TTS bridge for 03_produce."""

from __future__ import annotations

import json
import os
import re
import subprocess
from pathlib import Path
from typing import Literal, Optional

from pydantic import BaseModel, Field

from citeline.schema.models import FactClaim, InvestigationBrief, InvestigationDepth
from citeline.storage.archive import ArchiveStore


class ChapterSpec(BaseModel):
    """Bottom progress-bar chapter segment."""

    chapter_id: str
    label: str = Field(description="Short 2-6 char label for the chapter bar.")
    title: str


class ScriptLine(BaseModel):
    """Single spoken + subtitled line synchronized with TTS timeline."""

    line_id: int
    chapter_id: str
    claim_id: Optional[str] = None
    display_text: str = Field(description="Clean subtitle text (ideally 8-16 Chinese chars).")
    spoken_text: str = Field(description="TTS-friendly spoken Chinese text.")
    evidence_item_id: Optional[str] = None
    highlight_quote: Optional[str] = None
    depth_level: Optional[str] = None
    actor: Optional[str] = None
    event_time: Optional[str] = None
    source_name: Optional[str] = None
    tts_group: Optional[int] = Field(
        default=None,
        description="Index into merged TTS timeline.json sentences when multiple subtitle clauses share one TTS utterance.",
    )


class VideoScript(BaseModel):
    """Complete narration script and evidence bindings for one video slice."""

    topic_id: str
    title: str
    chapters: list[ChapterSpec]
    lines: list[ScriptLine]


_DIGIT_CH = {"0": "零", "1": "一", "2": "二", "3": "三", "4": "四", "5": "五", "6": "六", "7": "七", "8": "八", "9": "九"}


def _normalize_spoken_text(text: str) -> str:
    """Convert symbols/punctuation/years into natural spoken Chinese for TTS."""
    s = text.strip()
    s = re.sub(r"(\d{4})年", lambda m: "".join(_DIGIT_CH[ch] for ch in m.group(1)) + "年", s)
    s = re.sub(r"(\d+(?:\.\d+)?)%", r"百分之\1", s)
    s = s.replace("《", "").replace("》", "")
    s = s.replace("“", "").replace("”", "")
    s = s.replace("‘", "").replace("’", "")
    s = s.replace('"', "").replace("—", "，").replace("–", "至")
    s = re.sub(r"\s+", " ", s).strip()
    return s


def _split_subtitle_clauses(text: str, *, max_chars: int = 24) -> list[str]:
    """Split a sentence into natural spoken Chinese breath units (never mid-word)."""
    raw_parts = [p.strip() for p in re.split(r"[，。；！？、：]+", text) if p.strip()]
    clauses: list[str] = []

    # Natural syntactic break tokens in Chinese (never pause right after "的")
    break_after = ("了", "后", "中", "时", "称", "表示", "认为", "要求", "规定", "实施")
    break_before = ("但", "而", "并", "与", "对", "在", "从", "被", "以及", "或者", "如果")

    def _split_long_clause(part: str) -> list[str]:
        if len(part) <= max_chars:
            return [part]
        candidates: list[int] = []
        for i in range(6, len(part) - 5):
            if part[i - 1].isascii() and part[i].isascii():
                continue
            if any(part[i:].startswith(tok) for tok in break_before):
                candidates.append(i)
            elif any(part[:i].endswith(tok) for tok in break_after):
                candidates.append(i)
        if candidates:
            mid = len(part) / 2
            best = min(candidates, key=lambda idx: abs(idx - mid))
            return _split_long_clause(part[:best].strip()) + _split_long_clause(part[best:].strip())
        return [part]

    pieces: list[str] = []
    for part in raw_parts:
        pieces.extend(p for p in _split_long_clause(part) if p)

    forward_prefixes = ("但", "而", "并", "或者", "以及", "其中", "对于", "此外")
    i = 0
    while i < len(pieces):
        cur = pieces[i]
        is_short_date = len(cur) <= 12 and cur.endswith(("年", "月", "日", "底", "起", "初"))
        is_transition = len(cur) <= 8 and cur.startswith(forward_prefixes)
        if (is_short_date or is_transition) and i + 1 < len(pieces) and len(cur) + len(pieces[i + 1]) + 1 <= 26:
            pieces[i + 1] = f"{cur}，{pieces[i + 1]}"
            i += 1
            continue
        if len(cur) < 6 and clauses and len(clauses[-1]) + len(cur) + 1 <= max_chars and not cur.startswith(forward_prefixes):
            clauses[-1] = f"{clauses[-1]}，{cur}"
        else:
            clauses.append(cur)
        i += 1
    return clauses or [text]


def _polish_for_spoken_narration(statement: str) -> str:
    """Tighten bureaucratic phrasing into natural spoken Chinese without altering facts."""
    s = statement.strip()
    s = s.replace("紫云苗族布依族自治县", "紫云县")
    s = s.replace("紫云自治县教育局", "紫云县教育局")
    s = s.replace("紫云自治县第一中学", "紫云一中")
    s = s.replace("紫云自治县", "紫云县")
    s = s.replace("工作人员称此事还在调查处理当中", "工作人员回应称此事还在调查处理")
    return s


def _classify_chapter(claim: FactClaim) -> tuple[str, str, str]:
    """Map a claim to (chapter_id, short_label, full_title)."""
    st = claim.statement
    if claim.depth_level == InvestigationDepth.L3_PUBLIC_DATA or any(
        k in st for k in ("生产总值", "财政", "亿元", "医共体", "学位", "示范县")
    ):
        return ("ch_l3", "财政底账", "地方财政与公共投入")
    if claim.depth_level == InvestigationDepth.L2_RULES or "条例" in st:
        return ("ch_l2", "条例对照", "事业单位招录法规对照")
    if any(k in st for k in ("通报", "调查组", "工作人员称", "拒绝接受补偿", "赔偿标准", "补偿标准")):
        return ("ch_resp", "通报与拉锯", "官方通报与补偿拉锯")
    if any(k in st for k in ("不能聘用", "解除就业协议", "不能签订聘用合同", "未载明", "9人获准入编", "被拒的12名")):
        return ("ch_reject", "口头拒聘", "到岗三月突遭口头拒聘")
    return ("ch_hire", "引才到岗", "公费师范生招录到岗")


def build_video_script(
    brief: InvestigationBrief,
    store: ArchiveStore,
    *,
    max_claims: int = 16,
    include_intro_outro: bool = True,
) -> VideoScript:
    """Build a deterministic, FactGate-grounded Reference-Info style script.

    Audio-visual separation: voiceover explains the causal story in plain spoken
    Chinese without robotic numbering, while exact quotes and figures live on
    the visual evidence cards.
    """
    chapter_order = [
        ("ch_hire", "引才到岗", "公费师范生招录到岗"),
        ("ch_reject", "口头拒聘", "到岗三月突遭口头拒聘"),
        ("ch_resp", "通报与拉锯", "官方通报与补偿拉锯"),
        ("ch_l2", "条例对照", "事业单位招录法规对照"),
        ("ch_l3", "财政底账", "地方财政与公共投入"),
    ]

    # Select balanced claims across chapters so the video stays 2-3.5 minutes
    grouped: dict[str, list[FactClaim]] = {cid: [] for cid, _, _ in chapter_order}
    for claim in brief.claims:
        cid, _, _ = _classify_chapter(claim)
        grouped[cid].append(claim)

    def _is_redundant(cand: FactClaim, existing: list[tuple[str, FactClaim]]) -> bool:
        s1 = cand.statement
        bg1 = {s1[i : i + 2] for i in range(max(0, len(s1) - 1))}
        if not bg1:
            return False
        for _, prev in existing:
            s2 = prev.statement
            bg2 = {s2[i : i + 2] for i in range(max(0, len(s2) - 1))}
            if not bg2:
                continue
            jaccard = len(bg1 & bg2) / len(bg1 | bg2)
            if jaccard >= 0.34:
                return True
        return False

    def _chrono_key(c: FactClaim) -> tuple[str, str]:
        if c.event_time is not None:
            return (c.event_time.strftime("%Y-%m-%dT%H:%M:%S"), c.claim_id)
        # Put undated compensation updates right before 2026-12-05 refusal
        if "赔偿标准" in c.statement or "补偿标准" in c.statement:
            return ("2026-12-03T00:00:00", c.claim_id)
        return ("9999-12-31T23:59:59", c.claim_id)

    for cid in grouped:
        grouped[cid].sort(key=_chrono_key)
    selected_claims: list[tuple[str, FactClaim]] = []
    per_chapter_cap = {
        "ch_hire": 3,
        "ch_reject": 4,
        "ch_resp": 5,
        "ch_l2": 3,
        "ch_l3": 2,
    }
    for cid, _, _ in chapter_order:
        cap = per_chapter_cap.get(cid, 3)
        added = 0
        for c in grouped[cid]:
            if added >= cap or len(selected_claims) >= max_claims:
                break
            if _is_redundant(c, selected_claims):
                continue
            selected_claims.append((cid, c))
            added += 1

    # Fallback if a topic has different structure and selected_claims is empty
    if not selected_claims:
        selected_claims = [("ch_hire", c) for c in brief.claims[:max_claims]]

    active_chapter_ids = {cid for cid, _ in selected_claims}
    chapters = [
        ChapterSpec(chapter_id=cid, label=label, title=title)
        for cid, label, title in chapter_order
        if cid in active_chapter_ids
    ]

    lines: list[ScriptLine] = []
    line_id = 0

    def _add_narration(
        chapter_id: str,
        sentence: str,
        *,
        claim: Optional[FactClaim] = None,
        item_id: Optional[str] = None,
        quote: Optional[str] = None,
        source_name: Optional[str] = None,
    ) -> None:
        nonlocal line_id
        for clause in _split_subtitle_clauses(sentence):
            lines.append(
                ScriptLine(
                    line_id=line_id,
                    chapter_id=chapter_id,
                    claim_id=claim.claim_id if claim else None,
                    display_text=clause,
                    spoken_text=_normalize_spoken_text(clause),
                    evidence_item_id=item_id,
                    highlight_quote=quote,
                    depth_level=claim.depth_level.value if claim else None,
                    actor=claim.actor if claim else None,
                    event_time=claim.event_time.strftime("%Y-%m-%d") if (claim and claim.event_time) else None,
                    source_name=source_name,
                )
            )
            line_id += 1

    if include_intro_outro:
        # Authentic Reference-Info opening: 1 crisp greeting directly into the news hook
        first_claim = selected_claims[0][1]
        first_cit = first_claim.citations[0]
        first_item = store.get(first_cit.item_id)
        clean_ep_title = re.sub(r"(事实核查|核查)$", "", brief.title).strip() or brief.title
        opening_line = brief.opening_hook or f"欢迎收看本期参考信息。先来看{clean_ep_title}。"
        if not opening_line.startswith(("大家好", "欢迎")):
            opening_line = f"欢迎收看本期参考信息。{opening_line}"
        _add_narration(
            chapters[0].chapter_id,
            opening_line,
            claim=first_claim,
            item_id=first_cit.item_id,
            quote=first_cit.quote,
            source_name=first_item.source_name if first_item else None,
        )

    corpus_text = "\n".join(c.statement for _, c in selected_claims)
    has_compensation = "补偿" in corpus_text or "赔偿" in corpus_text
    has_joint_probe = "联合调查组" in corpus_text or "编制" in corpus_text

    chapter_bridges = {
        "ch_hire": None,
        "ch_reject": "按理说三方协议签完就算尘埃落定，但三个月后情况变了。",
        "ch_resp": (
            "一边是错过秋招春招的应届生，另一边是事后才提出的口头拒聘。舆论发酵后，当地通报和补偿方案陆续跟进。"
            if ("师范" in corpus_text or has_compensation)
            else None
        ),
        "ch_l2": (
            "把补偿提高到十万元，为什么仍有学生拒绝妥协？"
            if has_compensation
            else None
        ),
        "ch_l3": "再看当地公开的经济社会与教育投入数据。",
    }

    seen_chapters: set[str] = set()
    for cid, claim in selected_claims:
        cit = claim.citations[0]
        item = store.get(cit.item_id)
        src_name = item.source_name if item else "公开报道"
        if cid not in seen_chapters:
            seen_chapters.add(cid)
            bridge = chapter_bridges.get(cid)
            if bridge and not (cid == chapters[0].chapter_id and len(lines) <= 4):
                _add_narration(
                    cid,
                    bridge,
                    claim=claim,
                    item_id=cit.item_id,
                    quote=cit.quote,
                    source_name=src_name,
                )

        _add_narration(
            cid,
            _polish_for_spoken_narration(claim.statement),
            claim=claim,
            item_id=cit.item_id,
            quote=cit.quote,
            source_name=src_name,
        )

    if include_intro_outro:
        # Closing wrap-up tying L3 fiscal/education context back to the core dispute
        last_cid, last_claim = selected_claims[-1]
        last_cit = last_claim.citations[0]
        last_item = store.get(last_cit.item_id)
        if brief.closing_synthesis:
            closing_text = brief.closing_synthesis
        elif any(cid == "ch_l3" for cid, _ in selected_claims) and has_joint_probe:
            closing_text = (
                "一边是经济突破百亿、学位快速扩容带来的师资需求，"
                "一边却在入编关口用十万元补偿代替编制承诺。"
                "联合调查组最终如何界定这批公费师范生的编制归属，仍有待后续公开通报。"
            )
        elif has_joint_probe:
            closing_text = "联合调查组的最终结论，以及六名学生编制的去向，仍有待后续公开通报。"
        else:
            closing_text = "以上为该事件目前已公开的核验事实与制度依据。"
        _add_narration(
            last_cid,
            closing_text,
            claim=last_claim,
            item_id=last_cit.item_id,
            quote=last_cit.quote,
            source_name=last_item.source_name if last_item else None,
        )

    return VideoScript(topic_id=brief.topic_id, title=brief.title, chapters=chapters, lines=lines)


_SUBJECTIVE_BLOCKLIST = (
    "令人震惊",
    "太离谱",
    "必须严惩",
    "惊天黑幕",
    "毫无疑问",
    "简直不可思议",
    "彻底实锤",
    "良心何在",
)

_NUMBER_TOKEN_RE = re.compile(r"\d+(?:\.\d+)?%?")


def verify_no_hallucinated_facts(
    source_claims: list[FactClaim],
    candidate_text: str,
    *,
    extra_allowed_text: str = "",
) -> bool:
    """Reject LLM-polished lines that introduce ungrounded numbers or subjective hype."""
    if not candidate_text or not candidate_text.strip():
        return False
    for bad in _SUBJECTIVE_BLOCKLIST:
        if bad in candidate_text:
            return False

    source_corpus_parts = [extra_allowed_text]
    for c in source_claims:
        source_corpus_parts.append(c.statement)
        if c.actor:
            source_corpus_parts.append(c.actor)
        if c.event_time:
            source_corpus_parts.append(c.event_time.strftime("%Y-%m-%d"))
            source_corpus_parts.append(f"{c.event_time.year}年{c.event_time.month}月{c.event_time.day}日")
        for cit in c.citations:
            source_corpus_parts.append(cit.quote)
    source_corpus = "\n".join(source_corpus_parts)

    allowed_nums = set(_NUMBER_TOKEN_RE.findall(source_corpus))
    # Also allow base numeric values without % when % is written as 百分之X
    allowed_plain = {tok.rstrip("%") for tok in allowed_nums}
    for tok in _NUMBER_TOKEN_RE.findall(candidate_text):
        plain = tok.rstrip("%")
        if tok not in allowed_nums and plain not in allowed_plain:
            return False
    return True


def polish_script_with_llm(
    script: VideoScript,
    claims: list[FactClaim],
    llm: Any,
    *,
    extra_allowed_text: str = "",
) -> VideoScript:
    """Optionally polish deterministic narration with an LLM while enforcing zero hallucination."""
    claims_by_id = {c.claim_id: c for c in claims}
    # Group lines by (chapter_id, claim_id) so each claim keeps its evidence binding
    groups: list[tuple[str, Optional[str], list[ScriptLine]]] = []
    for ln in script.lines:
        if groups and groups[-1][0] == ln.chapter_id and groups[-1][1] == ln.claim_id:
            groups[-1][2].append(ln)
        else:
            groups.append((ln.chapter_id, ln.claim_id, [ln]))

    payload_items = [
        {
            "idx": idx,
            "claim_id": cid or "",
            "source_statement": claims_by_id[cid].statement if (cid and cid in claims_by_id) else "",
            "draft": "，".join(x.display_text for x in grp_lines),
        }
        for idx, (_, cid, grp_lines) in enumerate(groups)
    ]

    sys_prompt = (
        "你是《参考信息》风格新闻核查节目的口播编辑。"
        "请把每条 draft 润色成更自然、平实、有连线感的中文口播短句。"
        "硬性要求：1) 严禁新增任何原文没有的数字、日期、金额、人名或结论；"
        "2) 严禁加入情绪化或主观评价词；"
        "3) 输出 JSON: {\"items\": [{\"idx\": 0, \"text\": \"...\"}]}。"
    )
    user_prompt = json.dumps({"items": payload_items}, ensure_ascii=False)
    try:
        res = llm.complete_json(system_prompt=sys_prompt, user_prompt=user_prompt)
    except Exception:
        return script

    rewritten_map: dict[int, str] = {}
    for entry in res.get("items") or []:
        if isinstance(entry, dict) and "idx" in entry and isinstance(entry.get("text"), str):
            rewritten_map[int(entry["idx"])] = entry["text"].strip()

    new_lines: list[ScriptLine] = []
    next_id = 0
    for idx, (ch_id, cid, grp_lines) in enumerate(groups):
        template = grp_lines[0]
        cand_text = rewritten_map.get(idx, "")
        scoped_claims = [claims_by_id[cid]] if (cid and cid in claims_by_id) else claims
        if cand_text and verify_no_hallucinated_facts(
            scoped_claims,
            cand_text,
            extra_allowed_text=extra_allowed_text + "\n" + "，".join(x.display_text for x in grp_lines),
        ):
            clauses = _split_subtitle_clauses(cand_text)
        else:
            clauses = [x.display_text for x in grp_lines]

        for clause in clauses:
            new_lines.append(
                ScriptLine(
                    line_id=next_id,
                    chapter_id=ch_id,
                    claim_id=cid,
                    display_text=clause,
                    spoken_text=_normalize_spoken_text(clause),
                    evidence_item_id=template.evidence_item_id,
                    highlight_quote=template.highlight_quote,
                    depth_level=template.depth_level,
                    actor=template.actor,
                    event_time=template.event_time,
                    source_name=template.source_name,
                )
            )
            next_id += 1

    return VideoScript(
        topic_id=script.topic_id,
        title=script.title,
        chapters=script.chapters,
        lines=new_lines,
    )


def build_episode_script(
    briefs_and_stores: list[tuple[InvestigationBrief, ArchiveStore]],
    *,
    episode_id: Optional[str] = None,
    episode_title: Optional[str] = None,
    max_claims_per_topic: int = 8,
) -> VideoScript:
    """Compose 2-3 verified InvestigationBriefs into one cohesive Reference-Info episode."""
    if not briefs_and_stores:
        raise ValueError("At least one (brief, store) pair is required.")
    if len(briefs_and_stores) == 1:
        brief, store = briefs_and_stores[0]
        return build_video_script(brief, store, max_claims=max_claims_per_topic)

    cn_ordinals = ["一", "二", "三", "四", "五"]
    titles = [b.title for b, _ in briefs_and_stores]
    ep_id = episode_id or ("ep_" + "_".join(b.topic_id[:10] for b, _ in briefs_and_stores[:3]))
    ep_title = episode_title or "；".join(t[:18] for t in titles)

    chapters: list[ChapterSpec] = []
    lines: list[ScriptLine] = []
    line_id = 0

    def _emit(
        chapter_id: str,
        sentence: str,
        *,
        claim: Optional[FactClaim] = None,
        item_id: Optional[str] = None,
        quote: Optional[str] = None,
        source_name: Optional[str] = None,
    ) -> None:
        nonlocal line_id
        for clause in _split_subtitle_clauses(sentence):
            lines.append(
                ScriptLine(
                    line_id=line_id,
                    chapter_id=chapter_id,
                    claim_id=claim.claim_id if claim else None,
                    display_text=clause,
                    spoken_text=_normalize_spoken_text(clause),
                    evidence_item_id=item_id,
                    highlight_quote=quote,
                    depth_level=claim.depth_level.value if claim else None,
                    actor=claim.actor if claim else None,
                    event_time=claim.event_time.strftime("%Y-%m-%d") if (claim and claim.event_time) else None,
                    source_name=source_name,
                )
            )
            line_id += 1

    for t_idx, (brief, store) in enumerate(briefs_and_stores):
        sub_script = build_video_script(
            brief,
            store,
            max_claims=max_claims_per_topic,
            include_intro_outro=False,
        )
        ch_id = f"ep_t{t_idx + 1}"
        ord_label = cn_ordinals[t_idx] if t_idx < len(cn_ordinals) else str(t_idx + 1)
        clean_title = re.sub(r"^(真实信源|事实核查|关于)", "", brief.title)
        clean_title = re.sub(r"[《》]", "", clean_title)
        clean_title = re.sub(r"(事实核查|争议报道|核查|争议)$", "", clean_title).strip()
        short_name = (clean_title or brief.title)[:7]
        chapters.append(
            ChapterSpec(
                chapter_id=ch_id,
                label=f"{ord_label}·{short_name}",
                title=brief.title,
            )
        )

        first_ln = sub_script.lines[0]
        spoken_title = re.sub(r"(事实核查|核查)$", "", brief.title).strip() or brief.title
        if t_idx == 0:
            _emit(
                ch_id,
                f"欢迎收看本期参考信息，先来看第一条。{spoken_title}。",
                item_id=first_ln.evidence_item_id,
                quote=first_ln.highlight_quote,
                source_name=first_ln.source_name,
            )
        else:
            _emit(
                ch_id,
                f"再来看下一条消息，{spoken_title}。",
                item_id=first_ln.evidence_item_id,
                quote=first_ln.highlight_quote,
                source_name=first_ln.source_name,
            )

        for ln in sub_script.lines:
            lines.append(ln.model_copy(update={"line_id": line_id, "chapter_id": ch_id}))
            line_id += 1

    last_ln = lines[-1]
    _emit(
        chapters[-1].chapter_id,
        "本期参考信息就到这里，感谢收看。",
        item_id=last_ln.evidence_item_id,
        quote=last_ln.highlight_quote,
        source_name=last_ln.source_name,
    )

    return VideoScript(
        topic_id=ep_id,
        title=ep_title,
        chapters=chapters,
        lines=lines,
    )


def write_vo_lines(
    script: VideoScript,
    out_path: Path,
    *,
    merge_sentences: bool = True,
    max_tts_chars: int = 56,
) -> Path:
    """Write dual-track `display_text || spoken_text` file for OmniVoice TTS.

    When ``merge_sentences=True``, consecutive clauses sharing the same
    ``(chapter_id, claim_id)`` are merged into natural complete sentences (up to
    ``max_tts_chars``) so OmniVoice speaks in one continuous breath, while
    ``ln.tts_group`` records the exact mapping back to single-line subtitles.
    """
    out_path.parent.mkdir(parents=True, exist_ok=True)
    buf: list[str] = [f"# topic: {script.topic_id}", f"# title: {script.title}"]

    if not merge_sentences:
        last_ch: Optional[str] = None
        for idx, ln in enumerate(script.lines):
            ln.tts_group = idx
            if ln.chapter_id != last_ch:
                buf.append(f"# chapter: {ln.chapter_id}")
                last_ch = ln.chapter_id
            buf.append(f"{ln.display_text} || {ln.spoken_text}")
        out_path.write_text("\n".join(buf) + "\n", encoding="utf-8")
        return out_path

    groups: list[list[ScriptLine]] = []
    for ln in script.lines:
        if groups:
            prev = groups[-1]
            same_scope = prev[0].chapter_id == ln.chapter_id and prev[0].claim_id == ln.claim_id
            cur_len = sum(len(x.display_text) for x in prev) + len(prev)
            if same_scope and (cur_len + len(ln.display_text) <= max_tts_chars):
                prev.append(ln)
                continue
        groups.append([ln])

    last_ch = None
    for g_idx, grp in enumerate(groups):
        ch_id = grp[0].chapter_id
        if ch_id != last_ch:
            buf.append(f"# chapter: {ch_id}")
            last_ch = ch_id
        for ln in grp:
            ln.tts_group = g_idx
        disp_joined = "，".join(x.display_text.rstrip("，。；！？") for x in grp) + "。"
        spk_joined = "，".join(x.spoken_text.rstrip("，。；！？") for x in grp) + "。"
        buf.append(f"{disp_joined} || {spk_joined}")

    out_path.write_text("\n".join(buf) + "\n", encoding="utf-8")
    return out_path


def synthesize_voiceover(
    vo_lines_path: Path,
    out_audio_path: Path,
    timeline_path: Path,
    *,
    tts_python: Optional[str] = None,
    tts_script: Optional[str] = None,
    voice: Optional[str] = None,
    speed: float = 0.84,
    pause_ms: int = 260,
) -> tuple[Path, Path]:
    """Run local OmniVoice TTS CLI to generate `vo.wav` and `timeline.json`."""
    py_exe = tts_python or os.getenv("CITELINE_TTS_PYTHON")
    script_file = tts_script or os.getenv("CITELINE_TTS_SCRIPT")
    voice_name = voice or os.getenv("CITELINE_TTS_VOICE", "male_young_low")

    if not py_exe or not script_file:
        raise RuntimeError(
            "TTS engine not configured. Set CITELINE_TTS_PYTHON and CITELINE_TTS_SCRIPT "
            "or pass --tts-python and --tts-script."
        )
    if not Path(py_exe).exists():
        raise FileNotFoundError(f"TTS python executable not found: {py_exe}")
    if not Path(script_file).exists():
        raise FileNotFoundError(f"TTS script not found: {script_file}")

    out_audio_path.parent.mkdir(parents=True, exist_ok=True)
    timeline_path.parent.mkdir(parents=True, exist_ok=True)

    cmd = [
        py_exe,
        script_file,
        "--text-file",
        str(vo_lines_path),
        "--voice",
        voice_name,
        "--speed",
        str(speed),
        "--pause-ms",
        str(pause_ms),
        "--out",
        str(out_audio_path),
        "--timeline",
        str(timeline_path),
    ]
    res = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")
    if res.returncode != 0:
        raise RuntimeError(f"OmniVoice TTS failed (code={res.returncode}): {res.stderr or res.stdout}")
    if not out_audio_path.exists() or not timeline_path.exists():
        raise RuntimeError("TTS exited 0 but output audio or timeline.json was not created.")
    return out_audio_path, timeline_path
