"""Dual-loop handoff protocol generators for 《引线观察》 (commentary line).

Uses dedicated templates under ``config/handoff_templates/commentary/`` and
reuses formatting/locking helpers from ``citeline.produce.handoff``.
Always supports read-only inspection via an explicit ``handoff_dir`` so frozen
historical episodes (e.g. ``ep01_consumption_tax``) are never mutated.
"""

from __future__ import annotations

import hashlib
import json
import re
from datetime import datetime
from pathlib import Path
from typing import Any, Optional

import yaml

from citeline.shared.audio_utils import (
    DEFAULT_GLOBAL_PRON_YAML,
    _ASCII_CODE_RE,
    load_pronunciation_meta as _load_pronunciation_meta,
    scan_watchwords_in_text as _shared_scan_watchwords,
)
from citeline.shared.handoff_utils import (
    format_mm_ss,
    load_handoff_template,
    load_locked_items_summary,
    render_handoff_template as _render_template,
)

DEFAULT_COMMENTARY_TEMPLATE_DIR = (
    Path(__file__).resolve().parents[3] / "config" / "handoff_templates" / "commentary"
)


def _load_tpl(name: str, template_dir: Optional[Path] = None) -> str:
    return load_handoff_template(name, template_dir=template_dir or DEFAULT_COMMENTARY_TEMPLATE_DIR)


def _load_watchwords(pron_yaml_path: Optional[Path] = None) -> list[str]:
    w, _ = _load_pronunciation_meta(pron_yaml_path=pron_yaml_path)
    return w


def _resolve_script_file(episode_dir: Path, script_path: Optional[Path] = None) -> Optional[Path]:
    if script_path is not None and Path(script_path).is_file():
        return Path(script_path)
    for name in ("script_final_deai.md", "script_final.md", "script.md"):
        cand = episode_dir / name
        if cand.is_file():
            return cand
    return None


def ensure_commentary_decisions_file(
    handoff_dir: Path,
    episode_id: str,
    *,
    template_dir: Optional[Path] = None,
) -> Path:
    """Create ``decisions.md`` only if missing so manual edits are never overwritten."""
    handoff_dir.mkdir(parents=True, exist_ok=True)
    path = handoff_dir / "decisions.md"
    if not path.exists():
        path.write_text(
            _render_template(_load_tpl("decisions.md", template_dir), {"episode_id": episode_id}),
            encoding="utf-8",
        )
    return path


_REF_SPLIT_RE = re.compile(r"(?m)^##\s*参考文献")
_CLICHE_IGNORE_SUBSTRINGS = (
    "各位观众好", "欢迎收看", "引线观察", "就到这里", "我们下期见",
    "观众好欢迎", "欢迎收看引", "期引线观察", "观察就到",
)


def _strip_references_section(text: str) -> str:
    return _REF_SPLIT_RE.split(text or "", maxsplit=1)[0]


def _scan_watchwords_in_text(
    text: str,
    watchwords: list[str],
    *,
    replacement_keys: Optional[list[str]] = None,
    max_rows: int = 24,
) -> str:
    if not text:
        return "（未检出高危读音或英文代号）"
    from citeline.commentary.audio import strip_script_anchors

    scan_text = strip_script_anchors(_strip_references_section(text))
    found = _shared_scan_watchwords(
        scan_text,
        watchwords,
        replacement_keys=replacement_keys,
        max_rows=max_rows,
    )
    if not found:
        return "（未检出高危读音或英文代号）"
    hits = [f"| `{row['term']}` | {row['count']} | {row['note']} |" for row in found]
    header = "| 词 / 代号 | 出现次数 | 风险与建议 |\n| --- | --- | --- |"
    return "\n".join([header] + hits[:max_rows])


def _clean_for_ngram(text: str) -> str:
    from citeline.commentary.audio import strip_script_anchors

    body = strip_script_anchors(_strip_references_section(text))
    body = re.sub(r"\[\d+\]|\*\*(?:[^*]+)\*\*：|#.*", "", body)
    # Strip fixed show intro/outro sentences BEFORE n-gram slicing so shifted windows don't leak in
    body = re.sub(
        r"各位观众好[，,、\s]*欢迎收看《?引线观察》?[。！!\s]*|本期《?引线观察》?就到这里[，,、\s]*我们下期见[。！!\s]*",
        "",
        body,
    )
    return re.sub(r"[^\u4e00-\u9fff]+", "\n", body).strip()


def _scan_cross_episode_cliches(
    current_body: str,
    episode_dir: Path,
    *,
    max_recent: int = 3,
    max_items: int = 10,
) -> str:
    """Compare 4-6 char CJK n-grams against up to `max_recent` sibling episodes (warn-only, Top 10)."""
    from collections import Counter

    parent = Path(episode_dir).parent
    if not parent.is_dir():
        return "（暂无跨期高频套语告警）"

    curr_clean = _clean_for_ngram(current_body)
    if len(curr_clean.replace("\n", "")) < 10:
        return "（暂无跨期高频套语告警）"

    siblings: list[tuple[float, str, str]] = []
    for cand_dir in parent.iterdir():
        if not cand_dir.is_dir() or cand_dir.resolve() == Path(episode_dir).resolve():
            continue
        sp = _resolve_script_file(cand_dir)
        if sp is None:
            continue
        try:
            mtime = sp.stat().st_mtime
            txt = sp.read_text(encoding="utf-8", errors="replace")
        except Exception:
            continue
        siblings.append((mtime, cand_dir.name, _clean_for_ngram(txt)))

    if not siblings:
        return "（暂无跨期高频套语告警）"

    siblings.sort(key=lambda x: x[0], reverse=True)
    recent = siblings[:max_recent]

    def _ngram_counter(s: str) -> Counter[str]:
        c: Counter[str] = Counter()
        for seg in s.split("\n"):
            if len(seg) < 4:
                continue
            for n in (6, 5, 4):
                for i in range(0, max(0, len(seg) - n + 1)):
                    g = seg[i : i + n]
                    if any(ig in g for ig in _CLICHE_IGNORE_SUBSTRINGS):
                        continue
                    c[g] += 1
        return c

    curr_counts = _ngram_counter(curr_clean)
    sib_counts = [(name, _ngram_counter(txt)) for _, name, txt in recent]

    raw_hits: list[tuple[int, int, int, str, list[str]]] = []
    for gram, c_cnt in curr_counts.items():
        matched_eps = [name for name, sc in sib_counts if sc.get(gram, 0) > 0]
        if not matched_eps:
            continue
        tot = c_cnt + sum(sc.get(gram, 0) for _, sc in sib_counts)
        if tot < 3 and len(matched_eps) < 2:
            continue
        raw_hits.append((len(matched_eps) + 1, tot, len(gram), gram, matched_eps))

    if not raw_hits:
        return "（暂无跨期高频套语告警）"

    raw_hits.sort(key=lambda x: (-x[0], -x[1], -x[2], x[3]))
    kept: list[tuple[int, int, int, str, list[str]]] = []
    for item in raw_hits:
        gram = item[3]
        if any(gram in prev[3] or prev[3] in gram for prev in kept):
            continue
        kept.append(item)
        if len(kept) >= max_items:
            break

    if not kept:
        return "（暂无跨期高频套语告警）"

    lines = ["| 套语片段 | 命中期数 | 合计次数 | 曾出现于 |", "| --- | --- | --- | --- |"]
    for n_eps, tot, _ln, gram, eps in kept:
        lines.append(f"| `{gram}` | {n_eps} 期 | {tot} | {', '.join(eps)} |")
    return "\n".join(lines)


def _summarize_verified_facts(episode_dir: Path, *, max_items: int = 40) -> tuple[int, str]:
    fp = episode_dir / "verified_facts.json"
    if not fp.is_file():
        return 0, "（未找到 `verified_facts.json`）"
    try:
        raw = json.loads(fp.read_text(encoding="utf-8-sig"))
    except Exception:
        return 0, "（`verified_facts.json` 读取失败）"
    facts = raw.get("facts") if isinstance(raw, dict) else (raw if isinstance(raw, list) else [])
    if not facts:
        return 0, "（`verified_facts.json` 暂无条目）"
    lines: list[str] = []
    for f in facts[:max_items]:
        if not isinstance(f, dict):
            continue
        fid = str(f.get("id") or "-")
        src = str(f.get("source") or f.get("title") or "").strip()
        if len(src) > 88:
            src = src[:88].rstrip("（(,， ") + "…"
        url = str(f.get("url") or "").strip()
        quotes = f.get("exact_quotes") or []
        q_snip = str(quotes[0]).strip()[:64] if quotes else str(f.get("claim") or f.get("summary") or "").strip()[:64]
        src_part = f"[{src}]({url})" if (src and url) else (src or url or "未知来源")
        q_part = f"｜摘录：「{q_snip}」" if q_snip else ""
        lines.append(f"- `{fid}` {src_part}{q_part}")
    if len(facts) > max_items:
        lines.append(f"- ……另有 {len(facts) - max_items} 条（详见 `verified_facts.json`）")
    return len(facts), "\n".join(lines)


def _compute_md_diff_summary(prev_lines: list[str], curr_lines: list[str]) -> str:
    diffs: list[str] = []
    max_len = max(len(prev_lines), len(curr_lines))
    for i in range(max_len):
        old_l = prev_lines[i] if i < len(prev_lines) else None
        new_l = curr_lines[i] if i < len(curr_lines) else None
        if old_l != new_l:
            if old_l is None:
                diffs.append(f">   - [新增行 #{i + 1}] {str(new_l)[:44]}")
            elif new_l is None:
                diffs.append(f">   - [删除行 #{i + 1}] {str(old_l)[:44]}")
            else:
                diffs.append(f">   - [修改行 #{i + 1}] {str(new_l)[:44]}")
    if not diffs:
        return ">   - （内容与上一轮相同，无实质改动）"
    if len(diffs) > 8:
        rest = len(diffs) - 8
        diffs = diffs[:8] + [f">   - ……另有 {rest} 处行变动"]
    return "\n".join(diffs)


def _clean_commentary_for_slop_lint(script_text: str) -> str:
    """Extract narrative dialogue lines from a commentary Markdown script for AI-ism linting."""
    from citeline.commentary.audio import strip_script_anchors

    body = strip_script_anchors(_strip_references_section(script_text))
    cleaned_lines: list[str] = []
    for raw_ln in body.splitlines():
        s = raw_ln.strip()
        if not s or s.startswith(("#", ">", "---", "|", "<!--")):
            continue
        if "http://" in s or "https://" in s:
            continue
        s = re.sub(r"^\*{0,2}(?:大维|沈清|小夏)\*{0,2}[：:]\s*", "", s)
        s = re.sub(r"\[\d+\]", "", s).replace("**", "").strip()
        if s:
            cleaned_lines.append(s)
    return "\n".join(cleaned_lines)


def lint_commentary_script_ai_slop(script_text: str) -> dict[str, Any]:
    """Run the shared serious-news Chinese AI-ism Linter on a commentary script."""
    from citeline.produce.script_eval import lint_chinese_ai_slop

    cleaned = _clean_commentary_for_slop_lint(script_text)
    return lint_chinese_ai_slop(cleaned, check_ending=True)


def _build_visual_profile_from_cards_spec(spec: dict[str, Any]) -> dict[str, Any]:
    """Derive a lightweight `visual_profile` dict from a parsed `cards_spec.yaml`."""
    vt = spec.get("visual_treatment") if isinstance(spec.get("visual_treatment"), dict) else {}
    cards = [c for c in (spec.get("cards") or []) if isinstance(c, dict)]
    card_type_mix: dict[str, int] = {}
    remotion_mix: dict[str, int] = {}
    custom_svg_count = 0
    real_media_count = 0
    first_opening = ""
    for idx, c in enumerate(cards):
        ctype = str(c.get("type") or "unknown").strip().lower()
        card_type_mix[ctype] = card_type_mix.get(ctype, 0) + 1
        comp = str(c.get("remotion_composition") or "").strip()
        if comp:
            remotion_mix[comp] = remotion_mix.get(comp, 0) + 1
        if ctype == "html_svg":
            custom_svg_count += 1
        if ctype in ("real_photo", "photo", "map_anchor", "cutout_annotated"):
            real_media_count += 1
        if idx == 0:
            first_opening = f"motion_clip:{comp}" if (ctype == "motion_clip" and comp) else ctype
    return {
        "opening_style": str(vt.get("opening_style") or first_opening or "").strip(),
        "hero_motif": str(vt.get("hero_motif") or "").strip(),
        "remotion_mix": remotion_mix,
        "card_type_mix": card_type_mix,
        "custom_svg_count": custom_svg_count,
        "real_media_count": real_media_count,
    }


def _format_visual_variety_section(audit: dict[str, Any]) -> str:
    """Format the 5-second producer review block for `01_script_review.md`."""
    comp = audit.get("comparison_summary") or {}
    curr = comp.get("current") or {}
    prev = comp.get("previous")
    blocking = list(audit.get("blocking_issues") or [])
    warnings = list(audit.get("warnings") or [])
    passed = bool(audit.get("passed", True))
    sim_pct = float(audit.get("similarity_pct", round(float(audit.get("similarity_score", 0.0)) * 100.0, 1)))
    streak = int(audit.get("opening_streak", 0))

    if blocking:
        badge = "🔴 阻断（缺原创 `html_svg`）"
    elif warnings:
        badge = "🟡 需制片人把关（跨期相似度偏高）"
    else:
        badge = "✅ 通过"

    prev_opening = str(prev.get("opening_style") or "-") if isinstance(prev, dict) else "（无上期基线）"
    prev_motif = str(prev.get("hero_motif") or "-") if isinstance(prev, dict) else "-"
    prev_svg = str(prev.get("custom_svg_count", "-")) if isinstance(prev, dict) else "-"
    prev_real = str(prev.get("real_media_count", "-")) if isinstance(prev, dict) else "-"

    lines = [
        "## 跨期视觉防同质化自检",
        f"- **结论**：{badge} ｜ **相似度**：`{sim_pct:.1f}%` ｜ **连续同开场**：`{streak}` 期",
        "",
        "| 维度 | 本期 | 上期 |",
        "| --- | --- | --- |",
        f"| 开场形态 (`opening_style`) | `{curr.get('opening_style') or '-'}` | `{prev_opening}` |",
        f"| 核心视觉母题 (`hero_motif`) | {curr.get('hero_motif') or '-'} | {prev_motif} |",
        f"| 原创 `html_svg` 数 | `{curr.get('custom_svg_count', 0)}` | `{prev_svg}` |",
        f"| 实景/地图锚点数 | `{curr.get('real_media_count', 0)}` | `{prev_real}` |",
    ]
    for issue in blocking:
        lines.append(f"- **🔴 阻断**：{issue}")
    for warn in warnings:
        lines.append(f"- **🟡 告警**：{warn}")
    if not blocking and not warnings and passed:
        lines.append("- （未检出跨期撞车或原创信息图缺失告警）")
    return "\n".join(lines)


def write_commentary_script_handoff(
    *,
    episode_dir: Path,
    handoff_dir: Optional[Path] = None,
    episode_id: Optional[str] = None,
    script_path: Optional[Path] = None,
    date_str: Optional[str] = None,
    template_dir: Optional[Path] = None,
    pron_yaml_path: Optional[Path] = None,
    visual_variety_audit: Optional[dict[str, Any]] = None,
) -> tuple[Path, int]:
    """Generate ``01_script_review.md`` for a commentary episode without mutating source files."""
    ep_dir = Path(episode_dir)
    ep_id = (episode_id or ep_dir.name).strip()
    hdir = Path(handoff_dir) if handoff_dir is not None else (ep_dir / "handoff")
    hdir.mkdir(parents=True, exist_ok=True)

    decisions_path = ensure_commentary_decisions_file(hdir, ep_id, template_dir=template_dir)
    locked_items = load_locked_items_summary(decisions_path)

    sp = _resolve_script_file(ep_dir, script_path)
    script_name = sp.name if sp is not None else "script_final.md"
    script_body = sp.read_text(encoding="utf-8", errors="replace") if sp is not None else "（未找到文稿文件）"
    curr_lines = [ln.strip() for ln in script_body.splitlines() if ln.strip()]
    digest = hashlib.sha256(script_body.encode("utf-8")).hexdigest()[:16]

    state_path = hdir / ".script_handoff_state.json"
    prev_state: dict[str, Any] = {}
    if state_path.is_file():
        try:
            prev_state = json.loads(state_path.read_text(encoding="utf-8"))
        except Exception:
            prev_state = {}

    if not prev_state:
        round_num = 1
        diff_summary = ">   - 首轮初稿生成（暂无上一轮对照）。"
    elif prev_state.get("hash") == digest:
        round_num = int(prev_state.get("round") or 1)
        diff_summary = str(prev_state.get("last_diff_summary") or ">   - （内容与上一轮相同，无实质改动）")
    else:
        round_num = int(prev_state.get("round") or 1) + 1
        diff_summary = _compute_md_diff_summary(list(prev_state.get("lines") or []), curr_lines)

    state_path.write_text(
        json.dumps(
            {
                "round": round_num,
                "hash": digest,
                "script_file": script_name,
                "lines": curr_lines,
                "last_diff_summary": diff_summary,
                "updated_at": datetime.now().isoformat(timespec="seconds"),
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )

    ep_pron_p = ep_dir / "pron_dict.json"
    watchwords, repl_keys = _load_pronunciation_meta(pron_yaml_path, ep_pron_p if ep_pron_p.is_file() else None)
    watch_table = _scan_watchwords_in_text(script_body, watchwords, replacement_keys=repl_keys)
    cliche_table = _scan_cross_episode_cliches(script_body, ep_dir, max_recent=3, max_items=10)
    from citeline.produce.script_eval import format_ai_slop_markdown

    ai_slop_md = format_ai_slop_markdown(lint_commentary_script_ai_slop(script_body))
    facts_count, facts_summary = _summarize_verified_facts(ep_dir)

    rendered = _render_template(
        _load_tpl("01_script_review.md", template_dir),
        {
            "round": round_num,
            "episode_id": ep_id,
            "date": date_str or datetime.now().strftime("%Y-%m-%d"),
            "facts_count": facts_count,
            "round_diff_summary": diff_summary,
            "locked_items": locked_items,
            "pronunciation_watch_table": watch_table,
            "cross_episode_cliches": cliche_table,
            "ai_slop_warnings": ai_slop_md,
            "facts_summary": facts_summary,
            "script_name": script_name,
            "script_body": script_body.strip(),
        },
    )

    eff_vv_audit = visual_variety_audit
    if eff_vv_audit is None:
        cards_spec_p = ep_dir / "cards_spec.yaml"
        if cards_spec_p.is_file():
            try:
                spec_data = yaml.safe_load(cards_spec_p.read_text(encoding="utf-8"))
                if isinstance(spec_data, dict):
                    from citeline.commentary.visual_gate import audit_visual_variety

                    curr_prof = _build_visual_profile_from_cards_spec(spec_data)
                    eff_vv_audit = audit_visual_variety(curr_prof)
            except Exception:
                eff_vv_audit = None

    if eff_vv_audit is not None:
        vv_md = _format_visual_variety_section(eff_vv_audit)
        anchor = "## 完整双人正文（"
        if anchor in rendered:
            rendered = rendered.replace(anchor, f"{vv_md}\n\n{anchor}", 1)
        else:
            rendered = rendered.rstrip() + "\n\n" + vv_md + "\n"

    out_path = hdir / "01_script_review.md"
    out_path.write_text(rendered, encoding="utf-8")
    return out_path, round_num


def _collect_commentary_listen_rows(
    *,
    ep_dir: Path,
    manifest: dict[str, Any],
    watchwords: list[str],
    replacement_keys: Optional[list[str]] = None,
    max_rows: int = 24,
) -> tuple[str, dict[str, int]]:
    from citeline.commentary.audio import (
        DEAD_AIR_BLOCKING_SEC,
        PROSODY_SPLIT_BLOCKING_GAP_SEC,
        classify_dead_air_issue,
        classify_prosody_split,
    )

    # Separate quotas so noisy dropout alerts never crowd out high-risk watchwords / replacements
    anom_quota = max(1, max_rows - 8)
    blocking_rows: list[str] = []
    anom_rows: list[str] = []
    word_rows: list[str] = []
    blocking_dead_air = 0
    blocking_prosody = 0
    seen: set[tuple[str, str, str]] = set()
    sents = list(manifest.get("sentences") or [])

    def _add(bucket: list[str], cap: int, ts: str, speaker: str, snippet: str, kind: str, focus: str, slice_ref: str) -> None:
        key = (ts, speaker, kind)
        if key in seen or len(bucket) >= cap:
            return
        seen.add(key)
        safe_snip = snippet.replace("|", "\\|").replace("\n", " ")[:40]
        safe_focus = focus.replace("|", "\\|").replace("\n", " ")
        bucket.append(f"| `{ts}` | {speaker} | {safe_snip} | {kind} | {safe_focus} | `{slice_ref}` |")

    def _speaker_label(raw_cn: Any, raw_id: Any) -> str:
        s = str(raw_cn or "").strip()
        if s:
            return s
        rid = str(raw_id or "").strip().lower()
        if "xiaoxia" in rid:
            return "小夏"
        if "shenqing" in rid:
            return "沈清"
        if "dawei" in rid:
            return "大维"
        return rid or "未知"

    # 1. audio_audit.json (filter <0.55s normal comma_slot_outlier noise; keep >=0.55s breaks, prosody_splits, CPS, ASR)
    from citeline.shared.review_reel import (
        extract_asr_info,
        format_review_reel_markdown,
        is_pure_homophone_asr,
        load_review_reel_index,
    )

    def _format_asr_detail(asr_info: dict[str, Any]) -> str:
        detail = str(asr_info.get("reason") or asr_info.get("diff") or "").strip()
        if not detail and isinstance(asr_info.get("mismatches"), list):
            from citeline.produce.audio_audit import format_pinyin_mismatches

            detail = format_pinyin_mismatches(asr_info["mismatches"])
        if not detail:
            asr_txt = str(asr_info.get("asr_text") or "").strip()
            if asr_txt:
                detail = f"ASR 转写：{asr_txt[:32]}"
        return detail or "拼音差异"

    audit_path = ep_dir / "audio" / "audio_audit.json"
    if not audit_path.is_file():
        audit_path = ep_dir / "audio_audit.json"
    if audit_path.is_file():
        try:
            audit_data = json.loads(audit_path.read_text(encoding="utf-8"))
        except Exception:
            audit_data = {}
        for item in audit_data.get("items") or []:
            if not isinstance(item, dict):
                continue
            a = item.get("a")
            ts = format_mm_ss(float(a)) if isinstance(a, (int, float)) else "--:--"
            spk = _speaker_label(item.get("speaker_cn"), item.get("speaker"))
            txt = str(item.get("text") or item.get("full_sentence") or "")
            drop = item.get("dropout") or {}
            cps = item.get("cps")
            key_ref = str(item.get("key") or "-")
            if drop.get("flagged") or float(drop.get("max_dead_air_sec") or 0.0) >= DEAD_AIR_BLOCKING_SEC:
                reason = str(drop.get("reason") or "RMS 断拍")
                max_gap = float(drop.get("max_dead_air_sec") or 0.0)
                if "comma_slot_outlier" in reason and max_gap < DEAD_AIR_BLOCKING_SEC:
                    pass
                else:
                    drop_cls = classify_dead_air_issue(drop)
                    if drop_cls["severity"] == "BLOCKING":
                        blocking_dead_air += 1
                        _add(
                            blocking_rows,
                            anom_quota,
                            ts,
                            spk,
                            txt,
                            "🔴 阻断 · 硬断拍（必须重配）",
                            f"硬断拍 {max_gap:.2f}s ≥ {DEAD_AIR_BLOCKING_SEC:.2f}s（{reason}），须重配消除",
                            key_ref,
                        )
                    else:
                        _add(
                            anom_rows,
                            anom_quota,
                            ts,
                            spk,
                            txt,
                            "RMS 断拍 · 轻微停顿提示",
                            f"轻微停顿提示（{reason}）",
                            key_ref,
                        )
            if isinstance(cps, (int, float)) and (cps < 2.1 or cps > 8.5):
                _add(anom_rows, anom_quota, ts, spk, txt, "语速异常", f"实测 {cps:.2f} 字/秒，听是否吞字或拖音", key_ref)
            asr_info = extract_asr_info(item) if isinstance(item.get("asr"), dict) else {}
            if asr_info and asr_info.get("flagged") and not is_pure_homophone_asr(asr_info):
                _add(
                    anom_rows,
                    anom_quota,
                    ts,
                    spk,
                    txt,
                    "拼音 ASR 提示",
                    f"对账差异：{_format_asr_detail(asr_info)}（仍须人耳确认声调）",
                    key_ref,
                )

        # Read top-level asr_anomalies / asr_items (supports both flat and nested `asr` payloads)
        for asr_row in (audit_data.get("asr_anomalies") or audit_data.get("asr_items") or []):
            if not isinstance(asr_row, dict):
                continue
            asr_info = extract_asr_info(asr_row)
            if is_pure_homophone_asr(asr_info):
                continue
            a = asr_row.get("a")
            ts = (
                str(asr_row.get("mm_ss") or "").strip()
                or (format_mm_ss(float(a)) if isinstance(a, (int, float)) else "--:--")
            )
            spk = _speaker_label(asr_row.get("speaker_cn"), asr_row.get("speaker"))
            txt = str(asr_row.get("text") or asr_row.get("full_sentence") or "")
            key_ref = str(asr_row.get("key") or "-")
            _add(
                anom_rows,
                anom_quota,
                ts,
                spk,
                txt,
                "拼音 ASR 提示",
                f"对账差异：{_format_asr_detail(asr_info)}（仍须人耳确认声调）",
                key_ref,
            )

        for sp in audit_data.get("prosody_splits") or []:
            if not isinstance(sp, dict):
                continue
            t_val = sp.get("t")
            ts = format_mm_ss(float(t_val)) if isinstance(t_val, (int, float)) else "--:--"
            spk = _speaker_label(sp.get("speaker_cn"), sp.get("speaker"))
            snip = str(sp.get("snippet") or "")
            gap_s = float(sp.get("gap_sec") or 0.0)
            gid_ref = str(sp.get("tts_group") or "-")
            p_cls = classify_prosody_split(sp)
            is_blocking_split = (
                p_cls["severity"] == "BLOCKING"
                or str(sp.get("severity") or "").upper() == "BLOCKING"
                or bool(sp.get("must_resynth"))
            )
            if is_blocking_split:
                blocking_prosody += 1
                _add(
                    blocking_rows,
                    anom_quota,
                    ts,
                    spk,
                    snip,
                    "🔴 阻断 · 句内劈词（必须重配）",
                    f"明显词内劈断 {gap_s:.2f}s ≥ {PROSODY_SPLIT_BLOCKING_GAP_SEC:.2f}s，须重配消除",
                    gid_ref,
                )
            else:
                _add(
                    anom_rows,
                    anom_quota,
                    ts,
                    spk,
                    snip,
                    "句内劈词 · 轻微停顿提示",
                    f"无标点词内轻微停顿 {gap_s:.2f}s",
                    gid_ref,
                )

    # 2. Legacy audio_qa_report anomalies inside vo_manifest.json
    qa = manifest.get("audio_qa_report") or {}
    for anom in qa.get("anomalies") or []:
        if not isinstance(anom, dict):
            continue
        gid = str(anom.get("id") or anom.get("tts_group") or "")
        match_s = next((s for s in sents if str(s.get("tts_group") or "") == gid or str(s.get("id") or "") == gid), None)
        ts = format_mm_ss(float(match_s["a"])) if (match_s and isinstance(match_s.get("a"), (int, float))) else "--:--"
        spk = _speaker_label((match_s or {}).get("speaker_cn") or anom.get("speaker_cn"), (match_s or {}).get("speaker") or anom.get("speaker"))
        txt = str((match_s or {}).get("full_sentence") or anom.get("text") or gid)
        reason = str(anom.get("reason") or anom.get("issue") or "语速/时长异常")
        _add(anom_rows, anom_quota, ts, spk, txt, "音频 QA 告警", reason, gid or "-")

    combined_anom_rows = (blocking_rows + anom_rows)[:anom_quota]
    # 3. High-risk watchwords, pronunciation replacement keys & ASCII codes (guaranteed reserved quota)
    word_quota = max(4, max_rows - len(combined_anom_rows))
    seen_words: set[str] = set()
    for s in sents:
        if len(word_rows) >= word_quota:
            break
        text = str(s.get("text") or "")
        if not text:
            continue
        gid = str(s.get("tts_group") or s.get("id") or "")
        a = s.get("a")
        ts = format_mm_ss(float(a)) if isinstance(a, (int, float)) else "--:--"
        spk = _speaker_label(s.get("speaker_cn"), s.get("speaker"))

        for w in watchwords:
            if w in text and w not in seen_words:
                seen_words.add(w)
                _add(word_rows, word_quota, ts, spk, f"「{w}」{text}", "高危多音词", "人耳核对纯声调与咬字", gid or "-")
        for rk in replacement_keys or []:
            if rk in text and rk not in seen_words:
                seen_words.add(rk)
                _add(word_rows, word_quota, ts, spk, f"「{rk}」{text}", "词典替字", "核对替换后自然度与重音", gid or "-")
        for m in _ASCII_CODE_RE.finditer(text):
            tok = m.group(0)
            if tok not in seen_words:
                seen_words.add(tok)
                _add(word_rows, word_quota, ts, spk, f"「{tok}」{text}", "英文/代号", "核对字母/数字发音是否生硬", gid or "-")

    rows = (combined_anom_rows + word_rows)[:max_rows]
    if not rows:
        rows.append("| `--:--` | 小夏 / 沈清 | （未检出异常或观察词，建议抽听开场/收尾及关键数字句） | 常规抽听 | 核对气口与数字读法 | `-` |")
    stats = {
        "blocking_count": blocking_dead_air + blocking_prosody,
        "blocking_dead_air_count": blocking_dead_air,
        "blocking_prosody_count": blocking_prosody,
    }
    return "\n".join(rows), stats


def write_commentary_video_handoff(
    *,
    episode_dir: Path,
    handoff_dir: Optional[Path] = None,
    episode_id: Optional[str] = None,
    audio_lock_note: str = "默认复用本期现有 audio/tts_cache",
    template_dir: Optional[Path] = None,
    pron_yaml_path: Optional[Path] = None,
) -> Path:
    """Generate ``02_video_review.md`` for a commentary episode (read-only on episode_dir)."""
    ep_dir = Path(episode_dir)
    ep_id = (episode_id or ep_dir.name).strip()
    hdir = Path(handoff_dir) if handoff_dir is not None else (ep_dir / "handoff")
    hdir.mkdir(parents=True, exist_ok=True)

    decisions_path = ensure_commentary_decisions_file(hdir, ep_id, template_dir=template_dir)
    locked_items = load_locked_items_summary(decisions_path)

    manifest: dict[str, Any] = {}
    mp = ep_dir / "audio" / "vo_manifest.json"
    if mp.is_file():
        try:
            manifest = json.loads(mp.read_text(encoding="utf-8"))
        except Exception:
            manifest = {}

    dur = manifest.get("duration_sec")
    dur_str = f"{dur}s ({format_mm_ss(float(dur))})" if isinstance(dur, (int, float)) else "N/A"

    # Loudness audit: check render_audit.json first, then vo_manifest.json
    lufs_str = "N/A"
    for cand in (ep_dir / "render_audit.json", ep_dir / "audio" / "render_audit.json"):
        if cand.is_file():
            try:
                ra = json.loads(cand.read_text(encoding="utf-8"))
                la = ra.get("loudness_audit") or {}
                if "integrated_lufs" in la:
                    lufs_str = f"{la['integrated_lufs']} LUFS"
                    break
            except Exception:
                pass
    if lufs_str == "N/A":
        la = manifest.get("loudness_audit") or {}
        if "integrated_lufs" in la:
            lufs_str = f"{la['integrated_lufs']} LUFS"

    # Visual gate report summary
    vg_str = "（未找到 `visual_gate_report.json`）"
    vg_path = ep_dir / "visual_gate_report.json"
    if vg_path.is_file():
        try:
            vg = json.loads(vg_path.read_text(encoding="utf-8"))
            vg_str = (
                f"{vg.get('passed_count', 0)}/{vg.get('total_cards', 0)} 卡通过"
                f"（失败 {vg.get('fail_count', 0)}，最低对比度 {vg.get('min_contrast', 'N/A')}）"
            )
        except Exception:
            vg_str = "（`visual_gate_report.json` 读取失败）"

    mp4s = sorted(ep_dir.glob("*.mp4"), key=lambda p: p.stat().st_size, reverse=True)
    mp4_name = mp4s[0].name if mp4s else f"{ep_id}.mp4"
    covers = [p.name for p in sorted(ep_dir.glob("cover*.png")) if "bg" not in p.name.lower()]
    cover_hint = " / ".join(covers[:2]) if covers else "16:9 / 4:3 封面图"

    ep_pron_p = ep_dir / "pron_dict.json"
    watchwords, repl_keys = _load_pronunciation_meta(pron_yaml_path, ep_pron_p if ep_pron_p.is_file() else None)
    human_rows, listen_stats = _collect_commentary_listen_rows(
        ep_dir=ep_dir,
        manifest=manifest,
        watchwords=watchwords,
        replacement_keys=repl_keys,
    )

    rendered = _render_template(
        _load_tpl("02_video_review.md", template_dir),
        {
            "episode_id": ep_id,
            "duration": dur_str,
            "integrated_lufs": lufs_str,
            "mp4_name": mp4_name,
            "cover_hint": cover_hint,
            "audio_lock_note": audio_lock_note,
            "visual_gate_summary": vg_str,
            "locked_items": locked_items,
            "human_listen_rows": human_rows,
        },
    )
    if listen_stats["blocking_count"] > 0:
        blocking_note = (
            f"\n> **🔴 音频阻断门禁**：检出 **{listen_stats['blocking_count']}** 处必须重配项"
            f"（硬断拍 {listen_stats['blocking_dead_air_count']} 处 / "
            f"句内劈词 {listen_stats['blocking_prosody_count']} 处），"
            "必须重配消除后方可放行成片。\n"
        )
        rendered = rendered.rstrip() + "\n" + blocking_note
    from citeline.shared.review_reel import format_review_reel_markdown, load_review_reel_index

    reel_info = load_review_reel_index([ep_dir / "audio", ep_dir])
    reel_md = format_review_reel_markdown(reel_info)
    if reel_md:
        rendered = rendered.rstrip() + "\n" + reel_md
    out_path = hdir / "02_video_review.md"
    out_path.write_text(rendered, encoding="utf-8")
    return out_path


def init_commentary_engine_retro(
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

    out_path.write_text(
        _render_template(
            _load_tpl("03_engine_retro.md", template_dir),
            {
                "episode_id": episode_id,
                "script_rounds": script_rounds,
                "video_rounds": video_rounds,
                "bugs_todo_path": bugs_todo_path,
            },
        ),
        encoding="utf-8",
    )
    return out_path
