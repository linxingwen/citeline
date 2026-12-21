"""Bilibili publish-pack generator for 《引线观察》 long-form commentary episodes.

Produces 1:1 chapter timestamps aligned with `renderer.py` + deduplicated article-level
reference URLs from `verified_facts.json`, outputting `bilibili_description.txt` and
`publish_pack.json`.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any


def _fmt_ts(sec: float) -> str:
    s = max(0, int(round(sec)))
    mm, ss = divmod(s, 60)
    hh, mm = divmod(mm, 60)
    return f"{hh:02d}:{mm:02d}:{ss:02d}" if hh > 0 else f"{mm:02d}:{ss:02d}"


def compute_chapter_timestamps(
    manifest: dict[str, Any],
    chapters_cfg: list[dict[str, Any]] | None,
) -> list[dict[str, Any]]:
    """Compute 1:1 chapter start/end timestamps matching `renderer.py` chapter bar."""
    sentences = manifest.get("sentences") or []
    full_duration = float(manifest.get("duration_sec") or manifest.get("duration") or 0.0)
    if not chapters_cfg:
        return [{"id": 1, "label": "全片正文", "start_sec": 0.0, "start_ts": "00:00", "end_sec": full_duration}]

    turn_to_cid: dict[int, int] = {}
    for ch in chapters_cfg:
        for t_i in ch.get("turns", []):
            turn_to_cid[int(t_i)] = int(ch["id"])

    bounds: dict[int, list[float]] = {}
    for s in sentences:
        cid = turn_to_cid.get(int(s.get("turn_idx", 1)), int(chapters_cfg[0]["id"]))
        a, b = float(s.get("a", 0.0)), float(s.get("b", 0.0))
        if cid not in bounds:
            bounds[cid] = [a, b]
        else:
            bounds[cid][0] = min(bounds[cid][0], a)
            bounds[cid][1] = max(bounds[cid][1], b)

    spans: list[dict[str, Any]] = []
    cursor = 0.0
    for i, ch in enumerate(chapters_cfg):
        cid = int(ch["id"])
        st = 0.0 if i == 0 else cursor
        en = full_duration if i == len(chapters_cfg) - 1 else (
            bounds[cid][1] if cid in bounds else st + full_duration / max(1, len(chapters_cfg))
        )
        if i < len(chapters_cfg) - 1:
            next_cid = int(chapters_cfg[i + 1]["id"])
            if next_cid in bounds:
                en = max(en, bounds[next_cid][0])
        en = min(full_duration, max(st + 1.0, en)) if full_duration > 0 else st
        spans.append(
            {
                "id": cid,
                "label": str(ch.get("label", f"章节{cid}")),
                "start_sec": round(st, 2),
                "start_ts": _fmt_ts(st),
                "end_sec": round(en, 2),
            }
        )
        cursor = en
    return spans


def build_commentary_publish_pack(
    episode_dir: Path,
    *,
    storyboard_path: Path | None = None,
    manifest_path: Path | None = None,
    facts_path: Path | None = None,
    out_dir: Path | None = None,
    show_name: str = "引线观察",
    summary_blurb: str = "",
    related_episodes: list[dict[str, Any]] | None = None,
    title_options_override: list[str] | None = None,
    episode_num: int | None = None,
) -> dict[str, Any]:
    """Generate Bilibili description text (timestamps + verified references), publish_ready.md (7 blocks), and JSON pack."""
    from citeline.produce.publish_pack import (
        _build_recommended_tags,
        _build_title_options,
        _clean_article_title,
        _clean_source_name,
        render_publish_ready_md,
    )

    sb_p = storyboard_path or (episode_dir / "storyboard.json")
    sb = json.loads(sb_p.read_text(encoding="utf-8")) if sb_p.is_file() else {}

    m_p = manifest_path
    if m_p is None:
        for cand_rel in (sb.get("manifest", ""), "audio/vo_manifest.json", "audio/vo_manifest_v3.json"):
            if cand_rel and (episode_dir / cand_rel).is_file():
                m_p = episode_dir / cand_rel
                break
    manifest = json.loads(m_p.read_text(encoding="utf-8")) if (m_p and m_p.is_file()) else {"duration_sec": 0.0, "sentences": []}

    f_p = facts_path or (episode_dir / "verified_facts.json")
    facts_bundle = json.loads(f_p.read_text(encoding="utf-8")) if f_p.is_file() else {}

    topic = str(facts_bundle.get("topic") or manifest.get("topic") or sb.get("episode_tag") or episode_dir.name)
    chapters = compute_chapter_timestamps(manifest, sb.get("chapters"))

    # Deduplicated reference list preserving order, cleaning noisy source suffixes/titles
    references: list[dict[str, str]] = []
    seen_urls: set[str] = set()
    for f in facts_bundle.get("facts") or []:
        url = (f.get("url") or "").strip()
        raw_src = (f.get("source") or f.get("id") or "公开信源").strip()
        src = _clean_article_title(_clean_source_name(raw_src)) or raw_src
        if url and url not in seen_urls:
            seen_urls.add(url)
            references.append({"source": src, "url": url})

    desc_lines: list[str] = [f"【{show_name}】{topic}"]
    if summary_blurb.strip():
        desc_lines.extend(["", summary_blurb.strip()])

    desc_lines.extend(["", "【本期章节】"])
    for ch in chapters:
        desc_lines.append(f"{ch['start_ts']} {ch['label']}")

    if references:
        desc_lines.extend(["", "【一手信源与参考文献】"])
        for idx, ref in enumerate(references, start=1):
            desc_lines.append(f"[{idx}] {ref['source']} {ref['url']}")

    rel_list = [r for r in (related_episodes or []) if r.get("title")]
    if rel_list:
        desc_lines.extend(["", "【相关往期回顾】"])
        for rel in rel_list[:3]:
            ep_lbl = str(rel.get("episode_label") or rel.get("episode_id") or "").strip()
            bvid = str(rel.get("bvid") or "").strip()
            bvid_part = f" {bvid}" if bvid else ""
            prefix = f"{ep_lbl}：" if ep_lbl else ""
            desc_lines.append(f"- {prefix}{rel['title']}{bvid_part}")

    desc_text = "\n".join(desc_lines) + "\n"
    if len(desc_text) > 1950:
        desc_text = desc_text[:1945].rstrip() + "\n…\n"

    target_dir = out_dir or episode_dir
    target_dir.mkdir(parents=True, exist_ok=True)
    desc_path = target_dir / "bilibili_description.txt"
    pack_path = target_dir / "publish_pack.json"
    ready_path = target_dir / "publish_ready.md"
    desc_path.write_text(desc_text, encoding="utf-8")

    recommended_zone = "知识 · 社科·法律·心理"
    recommended_tags = _build_recommended_tags(
        show_name=show_name,
        chapters=chapters,
        extra_texts=[topic],
        default_seeds=("深度评述", "社会观察", "社科"),
    )
    title_opts = _build_title_options(
        show_name=show_name,
        base_title=topic,
        chapters=chapters,
        override_titles=title_options_override,
        is_commentary=True,
    )

    mp4_cands = sorted(episode_dir.glob("*1080p*.mp4")) or sorted(episode_dir.glob("*.mp4"))
    cov16 = episode_dir / "cover_16x9.png"
    cov43 = episode_dir / "cover_16x9_4x3.png"
    ready_md = render_publish_ready_md(
        show_type="guancha",
        show_name=show_name,
        topic_id=episode_dir.name,
        title_options=title_opts,
        recommended_zone=recommended_zone,
        recommended_tags=recommended_tags,
        description_text=desc_text,
        chapters=chapters,
        mp4_path=str(mp4_cands[0]) if mp4_cands else "",
        cover_path=str(cov16) if cov16.is_file() else "",
        cover_4x3_path=str(cov43) if cov43.is_file() else "",
        episode_num=episode_num,
    )
    ready_path.write_text(ready_md, encoding="utf-8")

    pack = {
        "ok": True,
        "show_name": show_name,
        "topic": topic,
        "title_options": title_opts,
        "recommended_zone": recommended_zone,
        "recommended_tags": recommended_tags,
        "duration_sec": float(manifest.get("duration_sec") or 0.0),
        "chapter_count": len(chapters),
        "reference_count": len(references),
        "chapters": chapters,
        "references": references,
        "related_episodes": rel_list[:3],
        "description_path": str(desc_path),
        "publish_ready_path": str(ready_path),
        "pack_path": str(pack_path),
    }
    pack_path.write_text(json.dumps(pack, ensure_ascii=False, indent=2), encoding="utf-8")
    return pack
