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


def _split_subtitle_clauses(text: str, *, max_chars: int = 16) -> list[str]:
    """Split a sentence into short, single-line subtitle clauses (8-16 chars)."""
    raw_parts = [p.strip() for p in re.split(r"[，。；！？、：]+", text) if p.strip()]
    clauses: list[str] = []
    for part in raw_parts:
        if len(part) <= max_chars:
            if clauses and len(clauses[-1]) + len(part) <= 13:
                clauses[-1] = f"{clauses[-1]}，{part}"
            else:
                clauses.append(part)
        else:
            # Break long clauses cleanly near midpoint without splitting digits/English words
            idx = 0
            while idx < len(part):
                end = min(idx + max_chars, len(part))
                if end < len(part):
                    # Avoid splitting inside an ASCII/number token
                    while end > idx + 6 and part[end - 1].isascii() and part[end].isascii():
                        end -= 1
                chunk = part[idx:end].strip()
                if chunk:
                    clauses.append(chunk)
                idx = end
    return clauses or [text[:max_chars]]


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
    if any(k in st for k in ("不能聘用", "解除就业协议", "不能签订聘用合同", "未载明", "9人获准入编")):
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

    selected_claims: list[tuple[str, FactClaim]] = []
    per_chapter_cap = {
        "ch_hire": 3,
        "ch_reject": 4,
        "ch_resp": 4,
        "ch_l2": 3,
        "ch_l3": 2,
    }
    for cid, _, _ in chapter_order:
        cap = per_chapter_cap.get(cid, 3)
        for c in grouped[cid][:cap]:
            if len(selected_claims) < max_claims:
                selected_claims.append((cid, c))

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

    # Opening hook grounded in the brief title and first claim
    first_claim = selected_claims[0][1]
    first_cit = first_claim.citations[0]
    first_item = store.get(first_cit.item_id)
    _add_narration(
        chapters[0].chapter_id,
        "贵州紫云县公费师范生招录风波，眼下成了舆论焦点。",
        claim=first_claim,
        item_id=first_cit.item_id,
        quote=first_cit.quote,
        source_name=first_item.source_name if first_item else None,
    )

    chapter_bridges = {
        "ch_hire": "先把时间线拉回到招录和到岗之初。",
        "ch_reject": "转折发生在入职大约三个月之后。",
        "ch_resp": "舆论发酵之后，当地通报和补偿方案接连出现。",
        "ch_l2": "回到制度本身，现行条例对聘用和解聘有明确规定。",
        "ch_l3": "把视角放宽，再看紫云县公开的财政与教育投入底账。",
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
            claim.statement,
            claim=claim,
            item_id=cit.item_id,
            quote=cit.quote,
            source_name=src_name,
        )

    # Closing wrap-up grounded in final claim
    last_cid, last_claim = selected_claims[-1]
    last_cit = last_claim.citations[0]
    last_item = store.get(last_cit.item_id)
    _add_narration(
        last_cid,
        "联合调查组的最终结论，以及六名学生编制的去向，仍有待后续公开通报。",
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
