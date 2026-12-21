"""Handoff protocol generators for the 4-sheet dual-loop workflow.

Inner loop (Content Editor / web AI):
- ``01_script_review.md``  (upgrades ``review_pack.md`` with guidance header, round diff, locked items)
- ``02_video_review.md``   (splits web AI visual audit vs human 30s audio spot-check table)

Outer loop (Technical Supervisor / web AI):
- ``03_engine_retro.md``   (cumulative episode retro, never overwrites user edits)
- ``04_code_audit.md``     (engineering audit skeleton populated from git diff/status/tests)

Shared state:
- ``decisions.md``         (append/edit-safe lock ledger with reasons)
- ``.script_handoff_state.json`` (tracks script hash & round for ``01_script_review.md``)
"""

from __future__ import annotations

import hashlib
import json
import re
import subprocess
from datetime import datetime
from pathlib import Path
from typing import Any, Optional

DEFAULT_TEMPLATE_DIR = Path(__file__).resolve().parents[3] / "config" / "handoff_templates"


def resolve_handoff_dir(out_dir: Path) -> Path:
    """Place handoff sheets at ``<ep>/handoff/`` when ``out_dir`` is ``<ep>/video/``."""
    base = out_dir.parent if out_dir.name.lower() == "video" else out_dir
    handoff_dir = base / "handoff"
    handoff_dir.mkdir(parents=True, exist_ok=True)
    return handoff_dir


def _load_template(name: str, template_dir: Optional[Path] = None) -> str:
    tdir = template_dir or DEFAULT_TEMPLATE_DIR
    path = tdir / name
    return path.read_text(encoding="utf-8")


def _render_template(template: str, values: dict[str, Any]) -> str:
    """Safe literal placeholder substitution (never breaks on braces inside markdown/code)."""
    out = template
    for key, val in values.items():
        out = out.replace("{" + key + "}", str(val))
    return out


def format_mm_ss(seconds: float) -> str:
    sec = max(0, int(round(seconds)))
    mm, ss = divmod(sec, 60)
    return f"{mm:02d}:{ss:02d}"


def ensure_decisions_file(
    handoff_dir: Path,
    episode_id: str,
    *,
    template_dir: Optional[Path] = None,
) -> Path:
    """Create ``decisions.md`` only if missing so manual edits are never overwritten."""
    handoff_dir.mkdir(parents=True, exist_ok=True)
    decisions_path = handoff_dir / "decisions.md"
    if not decisions_path.exists():
        tpl = _load_template("decisions.md", template_dir)
        decisions_path.write_text(
            _render_template(tpl, {"episode_id": episode_id}),
            encoding="utf-8",
        )
    return decisions_path


_BULLET_LOCK_RE = re.compile(r"^\s*[-*]\s*(?:\[[xX ]\]\s*)?(.+)$")


def load_locked_items_summary(decisions_path: Path) -> str:
    """Parse non-example lock entries from ``decisions.md`` (4-column table OR bullet/checkbox list)."""
    if not decisions_path.is_file():
        return ">   - （暂无已锁定项）"
    rows: list[str] = []
    for raw in decisions_path.read_text(encoding="utf-8", errors="replace").splitlines():
        line = raw.strip()
        if not line:
            continue
        if line.startswith("|") and line.endswith("|"):
            cells = [c.strip() for c in line.strip("|").split("|")]
            if len(cells) < 4:
                continue
            if cells[0] in ("ID", "---") or all(ch in "-: " for ch in cells[0]):
                continue
            # Skip untouched template example row
            if "示例" in cells[2] and "待按本期实际补充" in cells[2]:
                continue
            lock_id, stage, item, reason = cells[0], cells[1], cells[2], cells[3]
            if item:
                rows.append(f">   - `{lock_id}`（{stage}）{item} — {reason}")
            continue
        bm = _BULLET_LOCK_RE.match(raw)
        if bm:
            content = bm.group(1).strip()
            if not content or ("示例" in content and "待按本期实际补充" in content):
                continue
            rows.append(f">   - {content}")
    if not rows:
        return ">   - （暂无已锁定项）"
    return "\n".join(rows)


def _script_snapshot(script: Any) -> dict[str, Any]:
    title = str(getattr(script, "title", "") or "")
    items: list[dict[str, str]] = []
    for idx, ln in enumerate(getattr(script, "lines", None) or []):
        items.append(
            {
                "idx": str(idx),
                "chapter_id": str(getattr(ln, "chapter_id", "") or ""),
                "text": str(getattr(ln, "display_text", None) or getattr(ln, "text", "") or "").strip(),
                "spoken_text": str(getattr(ln, "spoken_text", "") or "").strip(),
            }
        )
    payload = json.dumps({"title": title, "lines": items}, ensure_ascii=False, sort_keys=True)
    digest = hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16]
    return {"hash": digest, "title": title, "lines": items}


def _compute_round_diff_summary(prev_snap: dict[str, Any], curr_snap: dict[str, Any]) -> str:
    import difflib

    prev_lines = prev_snap.get("lines") or []
    curr_lines = curr_snap.get("lines") or []
    diffs: list[str] = []

    if prev_snap.get("title") != curr_snap.get("title"):
        diffs.append(f">   - 标题变更：`{prev_snap.get('title', '')}` → `{curr_snap.get('title', '')}`")

    prev_keys = [(l.get("chapter_id") or "root", l.get("text") or "", l.get("spoken_text") or "") for l in prev_lines]
    curr_keys = [(l.get("chapter_id") or "root", l.get("text") or "", l.get("spoken_text") or "") for l in curr_lines]
    sm = difflib.SequenceMatcher(None, prev_keys, curr_keys)

    def _short(s: str, limit: int = 32) -> str:
        s = (s or "").strip().replace("\n", " ")
        return s if len(s) <= limit else s[: limit - 1] + "…"

    for tag, i1, i2, j1, j2 in sm.get_opcodes():
        if tag == "equal":
            continue
        if tag == "replace":
            span = max(i2 - i1, j2 - j1)
            for k in range(span):
                old_k = prev_keys[i1 + k] if (i1 + k) < i2 else None
                new_k = curr_keys[j1 + k] if (j1 + k) < j2 else None
                if old_k and new_k:
                    ch = new_k[0]
                    if old_k[1] != new_k[1]:
                        diffs.append(f">   - [修改 #{j1 + k} · {ch}] {_short(new_k[1], 44)}（原：{_short(old_k[1])}）")
                    else:
                        diffs.append(f">   - [口播改 #{j1 + k} · {ch}] {_short(new_k[2], 44)}（原：{_short(old_k[2])}）")
                elif new_k:
                    diffs.append(f">   - [新增 #{j1 + k} · {new_k[0]}] {_short(new_k[1], 48)}")
                elif old_k:
                    diffs.append(f">   - [删除 #{i1 + k} · {old_k[0]}] {_short(old_k[1], 48)}")
        elif tag == "insert":
            for j in range(j1, j2):
                ch, txt, _ = curr_keys[j]
                diffs.append(f">   - [新增 #{j} · {ch}] {_short(txt, 48)}")
        elif tag == "delete":
            for i in range(i1, i2):
                ch, txt, _ = prev_keys[i]
                diffs.append(f">   - [删除 #{i} · {ch}] {_short(txt, 48)}")

    if not diffs:
        return ">   - （内容与上一轮相同，无实质改动）"
    if len(diffs) > 12:
        rest = len(diffs) - 12
        diffs = diffs[:12] + [f">   - ……另有 {rest} 处改动"]
    return "\n".join(diffs)


def build_continuity_notes_section(
    script: Any,
    *,
    episodes_root: Optional[Path] = None,
    memory_db: Optional[Path] = None,
    memory_store: Optional[Any] = None,
    exclude_episode_id: str = "",
    exclude_episode_ids: Optional[set[str]] = None,
    max_per_topic: int = 2,
    max_total: int = 6,
) -> str:
    """Build a restrained, read-only ``## 往期关联纸条`` section placed below ``---``.

    Uses unified `channel_memory.db` as the primary single source of truth (labeling
    `[引线简报·第X期]` / `[引线观察·第Y期]`), with fallback to legacy `ChannelHistoryIndex`
    only for isolated temporary `episodes_root` directories without a memory DB.
    """
    lines: list[str] = ["## 往期关联纸条"]

    # Extract per-chapter titles (fall back to script title if single-topic without chapters)
    topics: list[tuple[str, str]] = []
    for ch in getattr(script, "chapters", None) or []:
        cid = str(ch.get("chapter_id") if isinstance(ch, dict) else getattr(ch, "chapter_id", "") or "").strip()
        title = str(ch.get("title") if isinstance(ch, dict) else getattr(ch, "title", "") or "").strip()
        label = str(ch.get("label") if isinstance(ch, dict) else getattr(ch, "label", "") or cid or title[:10]).strip()
        if title:
            topics.append((label, title))
    if not topics:
        st = str(getattr(script, "title", "") or "").strip()
        if st:
            topics.append(("本期", st))
    if not topics:
        lines.append("- 本期暂无高相关往期记录")
        return "\n".join(lines)

    from citeline.memory.recall import recall_related_memory
    from citeline.memory.store import ChannelMemoryStore, DEFAULT_MEMORY_DB

    # Decide whether to use unified channel_memory.db (SSOT)
    eff_store = memory_store
    if eff_store is None:
        if memory_db is not None and Path(memory_db).is_file():
            eff_store = ChannelMemoryStore(Path(memory_db))
        elif episodes_root is None and DEFAULT_MEMORY_DB.is_file():
            eff_store = ChannelMemoryStore(DEFAULT_MEMORY_DB)
        elif (
            episodes_root is not None
            and Path(episodes_root).resolve() == Path("data/studio_episodes").resolve()
            and DEFAULT_MEMORY_DB.is_file()
        ):
            eff_store = ChannelMemoryStore(DEFAULT_MEMORY_DB)

    if eff_store is not None:
        excluded_set = set(exclude_episode_ids or set())
        if exclude_episode_id:
            excluded_set.add(exclude_episode_id)
        notes: list[str] = []
        for label, title in topics:
            if len(notes) >= max_total:
                break
            matches = recall_related_memory(
                eff_store,
                title,
                exclude_episode_id=exclude_episode_id,
                exclude_parent_key=exclude_episode_id,
                top_k=max_per_topic + len(excluded_set),
                min_score=0.22,
            )
            kept_for_topic = 0
            for m in matches:
                if len(notes) >= max_total or kept_for_topic >= max_per_topic:
                    break
                if m.get("episode_id") in excluded_set or m.get("parent_episode_key") in excluded_set:
                    continue
                badge = str(m.get("source_badge") or m.get("episode_label") or m.get("episode_id"))
                pub_dt = str(m.get("published_at") or "")
                bvid_tag = f" `{m['bvid']}`" if m.get("bvid") else ""
                ents = "、".join((m.get("matched_entities") or [])[:4]) or "语义相近"
                open_c = m.get("matched_open_claims") or []
                hint = f"｜未决悬念：「{str(open_c[0].get('statement', ''))[:42]}」" if open_c else ""
                notes.append(
                    f"- `{label}` → **{badge}** 《{m.get('item_title') or m.get('title')}》({pub_dt}){bvid_tag}"
                    f"{hint}｜重合：`{ents}`｜召回分 `{float(m.get('score') or 0.0):.2f}`"
                )
                kept_for_topic += 1

        if not notes:
            lines.append("- 本期暂无高相关往期记录")
        else:
            lines.append("> 仅作“翻旧账、递纸条”参考（来源：`channel_memory.db`），是否呼应或转给深度栏目由内容总编拍板。")
            lines.extend(notes)
        return "\n".join(lines)

    # Fallback: isolated temporary episodes_root without memory DB (legacy compatibility)
    if episodes_root is None or not Path(episodes_root).is_dir():
        lines.append("- 本期暂无高相关往期记录")
        return "\n".join(lines)

    from citeline.investigate.continuity import ChannelHistoryIndex

    idx = ChannelHistoryIndex.from_episodes_root(
        Path(episodes_root),
        exclude_episode_id=exclude_episode_id,
        exclude_episode_ids=exclude_episode_ids,
        produced_only=False,
    )
    if not idx.entries:
        lines.append("- 本期暂无高相关往期记录")
        return "\n".join(lines)

    notes_legacy: list[str] = []
    for label, title in topics:
        if len(notes_legacy) >= max_total:
            break
        matches = idx.match_topic_candidates(title, max_matches=max_per_topic)
        for m in matches:
            if len(notes_legacy) >= max_total:
                break
            overlap = "、".join(m.shared_terms[:4]) if m.shared_terms else "语义相近"
            key_part = f"｜摘句：「{m.key_line}」" if m.key_line else ""
            notes_legacy.append(
                f"- `{label}` → **`{m.episode_id}` {m.published_status}** 《{m.prior_topic_title}》"
                f"{key_part}｜重叠：`{overlap}`｜相似度 `{m.similarity:.2f}`"
            )

    if not notes_legacy:
        lines.append("- 本期暂无高相关往期记录")
    else:
        lines.append("> 仅作“翻旧账、递纸条”参考，是否呼应或转给深度栏目由内容总编拍板。")
        lines.extend(notes_legacy)
    return "\n".join(lines)


def write_script_handoff(
    *,
    handoff_dir: Path,
    episode_id: str,
    script: Any,
    review_pack_path: Path,
    eval_report: Optional[Any] = None,
    date_str: Optional[str] = None,
    episodes_root: Optional[Path] = None,
    memory_db: Optional[Path] = None,
    memory_store: Optional[Any] = None,
    exclude_episode_ids: Optional[set[str]] = None,
    template_dir: Optional[Path] = None,
) -> tuple[Path, int]:
    """Write ``01_script_review.md`` with round tracking, diff summary, and locked items."""
    handoff_dir.mkdir(parents=True, exist_ok=True)
    decisions_path = ensure_decisions_file(handoff_dir, episode_id, template_dir=template_dir)
    locked_items = load_locked_items_summary(decisions_path)

    state_path = handoff_dir / ".script_handoff_state.json"
    curr_snap = _script_snapshot(script)
    prev_state: dict[str, Any] = {}
    if state_path.is_file():
        try:
            prev_state = json.loads(state_path.read_text(encoding="utf-8"))
        except Exception:
            prev_state = {}

    if not prev_state:
        round_num = 1
        diff_summary = ">   - 首轮初稿生成（暂无上一轮对照）。"
    elif prev_state.get("hash") == curr_snap["hash"]:
        round_num = int(prev_state.get("round") or 1)
        diff_summary = str(prev_state.get("last_diff_summary") or ">   - （内容与上一轮相同，无实质改动）")
    else:
        round_num = int(prev_state.get("round") or 1) + 1
        diff_summary = _compute_round_diff_summary(prev_state, curr_snap)

    state_path.write_text(
        json.dumps(
            {
                "round": round_num,
                "hash": curr_snap["hash"],
                "title": curr_snap["title"],
                "lines": curr_snap["lines"],
                "last_diff_summary": diff_summary,
                "updated_at": datetime.now().isoformat(timespec="seconds"),
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )

    score = getattr(eval_report, "total_score", "N/A") if eval_report is not None else "N/A"
    blocking = len(getattr(eval_report, "blocking_issues", None) or []) if eval_report is not None else 0
    eff_date = date_str or datetime.now().strftime("%Y-%m-%d")
    review_pack_body = review_pack_path.read_text(encoding="utf-8") if review_pack_path.is_file() else ""

    eff_episodes_root = episodes_root
    if eff_episodes_root is None:
        parent_ep = handoff_dir.parent
        if parent_ep.parent.name == "studio_episodes":
            eff_episodes_root = parent_ep.parent
    eff_exclude_id = handoff_dir.parent.name if eff_episodes_root is not None else episode_id
    continuity_notes = build_continuity_notes_section(
        script,
        episodes_root=eff_episodes_root,
        memory_db=memory_db,
        memory_store=memory_store,
        exclude_episode_id=eff_exclude_id,
        exclude_episode_ids=exclude_episode_ids,
    )
    c_issues = list(getattr(eval_report, "continuity_issues", None) or []) if eval_report is not None else []
    if c_issues:
        gate_lines = ["", "### 连续性防冷饭门禁与 `delta_fact` 对照"]
        for ci in c_issues:
            lvl = str(ci.get("level") or "INFO")
            prior_ref = f"{ci.get('prior_badge', '')}《{str(ci.get('prior_title', ''))[:24]}》(`{ci.get('prior_id', '')}`)" if ci.get("prior_id") else ""
            df = f"｜`delta_fact`：「{ci['delta_fact']}」" if ci.get("delta_fact") else ""
            gate_lines.append(f"- **[{lvl}]** `{ci.get('topic_id', '')}` {prior_ref} — {ci.get('message', '')}{df}")
        continuity_notes = continuity_notes + "\n" + "\n".join(gate_lines)

    tpl = _load_template("01_script_review.md", template_dir)
    rendered = _render_template(
        tpl,
        {
            "round": round_num,
            "episode_id": episode_id,
            "date": eff_date,
            "score": score,
            "blocking": blocking,
            "round_diff_summary": diff_summary,
            "locked_items": locked_items,
            "continuity_notes": continuity_notes,
            "review_pack_body": review_pack_body.strip(),
        },
    )
    out_path = handoff_dir / "01_script_review.md"
    out_path.write_text(rendered, encoding="utf-8")
    return out_path, round_num


def _find_timestamp_for_text(
    needle: str,
    timeline_sents: list[dict[str, Any]],
    manifest_sents: list[dict[str, Any]],
    *,
    group_idx: int = -1,
) -> str:
    """Resolve best-effort ``MM:SS`` timestamp from timeline/manifest entries."""
    if 0 <= group_idx < len(timeline_sents):
        a = timeline_sents[group_idx].get("a")
        if isinstance(a, (int, float)):
            return format_mm_ss(float(a))

    clean = re.sub(r"\s+", "", needle or "")
    snippet = clean[:14] if len(clean) >= 6 else clean
    if snippet:
        for pool in (manifest_sents, timeline_sents):
            for row in pool:
                hay = re.sub(r"\s+", "", str(row.get("text") or "") + str(row.get("spoken_text") or ""))
                if snippet in hay:
                    a = row.get("a")
                    if isinstance(a, (int, float)):
                        return format_mm_ss(float(a))
    if group_idx >= 0:
        for row in manifest_sents:
            if row.get("tts_group") == group_idx:
                a = row.get("a")
                if isinstance(a, (int, float)):
                    return format_mm_ss(float(a))
    return "--:--"


def _collect_human_listen_rows(
    *,
    video_dir: Path,
    manifest: dict[str, Any],
    timeline: dict[str, Any],
    high_risk_findings: Optional[list[str]] = None,
    high_risk_wavs: Optional[list[dict[str, Any]]] = None,
) -> str:
    timeline_sents = list(timeline.get("sentences") or [])
    manifest_sents = list(manifest.get("sentences") or [])
    rows: list[str] = []
    seen_keys: set[tuple[str, str, str]] = set()

    def _add(ts: str, snippet: str, kind: str, focus: str, wav_name: str) -> None:
        key = (ts, snippet[:24], kind)
        if key in seen_keys:
            return
        seen_keys.add(key)
        safe_snip = snippet.replace("|", "\\|").replace("\n", " ")[:40]
        safe_focus = focus.replace("|", "\\|").replace("\n", " ")
        rows.append(f"| `{ts}` | {safe_snip} | {kind} | {safe_focus} | `{wav_name}` |")

    # 1. High-risk pronunciation findings (prefer wav-enriched dicts when provided)
    if high_risk_wavs:
        for item in high_risk_wavs:
            gid = int(item.get("group", -1))
            finding = str(item.get("finding") or "")
            wav_p = str(item.get("wav_path") or "")
            wav_name = Path(wav_p).name if wav_p else "-"
            ts = _find_timestamp_for_text(finding, timeline_sents, manifest_sents, group_idx=gid)
            _add(ts, finding, "高危读音", "核对多音字声调、英文/代号读法与连读", wav_name)
    elif high_risk_findings:
        for finding in high_risk_findings:
            m_g = re.match(r"^\[g=(\d+)\]", str(finding))
            gid = int(m_g.group(1)) if m_g else -1
            ts = _find_timestamp_for_text(str(finding), timeline_sents, manifest_sents, group_idx=gid)
            _add(ts, str(finding), "高危读音", "核对多音字声调、英文/代号读法与连读", "-")

    # 2. audio_audit.json (RMS dropout, abnormal CPS, optional pinyin ASR hints)
    audit_path = video_dir / "audio_audit.json"
    if audit_path.is_file():
        try:
            audit_data = json.loads(audit_path.read_text(encoding="utf-8"))
        except Exception:
            audit_data = {}
        for item in audit_data.get("items") or []:
            key = str(item.get("key") or "")
            text = str(item.get("text") or "")
            drop = item.get("dropout") or {}
            cps = item.get("cps")
            ts = (
                str(item.get("mm_ss") or "").strip()
                or (format_mm_ss(float(item["a"])) if isinstance(item.get("a"), (int, float)) else "")
                or _find_timestamp_for_text(text, timeline_sents, manifest_sents)
            )
            wav_name = (
                Path(str(item["wav_path"])).name
                if item.get("wav_path")
                else (f"{key}.wav" if key else "-")
            )
            if drop.get("flagged"):
                reason = str(drop.get("reason") or "RMS 断拍")
                _add(ts, text, "RMS 断拍", f"疑似断拍/停顿异常（{reason}）", wav_name)
            elif isinstance(cps, (int, float)) and (cps < 2.1 or cps > 8.5):
                _add(ts, text, "语速异常", f"实测 {cps:.2f} 字/秒，听是否吞字或拖音", wav_name)
            asr_info = item.get("asr")
            if isinstance(asr_info, dict) and asr_info.get("flagged"):
                detail = str(asr_info.get("reason") or asr_info.get("diff") or "").strip()
                if not detail and isinstance(asr_info.get("mismatches"), list):
                    from citeline.produce.audio_audit import format_pinyin_mismatches

                    detail = format_pinyin_mismatches(asr_info["mismatches"])
                detail = detail or "拼音差异"
                _add(ts, text, "拼音 ASR 提示", f"对账差异：{detail}（仍须人耳确认声调）", wav_name)

        for asr_row in (audit_data.get("asr_anomalies") or audit_data.get("asr_items") or []):
            if not isinstance(asr_row, dict):
                continue
            key = str(asr_row.get("key") or "")
            text = str(asr_row.get("text") or "")
            detail = str(asr_row.get("reason") or asr_row.get("diff") or "").strip()
            if not detail and isinstance(asr_row.get("mismatches"), list):
                from citeline.produce.audio_audit import format_pinyin_mismatches

                detail = format_pinyin_mismatches(asr_row["mismatches"])
            detail = detail or "拼音差异"
            ts = (
                str(asr_row.get("mm_ss") or "").strip()
                or (format_mm_ss(float(asr_row["a"])) if isinstance(asr_row.get("a"), (int, float)) else "")
                or _find_timestamp_for_text(text, timeline_sents, manifest_sents)
            )
            wav_name = (
                str(asr_row.get("wav_name") or "").strip()
                or (Path(str(asr_row["wav_path"])).name if asr_row.get("wav_path") else "")
                or (f"{key}.wav" if key else "-")
            )
            _add(ts, text, "拼音 ASR 提示", f"对账差异：{detail}（仍须人耳确认声调）", wav_name)

        for ps_row in (audit_data.get("prosody_splits") or []):
            if not isinstance(ps_row, dict):
                continue
            word = str(ps_row.get("word") or ps_row.get("pair") or "")
            gap = ps_row.get("gap_sec")
            gap_str = f"{float(gap):.2f}s" if isinstance(gap, (int, float)) else ""
            a_val = ps_row.get("a") if isinstance(ps_row.get("a"), (int, float)) else ps_row.get("t")
            ts = format_mm_ss(float(a_val)) if isinstance(a_val, (int, float)) else "--:--"
            snippet = str(ps_row.get("text") or word or "句内停顿")
            _add(ts, snippet, "句内劈词", f"词内异常停顿「{word}」({gap_str})，抽听是否劈词", "-")

    if not rows:
        rows.append("| `--:--` | （自动未检出高危项，建议抽听首尾及新增替字句） | 常规抽听 | 确认首尾咬字与自然度 | `-` |")
    return "\n".join(rows)


def write_video_handoff(
    *,
    handoff_dir: Path,
    video_dir: Path,
    episode_id: str,
    manifest: dict[str, Any],
    mp4_path: Optional[Path] = None,
    cover_path: Optional[Path] = None,
    cover_4x3_path: Optional[Path] = None,
    high_risk_findings: Optional[list[str]] = None,
    high_risk_wavs: Optional[list[dict[str, Any]]] = None,
    audio_lock_note: str = "复用本期现有 tts_cache",
    template_dir: Optional[Path] = None,
    auto_ingest_memory: bool = False,
    memory_db: Optional[Path] = None,
) -> Path:
    """Write ``02_video_review.md`` splitting AI visual audit and human 30s listen checklist."""
    handoff_dir.mkdir(parents=True, exist_ok=True)
    decisions_path = ensure_decisions_file(handoff_dir, episode_id, template_dir=template_dir)
    locked_items = load_locked_items_summary(decisions_path)

    timeline: dict[str, Any] = {}
    tl_path = video_dir / "timeline.json"
    if tl_path.is_file():
        try:
            timeline = json.loads(tl_path.read_text(encoding="utf-8"))
        except Exception:
            timeline = {}

    va = manifest.get("visual_audit") or {}
    la = manifest.get("loudness_audit") or {}
    lufs_str = f"{la['integrated_lufs']} LUFS" if "integrated_lufs" in la else "N/A"
    mp4_name = mp4_path.name if mp4_path else f"{episode_id}.mp4"
    cover_names = [p.name for p in (cover_path, cover_4x3_path) if p is not None]
    cover_hint = " / ".join(cover_names) if cover_names else "16:9 / 4:3 封面图"

    human_rows = _collect_human_listen_rows(
        video_dir=video_dir,
        manifest=manifest,
        timeline=timeline,
        high_risk_findings=high_risk_findings,
        high_risk_wavs=high_risk_wavs,
    )

    tpl = _load_template("02_video_review.md", template_dir)
    rendered = _render_template(
        tpl,
        {
            "episode_id": episode_id,
            "duration": manifest.get("duration", "N/A"),
            "integrated_lufs": lufs_str,
            "mp4_name": mp4_name,
            "cover_hint": cover_hint,
            "audio_lock_note": audio_lock_note,
            "visual_passed": str(va.get("passed", False)).lower(),
            "n_ov": len(va.get("overflow_warnings") or []),
            "n_hl": len(va.get("missing_highlight_warnings") or []),
            "n_or": len(va.get("orphan_line_warnings") or []),
            "n_em": len(va.get("empty_card_warnings") or []),
            "locked_items": locked_items,
            "human_listen_rows": human_rows,
        },
    )
    ep_dir_cand = video_dir.parent
    pre_ingest_note = ""
    if auto_ingest_memory and (ep_dir_cand / "briefs").is_dir():
        try:
            from citeline.memory.ingest import ingest_brief_episode
            from citeline.memory.store import ChannelMemoryStore, DEFAULT_MEMORY_DB

            eff_db = Path(memory_db) if memory_db is not None else DEFAULT_MEMORY_DB
            mstore = ChannelMemoryStore(eff_db)
            ing = ingest_brief_episode(mstore, ep_dir_cand, bvid="")
            if ing.get("ok"):
                pre_ingest_note = f"（已自动预入库 `{ing.get('topics_count', 0)}` 条新闻至 `{eff_db}`，次日 `shortlist` 立即生效）"
        except Exception:
            pre_ingest_note = ""

    ep_num_m = re.search(r"(\d+)$", ep_dir_cand.name or episode_id)
    ep_num_hint = ep_num_m.group(1) if ep_num_m else "<N>"
    bvid_footer = (
        "\n\n---\n\n"
        f"## 发布后 BV 号补录{pre_ingest_note}\n"
        "- B 站发布拿到真实 BV 号后，执行以下命令一键补录本期全部条目：\n"
        "```powershell\n"
        f".venv\\Scripts\\python.exe -m citeline memory set-bvid --show jianbao --episode-num {ep_num_hint} --bvid <BV...>\n"
        "```\n"
    )
    out_path = handoff_dir / "02_video_review.md"
    out_path.write_text(rendered + bvid_footer, encoding="utf-8")
    return out_path


def init_engine_retro(
    *,
    handoff_dir: Path,
    episode_id: str,
    bugs_todo_path: str = "data/bugs_todo.md",
    video_rounds: int = 1,
    template_dir: Optional[Path] = None,
) -> Path:
    """Create ``03_engine_retro.md`` only if missing so manual retro notes are never overwritten."""
    handoff_dir.mkdir(parents=True, exist_ok=True)
    out_path = handoff_dir / "03_engine_retro.md"
    if out_path.exists():
        return out_path

    state_path = handoff_dir / ".script_handoff_state.json"
    script_rounds = 1
    if state_path.is_file():
        try:
            script_rounds = int(json.loads(state_path.read_text(encoding="utf-8")).get("round") or 1)
        except Exception:
            script_rounds = 1

    tpl = _load_template("03_engine_retro.md", template_dir)
    rendered = _render_template(
        tpl,
        {
            "episode_id": episode_id,
            "script_rounds": script_rounds,
            "video_rounds": video_rounds,
            "bugs_todo_path": bugs_todo_path,
        },
    )
    out_path.write_text(rendered, encoding="utf-8")
    return out_path


def _run_git(args: list[str], cwd: Path) -> str:
    proc = subprocess.run(
        ["git", *args],
        cwd=str(cwd),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )
    return (proc.stdout or "").strip()


def write_code_audit_handoff(
    *,
    out_path: Path,
    base_ref: str = "main",
    head_ref: str = "HEAD",
    repo_root: Optional[Path] = None,
    template_dir: Optional[Path] = None,
) -> Path:
    """Generate ``04_code_audit.md`` skeleton populated directly from git metadata."""
    cwd = repo_root or Path.cwd()
    diff_range = f"{base_ref}..{head_ref}"
    diff_stat = _run_git(["diff", "--stat", diff_range], cwd) or "（无提交差异）"
    raw_commits = _run_git(["log", "--oneline", diff_range], cwd)
    commit_list = (
        "\n".join(f"  - `{ln}`" for ln in raw_commits.splitlines() if ln.strip())
        if raw_commits
        else "  - （无新增提交）"
    )
    git_status_short = _run_git(["status", "-s"], cwd) or "（工作区洁净）"
    raw_name_status = _run_git(["diff", "--name-status", diff_range], cwd)

    changed_files: list[tuple[str, str]] = []
    for ln in raw_name_status.splitlines():
        parts = ln.split("\t")
        if len(parts) >= 2:
            changed_files.append((parts[0].strip(), parts[-1].strip().replace("\\", "/")))

    pyproject_changed = "是（请核查依赖变更）" if any(f == "pyproject.toml" for _, f in changed_files) else "否"
    frozen_hits = [
        f
        for _, f in changed_files
        if f.startswith("data/studio_episodes/yinxian7/")
        or f.startswith("data/commentary/ep01_consumption_tax/")
    ]
    frozen_check = (
        f"告警：检测到触碰 {', '.join(frozen_hits)}"
        if frozen_hits
        else "未触碰（安全）"
    )

    test_rows: list[str] = []
    status_label = {"A": "新增", "M": "修改", "D": "删除", "R": "重命名"}
    for st, fpath in changed_files:
        if fpath.startswith("tests/"):
            label = status_label.get(st[:1], st)
            test_rows.append(f"| `{fpath}` | {label} | TODO（明确说明是否放宽断言/守卫及理由） |")
    test_changes_table = "\n".join(test_rows) if test_rows else "| （本轮未修改 `tests/` 文件） | - | - |"

    tpl = _load_template("04_code_audit.md", template_dir)
    rendered = _render_template(
        tpl,
        {
            "base_ref": base_ref,
            "head_ref": head_ref,
            "git_diff_stat": diff_stat,
            "commit_list": commit_list,
            "pyproject_changed": pyproject_changed,
            "git_status_short": git_status_short,
            "frozen_check": frozen_check,
            "test_changes_table": test_changes_table,
        },
    )
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(rendered, encoding="utf-8")
    return out_path
