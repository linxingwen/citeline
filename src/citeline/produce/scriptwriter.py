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


class VideoScript(BaseModel):
    """Complete narration script and evidence bindings for one video slice."""

    topic_id: str
    title: str
    chapters: list[ChapterSpec]
    lines: list[ScriptLine]


def _normalize_spoken_text(text: str) -> str:
    """Convert symbols/punctuation into natural spoken Chinese for TTS."""
    s = text.strip()
    s = re.sub(r"(\d+(?:\.\d+)?)%", r"百分之\1", s)
    s = s.replace("《", "").replace("》", "")
    s = s.replace("“", "").replace("”", "")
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

    # Reference-Info style opening greeting & case framing
    first_claim = selected_claims[0][1]
    first_cit = first_claim.citations[0]
    first_item = store.get(first_cit.item_id)
    opening_core = brief.opening_hook or f"今天我们追踪的是一起引发广泛关注的基层引才争议：{brief.title}。"
    _add_narration(
        chapters[0].chapter_id,
        (
            "欢迎收看本期参考核验。"
            f"{opening_core}"
            "事情是怎么一步步走到今天的？我们按时间线，对照公开通报和法规底账逐一核对。"
        ),
        claim=first_claim,
        item_id=first_cit.item_id,
        quote=first_cit.quote,
        source_name=first_item.source_name if first_item else None,
    )

    chapter_bridges = {
        "ch_hire": "先把时间线拉回到招录和到岗之初。",
        "ch_reject": "按理说三方协议签完就算尘埃落定，但转折发生在入职大约三个月之后。",
        "ch_resp": "一边是错过秋招春招的应届生，另一边是事后才提出的口头拒聘。舆论发酵后，当地通报和补偿方案陆续跟进。",
        "ch_l2": "把补偿提高到十万元，为什么仍有学生拒绝妥协？回到制度本身，现行条例对聘用和解聘有明确规定。",
        "ch_l3": "既然条例对解聘有明确门槛，当地又为什么在编制上出现拉锯？把视角放宽，再看紫云县公开的财政与教育投入底账。",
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

    # Closing wrap-up tying L3 fiscal/education context back to the core dispute
    last_cid, last_claim = selected_claims[-1]
    last_cit = last_claim.citations[0]
    last_item = store.get(last_cit.item_id)
    closing_text = brief.closing_synthesis or (
        "一边是经济突破百亿、学位快速扩容带来的师资需求，"
        "一边却在入编关口用十万元补偿代替编制承诺。"
        "联合调查组最终如何界定这批公费师范生的编制归属，仍有待后续公开通报。"
        if any(cid == "ch_l3" for cid, _ in selected_claims)
        else "联合调查组的最终结论，以及六名学生编制的去向，仍有待后续公开通报。"
    )
    _add_narration(
        last_cid,
        closing_text,
        claim=last_claim,
        item_id=last_cit.item_id,
        quote=last_cit.quote,
        source_name=last_item.source_name if last_item else None,
    )

    return VideoScript(topic_id=brief.topic_id, title=brief.title, chapters=chapters, lines=lines)


def write_vo_lines(script: VideoScript, out_path: Path) -> Path:
    """Write dual-track `display_text || spoken_text` file for OmniVoice TTS."""
    out_path.parent.mkdir(parents=True, exist_ok=True)
    buf: list[str] = [f"# topic: {script.topic_id}", f"# title: {script.title}"]
    last_ch: Optional[str] = None
    for ln in script.lines:
        if ln.chapter_id != last_ch:
            buf.append(f"# chapter: {ln.chapter_id}")
            last_ch = ln.chapter_id
        buf.append(f"{ln.display_text} || {ln.spoken_text}")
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
    speed: float = 1.06,
    pause_ms: int = 180,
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
