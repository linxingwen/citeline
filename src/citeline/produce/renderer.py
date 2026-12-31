"""Deterministic HTML5 Canvas renderer and Playwright->FFmpeg video encoder."""

from __future__ import annotations

import base64
import io
import json
import re
import subprocess
from pathlib import Path
from typing import Any, Optional

from citeline.produce.data_cards import make_visual_card_asset_key
from citeline.produce.evidence_shot import (
    EvidenceCardAsset,
    _is_bare_domain_name,
    _is_flattened_table_wall,
    _is_timestamp_only_boilerplate,
    build_chapter_title_card_html,
    compute_paragraph_idf,
    is_png_transparent_floating,
    make_asset_key,
    make_clean_card_key,
    make_photo_asset_key,
    score_paragraph_relevance,
)
from citeline.produce.profiles import REFERENCE_PROFILE, ShowProfile
from citeline.produce.scriptwriter import VideoScript


def _is_redline_run(asset_key: str, shot_type: str) -> bool:
    """Return True when a visual run displays a high-salience red-underlined quote card."""
    if shot_type in ("host_center", "context_clean", "news_photo"):
        return False
    ak = str(asset_key or "")
    if not ak or ak.startswith(("clean_", "photo_", "vcard_", "ch_title_")):
        return False
    return True


def _stabilize_shot_dwell_times(
    synced_sentences: list[dict[str, Any]],
    *,
    min_dwell_sec: float = 4.5,
    available_assets: Optional[set[str]] = None,
    clean_asset_resolver: Optional[Any] = None,
    transparent_cards: Optional[set[str]] = None,
) -> list[dict[str, Any]]:
    """Merge rapid intra-chapter visual cuts shorter than `min_dwell_sec` into adjacent runs.

    Preserves:
    - All `host_center` runs (intro/outro).
    - Chapter boundaries (never merges across different `chapter_id`s).
    - The first visual run of each chapter when its `shot_type == "news_photo"` (3-5s anchor).
    - Strict Redline Congruence: NEVER stretches a red-underline card onto a sentence with a different/empty claim_id.
    """
    if len(synced_sentences) <= 1 or min_dwell_sec <= 0:
        return [dict(s) for s in synced_sentences]

    out = [dict(s) for s in synced_sentences]
    n = len(out)

    def _run_claim_ids(start_i: int, end_i: int) -> set[str]:
        return {
            str(out[k].get("claim_id") or "").strip()
            for k in range(start_i, end_i + 1)
            if str(out[k].get("claim_id") or "").strip()
        }

    def _bigram_set(text: str) -> set[str]:
        cleaned = re.sub(r"[^\u4e00-\u9fffA-Za-z0-9]", "", text or "")
        if len(cleaned) < 2:
            return {cleaned} if cleaned else set()
        return {cleaned[k : k + 2] for k in range(len(cleaned) - 1)}

    def _run_item_ids(start_i: int, end_i: int) -> set[str]:
        return {
            str(out[k].get("evidence_item_id") or "").strip()
            for k in range(start_i, end_i + 1)
            if str(out[k].get("evidence_item_id") or "").strip()
        }

    def _can_absorb_into_target(
        src_start: int,
        src_end: int,
        tgt_start: int,
        tgt_end: int,
        tgt_ak: str,
        tgt_st: str,
    ) -> bool:
        if tgt_st == "host_center" or str(tgt_ak or "").startswith(("vcard_", "ch_title_")):
            return False
        src_iids = _run_item_ids(src_start, src_end)
        tgt_iids = _run_item_ids(tgt_start, tgt_end)
        # Never absorb a short run onto a card from a different evidence item / source.
        if src_iids and tgt_iids and not (src_iids & tgt_iids):
            return False
        src_claims = _run_claim_ids(src_start, src_end)
        tgt_claims = _run_claim_ids(tgt_start, tgt_end)
        # Never pull non-photo body narration onto a photo opener unless same source AND claim.
        src_is_photo = all(str(out[k].get("shot_type") or "") == "news_photo" for k in range(src_start, src_end + 1))
        if tgt_st == "news_photo" and not src_is_photo:
            if not (src_iids and tgt_iids and (src_iids & tgt_iids) and src_claims and tgt_claims and (src_claims & tgt_claims)):
                return False
        if _is_redline_run(tgt_ak, tgt_st):
            if not (src_claims and tgt_claims and (src_claims & tgt_claims)):
                return False
            # Class-C guard: never absorb a preceding context_clean short run forward into a
            # later redline card unless it belongs to the same evidence_item_id AND matches its quote.
            src_is_clean = any(str(out[k].get("shot_type") or "") == "context_clean" for k in range(src_start, src_end + 1))
            if src_is_clean and tgt_start > src_end:
                if not (src_iids and tgt_iids and (src_iids & tgt_iids)):
                    return False
                hq_text = "".join(str(out[k].get("highlight_quote") or "") for k in range(tgt_start, tgt_end + 1)).strip()
                if hq_text:
                    src_txt = "".join(str(out[k].get("text") or "") for k in range(src_start, src_end + 1))
                    src_bg = _bigram_set(src_txt)
                    hq_bg = _bigram_set(hq_text)
                    ov = len(src_bg & hq_bg) / max(1, min(len(src_bg), len(hq_bg)))
                    if ov < 0.15:
                        return False
            return True
        # For non-redline context_clean targets: avoid absorbing forward across disjoint claims.
        if tgt_start > src_end and src_claims and tgt_claims and not (src_claims & tgt_claims):
            return False
        return True

    def _clean_key_for_run(start_i: int, end_i: int) -> Optional[str]:
        q_txt = "".join(str(out[k].get("text") or "") for k in range(start_i, end_i + 1))
        is_opener = not any(str(out[k].get("claim_id") or "").strip() for k in range(start_i, end_i + 1))
        for k in range(start_i, end_i + 1):
            iid = str(out[k].get("evidence_item_id") or "").strip()
            if iid:
                if clean_asset_resolver is not None:
                    try:
                        resolved = clean_asset_resolver(iid, q_txt, prefer_lead=is_opener)
                    except TypeError:
                        resolved = clean_asset_resolver(iid, q_txt)
                    if resolved and (available_assets is None or resolved in available_assets):
                        return resolved
                ck = make_clean_card_key(iid)
                if available_assets is None or ck in available_assets:
                    return ck
            ak = str(out[k].get("asset_key") or "")
            if ak and not ak.startswith(("clean_", "photo_", "vcard_")) and "_" in ak:
                ck = f"clean_{ak.split('_', 1)[0]}"
                if available_assets is not None and ck in available_assets:
                    return ck
        return None

    for _ in range(n + 2):
        runs: list[tuple[int, int, str, str, str, float]] = []
        i = 0
        while i < n:
            ch = str(out[i].get("chapter_id") or "")
            ak = str(out[i].get("asset_key") or "")
            st = str(out[i].get("shot_type") or "")
            j = i
            while (
                j + 1 < n
                and str(out[j + 1].get("chapter_id") or "") == ch
                and str(out[j + 1].get("asset_key") or "") == ak
                and str(out[j + 1].get("shot_type") or "") == st
            ):
                j += 1
            dwell = float(out[j].get("b", 0.0)) - float(out[i].get("a", 0.0))
            runs.append((i, j, ch, ak, st, dwell))
            i = j + 1

        chapter_first_visual_run: dict[str, int] = {}
        chapter_first_text_run: dict[str, int] = {}
        for r_idx, (_, _, ch, ak_r, st, _) in enumerate(runs):
            if st != "host_center" and ch not in chapter_first_visual_run:
                chapter_first_visual_run[ch] = r_idx
            if (
                st not in ("host_center", "news_photo")
                and not str(ak_r or "").startswith(("vcard_", "photo_", "ch_title_"))
                and ch not in chapter_first_text_run
            ):
                chapter_first_text_run[ch] = r_idx

        merged_any = False
        for r_idx, (start_i, end_i, ch, ak, st, dwell) in enumerate(runs):
            if st == "host_center":
                continue
            if str(ak or "").startswith(("vcard_", "ch_title_")):
                continue
            if st == "news_photo" and chapter_first_visual_run.get(ch) == r_idx:
                continue
            if dwell >= min_dwell_sec:
                continue

            cands: list[int] = []
            if r_idx > 0 and runs[r_idx - 1][2] == ch:
                cands.append(r_idx - 1)
            if r_idx + 1 < len(runs) and runs[r_idx + 1][2] == ch:
                cands.append(r_idx + 1)

            is_ch_first_text = chapter_first_text_run.get(ch) == r_idx
            target_r: Optional[int] = None
            for cand_r in cands:
                c_s, c_e, _, c_ak, c_st, _ = runs[cand_r]
                if is_ch_first_text and transparent_cards and c_ak in transparent_cards:
                    continue
                if _can_absorb_into_target(start_i, end_i, c_s, c_e, c_ak, c_st):
                    target_r = cand_r
                    break

            if target_r is not None:
                t_start, _, _, t_ak, t_st, _ = runs[target_r]
                t_src = out[t_start].get("source_name")
                for k in range(start_i, end_i + 1):
                    out[k]["asset_key"] = t_ak
                    out[k]["shot_type"] = t_st
                    if t_src:
                        out[k]["source_name"] = t_src
                merged_any = True
                break

            if _is_redline_run(ak, st):
                ck = _clean_key_for_run(start_i, end_i)
                if ck:
                    for k in range(start_i, end_i + 1):
                        out[k]["asset_key"] = ck
                        out[k]["shot_type"] = "context_clean"
                    merged_any = True
                    break

        if not merged_any:
            break

    return out


def stabilize_manifest_dwell_times(
    manifest: dict[str, Any],
    *,
    min_dwell_sec: float = 4.5,
    available_assets: Optional[set[str]] = None,
) -> dict[str, Any]:
    """Run anti-flash dwell stabilization AFTER subtitle alignment so final boundaries match real speech."""
    sents = manifest.get("sentences") or []
    avail = available_assets if available_assets is not None else set((manifest.get("images") or {}).keys())
    updated = dict(manifest)
    updated["sentences"] = _stabilize_shot_dwell_times(
        sents,
        min_dwell_sec=min_dwell_sec,
        available_assets=avail,
        transparent_cards=set(manifest.get("transparent_cards") or []),
    )
    return updated


def _guess_image_mime(path: Path) -> str:
    ext = path.suffix.lower()
    if ext in (".jpg", ".jpeg"):
        return "image/jpeg"
    if ext == ".webp":
        return "image/webp"
    if ext == ".svg":
        return "image/svg+xml"
    return "image/png"


def _encode_image_data_uri(path: Path) -> str:
    b64 = base64.b64encode(path.read_bytes()).decode("ascii")
    return f"data:{_guess_image_mime(path)};base64,{b64}"


def _format_manifest_image_ref(
    path: Path,
    *,
    embed_base64: bool,
    base_dir: Optional[Path] = None,
) -> str:
    """Format an image reference for manifest.json: inline data URI or compact relative path."""
    if not path.exists():
        return ""
    if embed_base64:
        return _encode_image_data_uri(path)
    if base_dir is not None:
        try:
            import os

            rel = os.path.relpath(path.resolve(), base_dir.resolve())
            return rel.replace("\\", "/")
        except ValueError:
            # Different drive letters on Windows
            pass
    return path.resolve().as_uri()


def _inline_manifest_images(
    manifest: dict[str, Any],
    *,
    base_dir: Optional[Path] = None,
) -> dict[str, Any]:
    """Return a shallow copy of ``manifest`` with relative/file image refs inlined as Base64 data URIs on demand."""
    images = manifest.get("images")
    if not isinstance(images, dict) or not images:
        return manifest

    from urllib.parse import urlparse
    from urllib.request import url2pathname

    inlined: dict[str, str] = {}
    changed = False
    for key, val in images.items():
        if not isinstance(val, str) or not val or val.startswith(("data:", "http://", "https://")):
            inlined[key] = val
            continue
        cand: Optional[Path] = None
        if val.startswith("file://"):
            parsed = urlparse(val)
            raw_path = url2pathname(parsed.path)
            if parsed.netloc and parsed.netloc not in ("", "localhost"):
                raw_path = f"//{parsed.netloc}{raw_path}"
            cand = Path(raw_path)
        else:
            p = Path(val)
            cand = p if p.is_absolute() else ((base_dir / p) if base_dir is not None else p)
        if cand is not None and cand.is_file():
            inlined[key] = _encode_image_data_uri(cand)
            changed = True
        else:
            inlined[key] = val

    if not changed:
        return manifest
    out = dict(manifest)
    out["images"] = inlined
    return out


def _build_chapter_title_svg_data_uri(
    label: str,
    title: str,
    chapter_num: int,
    total_chapters: int,
    palette: Optional[dict[str, str]] = None,
) -> str:
    """Lightweight offline SVG preview of a chapter title card (upgraded to Playwright PNG in render_video)."""
    import html as _html

    pal = palette or {}
    paper_bg = str(pal.get("paper_bg") or "#f7f3ec").strip()
    paper_grid = str(pal.get("paper_grid") or "#e3dacb").strip()
    primary = str(pal.get("chapter_active_bg") or "#7c1d24").strip()
    safe_total = max(1, int(total_chapters))
    safe_num = max(1, min(safe_total, int(chapter_num)))
    clean_label = _html.escape((label or "").strip() or f"第 {safe_num} 章")
    clean_title = _html.escape((title or "").strip() or clean_label)
    svg = (
        f'<svg xmlns="http://www.w3.org/2000/svg" width="1320" height="660" viewBox="0 0 1320 660">'
        f'<rect width="1320" height="660" fill="#ffffff"/>'
        f'<rect x="16" y="16" width="1288" height="628" rx="4" fill="{_html.escape(paper_bg)}" stroke="{_html.escape(paper_grid)}"/>'
        f'<rect x="16" y="16" width="10" height="628" fill="{_html.escape(primary)}"/>'
        f'<text x="92" y="110" font-size="26" font-weight="700" fill="{_html.escape(primary)}" '
        f'font-family="Microsoft YaHei, PingFang SC, sans-serif">{safe_num:02d} / {safe_total:02d} · {clean_label}</text>'
        f'<text x="92" y="340" font-size="48" font-weight="900" fill="#181a1f" '
        f'font-family="Microsoft YaHei, PingFang SC, sans-serif">{clean_title}</text>'
        f'</svg>'
    )
    b64 = base64.b64encode(svg.encode("utf-8")).decode("ascii")
    return f"data:image/svg+xml;base64,{b64}"


def build_render_manifest(
    script: VideoScript,
    timeline: dict[str, Any],
    assets: dict[str, EvidenceCardAsset],
    *,
    embed_base64: bool = True,
    base_dir: Optional[Path] = None,
    profile: Optional[ShowProfile] = None,
    host_avatar_path: Optional[Path] = None,
    skip_dwell_stabilize: bool = False,
    chapter_title_fallback: Optional[bool] = None,
) -> dict[str, Any]:
    """Combine VideoScript, TTS timeline.json, and PNG assets into one render manifest."""
    raw_sentences = timeline.get("sentences", [])
    duration = float(timeline.get("duration") or 0.0)
    if duration <= 0.0 and raw_sentences:
        duration = float(raw_sentences[-1]["b"]) + 0.5

    prof = profile or REFERENCE_PROFILE
    palette_dict = prof.palette.model_dump()

    # Encode unique images once & track transparent RGBA floating cards
    image_map: dict[str, str] = {}
    transparent_cards: list[str] = []
    for key, asset in assets.items():
        p = Path(asset.image_path)
        if getattr(asset, "is_transparent", False) or (p.exists() and is_png_transparent_floating(p)):
            transparent_cards.append(key)
        image_map[key] = _format_manifest_image_ref(p, embed_base64=embed_base64, base_dir=base_dir)
    transparent_set = set(transparent_cards)

    # Index chapters for photo-less chapter title card fallback
    chapter_meta_by_id: dict[str, tuple[str, str, int, int]] = {}
    all_chapters = list(getattr(script, "chapters", None) or [])
    total_ch_count = max(1, len(all_chapters))
    for ch_idx, ch_obj in enumerate(all_chapters, start=1):
        cid = str(getattr(ch_obj, "chapter_id", "") or "").strip()
        if not cid:
            continue
        ch_label = str(getattr(ch_obj, "label", "") or cid).strip()
        ch_title = str(getattr(ch_obj, "title", "") or ch_label).strip()
        chapter_meta_by_id[cid] = (ch_label, ch_title, ch_idx, total_ch_count)

    chapter_title_cards: dict[str, str] = {}

    def _ensure_chapter_title_card(ch_id: str) -> str:
        safe_cid = re.sub(r"[^A-Za-z0-9_-]+", "_", str(ch_id or "ch")).strip("_") or "ch"
        title_key = f"ch_title_{safe_cid}"
        if title_key not in chapter_title_cards:
            lbl, ttl, c_num, c_tot = chapter_meta_by_id.get(
                ch_id, (ch_id or "章节", ch_id or "章节", 1, total_ch_count)
            )
            chapter_title_cards[title_key] = build_chapter_title_card_html(
                label=lbl,
                title=ttl,
                chapter_num=c_num,
                total_chapters=c_tot,
                palette=palette_dict,
            )
            if title_key not in image_map:
                existing_png = (base_dir / "evidence_cards" / f"{title_key}.png") if base_dir is not None else None
                if existing_png is not None and existing_png.is_file():
                    image_map[title_key] = _format_manifest_image_ref(
                        existing_png,
                        embed_base64=embed_base64,
                        base_dir=base_dir,
                    )
                else:
                    image_map[title_key] = _build_chapter_title_svg_data_uri(
                        lbl,
                        ttl,
                        c_num,
                        c_tot,
                        palette=palette_dict,
                    )
        return title_key

    use_title_fallback_for_photo = (
        chapter_title_fallback if chapter_title_fallback is not None else (base_dir is not None)
    )

    lines_by_idx = {ln.line_id: ln for ln in script.lines}
    has_tts_groups = any(ln.tts_group is not None for ln in script.lines)
    grouped_lines: dict[int, list[Any]] = {}
    group_display_by_idx: dict[int, str] = {}
    if has_tts_groups:
        # Detect cross-chapter tts_group ID collisions; when unique keep exact gid keys, otherwise index sequentially by (chapter_id, tts_group)
        seen_gid_to_ch: dict[int, str] = {}
        has_gid_collision = False
        for ln in script.lines:
            if ln.tts_group is None:
                continue
            prev_ch = seen_gid_to_ch.get(ln.tts_group)
            if prev_ch is not None and prev_ch != ln.chapter_id:
                has_gid_collision = True
                break
            seen_gid_to_ch[ln.tts_group] = ln.chapter_id
        if has_gid_collision:
            seq_idx = -1
            last_pair: Optional[tuple[str, int]] = None
            for ln in script.lines:
                if ln.tts_group is None:
                    continue
                pair = (ln.chapter_id, ln.tts_group)
                if pair != last_pair:
                    seq_idx += 1
                    last_pair = pair
                grouped_lines.setdefault(seq_idx, []).append(ln)
                group_display_by_idx[seq_idx] = (
                    f"{group_display_by_idx.get(seq_idx, '')}{ln.display_text or ''}"
                )
        else:
            for ln in script.lines:
                if ln.tts_group is not None:
                    grouped_lines.setdefault(ln.tts_group, []).append(ln)
                    group_display_by_idx[ln.tts_group] = (
                        f"{group_display_by_idx.get(ln.tts_group, '')}{ln.display_text or ''}"
                    )

    para_clean_by_prefix: dict[str, list[tuple[str, str]]] = {}
    for k, asset in assets.items():
        if k.startswith("clean_") and getattr(asset, "item_id", "") and getattr(asset, "quote", ""):
            if k != make_clean_card_key(asset.item_id):
                para_clean_by_prefix.setdefault(asset.item_id[:10], []).append((k, asset.quote))

    # Strict chapter-level isolation index: track exact items & visual cards allowed inside each chapter_id
    chapter_items: dict[str, list[str]] = {}
    chapter_vcards: dict[str, list[str]] = {}
    for ln in script.lines:
        cid = getattr(ln, "chapter_id", "") or ""
        if not cid:
            continue
        eid = getattr(ln, "evidence_item_id", None)
        if eid and eid not in chapter_items.setdefault(cid, []):
            chapter_items[cid].append(eid)
        vcid = getattr(ln, "visual_card_id", None)
        if vcid and vcid not in chapter_vcards.setdefault(cid, []):
            chapter_vcards[cid].append(vcid)

    def _is_stub_clean_asset(clean_key: str) -> bool:
        a = assets.get(clean_key)
        if a is None:
            return False
        txt = (getattr(a, "rendered_text", "") or getattr(a, "quote", "") or "").strip()
        if _is_timestamp_only_boilerplate(txt) or _is_flattened_table_wall(txt):
            return True
        iid = getattr(a, "item_id", "") or ""
        if iid and para_clean_by_prefix.get(iid[:10]):
            return False
        if not txt:
            return False
        return len(txt) < 85 or txt.rstrip().endswith(("....", "……"))

    def _chapter_primary_clean_key(ch_id: str, exclude_item: str = "") -> Optional[str]:
        candidates: list[tuple[int, str]] = []
        for iid in chapter_items.get(ch_id, []):
            if iid == exclude_item:
                continue
            ck = make_clean_card_key(iid)
            if ck in assets:
                quote_cnt = sum(1 for k in assets if k.startswith(f"{iid[:10]}_"))
                richness = (
                    len(para_clean_by_prefix.get(iid[:10], [])) * 500
                    + quote_cnt * 200
                    + len(getattr(assets[ck], "rendered_text", "") or "")
                )
                if richness >= 250:
                    candidates.append((richness, ck))
        if candidates:
            candidates.sort(key=lambda x: x[0], reverse=True)
            return candidates[0][1]
        return None

    def _pick_chapter_fallback_asset(ch_id: str, raw_shot: str) -> tuple[str, str]:
        """Pick fallback asset STRICTLY within the same chapter_id (never borrow from another chapter)."""
        for iid in chapter_items.get(ch_id, []):
            ck = make_clean_card_key(iid)
            if ck in assets:
                return (ck, "context_clean" if raw_shot != "host_center" else "host_center")
        for iid in chapter_items.get(ch_id, []):
            p_cands = para_clean_by_prefix.get(iid[:10], [])
            if p_cands and p_cands[0][0] in assets:
                return (p_cands[0][0], "context_clean" if raw_shot != "host_center" else "host_center")
        for iid in chapter_items.get(ch_id, []):
            pk = make_photo_asset_key(iid)
            if pk in assets:
                return (pk, "news_photo" if raw_shot != "host_center" else "host_center")
        for vcid in chapter_vcards.get(ch_id, []):
            vk = make_visual_card_asset_key(vcid)
            if vk in assets:
                return (vk, raw_shot)
        allowed_prefixes = {iid[:10] for iid in chapter_items.get(ch_id, []) if iid}
        for k, a in assets.items():
            a_iid = getattr(a, "item_id", "") or ""
            if a_iid and (a_iid in chapter_items.get(ch_id, []) or a_iid[:10] in allowed_prefixes):
                return (k, "editorial_clipping" if _is_redline_run(k, raw_shot) else raw_shot)
        return ("", raw_shot)

    def _pick_clean_asset_key(
        item_id: str,
        query_text: str = "",
        *,
        prefer_lead: bool = False,
    ) -> Optional[str]:
        if not item_id:
            return None
        base_k = make_clean_card_key(item_id)
        base_is_bad = base_k in assets and _is_stub_clean_asset(base_k)
        cands = para_clean_by_prefix.get(item_id[:10], [])
        good_cands = [
            (k, p_txt)
            for k, p_txt in cands
            if not _is_timestamp_only_boilerplate(p_txt) and not _is_flattened_table_wall(p_txt)
        ]
        eff_cands = good_cands or cands
        if prefer_lead and base_k in assets and not base_is_bad:
            return base_k
        if eff_cands and (query_text or "").strip() and not prefer_lead:
            bg_idf, num_idf = compute_paragraph_idf([p_txt for _, p_txt in eff_cands]) if len(eff_cands) >= 2 else (None, None)
            best_k: Optional[str] = None
            best_sc = 0.0
            for k, para_txt in eff_cands:
                sc = score_paragraph_relevance(
                    query_text,
                    para_txt,
                    bigram_idf=bg_idf,
                    num_idf=num_idf,
                )
                if sc > best_sc:
                    best_sc = sc
                    best_k = k
            if best_k is not None and best_sc >= 0.14:
                return best_k
            if best_k is not None and best_sc >= 0.08:
                base_txt = ""
                if base_k in assets:
                    base_txt = (getattr(assets[base_k], "rendered_text", "") or getattr(assets[base_k], "quote", "") or "").strip()
                base_sc = (
                    score_paragraph_relevance(query_text, base_txt, bigram_idf=bg_idf, num_idf=num_idf)
                    if base_txt and not base_is_bad
                    else -1.0
                )
                if base_is_bad or best_sc > base_sc * 1.5:
                    return best_k
        if base_k in assets and not base_is_bad:
            return base_k
        if eff_cands:
            return eff_cands[0][0]
        return base_k if base_k in assets else None

    def _upgrade_continuation_to_masthead(ch_id: str, ln: Any, ak: str, st: str) -> tuple[str, str]:
        """Ensure the first text card of any chapter never downgrades to a headerless continuation card."""
        if st in ("host_center", "news_photo") or not ak or ak.startswith(("vcard_", "photo_", "ch_title_")):
            return (ak, st)
        if ak not in transparent_set:
            return (ak, st)
        eid = getattr(ln, "evidence_item_id", None) if ln else None
        if eid:
            lead_k = make_clean_card_key(eid)
            if lead_k in assets and lead_k not in transparent_set:
                return (lead_k, "context_clean")
        for iid in chapter_items.get(ch_id, []):
            ck = make_clean_card_key(iid)
            if ck in assets and ck not in transparent_set:
                return (ck, "context_clean")
        allowed_prefixes = {iid[:10] for iid in chapter_items.get(ch_id, []) if iid}
        for k, a in assets.items():
            if k in transparent_set or k.startswith(("vcard_", "photo_", "ch_title_")):
                continue
            a_iid = getattr(a, "item_id", "") or ""
            if a_iid and (a_iid in chapter_items.get(ch_id, []) or a_iid[:10] in allowed_prefixes):
                return (k, "context_clean" if k.startswith("clean_") else st)
        return (ak, st)

    seen_chapter_first_text: set[str] = set()
    seen_chapter_first_photo_opener: set[str] = set()

    def _resolve_asset_and_shot(ln: Any, query_text: str = "") -> tuple[str, str]:
        raw_shot = getattr(ln, "shot_type", "editorial_clipping") if ln else "editorial_clipping"
        if raw_shot == "host_center":
            return ("", "host_center")
        ch_id = getattr(ln, "chapter_id", "") if ln else ""
        q_ctx = query_text or (getattr(ln, "display_text", "") if ln else "")
        is_chapter_opener = bool(ln and getattr(ln, "claim_id", None) is None and raw_shot != "host_center")
        is_first_ch_text = bool(ch_id and ch_id not in seen_chapter_first_text)

        def _finalize(ak_val: str, st_val: str) -> tuple[str, str]:
            is_text_card = (
                st_val not in ("host_center", "news_photo")
                and bool(ak_val)
                and not ak_val.startswith(("vcard_", "photo_", "ch_title_"))
            )
            if is_text_card and ch_id and ch_id not in seen_chapter_first_text:
                ak_val, st_val = _upgrade_continuation_to_masthead(ch_id, ln, ak_val, st_val)
                seen_chapter_first_text.add(ch_id)
            return (ak_val, st_val)

        if ln and getattr(ln, "visual_card_id", None):
            vc_cand = make_visual_card_asset_key(ln.visual_card_id)
            if vc_cand in assets:
                return (vc_cand, raw_shot)
        if ln and raw_shot == "context_clean" and ln.evidence_item_id:
            clean_cand = _pick_clean_asset_key(
                ln.evidence_item_id,
                q_ctx,
                prefer_lead=(is_chapter_opener or is_first_ch_text),
            )
            if clean_cand and clean_cand in assets:
                return _finalize(clean_cand, "context_clean")
            photo_cand = make_photo_asset_key(ln.evidence_item_id)
            if photo_cand in assets:
                return (photo_cand, "context_clean")
        if ln and raw_shot == "news_photo":
            is_first_ch_photo = bool(ch_id and ch_id not in seen_chapter_first_photo_opener)
            if ln.evidence_item_id:
                photo_cand = make_photo_asset_key(ln.evidence_item_id)
                if photo_cand in assets:
                    if ch_id:
                        seen_chapter_first_photo_opener.add(ch_id)
                    return (photo_cand, "news_photo")
            # Photo-less news_photo opener: always render unified v11 chapter title card
            # for the chapter's first news_photo (even when it carries a claim_id like t1_c1).
            if use_title_fallback_for_photo and ch_id and (is_chapter_opener or is_first_ch_photo):
                seen_chapter_first_photo_opener.add(ch_id)
                return (_ensure_chapter_title_card(ch_id), "news_photo")
            if ln.evidence_item_id:
                # NEVER fall back a missing news_photo to an unrelated red-underline card or another chapter!
                clean_cand = _pick_clean_asset_key(ln.evidence_item_id, q_ctx, prefer_lead=True)
                if clean_cand and clean_cand in assets and clean_cand not in transparent_set:
                    if _is_stub_clean_asset(clean_cand):
                        prim_clean = _chapter_primary_clean_key(ch_id, exclude_item=ln.evidence_item_id)
                        if prim_clean and prim_clean not in transparent_set:
                            return _finalize(prim_clean, "context_clean")
                    return _finalize(clean_cand, "context_clean")
                prim_clean = _chapter_primary_clean_key(ch_id, exclude_item=ln.evidence_item_id)
                if prim_clean and prim_clean not in transparent_set:
                    return _finalize(prim_clean, "context_clean")
            if ch_id:
                return (_ensure_chapter_title_card(ch_id), "news_photo")
        if ln and ln.evidence_item_id and ln.highlight_quote:
            cand = make_asset_key(ln.evidence_item_id, ln.highlight_quote)
            if cand in assets:
                return _finalize(cand, "editorial_clipping" if raw_shot == "news_photo" else raw_shot)
        if ln and ln.evidence_item_id:
            clean_cand = _pick_clean_asset_key(
                ln.evidence_item_id,
                q_ctx,
                prefer_lead=(is_chapter_opener or is_first_ch_text),
            )
            if clean_cand and clean_cand in assets:
                return _finalize(clean_cand, "context_clean" if raw_shot != "host_center" else "host_center")
            photo_cand = make_photo_asset_key(ln.evidence_item_id)
            if photo_cand in assets:
                return (photo_cand, "news_photo" if raw_shot != "host_center" else "host_center")
        fb_ak, fb_st = _pick_chapter_fallback_asset(ch_id, raw_shot)
        return _finalize(fb_ak, fb_st)

    synced_sentences: list[dict[str, Any]] = []
    sub_idx = 0
    for s in raw_sentences:
        idx = int(s["i"])
        a_ts = float(s["a"])
        b_ts = float(s["b"])
        grp = grouped_lines.get(idx) if has_tts_groups else None
        if grp:
            def _acoustic_weight(ln_obj: Any, is_last: bool) -> float:
                spk = (ln_obj.spoken_text or ln_obj.display_text or "").strip()
                commas = sum(spk.count(p) for p in ("，", "、", "；", "：", "。"))
                core_chars = max(1, len(spk) - commas)
                # Account for natural Chinese comma breath pauses (~1.8 chars) and clause boundaries
                return float(core_chars) + 1.8 * commas + (0.0 if is_last else 1.8)

            weights = [_acoustic_weight(x, j == len(grp) - 1) for j, x in enumerate(grp)]
            total_weight = sum(weights) or 1.0
            cursor = a_ts
            span = max(0.2, b_ts - a_ts)
            for j, ln in enumerate(grp):
                w = weights[j] / total_weight
                seg_end = b_ts if j == len(grp) - 1 else round(cursor + span * w, 3)
                asset_key, eff_shot = _resolve_asset_and_shot(ln, group_display_by_idx.get(idx, ln.display_text))
                synced_sentences.append(
                    {
                        "i": sub_idx,
                        "text": ln.display_text,
                        "spoken_text": ln.spoken_text or ln.display_text,
                        "a": round(cursor, 3),
                        "b": seg_end,
                        "chapter_id": ln.chapter_id,
                        "claim_id": ln.claim_id or "",
                        "evidence_item_id": ln.evidence_item_id or "",
                        "tts_group": idx,
                        "asset_key": asset_key,
                        "shot_type": eff_shot,
                        "depth_level": ln.depth_level or "L1_timeline",
                        "actor": ln.actor or "",
                        "event_time": ln.event_time or "",
                        "source_name": ln.source_name or (assets[asset_key].source_name if asset_key in assets else ""),
                    }
                )
                cursor = seg_end
                sub_idx += 1
            continue

        ln = lines_by_idx.get(idx)
        q_ctx = (
            group_display_by_idx.get(ln.tts_group, ln.display_text)
            if (ln and ln.tts_group is not None)
            else (ln.display_text if ln else "")
        )
        asset_key, eff_shot = _resolve_asset_and_shot(ln, q_ctx)
        synced_sentences.append(
            {
                "i": sub_idx,
                "text": s["text"],
                "spoken_text": (ln.spoken_text or ln.display_text) if ln else s["text"],
                "a": a_ts,
                "b": b_ts,
                "chapter_id": ln.chapter_id if ln else script.chapters[0].chapter_id,
                "claim_id": ln.claim_id if ln else "",
                "evidence_item_id": (ln.evidence_item_id or "") if ln else "",
                "tts_group": idx,
                "asset_key": asset_key,
                "shot_type": eff_shot,
                "depth_level": (ln.depth_level or "L1_timeline") if ln else "L1_timeline",
                "actor": (ln.actor or "") if ln else "",
                "event_time": (ln.event_time or "") if ln else "",
                "source_name": (ln.source_name or (assets[asset_key].source_name if asset_key in assets else ""))
                if ln
                else "",
            }
        )
        sub_idx += 1

    if not skip_dwell_stabilize:
        synced_sentences = _stabilize_shot_dwell_times(
            synced_sentences,
            min_dwell_sec=4.5,
            available_assets=set(assets.keys()) | set(chapter_title_cards.keys()),
            clean_asset_resolver=_pick_clean_asset_key,
            transparent_cards=transparent_set,
        )

    if host_avatar_path is not None and host_avatar_path.is_file():
        image_map["__host_avatar__"] = _format_manifest_image_ref(
            host_avatar_path,
            embed_base64=embed_base64,
            base_dir=base_dir,
        )

    motion_clips: dict[str, str] = {}
    for key, asset in assets.items():
        mc_raw = getattr(asset, "motion_clip_path", None)
        if mc_raw:
            mc_p = Path(str(mc_raw))
            if mc_p.is_file() and mc_p.stat().st_size > 1024:
                motion_clips[key] = str(mc_p)

    manifest_out: dict[str, Any] = {
        "topic_id": script.topic_id,
        "title": script.title,
        "show_name": prof.show_name,
        "header_subtitle": prof.header_subtitle,
        "badge_title": prof.badge_title,
        "badge_subtitle": prof.badge_subtitle,
        "visual_theme": prof.visual_theme,
        "palette": prof.palette.model_dump(),
        "show_chapter_bar": prof.show_chapter_bar,
        "enable_avatar_audio_ring": getattr(prof, "enable_avatar_audio_ring", True),
        "duration": round(duration, 3),
        "chapters": [ch.model_dump() for ch in script.chapters],
        "sentences": synced_sentences,
        "images": image_map,
        "transparent_cards": sorted(set(transparent_cards)),
    }
    if motion_clips:
        manifest_out["motion_clips"] = motion_clips
    if chapter_title_cards:
        manifest_out["chapter_title_cards"] = chapter_title_cards
    return manifest_out


_AUDIT_DUP_LEAD_RE = re.compile(r"(?:^|(?<=[\n。！？]))([^\n。！？]{8,140}[。！？])\s*\1")
_AUDIT_BYLINE_RE = re.compile(
    r"(?:[\u4e00-\u9fff]{0,8}(?:记者|编辑|责编|责任编辑|实习生|特约记者|通讯员))\s*[｜|：:]\s*[\u4e00-\u9fff·]{2,6}|"
    r"(?:[\u4e00-\u9fff]{0,8}(?:记者|编辑|责编|责任编辑|实习生|特约记者|通讯员|视频来源))[\u4e00-\u9fff·]{2,5}(?:\s*(?:记者|编辑|责编|责任编辑|实习生|特约记者|通讯员|视频来源)[\u4e00-\u9fff·]{2,5})+"
)
_AUDIT_WIRE_PREFIX_RE = re.compile(r"^\s*\d{1,2}:\d{2}\s*【[^】]{4,64}】")
_AUDIT_END_MARKER_RE = re.compile(r"[（(]\s*完\s*[）)]\s*$")
_AUDIT_RAW_MARKDOWN_RE = re.compile(
    r"!\[[^\]]*\]\([^)]*\)|\[\s*\]\([^)]*\)|\[[^\]]+\]\((?:https?://|javascript:)[^)]*\)"
)


def _infer_item_id_from_asset_key(
    asset_key: str,
    known_items: set[str],
    assets: Optional[dict[str, EvidenceCardAsset]] = None,
) -> str:
    ak = (asset_key or "").strip()
    if not ak or ak.startswith("ch_title_"):
        return ""
    if assets and ak in assets:
        return str(getattr(assets[ak], "item_id", "") or "")
    if ak.startswith("vcard_"):
        return ak[len("vcard_") :]
    pfx = ""
    if ak.startswith("photo_"):
        pfx = ak[len("photo_") :].split("_", 1)[0]
    elif ak.startswith("clean_"):
        pfx = ak[len("clean_") :].split("_", 1)[0]
    elif "_" in ak:
        pfx = ak.split("_", 1)[0]
    if pfx:
        for iid in known_items:
            if iid.startswith(pfx):
                return iid
    return pfx


def inspect_news_photo_quality(img_path: Path, *, crop_top_ratio: Optional[float] = None) -> Optional[str]:
    """Lightweight local pixel audit for news_photo assets (detect white/solid logos & tiny bordered tables)."""
    if not img_path or not img_path.is_file():
        return None
    try:
        import numpy as np
        from PIL import Image

        with Image.open(img_path) as im:
            rgb = im.convert("RGB")
            if crop_top_ratio is not None and 0.2 < crop_top_ratio < 1.0:
                rgb = rgb.crop((0, 0, rgb.width, max(16, int(rgb.height * crop_top_ratio))))
            if rgb.width > 480:
                scale = 480.0 / rgb.width
                rgb = rgb.resize((480, max(1, int(rgb.height * scale))), Image.Resampling.BILINEAR)
            arr = np.asarray(rgb, dtype=np.float32)
    except Exception:
        return None

    h, w, _ = arr.shape
    if h < 16 or w < 16:
        return "tiny_or_corrupt_photo"

    lum = 0.299 * arr[:, :, 0] + 0.587 * arr[:, :, 1] + 0.114 * arr[:, :, 2]
    hist, _ = np.histogram(lum, bins=32, range=(0, 256))
    probs = hist[hist > 0].astype(np.float64) / float(lum.size)
    entropy = float(-np.sum(probs * np.log2(probs)))

    near_white_ratio = float(np.mean((arr[:, :, 0] >= 242) & (arr[:, :, 1] >= 242) & (arr[:, :, 2] >= 242)))
    quant = (arr // 16).astype(np.int32)
    flat_bins = quant[:, :, 0] * 256 + quant[:, :, 1] * 16 + quant[:, :, 2]
    _, counts = np.unique(flat_bins, return_counts=True)
    dominant_ratio = float(counts.max()) / float(flat_bins.size)

    if near_white_ratio >= 0.72 and entropy < 3.0:
        return f"white_bg_logo_placeholder (white={near_white_ratio:.2f}, entropy={entropy:.2f})"
    if dominant_ratio >= 0.78 and entropy < 2.6:
        return f"solid_banner_placeholder (dominant={dominant_ratio:.2f}, entropy={entropy:.2f})"

    pad_y, pad_x = max(2, int(h * 0.14)), max(2, int(w * 0.14))
    border_mask = np.zeros((h, w), dtype=bool)
    border_mask[:pad_y, :] = True
    border_mask[-pad_y:, :] = True
    border_mask[:, :pad_x] = True
    border_mask[:, -pad_x:] = True
    border_rgb = arr[border_mask]
    border_median = np.median(border_rgb, axis=0)
    border_dist = np.max(np.abs(border_rgb - border_median), axis=1)
    border_uniform = float(np.mean(border_dist <= 18.0))
    if border_uniform >= 0.90:
        all_dist = np.max(np.abs(arr - border_median), axis=2)
        non_bg = all_dist > 22.0
        ys, xs = np.where(non_bg)
        if ys.size == 0:
            return "blank_uniform_photo"
        bbox_area = float((ys.max() - ys.min() + 1) * (xs.max() - xs.min() + 1))
        content_ratio = bbox_area / float(h * w)
        if content_ratio < 0.38:
            return f"tiny_bordered_graphic (border_uniform={border_uniform:.2f}, content_box={content_ratio:.2f})"

    return None


def inspect_visual_card_blank_body(
    img_source: Any,
    *,
    min_non_bg_ratio: float = 0.012,
    y_range: tuple[float, float] = (0.24, 0.78),
    x_range: tuple[float, float] = (0.10, 0.90),
) -> Optional[str]:
    """Deterministic blank-body pixel audit for rendered `vcard_*` data card PNGs.

    Inspects the central body ROI (default y=24%..78%, x=10%..90%, excluding header & footer).
    Returns a diagnostic reason string when the body region is nearly uniform/blank; else None.
    """
    try:
        import numpy as np
        from PIL import Image

        if isinstance(img_source, (bytes, bytearray)):
            raw_im = Image.open(io.BytesIO(img_source))
        else:
            p = Path(img_source)
            if not p.is_file():
                return None
            raw_im = Image.open(p)

        with raw_im as im:
            if im.mode in ("RGBA", "LA") or ("transparency" in im.info):
                rgba = im.convert("RGBA")
                bg = Image.new("RGBA", rgba.size, (255, 255, 255, 255))
                rgb = Image.alpha_composite(bg, rgba).convert("RGB")
            else:
                rgb = im.convert("RGB")
            arr = np.asarray(rgb, dtype=np.float32)
    except Exception:
        return None

    h, w, _ = arr.shape
    if h < 32 or w < 32:
        return "tiny_or_corrupt_data_card"

    y0 = max(0, min(h - 1, int(round(h * y_range[0]))))
    y1 = max(y0 + 1, min(h, int(round(h * y_range[1]))))
    x0 = max(0, min(w - 1, int(round(w * x_range[0]))))
    x1 = max(x0 + 1, min(w, int(round(w * x_range[1]))))
    roi = arr[y0:y1, x0:x1]
    if roi.size == 0:
        return None

    bg_rgb = np.median(roi, axis=(0, 1))
    dist = np.max(np.abs(roi - bg_rgb), axis=2)
    non_bg_ratio = float(np.mean(dist > 18.0))
    if non_bg_ratio < float(min_non_bg_ratio):
        return f"blank_data_card_body (non_bg_ratio={non_bg_ratio:.4f} < {min_non_bg_ratio:.4f})"
    return None


def _load_manifest_image_source(
    key: str,
    *,
    assets: Optional[dict[str, EvidenceCardAsset]] = None,
    manifest: Optional[dict[str, Any]] = None,
) -> Optional[Any]:
    """Resolve a rendered asset PNG as a Path or raw bytes for pixel-level audits."""
    if assets and key in assets:
        p = Path(str(getattr(assets[key], "image_path", "") or ""))
        if p.is_file():
            return p
    images_map = (manifest or {}).get("images")
    if isinstance(images_map, dict):
        val = images_map.get(key)
        if isinstance(val, str) and val:
            if val.startswith("data:image/") and ";base64," in val:
                try:
                    return base64.b64decode(val.split(";base64,", 1)[1])
                except Exception:
                    return None
            if val.startswith("file://"):
                from urllib.parse import urlparse
                from urllib.request import url2pathname

                parsed = urlparse(val)
                raw_path = url2pathname(parsed.path)
                if parsed.netloc and parsed.netloc not in ("", "localhost"):
                    raw_path = f"//{parsed.netloc}{raw_path}"
                p = Path(raw_path)
                if p.is_file():
                    return p
            else:
                p = Path(val)
                if p.is_file():
                    return p
    return None


def audit_rendered_manifest(
    manifest: dict[str, Any],
    script: Optional[VideoScript] = None,
    assets: Optional[dict[str, EvidenceCardAsset]] = None,
    *,
    card_texts: Optional[dict[str, str]] = None,
    card_dom_audits: Optional[dict[str, dict[str, Any]]] = None,
    briefs: Optional[list[Any]] = None,
    raise_on_critical: bool = False,
) -> dict[str, Any]:
    """Deterministic post-build audit for cross-chapter leakage, stuck clean cards, dirty text, and card DOM health."""
    sentences = manifest.get("sentences") or []
    allowed_by_ch: dict[str, set[str]] = {}
    if script is not None and getattr(script, "lines", None):
        for ln in script.lines:
            cid = getattr(ln, "chapter_id", "") or ""
            if not cid:
                continue
            allowed = allowed_by_ch.setdefault(cid, set())
            if getattr(ln, "evidence_item_id", None):
                allowed.add(str(ln.evidence_item_id))
            if getattr(ln, "visual_card_id", None):
                allowed.add(str(ln.visual_card_id))
    for s in sentences:
        cid = str(s.get("chapter_id") or "")
        eid = str(s.get("evidence_item_id") or "").strip()
        if cid and eid:
            allowed_by_ch.setdefault(cid, set()).add(eid)

    all_known_items: set[str] = set()
    for sset in allowed_by_ch.values():
        all_known_items.update(sset)

    # 1. Zero cross-chapter leakage check
    cross_chapter_violations: list[dict[str, Any]] = []
    for idx, s in enumerate(sentences):
        if str(s.get("shot_type") or "") == "host_center":
            continue
        ch_id = str(s.get("chapter_id") or "")
        ak = str(s.get("asset_key") or "")
        if not ch_id or not ak:
            continue
        resolved_iid = _infer_item_id_from_asset_key(ak, all_known_items, assets)
        if not resolved_iid:
            continue
        allowed = allowed_by_ch.get(ch_id, set())
        if not allowed:
            continue
        in_allowed = (
            resolved_iid in allowed
            or any(x.startswith(resolved_iid) or resolved_iid.startswith(x) for x in allowed)
        )
        # Only flag as cross-chapter if it belongs to some known item in the episode outside this chapter
        known_anywhere = (
            resolved_iid in all_known_items
            or any(x.startswith(resolved_iid) or resolved_iid.startswith(x) for x in all_known_items)
        )
        if known_anywhere and not in_allowed:
            cross_chapter_violations.append(
                {
                    "sentence_idx": idx,
                    "chapter_id": ch_id,
                    "tts_group": s.get("tts_group"),
                    "asset_key": ak,
                    "asset_item_id": resolved_iid,
                    "allowed_items": sorted(allowed),
                }
            )

    # 2. Stuck clean-card rate check (>=3 consecutive distinct tts_groups OR >18.0s continuous hold in full episodes)
    stuck_card_warnings: list[dict[str, Any]] = []
    ch_runs: dict[str, list[tuple[Optional[Any], str, str, float, float]]] = {}
    for s in sentences:
        ch_id = str(s.get("chapter_id") or "")
        ak = str(s.get("asset_key") or "")
        st = str(s.get("shot_type") or "")
        grp = s.get("tts_group")
        a_s = float(s.get("a") or 0.0)
        b_s = float(s.get("b") or a_s)
        runs = ch_runs.setdefault(ch_id, [])
        if not runs or runs[-1][:3] != (grp, ak, st):
            runs.append((grp, ak, st, a_s, b_s))
        else:
            prev_grp, prev_ak, prev_st, prev_a, prev_b = runs[-1]
            runs[-1] = (prev_grp, prev_ak, prev_st, min(prev_a, a_s), max(prev_b, b_s))

    for ch_id, runs in ch_runs.items():
        i = 0
        while i < len(runs):
            grp, ak, st, run_a, run_b = runs[i]
            if not ak.startswith("clean_") or st in ("host_center", "news_photo"):
                i += 1
                continue
            groups_seen: list[Any] = [grp]
            span_a, span_b = run_a, run_b
            j = i + 1
            while j < len(runs) and runs[j][1] == ak and runs[j][2] not in ("host_center", "news_photo"):
                if runs[j][0] not in groups_seen:
                    groups_seen.append(runs[j][0])
                span_a = min(span_a, runs[j][3])
                span_b = max(span_b, runs[j][4])
                j += 1
            hold_sec = max(0.0, span_b - span_a)
            if len(groups_seen) >= 3 or (len(sentences) >= 4 and hold_sec > 18.0):
                stuck_card_warnings.append(
                    {
                        "chapter_id": ch_id,
                        "asset_key": ak,
                        "consecutive_groups": len(groups_seen),
                        "duration_sec": round(hold_sec, 2),
                        "tts_groups": groups_seen,
                    }
                )
            i = j

    # 3. Dirty text scan (duplicate lead sentences or reporter/editor bylines)
    texts_to_scan: dict[str, str] = {}
    if manifest.get("card_texts") and isinstance(manifest["card_texts"], dict):
        for k, txt in manifest["card_texts"].items():
            if txt:
                texts_to_scan[k] = str(txt)
    if assets:
        for k, a in assets.items():
            txt = (getattr(a, "rendered_text", "") or getattr(a, "quote", "") or "").strip()
            if txt:
                texts_to_scan[k] = txt
    if card_texts:
        for k, txt in card_texts.items():
            if txt:
                texts_to_scan[k] = txt

    dirty_text_warnings: list[dict[str, Any]] = []
    for k, txt in texts_to_scan.items():
        if _AUDIT_DUP_LEAD_RE.search(txt):
            dirty_text_warnings.append({"asset_key": k, "reason": "duplicate_lead_sentence", "snippet": txt[:80]})
        if _AUDIT_BYLINE_RE.search(txt):
            dirty_text_warnings.append({"asset_key": k, "reason": "editorial_byline_leak", "snippet": txt[:80]})
        if _AUDIT_WIRE_PREFIX_RE.search(txt):
            dirty_text_warnings.append({"asset_key": k, "reason": "wire_timestamp_prefix", "snippet": txt[:80]})
        if _AUDIT_END_MARKER_RE.search(txt.rstrip()):
            dirty_text_warnings.append({"asset_key": k, "reason": "trailing_end_marker", "snippet": txt[-40:]})
        if _AUDIT_RAW_MARKDOWN_RE.search(txt):
            dirty_text_warnings.append({"asset_key": k, "reason": "raw_markdown_leak", "snippet": txt[:100]})
        if _is_timestamp_only_boilerplate(txt):
            dirty_text_warnings.append({"asset_key": k, "reason": "timestamp_only_card", "snippet": txt[:80]})
        if _is_flattened_table_wall(txt):
            dirty_text_warnings.append({"asset_key": k, "reason": "flattened_table_wall", "snippet": txt[:100]})

    seen_bare_domain_keys: set[str] = set()
    for s in sentences:
        if str(s.get("shot_type") or "") == "host_center":
            continue
        src_name = str(s.get("source_name") or "").strip()
        ak = str(s.get("asset_key") or "")
        if _is_bare_domain_name(src_name) and ak not in seen_bare_domain_keys:
            seen_bare_domain_keys.add(ak)
            dirty_text_warnings.append({"asset_key": ak, "reason": "bare_domain_masthead", "snippet": src_name})
    if assets:
        for k, a in assets.items():
            a_src = str(getattr(a, "source_name", "") or "").strip()
            if _is_bare_domain_name(a_src) and k not in seen_bare_domain_keys:
                seen_bare_domain_keys.add(k)
                dirty_text_warnings.append({"asset_key": k, "reason": "bare_domain_masthead", "snippet": a_src})

    # 4. DOM layout audit aggregation (overflow, missing highlight, orphan last line, empty card)
    merged_dom_audits: dict[str, dict[str, Any]] = {}
    if manifest.get("card_dom_audits") and isinstance(manifest["card_dom_audits"], dict):
        for k, v in manifest["card_dom_audits"].items():
            if isinstance(v, dict) and v:
                merged_dom_audits[k] = v
    if assets:
        for k, a in assets.items():
            da = getattr(a, "dom_audit", None)
            if isinstance(da, dict) and da:
                merged_dom_audits[k] = da
    if card_dom_audits:
        for k, v in card_dom_audits.items():
            if isinstance(v, dict) and v:
                merged_dom_audits[k] = v

    overflow_warnings: list[dict[str, Any]] = []
    missing_highlight_warnings: list[dict[str, Any]] = []
    orphan_line_warnings: list[dict[str, Any]] = []
    empty_card_warnings: list[dict[str, Any]] = []
    invalid_chart_warnings: list[dict[str, Any]] = []
    bad_photo_warnings: list[dict[str, Any]] = []
    for k, da in merged_dom_audits.items():
        if da.get("overflow"):
            overflow_warnings.append({"asset_key": k, "final_font_size": da.get("final_font_size", 0)})
        if da.get("missing_highlight"):
            missing_highlight_warnings.append({"asset_key": k})
        if da.get("orphan_last_line"):
            orphan_line_warnings.append({"asset_key": k, "final_font_size": da.get("final_font_size", 0)})
        if da.get("empty_card"):
            empty_card_warnings.append({"asset_key": k})
        if da.get("invalid_chart"):
            invalid_chart_warnings.append({"asset_key": k, "reason": str(da.get("invalid_chart"))})

    if briefs:
        from citeline.produce.data_cards import validate_visual_card_spec

        for b in briefs:
            for vc in getattr(b, "visual_cards", None) or []:
                errs = validate_visual_card_spec(vc)
                if errs:
                    invalid_chart_warnings.append(
                        {"asset_key": f"vcard_{vc.card_id}", "card_id": vc.card_id, "errors": errs}
                    )

    if assets:
        for k, a in assets.items():
            if not str(k).startswith("photo_"):
                continue
            img_p = Path(str(getattr(a, "image_path", "") or ""))
            clean_p = img_p.with_name(f"{img_p.stem}_clean.png") if img_p.name else Path()
            if clean_p.is_file():
                reason = inspect_news_photo_quality(clean_p)
            else:
                # Crop top 68% so dark bottom headline overlay cannot mask a white-bg logo
                reason = inspect_news_photo_quality(img_p, crop_top_ratio=0.68)
            if reason:
                bad_photo_warnings.append({"asset_key": k, "image_path": str(img_p), "reason": reason})

    # Pixel-level blank-body check for rendered vcard_* data cards (blocks passed=False via empty_card_warnings)
    vcard_keys: list[str] = []
    if assets:
        for k in assets:
            if str(k).startswith("vcard_") and k not in vcard_keys:
                vcard_keys.append(str(k))
    manifest_images = manifest.get("images")
    if isinstance(manifest_images, dict):
        for k in manifest_images:
            if str(k).startswith("vcard_") and k not in vcard_keys:
                vcard_keys.append(str(k))
    already_empty_keys = {str(w.get("asset_key") or "") for w in empty_card_warnings}
    for k in vcard_keys:
        if k in already_empty_keys:
            continue
        img_src = _load_manifest_image_source(k, assets=assets, manifest=manifest)
        if img_src is None:
            continue
        blank_reason = inspect_visual_card_blank_body(img_src)
        if blank_reason:
            empty_card_warnings.append(
                {
                    "asset_key": k,
                    "reason": blank_reason,
                    "source": "pixel_body_audit",
                }
            )
            already_empty_keys.add(k)

    # 5. Premature intra-group card switch check (A-class):
    # First sentence in a multi-sentence `clean_*` group barely overlaps card text
    # while a later sentence in the same group strongly matches it.
    def _bigram_overlap_ratio(query: str, doc: str) -> float:
        q_clean = re.sub(r"[\s，。；：、！？“”‘’\"'《》【】()（）\-—–·,.!?;:\[\]]+", "", query or "")
        d_clean = re.sub(r"[\s，。；：、！？“”‘’\"'《》【】()（）\-—–·,.!?;:\[\]]+", "", doc or "")
        if len(q_clean) < 2 or len(d_clean) < 2:
            return 0.0
        q_bg = {q_clean[i : i + 2] for i in range(len(q_clean) - 1)}
        if not q_bg:
            return 0.0
        d_bg = {d_clean[i : i + 2] for i in range(len(d_clean) - 1)}
        return len(q_bg & d_bg) / len(q_bg)

    early_card_switch_warnings: list[dict[str, Any]] = []
    grouped_sents: dict[Any, list[dict[str, Any]]] = {}
    for s in sentences:
        grp_id = s.get("tts_group")
        if grp_id is None:
            continue
        grouped_sents.setdefault(grp_id, []).append(s)

    for grp_id, grp in grouped_sents.items():
        if len(grp) < 2:
            continue
        st0 = str(grp[0].get("shot_type") or "")
        ak0 = str(grp[0].get("asset_key") or "")
        if st0 != "context_clean" or not ak0.startswith("clean_"):
            continue
        if not all(str(x.get("asset_key") or "") == ak0 for x in grp):
            continue
        card_doc = str(texts_to_scan.get(ak0) or "").strip()
        if len(card_doc) < 40:
            continue
        first_txt = str(grp[0].get("text") or "").strip()
        first_core = re.sub(r"[\s，。；：、！？“”‘’\"'《》【】()（）\-—–·,.!?;:\[\]]+", "", first_txt)
        if len(first_core) < 8:
            continue
        first_ov = _bigram_overlap_ratio(first_txt, card_doc)
        later_ov = max(_bigram_overlap_ratio(str(x.get("text") or ""), card_doc) for x in grp[1:])
        if first_ov < 0.08 and later_ov >= 0.25:
            early_card_switch_warnings.append(
                {
                    "tts_group": grp_id,
                    "chapter_id": str(grp[0].get("chapter_id") or ""),
                    "asset_key": ak0,
                    "first_sentence": first_txt,
                    "first_overlap": round(first_ov, 3),
                    "later_overlap": round(later_ov, 3),
                }
            )

    passed = (
        len(cross_chapter_violations) == 0
        and len(stuck_card_warnings) == 0
        and len(dirty_text_warnings) == 0
        and len(overflow_warnings) == 0
        and len(missing_highlight_warnings) == 0
        and len(empty_card_warnings) == 0
        and len(invalid_chart_warnings) == 0
        and len(bad_photo_warnings) == 0
        and len(early_card_switch_warnings) == 0
    )
    report: dict[str, Any] = {
        "passed": passed,
        "critical_passed": len(cross_chapter_violations) == 0 and len(invalid_chart_warnings) == 0,
        "cross_chapter_violations": cross_chapter_violations,
        "stuck_card_warnings": stuck_card_warnings,
        "dirty_text_warnings": dirty_text_warnings,
        "overflow_warnings": overflow_warnings,
        "missing_highlight_warnings": missing_highlight_warnings,
        "orphan_line_warnings": orphan_line_warnings,
        "empty_card_warnings": empty_card_warnings,
        "invalid_chart_warnings": invalid_chart_warnings,
        "bad_photo_warnings": bad_photo_warnings,
        "early_card_switch_warnings": early_card_switch_warnings,
    }
    if raise_on_critical and cross_chapter_violations:
        raise ValueError(
            f"视觉防呆门禁拦截到 {len(cross_chapter_violations)} 处跨章节串卡: {cross_chapter_violations[:3]}"
        )
    return report


def build_player_html(
    manifest: dict[str, Any],
    *,
    width: int = 1920,
    height: int = 1080,
    base_dir: Optional[Path] = None,
    inline_images: bool = True,
) -> str:
    """Generate standalone HTML5 Canvas player exposing deterministic `window.renderAt(t)`.

    When ``inline_images=True`` (default), relative/file image paths in ``manifest["images"]``
    are Base64-inlined on demand so the exported single-file ``player.html`` is self-contained
    while keeping ``manifest.json`` lightweight on disk.
    """
    html_manifest = _inline_manifest_images(manifest, base_dir=base_dir) if inline_images else manifest
    manifest_json = json.dumps(html_manifest, ensure_ascii=False)
    return f"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8" />
<title>{manifest.get("title", "Citeline Video")}</title>
<style>
  html, body {{
    margin: 0;
    padding: 0;
    width: {width}px;
    height: {height}px;
    overflow: hidden;
    background: #e8dfd3;
  }}
  canvas {{
    display: block;
    width: {width}px;
    height: {height}px;
  }}
</style>
</head>
<body>
<canvas id="stage" width="{width}" height="{height}"></canvas>
<script>
const MANIFEST = {manifest_json};
const W = {width};
const H = {height};
const canvas = document.getElementById("stage");
const ctx = canvas.getContext("2d");

const imgCache = {{}};
const TRANSPARENT_CARDS = new Set(MANIFEST.transparent_cards || []);
const imgKeys = Object.keys(MANIFEST.images || {{}});
let loadedCount = 0;
window.__IMAGES_READY__ = imgKeys.length === 0;

for (const k of imgKeys) {{
  const im = new Image();
  im.onload = im.onerror = () => {{
    loadedCount += 1;
    if (loadedCount >= imgKeys.length) {{
      window.__IMAGES_READY__ = true;
    }}
  }};
  im.src = MANIFEST.images[k];
  imgCache[k] = im;
}}

function roundRectPath(x, y, w, h, r) {{
  ctx.beginPath();
  ctx.moveTo(x + r, y);
  ctx.arcTo(x + w, y, x + w, y + h, r);
  ctx.arcTo(x + w, y + h, x, y + h, r);
  ctx.arcTo(x, y + h, x, y, r);
  ctx.arcTo(x, y, x + w, y, r);
  ctx.closePath();
}}

function getSentenceAt(t) {{
  const arr = MANIFEST.sentences || [];
  if (!arr.length) return null;
  let active = arr[0];
  for (let i = 0; i < arr.length; i++) {{
    if (t >= arr[i].a) {{
      active = arr[i];
    }} else {{
      break;
    }}
  }}
  return active;
}}

function _plainSubLen(s) {{
  return (s || "").replace(/[，。；：、！？“”‘’"'《》（）()「」『』\\s]/g, "").length;
}}

function _splitSubtitleSegments(text, maxPlain = 24, maxChunks = 3) {{
  const s = (text || "").trim();
  if (_plainSubLen(s) <= maxPlain || maxChunks <= 1) {{
    return [s];
  }}
  const OPEN_Q = new Set(["“", "「", "『", "《", "‘", "（", "("]);
  const CLOSE_Q = new Set(["”", "」", "』", "》", "’", "）", ")"]);
  const STRONG_P = new Set(["，", "；", "：", "。", "！", "？"]);
  const MED_P = new Set(["、", " "]);
  const trackAsciiDq = ((s.match(/"/g) || []).length % 2 === 0);

  const mid = s.length / 2;
  let depth = 0;
  let inAsciiDq = false;
  let bestTier1 = -1, bestDist1 = 1e9;
  let bestTier2 = -1, bestDist2 = 1e9;
  let bestQuoteOpen = -1, bestDistQ = 1e9;

  for (let i = 0; i < s.length; i++) {{
    const ch = s[i];
    if (OPEN_Q.has(ch)) {{
      if (depth === 0 && !inAsciiDq && i >= 4 && i <= s.length - 4) {{
        const lLen = _plainSubLen(s.slice(0, i));
        const rLen = _plainSubLen(s.slice(i));
        if (lLen >= 4 && rLen >= 4) {{
          const d = Math.abs(i - mid);
          if (d < bestDistQ) {{
            bestDistQ = d;
            bestQuoteOpen = i;
          }}
        }}
      }}
      depth += 1;
      continue;
    }}
    if (CLOSE_Q.has(ch)) {{
      depth = Math.max(0, depth - 1);
      continue;
    }}
    if (trackAsciiDq && ch === '"') {{
      inAsciiDq = !inAsciiDq;
      continue;
    }}
    if (depth > 0 || inAsciiDq) continue;
    if (i < 4 || i > s.length - 5) continue;
    const lLen = _plainSubLen(s.slice(0, i + 1));
    const rLen = _plainSubLen(s.slice(i + 1));
    if (lLen < 4 || rLen < 4) continue;
    const d = Math.abs(i - mid);
    if (STRONG_P.has(ch)) {{
      if (d < bestDist1) {{
        bestDist1 = d;
        bestTier1 = i;
      }}
    }} else if (MED_P.has(ch)) {{
      if (d < bestDist2) {{
        bestDist2 = d;
        bestTier2 = i;
      }}
    }}
  }}

  let left = "", right = "";
  if (bestTier1 >= 0) {{
    left = s.slice(0, bestTier1 + 1).trim();
    right = s.slice(bestTier1 + 1).trim();
  }} else if (bestTier2 >= 0) {{
    left = s.slice(0, bestTier2 + 1).trim();
    right = s.slice(bestTier2 + 1).trim();
  }} else if (bestQuoteOpen >= 0) {{
    left = s.slice(0, bestQuoteOpen).trim();
    right = s.slice(bestQuoteOpen).trim();
  }} else {{
    return [s];
  }}
  if (!left || !right) return [s];

  const out = [];
  if (maxChunks > 2 && _plainSubLen(left) > maxPlain) {{
    out.push(..._splitSubtitleSegments(left, maxPlain, maxChunks - 1));
  }} else {{
    out.push(left);
  }}
  const rem = Math.max(1, maxChunks - out.length);
  if (rem > 1 && _plainSubLen(right) > maxPlain) {{
    out.push(..._splitSubtitleSegments(right, maxPlain, rem));
  }} else {{
    out.push(right);
  }}
  return out;
}}

function splitLongSubtitleCue(text, a, b, t) {{
  const s = (text || "").trim();
  if (_plainSubLen(s) <= 24 || b <= a + 1.2) {{
    return s;
  }}
  const parts = _splitSubtitleSegments(s, 24, 3);
  if (parts.length <= 1) return s;
  const totalLen = parts.reduce((acc, p) => acc + Math.max(1, p.length), 0);
  let cursor = a;
  for (let i = 0; i < parts.length; i++) {{
    const segEnd = (i === parts.length - 1) ? b : cursor + (b - a) * (Math.max(1, parts[i].length) / totalLen);
    if (t < segEnd || i === parts.length - 1) {{
      return parts[i];
    }}
    cursor = segEnd;
  }}
  return parts[parts.length - 1];
}}

function getDisplaySubtitle(t) {{
  const arr = MANIFEST.sentences || [];
  for (let i = 0; i < arr.length; i++) {{
    if (t >= arr[i].a && t <= arr[i].b) {{
      return splitLongSubtitleCue(arr[i].text, arr[i].a, arr[i].b, t);
    }}
  }}
  // Anti-flicker micro-gap bridge (< 0.18s between consecutive clauses) without overwriting next onset
  for (let i = 0; i < arr.length - 1; i++) {{
    const gap = arr[i + 1].a - arr[i].b;
    if (gap > 0 && gap <= 0.18 && t > arr[i].b && t < arr[i + 1].a) {{
      return splitLongSubtitleCue(arr[i].text, arr[i].a, arr[i].b, arr[i].b);
    }}
  }}
  return "";
}}

function isNightTheme() {{
  return MANIFEST.visual_theme === "deep_dive_night";
}}

function getPalette() {{
  const p = MANIFEST.palette || {{}};
  return {{
    paperBg: p.paper_bg || "#e8dfd3",
    paperGrid: p.paper_grid || "#dcd1c1",
    accentColor: p.accent_color || "#e68a3e",
    accentGlowRgb: p.accent_glow_rgb || "235, 140, 58",
    titleStrokeRgba: p.title_stroke_rgba || "rgba(180, 105, 40, 0.58)",
    chapterActiveBg: p.chapter_active_bg || "#7c1d24",
  }};
}}

function drawPaperBackground() {{
  if (isNightTheme()) {{
    const bg = ctx.createLinearGradient(0, 0, 0, H);
    bg.addColorStop(0, "#081326");
    bg.addColorStop(0.55, "#0d1d3a");
    bg.addColorStop(1, "#0a1730");
    ctx.fillStyle = bg;
    ctx.fillRect(0, 0, W, H);

    // Subtle deterministic starfield + midnight grid
    ctx.strokeStyle = "rgba(120, 165, 225, 0.06)";
    ctx.lineWidth = 1;
    ctx.beginPath();
    for (let x = 0; x <= W; x += 64) {{
      ctx.moveTo(x + 0.5, 0);
      ctx.lineTo(x + 0.5, H);
    }}
    for (let y = 0; y <= H; y += 64) {{
      ctx.moveTo(0, y + 0.5);
      ctx.lineTo(W, y + 0.5);
    }}
    ctx.stroke();

    let seed = 1337;
    for (let i = 0; i < 95; i++) {{
      seed = (seed * 1664525 + 1013904223) >>> 0;
      const sx = (seed % W);
      seed = (seed * 1664525 + 1013904223) >>> 0;
      const sy = (seed % H);
      const sr = (i % 5 === 0) ? 1.8 : 1.1;
      const alpha = 0.16 + ((i % 7) * 0.05);
      ctx.fillStyle = `rgba(219, 234, 254, ${{alpha.toFixed(2)}})`;
      ctx.beginPath();
      ctx.arc(sx, sy, sr, 0, Math.PI * 2);
      ctx.fill();
    }}
    return;
  }}

  const pal = getPalette();
  ctx.fillStyle = pal.paperBg;
  ctx.fillRect(0, 0, W, H);
  ctx.strokeStyle = pal.paperGrid;
  ctx.lineWidth = 1;
  const step = 48;
  ctx.beginPath();
  for (let x = 0; x <= W; x += step) {{
    ctx.moveTo(x + 0.5, 0);
    ctx.lineTo(x + 0.5, H);
  }}
  for (let y = 0; y <= H; y += step) {{
    ctx.moveTo(0, y + 0.5);
    ctx.lineTo(W, y + 0.5);
  }}
  ctx.stroke();
}}

function drawTopHeader(active) {{
  // Minimalist Mobile-First layout: keep top margin clean negative space (show name floats above avatar)
}}

function drawEvidenceCard(active, t) {{
  const night = isNightTheme();
  const cardX = night ? 130 : 96;
  const cardY = night ? 68 : 148;
  const cardW = night ? 1660 : 1320;
  const cardH = night ? 796 : 660;
  const key = active ? active.asset_key : "";
  const im = imgCache[key];
  const isTransparent = !!(key && TRANSPARENT_CARDS.has(key) && im && im.complete && im.naturalWidth > 0);

  if (isTransparent) {{
    const pad = 4;
    const innerW = cardW - pad * 2;
    const innerH = cardH - pad * 2;
    const scale = Math.min(innerW / im.naturalWidth, innerH / im.naturalHeight);
    const dw = im.naturalWidth * scale;
    const dh = im.naturalHeight * scale;
    const dx = cardX + (cardW - dw) / 2;
    const dy = cardY + (cardH - dh) / 2;
    ctx.drawImage(im, dx, dy, dw, dh);
    return;
  }}

  ctx.save();
  ctx.shadowColor = night ? "rgba(0, 0, 0, 0.45)" : "rgba(35, 28, 20, 0.14)";
  ctx.shadowBlur = night ? 34 : 26;
  ctx.shadowOffsetY = 8;
  ctx.fillStyle = "#ffffff";
  roundRectPath(cardX, cardY, cardW, cardH, night ? 10 : 6);
  ctx.fill();
  ctx.restore();

  ctx.save();
  roundRectPath(cardX, cardY, cardW, cardH, night ? 10 : 6);
  ctx.clip();

  if (im && im.complete && im.naturalWidth > 0) {{
    const pad = 4;
    const innerW = cardW - pad * 2;
    const innerH = cardH - pad * 2;
    const scale = Math.min(innerW / im.naturalWidth, innerH / im.naturalHeight);
    const dw = im.naturalWidth * scale;
    const dh = im.naturalHeight * scale;
    const dx = cardX + (cardW - dw) / 2;
    const dy = cardY + (cardH - dh) / 2;
    ctx.drawImage(im, dx, dy, dw, dh);
  }} else {{
    ctx.fillStyle = "#faf8f4";
    ctx.fillRect(cardX, cardY, cardW, cardH);
  }}
  ctx.restore();
}}

function drawRightPanel(active, centered = false) {{
  const night = isNightTheme();
  const pal = getPalette();
  // Compact bottom-right emblem in deep_dive_night mode so charts/tables get full width
  const cx = centered ? (W / 2) : (night ? 1824 : 1670);
  const cy = centered ? 468 : (night ? 972 : 492);
  const r = centered ? 168 : (night ? 52 : 122);
  const glowR = centered ? 340 : (night ? 96 : 240);
  const grad = ctx.createRadialGradient(cx, cy, centered ? 60 : (night ? 14 : 36), cx, cy, glowR);
  if (night) {{
    grad.addColorStop(0, "rgba(56, 189, 248, 0.36)");
    grad.addColorStop(0.6, "rgba(56, 189, 248, 0.12)");
    grad.addColorStop(1, "rgba(56, 189, 248, 0.0)");
  }} else {{
    grad.addColorStop(0, `rgba(${{pal.accentGlowRgb}}, 0.44)`);
    grad.addColorStop(0.58, `rgba(${{pal.accentGlowRgb}}, 0.16)`);
    grad.addColorStop(1, `rgba(${{pal.accentGlowRgb}}, 0.0)`);
  }}
  ctx.fillStyle = grad;
  ctx.fillRect(cx - glowR, cy - glowR, glowR * 2, glowR * 2);

  // Subtle floating show title directly above circular avatar
  const showName = MANIFEST.show_name || MANIFEST.badge_title || "引线简报";
  if (centered || !night) {{
    ctx.save();
    ctx.font = (centered ? 'bold 38px ' : 'bold 28px ') + '"Microsoft YaHei", "PingFang SC", "Noto Sans CJK SC", sans-serif';
    ctx.textAlign = "center";
    ctx.textBaseline = "middle";
    ctx.lineJoin = "round";
    ctx.lineWidth = centered ? 5 : 4;
    ctx.strokeStyle = night ? "rgba(15, 23, 42, 0.85)" : pal.titleStrokeRgba;
    ctx.strokeText(showName, cx, cy - r - (centered ? 52 : 44));
    ctx.fillStyle = "#fffdf8";
    ctx.fillText(showName, cx, cy - r - (centered ? 52 : 44));
    ctx.restore();
  }}

  // Circular emblem (optional host avatar or minimalist text emblem)
  const avatarIm = imgCache["__host_avatar__"];
  ctx.save();
  ctx.shadowColor = night ? "rgba(14, 165, 233, 0.30)" : `rgba(${{pal.accentGlowRgb}}, 0.28)`;
  ctx.shadowBlur = 22;
  ctx.fillStyle = "#fffaf3";
  ctx.beginPath();
  ctx.arc(cx, cy, r, 0, Math.PI * 2);
  ctx.fill();
  ctx.restore();

  if (avatarIm && avatarIm.complete && avatarIm.naturalWidth > 0) {{
    ctx.save();
    ctx.beginPath();
    ctx.arc(cx, cy, r - 2, 0, Math.PI * 2);
    ctx.clip();
    if (!centered) {{
      // Mirror horizontally on the right-hand slot so the host faces the news card on the left
      ctx.translate(cx, 0);
      ctx.scale(-1, 1);
      ctx.translate(-cx, 0);
    }}
    const d = (r - 2) * 2;
    if (avatarIm.naturalHeight > avatarIm.naturalWidth * 1.15) {{
      // Vertical portrait/bust artwork: frame head & shoulders centered instead of body midpoint
      const s = (d / avatarIm.naturalWidth) * 0.88;
      const aw = avatarIm.naturalWidth * s;
      const ah = avatarIm.naturalHeight * s;
      ctx.drawImage(avatarIm, cx - aw * 0.50, cy - r + r * 0.14, aw, ah);
    }} else {{
      const s = Math.max(d / avatarIm.naturalWidth, d / avatarIm.naturalHeight);
      const aw = avatarIm.naturalWidth * s;
      const ah = avatarIm.naturalHeight * s;
      ctx.drawImage(avatarIm, cx - aw / 2, cy - ah / 2, aw, ah);
    }}
    ctx.restore();
  }} else {{
    ctx.fillStyle = "#181a1f";
    ctx.font = (night && !centered ? 'bold 20px ' : 'bold 34px ') + '"Microsoft YaHei", "PingFang SC", sans-serif';
    ctx.textAlign = "center";
    ctx.textBaseline = "middle";
    ctx.fillText(showName, cx, night && !centered ? cy : cy - 10);
    if (!night || centered) {{
      ctx.fillStyle = night ? "#0284c7" : pal.accentColor;
      ctx.font = 'bold 18px Consolas, monospace';
      ctx.fillText(MANIFEST.badge_subtitle || "CITELINE", cx, cy + 26);
    }}
  }}

  ctx.save();
  ctx.beginPath();
  ctx.arc(cx, cy, r, 0, Math.PI * 2);
  ctx.lineWidth = night && !centered ? 3 : 4;
  ctx.strokeStyle = night ? "#38bdf8" : pal.accentColor;
  ctx.stroke();
  ctx.restore();
}}

function formatBroadcastSubtitle(text) {{
  let s = (text || "").trim();
  if (!s) return "";
  // Strip dangling comma/pause before closing quotes
  s = s.replace(/[，、；：]+([”’」』"'）\\)])/g, "$1");
  // Strip trailing weak punctuation while preserving ？ and ！
  s = s.replace(/[，。、；：]+$/g, "").trim();
  // Remove redundant spaces between CJK characters and digits/ASCII BEFORE turning commas into spaces
  s = s.replace(/([\u4e00-\u9fff])\\s+([\\dA-Za-z])/g, "$1$2");
  s = s.replace(/([\\dA-Za-z])\\s+([\u4e00-\u9fff])/g, "$1$2");
  // Replace internal pause commas/semicolons with crisp single space (preserves break before digits/years)
  s = s.replace(/[，；]+/g, " ");
  s = s.replace(/\\s{{2,}}/g, " ").trim();
  return s;
}}

function drawSubtitle(text) {{
  const clean = formatBroadcastSubtitle(text);
  if (!clean) return;
  const showBar = MANIFEST.show_chapter_bar !== false;
  const baseY = showBar ? 928 : 972;
  const maxW = W - 140;
  ctx.save();
  ctx.textAlign = "center";
  ctx.textBaseline = "middle";
  ctx.lineJoin = "round";

  // Strict single-line adaptive broadcast sizing (46px -> 32px, never two-line wrap)
  let fs = 46;
  const fontFamily = '"Microsoft YaHei", "PingFang SC", "Noto Sans CJK SC", sans-serif';
  ctx.font = `bold ${{fs}}px ${{fontFamily}}`;
  while (fs > 32 && ctx.measureText(clean).width > maxW) {{
    fs -= 1;
    ctx.font = `bold ${{fs}}px ${{fontFamily}}`;
  }}

  ctx.shadowColor = "rgba(0, 0, 0, 0.45)";
  ctx.shadowBlur = 4;
  ctx.shadowOffsetX = 0;
  ctx.shadowOffsetY = 2;
  ctx.lineWidth = Math.max(6, Math.round(fs * 0.16));
  ctx.strokeStyle = "#1f1d1b";
  ctx.strokeText(clean, W / 2, baseY, maxW);
  ctx.shadowColor = "transparent";
  ctx.fillStyle = "#ffffff";
  ctx.fillText(clean, W / 2, baseY, maxW);
  ctx.restore();
}}

function getChapterSpans() {{
  const chapters = MANIFEST.chapters || [];
  const sentences = MANIFEST.sentences || [];
  const total = Math.max(1, MANIFEST.duration || 1);
  if (!chapters.length) return [];

  const bounds = {{}};
  for (const s of sentences) {{
    const cid = s.chapter_id;
    if (!bounds[cid]) {{
      bounds[cid] = {{ start: s.a, end: s.b }};
    }} else {{
      bounds[cid].start = Math.min(bounds[cid].start, s.a);
      bounds[cid].end = Math.max(bounds[cid].end, s.b);
    }}
  }}

  const spans = [];
  let cursor = 0;
  for (let i = 0; i < chapters.length; i++) {{
    const ch = chapters[i];
    const b = bounds[ch.chapter_id];
    const start = i === 0 ? 0 : cursor;
    let end = i === chapters.length - 1 ? total : (b ? b.end : start + total / chapters.length);
    if (i < chapters.length - 1 && sentences.length) {{
      // Extend right up to the next chapter's first sentence start for seamless alignment
      const nextCh = chapters[i + 1];
      const nextB = bounds[nextCh.chapter_id];
      if (nextB) end = Math.max(end, nextB.start);
    }}
    end = Math.min(total, Math.max(start + 0.5, end));
    spans.push({{ ...ch, start, end }});
    cursor = end;
  }}
  return spans;
}}

function drawChapterBar(active, t) {{
  if (MANIFEST.show_chapter_bar === false) return;
  const pal = getPalette();
  const barY = 1012;
  const barH = 68;
  ctx.fillStyle = "#14161a";
  ctx.fillRect(0, barY, W, barH);

  const total = Math.max(1, MANIFEST.duration || 1);
  const ratio = Math.min(1, Math.max(0, t / total));
  const spans = getChapterSpans();
  if (!spans.length) return;
  const isHostCenter = !!(active && active.shot_type === "host_center");
  const activeCh = isHostCenter ? null : (active ? active.chapter_id : spans[0].chapter_id);

  const baseFontPx = spans.length >= 8 ? 16 : (spans.length >= 7 ? 18 : (spans.length >= 5 ? 21 : 24));
  ctx.textAlign = "center";
  ctx.textBaseline = "middle";

  for (let i = 0; i < spans.length; i++) {{
    const ch = spans[i];
    const sx = (ch.start / total) * W;
    const segW = ((ch.end - ch.start) / total) * W;
    const isAct = ch.chapter_id === activeCh;
    if (isAct) {{
      ctx.fillStyle = pal.chapterActiveBg;
      ctx.fillRect(sx, barY + 4, segW, barH - 4);
    }}
    if (i > 0) {{
      ctx.fillStyle = "#2b303a";
      ctx.fillRect(Math.round(sx) - 1, barY + 10, 2, barH - 20);
    }}
    const segFontPx = segW < 180 ? Math.min(baseFontPx, 17) : baseFontPx;
    ctx.font = `bold ${{segFontPx}}px "Microsoft YaHei", "PingFang SC", sans-serif`;
    ctx.fillStyle = isAct ? "#ffffff" : "#a3aab5";
    ctx.fillText(ch.label, sx + segW / 2, barY + barH / 2 + 2, Math.max(40, segW - 16));
  }}

  // Top progress line drawn after segments so it aligns 1:1 with chapter dividers
  ctx.fillStyle = "#2b303a";
  ctx.fillRect(0, barY, W, 4);
  if (t >= 0) {{
    ctx.fillStyle = pal.accentColor;
    ctx.fillRect(0, barY, W * ratio, 4);
  }}
}}

window.renderAt = function(t) {{
  const active = getSentenceAt(t);
  const isHostCenter = !!(active && active.shot_type === "host_center");
  drawPaperBackground();
  drawTopHeader(active);
  if (!isHostCenter) {{
    drawEvidenceCard(active, t);
  }}
  drawRightPanel(active, isHostCenter);
  drawSubtitle(getDisplaySubtitle(t));
  drawChapterBar(active, t);
}};

function renderBase(activeIdx, showSubtitle) {{
  const arr = MANIFEST.sentences || [];
  const active = (activeIdx >= 0 && activeIdx < arr.length) ? arr[activeIdx] : (arr[0] || null);
  const isHostCenter = !!(active && active.shot_type === "host_center");
  drawPaperBackground();
  drawTopHeader(active);
  if (!isHostCenter) {{
    drawEvidenceCard(active, 0);
  }}
  drawRightPanel(active, isHostCenter);
  drawSubtitle(showSubtitle && active ? active.text : "");
  drawChapterBar(active, -1);
}}
window.renderBase = renderBase;

window.renderAt(0);
</script>
</body>
</html>"""


def compute_frame_states(
    manifest: dict[str, Any],
    *,
    fps: int = 30,
) -> tuple[list[tuple[int, bool]], list[tuple[int, bool]]]:
    """Map every frame to its unique static visual state (active_sentence_idx, show_subtitle)."""
    duration = float(manifest.get("duration") or 0.0)
    if duration <= 0.0:
        raise ValueError("Manifest duration must be > 0")
    total_frames = max(1, int(round(duration * fps)))
    sentences = manifest.get("sentences") or []

    frame_keys: list[tuple[int, bool]] = []
    unique_keys: list[tuple[int, bool]] = []
    seen: set[tuple[int, bool]] = set()

    for frame_idx in range(total_frames):
        t = frame_idx / fps
        if not sentences:
            key = (-1, False)
        else:
            active_idx = 0
            for i, s in enumerate(sentences):
                if t >= float(s["a"]):
                    active_idx = i
                else:
                    break
            show_sub = False
            for s in sentences:
                if float(s["a"]) <= t <= float(s["b"]) + 0.14:
                    show_sub = True
                    break
            key = (active_idx, show_sub)
        frame_keys.append(key)
        if key not in seen:
            seen.add(key)
            unique_keys.append(key)

    return frame_keys, unique_keys


def _detect_video_encoder() -> list[str]:
    """Auto-detect NVIDIA NVENC hardware encoder; fall back cleanly to libx264."""
    try:
        probe = subprocess.run(
            [
                "ffmpeg",
                "-hide_banner",
                "-loglevel",
                "error",
                "-f",
                "lavfi",
                "-i",
                "color=c=black:s=64x64:d=0.04",
                "-c:v",
                "h264_nvenc",
                "-f",
                "null",
                "-",
            ],
            capture_output=True,
            timeout=5,
        )
        if probe.returncode == 0:
            return ["-c:v", "h264_nvenc", "-preset", "p4", "-rc", "vbr", "-cq", "20", "-b:v", "0"]
    except Exception:
        pass
    return ["-c:v", "libx264", "-preset", "fast", "-crf", "19"]


def _is_text_newspaper_card(sentence: dict[str, Any]) -> bool:
    """Return True if a manifest sentence displays a text newspaper card (not host_center/vcard/news_photo)."""
    st = str(sentence.get("shot_type") or "").strip()
    if st in ("host_center", "news_photo"):
        return False
    ak = str(sentence.get("asset_key") or "").strip()
    if ak.startswith(("vcard_", "photo_", "ch_title_")):
        return False
    return True


def _is_same_article_text_card_transition(prev_s: dict[str, Any], curr_s: dict[str, Any]) -> bool:
    """Return True when adjacent sentences share chapter_id + non-empty evidence_item_id on text cards."""
    prev_ch = str(prev_s.get("chapter_id") or "").strip()
    curr_ch = str(curr_s.get("chapter_id") or "").strip()
    if not prev_ch or prev_ch != curr_ch:
        return False
    prev_eid = str(prev_s.get("evidence_item_id") or "").strip()
    curr_eid = str(curr_s.get("evidence_item_id") or "").strip()
    if not prev_eid or prev_eid != curr_eid:
        return False
    return _is_text_newspaper_card(prev_s) and _is_text_newspaper_card(curr_s)


def _build_render_transitions(
    frame_keys: list[tuple[int, bool]],
    sentences: list[dict[str, Any]],
    *,
    page_turn_frames: int,
    crossfade_frames: int,
) -> dict[int, tuple[str, tuple[int, bool], tuple[int, bool], float]]:
    """Precompute per-frame transition windows: (kind, from_key, to_key, progress)."""
    total_frames = len(frame_keys)
    transitions: dict[int, tuple[str, tuple[int, bool], tuple[int, bool], float]] = {}
    for fi in range(1, total_frames):
        prev_key = frame_keys[fi - 1]
        curr_key = frame_keys[fi]
        if prev_key[0] == curr_key[0] or prev_key[0] < 0 or curr_key[0] < 0:
            continue
        prev_s = sentences[prev_key[0]]
        curr_s = sentences[curr_key[0]]
        is_ch_change = prev_s.get("chapter_id") != curr_s.get("chapter_id")
        is_visual_change = (
            prev_s.get("asset_key") != curr_s.get("asset_key")
            or prev_s.get("shot_type") != curr_s.get("shot_type")
        )
        if is_ch_change:
            span = min(page_turn_frames, total_frames - fi)
            for off in range(span):
                transitions[fi + off] = ("page_turn", prev_key, curr_key, (off + 1) / (span + 1))
        elif is_visual_change and not _is_same_article_text_card_transition(prev_s, curr_s):
            span = min(crossfade_frames, total_frames - fi)
            for off in range(span):
                if (fi + off) not in transitions:
                    transitions[fi + off] = ("crossfade", prev_key, curr_key, (off + 1) / (span + 1))
    return transitions


def _blend_page_turn(
    prev_arr: Any,
    curr_arr: Any,
    progress: float,
    *,
    bar_y: int,
) -> Any:
    """Render a crisp 12-frame right-to-left newspaper page-turn wipe with fold shadow in NumPy."""
    import numpy as np

    u = min(1.0, max(0.0, progress))
    # Ease-out cubic for natural paper flick deceleration
    p = 1.0 - (1.0 - u) ** 3
    h, w, _ = curr_arr.shape
    split_x = int(round(w * (1.0 - p)))
    out = curr_arr.copy()
    if split_x <= 0:
        out = curr_arr.copy()
    elif split_x < w:
        out[:bar_y, :split_x] = prev_arr[:bar_y, :split_x]
        # Subtle paper-curl highlight on the left edge of the turning page (10px)
        hl_w = min(10, split_x)
        hl_ramp = np.linspace(0.0, 0.22, hl_w, dtype=np.float32)[None, :, None]
        left_slice = out[:bar_y, split_x - hl_w : split_x].astype(np.float32)
        out[:bar_y, split_x - hl_w : split_x] = np.clip(
            left_slice * (1.0 - hl_ramp) + 255.0 * hl_ramp, 0, 255
        ).astype(np.uint8)
        # Soft drop shadow cast onto the newly revealed page (44px)
        sh_w = min(44, w - split_x)
        if sh_w > 0:
            sh_ramp = (1.0 - 0.26 * (1.0 - np.linspace(0.0, 1.0, sh_w, dtype=np.float32)) ** 2)[None, :, None]
            right_slice = out[:bar_y, split_x : split_x + sh_w].astype(np.float32)
            out[:bar_y, split_x : split_x + sh_w] = np.clip(right_slice * sh_ramp, 0, 255).astype(np.uint8)
    else:
        out[:bar_y, :] = prev_arr[:bar_y, :]
    # Keep previous chapter-bar highlight until page-turn midpoint to prevent early jump
    if u < 0.5 and bar_y < h:
        out[bar_y:] = prev_arr[bar_y:]
    return out


def _blend_crossfade(
    prev_arr: Any,
    curr_arr: Any,
    progress: float,
    *,
    bar_y: int,
    blend_y: Optional[int] = None,
) -> Any:
    """Gentle 5-frame crossfade on intra-chapter card/shot transitions (hard-cut subtitle lane)."""
    import numpy as np

    a = min(1.0, max(0.0, progress))
    eff_y = bar_y if blend_y is None else max(0, min(bar_y, int(blend_y)))
    out = curr_arr.copy()
    if eff_y > 0:
        blended = (
            prev_arr[:eff_y].astype(np.float32) * (1.0 - a)
            + curr_arr[:eff_y].astype(np.float32) * a
        )
        out[:eff_y] = np.clip(blended, 0, 255).astype(np.uint8)
    return out


def _card_slot_rect(visual_theme: str, width: int = 1920, height: int = 1080) -> tuple[int, int, int, int]:
    """Return `(x, y, w, h)` of the evidence/data card frame matching `drawEvidenceCard`."""
    if visual_theme == "deep_dive_night":
        bx, by, bw, bh = 130, 68, 1660, 796
    else:
        bx, by, bw, bh = 96, 148, 1320, 660
    if width == 1920 and height == 1080:
        return (bx, by, bw, bh)
    sx, sy = width / 1920.0, height / 1080.0
    x = int(round(bx * sx))
    y = int(round(by * sy))
    w = max(2, int(round(bw * sx)))
    h = max(2, int(round(bh * sy)))
    return (x, y, min(w, width - x), min(h, height - y))


def _parse_rgb_triplet(raw: str, fallback: tuple[int, int, int] = (174, 150, 228)) -> tuple[int, int, int]:
    """Parse ``"174, 150, 228"`` into an ``(r, g, b)`` integer tuple."""
    parts = [p.strip() for p in (raw or "").split(",") if p.strip()]
    if len(parts) == 3:
        try:
            vals = tuple(max(0, min(255, int(float(p)))) for p in parts)
            return (vals[0], vals[1], vals[2])
        except ValueError:
            pass
    return fallback


def _avatar_circle_geometry(
    visual_theme: str,
    *,
    centered: bool = False,
    width: int = 1920,
    height: int = 1080,
) -> tuple[int, int, int]:
    """Return ``(cx, cy, r)`` matching ``drawRightPanel`` in canvas JS."""
    night = visual_theme == "deep_dive_night"
    cx = 960 if centered else (1824 if night else 1670)
    cy = 468 if centered else (972 if night else 492)
    r = 168 if centered else (52 if night else 122)
    if width == 1920 and height == 1080:
        return (cx, cy, r)
    sx, sy = width / 1920.0, height / 1080.0
    sr = min(sx, sy)
    return (int(round(cx * sx)), int(round(cy * sy)), max(8, int(round(r * sr))))


def _compute_frame_audio_levels(
    audio_path: Path,
    total_frames: int,
    fps: int,
    *,
    attack: float = 0.55,
    release: float = 0.22,
) -> Any:
    """Compute smoothed per-frame RMS audio envelope normalized to ``[0.0, 1.0]``."""
    import numpy as np

    n = max(1, int(total_frames))
    levels = np.zeros(n, dtype=np.float32)
    p = Path(audio_path)
    if not p.is_file() or fps <= 0:
        return levels
    try:
        import soundfile as sf

        data, sr = sf.read(str(p), dtype="float32")
    except Exception:
        return levels
    if data.size == 0 or sr <= 0:
        return levels
    mono = data.mean(axis=1) if data.ndim > 1 else data.reshape(-1)
    samples_per_frame = max(1.0, float(sr) / float(fps))
    raw = np.zeros(n, dtype=np.float32)
    for fi in range(n):
        a = int(round(fi * samples_per_frame))
        b = min(mono.size, max(a + 1, int(round((fi + 1) * samples_per_frame))))
        if a >= mono.size:
            break
        seg = mono[a:b]
        raw[fi] = float(np.sqrt(np.mean(seg * seg)))
    pos = raw[raw > 1e-4]
    if pos.size == 0:
        return levels
    ref = float(np.percentile(pos, 96))
    if ref <= 1e-5:
        return levels
    norm = np.clip((raw - ref * 0.06) / (ref * 0.94), 0.0, 1.0)
    cur = 0.0
    for fi in range(n):
        tgt = float(norm[fi])
        coeff = attack if tgt > cur else release
        cur += (tgt - cur) * coeff
        levels[fi] = cur
    return levels


_AVATAR_RING_GEOM_CACHE: dict[tuple[int, int, int, int, int, int], dict[str, Any]] = {}


def _get_avatar_ring_geom(
    cx: int,
    cy: int,
    r: int,
    num_bars: int,
    h: int,
    w: int,
) -> Optional[dict[str, Any]]:
    """Precompute and cache polar geometry masks for fast per-frame audio ring compositing."""
    import math
    import numpy as np

    key = (cx, cy, r, num_bars, h, w)
    cached = _AVATAR_RING_GEOM_CACHE.get(key)
    if cached is not None:
        return cached
    inner_r = r + max(5, int(round(r * 0.05)))
    max_bar = max(14, int(round(r * 0.22)))
    pad = inner_r + max_bar + 14
    x0 = max(0, cx - pad)
    x1 = min(w, cx + pad + 1)
    y0 = max(0, cy - pad)
    y1 = min(h, cy + pad + 1)
    if x1 <= x0 or y1 <= y0:
        return None
    yy, xx = np.ogrid[y0:y1, x0:x1]
    dx = (xx - cx).astype(np.float32)
    dy = (yy - cy).astype(np.float32)
    dist = np.sqrt(dx * dx + dy * dy)
    ang = np.arctan2(dy, dx)
    sector_w = (2.0 * math.pi) / float(max(1, num_bars))
    ang_pos = (ang + math.pi) / sector_w
    idx = np.floor(ang_pos).astype(np.float32)
    frac = ang_pos - idx
    ang_mask = ((frac >= 0.22) & (frac <= 0.78)).astype(np.float32)
    geom = {
        "x0": x0,
        "x1": x1,
        "y0": y0,
        "y1": y1,
        "inner_r": inner_r,
        "max_bar": max_bar,
        "dist": dist,
        "idx": idx,
        "ang_mask": ang_mask,
    }
    _AVATAR_RING_GEOM_CACHE[key] = geom
    return geom


def _draw_avatar_audio_ring(
    frame_arr: Any,
    *,
    cx: int,
    cy: int,
    r: int,
    level: float,
    accent_rgb: tuple[int, int, int] = (250, 246, 255),
    phase: float = 0.0,
    num_bars: int = 36,
) -> Any:
    """Draw smooth, anti-aliased concentric podcast-style audio-reactive breathing rings."""
    import math
    import numpy as np

    h, w, _ = frame_arr.shape
    geom = _get_avatar_ring_geom(cx, cy, r, num_bars, h, w)
    if geom is None:
        return frame_arr

    lv = float(max(0.0, min(1.0, level)))
    breath = 0.12 + 0.06 * math.sin(phase * 2.1)
    energy = max(lv, breath)
    scale_r = r / 122.0

    x0, x1, y0, y1 = geom["x0"], geom["x1"], geom["y0"], geom["y1"]
    dist = geom["dist"]

    roi = frame_arr[y0:y1, x0:x1].astype(np.float32)

    # 1) Soft inner rim glow hugging the avatar border
    r_inner = r + 3.0 * scale_r
    inner_glow = np.exp(-0.5 * ((dist - r_inner) / (2.6 * scale_r)) ** 2) * (0.28 + 0.42 * energy)

    # 2) Primary smooth voice-reactive breathing ring (r+7 .. r+24 scaled to avatar radius)
    r_main = r + (7.0 + 17.0 * energy) * scale_r
    main_ring = np.exp(-0.5 * ((dist - r_main) / (1.85 * scale_r)) ** 2) * (0.48 + 0.46 * energy)
    # Subtle soft deep-violet shadow behind primary ring for crisp separation on purple grid
    main_halo = np.exp(-0.5 * ((dist - r_main) / (6.0 * scale_r)) ** 2) * (0.18 + 0.28 * energy)

    # 3) Outer ripple wave ring that expands gently on peaks
    ripple_prog = (phase * 1.1) % 1.0
    r_outer = r + (14.0 + 20.0 * max(energy, ripple_prog * 0.6)) * scale_r
    outer_wave = (
        np.exp(-0.5 * ((dist - r_outer) / (2.4 * scale_r)) ** 2)
        * (0.10 + 0.34 * energy * (1.0 - 0.35 * ripple_prog))
    )

    # Composite subtle deep-violet halo first
    halo_col = np.array((72, 60, 148), dtype=np.float32)
    h_a = np.clip(main_halo, 0.0, 0.50)[..., None]
    roi = roi * (1.0 - h_a) + halo_col * h_a

    # Composite crisp bright white-lavender concentric rings
    ring_alpha = np.clip(np.maximum.reduce([inner_glow, main_ring, outer_wave]), 0.0, 0.90)[..., None]
    hi_col = np.array((252, 249, 255), dtype=np.float32)
    soft_col = np.array(accent_rgb, dtype=np.float32)
    mix_t = np.clip(main_ring * 0.9 + inner_glow * 0.5, 0.0, 1.0)[..., None]
    col = soft_col * (1.0 - mix_t) + hi_col * mix_t
    roi = roi * (1.0 - ring_alpha) + col * ring_alpha

    frame_arr[y0:y1, x0:x1] = np.clip(roi, 0.0, 255.0).astype(np.uint8)
    return frame_arr


class _CardMotionClipDecoder:
    """Streaming FFmpeg rawvideo decoder for card-slot Remotion MP4 clips (O(1) RAM, safe fallback)."""

    def __init__(
        self,
        clip_path: Path,
        *,
        width: int,
        height: int,
        fps: int = 30,
        pad_color: str = "#171522",
    ) -> None:
        self.clip_path = Path(clip_path)
        self.width = int(width)
        self.height = int(height)
        self.fps = int(fps)
        self.pad_color = pad_color
        self._frame_bytes = self.width * self.height * 3
        self._proc: Optional[subprocess.Popen[bytes]] = None
        self._last_frame: Any = None
        self._eof = False

    def _start(self) -> None:
        if self._proc is not None or self._eof:
            return
        if not self.clip_path.is_file() or self.clip_path.stat().st_size <= 0:
            self._eof = True
            return
        cmd = [
            "ffmpeg",
            "-hide_banner",
            "-loglevel",
            "error",
            "-i",
            str(self.clip_path),
            "-vf",
            (
                f"fps={self.fps},"
                f"scale={self.width}:{self.height}:force_original_aspect_ratio=decrease,"
                f"pad={self.width}:{self.height}:(ow-iw)/2:(oh-ih)/2:color={self.pad_color}"
            ),
            "-f",
            "rawvideo",
            "-pix_fmt",
            "rgb24",
            "pipe:1",
        ]
        try:
            self._proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        except Exception:
            self._eof = True
            self._proc = None

    def read_frame(self) -> Any:
        import numpy as np

        if self._eof:
            return self._last_frame
        self._start()
        if self._proc is None or self._proc.stdout is None:
            self._eof = True
            return self._last_frame
        try:
            chunk = self._proc.stdout.read(self._frame_bytes)
        except Exception:
            chunk = b""
        if len(chunk) < self._frame_bytes:
            self._eof = True
            self.close()
            return self._last_frame
        self._last_frame = np.frombuffer(chunk, dtype=np.uint8).reshape((self.height, self.width, 3)).copy()
        return self._last_frame

    def close(self) -> None:
        proc = self._proc
        self._proc = None
        if proc is None:
            return
        try:
            if proc.stdout is not None:
                proc.stdout.close()
        except Exception:
            pass
        try:
            if proc.poll() is None:
                proc.terminate()
            proc.wait(timeout=5)
        except Exception:
            try:
                proc.kill()
            except Exception:
                pass


_SUB_PUNCT_RE = re.compile(r"[，。；：、！？“”‘’\"'《》（）()「」『』\s]")
_SUB_OPEN_QUOTES = set("“「『《‘（(")
_SUB_CLOSE_QUOTES = set("”」』》’）)")
_SUB_PAREN_OPEN = set("（(")
_SUB_PAREN_CLOSE = set("）)")
_SUB_STRONG_PAUSES = set("，；：。！？")
_SUB_MED_PAUSES = set("、 ")
_SUB_MIN_BALANCED_CHARS = 6


def _plain_subtitle_len(text: str) -> int:
    return len(_SUB_PUNCT_RE.sub("", text or ""))


def _split_subtitle_text_safely(
    txt: str,
    *,
    max_plain_chars: int = 24,
    max_chunks: int = 3,
) -> list[str]:
    """Split long subtitle text into mobile-friendly chunks (<=max_plain_chars) without breaking unclosed quotes or parenthetical abbreviations."""
    s = (txt or "").strip()
    plain_total = _plain_subtitle_len(s)
    if not s or plain_total <= max_plain_chars or max_chunks <= 1:
        return [s] if s else []

    track_ascii_dq = (s.count('"') % 2 == 0) and ('"' in s)
    mid = len(s) / 2.0
    depth = 0
    in_ascii_dq = False

    # (balanced_idx, balanced_dist) require both sides >= 6 plain chars;
    # (short_idx, short_dist) allow 4-5 char fallback only for very long unbreakable lines.
    best_t1, best_d1 = -1, 1e9
    best_t2, best_d2 = -1, 1e9
    best_qopen, best_dq = -1, 1e9
    best_pclose, best_dp = -1, 1e9

    short_t1, short_d1 = -1, 1e9
    short_t2, short_d2 = -1, 1e9
    short_qopen, short_dq = -1, 1e9
    short_pclose, short_dp = -1, 1e9

    for i, ch in enumerate(s):
        if ch in _SUB_OPEN_QUOTES:
            # Never start a new subtitle chunk with an opening parenthesis like （PCE）/(PMI)/（AI）
            if ch not in _SUB_PAREN_OPEN and depth == 0 and not in_ascii_dq and 4 <= i <= len(s) - 4:
                l_len = _plain_subtitle_len(s[:i])
                r_len = _plain_subtitle_len(s[i:])
                d = abs(i - mid)
                if l_len >= _SUB_MIN_BALANCED_CHARS and r_len >= _SUB_MIN_BALANCED_CHARS:
                    if d < best_dq:
                        best_dq = d
                        best_qopen = i
                elif l_len >= 4 and r_len >= 4:
                    if d < short_dq:
                        short_dq = d
                        short_qopen = i
            depth += 1
            continue
        if ch in _SUB_CLOSE_QUOTES:
            depth = max(0, depth - 1)
            # After closing a parenthetical term like （PCE）, allow splitting after ）/)
            if (
                ch in _SUB_PAREN_CLOSE
                and depth == 0
                and not in_ascii_dq
                and 4 <= i <= len(s) - 5
                and s[i + 1] not in _SUB_STRONG_PAUSES
                and s[i + 1] not in _SUB_MED_PAUSES
                and s[i + 1] not in _SUB_CLOSE_QUOTES
                and s[i + 1] != '"'
            ):
                l_len = _plain_subtitle_len(s[: i + 1])
                r_len = _plain_subtitle_len(s[i + 1 :])
                d = abs(i - mid)
                if l_len >= _SUB_MIN_BALANCED_CHARS and r_len >= _SUB_MIN_BALANCED_CHARS:
                    if d < best_dp:
                        best_dp = d
                        best_pclose = i
                elif l_len >= 4 and r_len >= 4:
                    if d < short_dp:
                        short_dp = d
                        short_pclose = i
            continue
        if track_ascii_dq and ch == '"':
            in_ascii_dq = not in_ascii_dq
            continue
        if depth > 0 or in_ascii_dq:
            continue
        if i < 4 or i > len(s) - 5:
            continue
        l_len = _plain_subtitle_len(s[: i + 1])
        r_len = _plain_subtitle_len(s[i + 1 :])
        if l_len < 4 or r_len < 4:
            continue
        balanced = l_len >= _SUB_MIN_BALANCED_CHARS and r_len >= _SUB_MIN_BALANCED_CHARS
        d = abs(i - mid)
        if ch in _SUB_STRONG_PAUSES:
            if balanced:
                if d < best_d1:
                    best_d1 = d
                    best_t1 = i
            elif d < short_d1:
                short_d1 = d
                short_t1 = i
        elif ch in _SUB_MED_PAUSES:
            if balanced:
                if d < best_d2:
                    best_d2 = d
                    best_t2 = i
            elif d < short_d2:
                short_d2 = d
                short_t2 = i

    if best_t1 >= 0:
        left, right = s[: best_t1 + 1].strip(), s[best_t1 + 1 :].strip()
    elif best_t2 >= 0:
        left, right = s[: best_t2 + 1].strip(), s[best_t2 + 1 :].strip()
    elif best_qopen >= 0:
        left, right = s[:best_qopen].strip(), s[best_qopen:].strip()
    elif best_pclose >= 0:
        left, right = s[: best_pclose + 1].strip(), s[best_pclose + 1 :].strip()
    elif plain_total > max_plain_chars + 4:
        # Only fall back to 4-5 char sides when the line significantly exceeds max_plain_chars
        if short_t1 >= 0:
            left, right = s[: short_t1 + 1].strip(), s[short_t1 + 1 :].strip()
        elif short_t2 >= 0:
            left, right = s[: short_t2 + 1].strip(), s[short_t2 + 1 :].strip()
        elif short_qopen >= 0:
            left, right = s[:short_qopen].strip(), s[short_qopen:].strip()
        elif short_pclose >= 0:
            left, right = s[: short_pclose + 1].strip(), s[short_pclose + 1 :].strip()
        else:
            # Final fallback for very long quoted sentences (e.g. 40+ char direct quotes):
            # allow splitting cleanly at a comma/semicolon inside the quote instead of overflowing 1 line.
            in_q_best, in_q_dist = -1, 1e9
            for qi, qch in enumerate(s):
                if qch not in _SUB_STRONG_PAUSES and qch not in _SUB_MED_PAUSES:
                    continue
                if qi < 4 or qi > len(s) - 5:
                    continue
                if _plain_subtitle_len(s[: qi + 1]) >= _SUB_MIN_BALANCED_CHARS and _plain_subtitle_len(s[qi + 1 :]) >= _SUB_MIN_BALANCED_CHARS:
                    qd = abs(qi - mid)
                    if qd < in_q_dist:
                        in_q_dist = qd
                        in_q_best = qi
            if in_q_best >= 0:
                left, right = s[: in_q_best + 1].strip(), s[in_q_best + 1 :].strip()
            else:
                return [s]
    else:
        return [s]

    if not left or not right:
        return [s]

    out: list[str] = []
    if max_chunks > 2 and _plain_subtitle_len(left) > max_plain_chars:
        out.extend(_split_subtitle_text_safely(left, max_plain_chars=max_plain_chars, max_chunks=max_chunks - 1))
    else:
        out.append(left)

    rem = max(1, max_chunks - len(out))
    if rem > 1 and _plain_subtitle_len(right) > max_plain_chars:
        out.extend(_split_subtitle_text_safely(right, max_plain_chars=max_plain_chars, max_chunks=rem))
    else:
        out.append(right)
    return out


def _expand_long_subtitle_manifest(manifest: dict[str, Any], *, max_plain_chars: int = 24) -> dict[str, Any]:
    """Split >24-char single-line subtitle entries into quote-safe consecutive cues for MP4 rendering.

    Preserves ``chapter_id``, ``asset_key``, ``shot_type``, and ``tts_group`` so card/chapter
    transitions never re-trigger between split halves.
    """
    sents = manifest.get("sentences") or []
    if not sents:
        return manifest
    expanded: list[dict[str, Any]] = []
    changed = False
    for s in sents:
        txt = str(s.get("text") or "").strip()
        a_s = float(s.get("a") or 0.0)
        b_s = float(s.get("b") or a_s)
        plain_len = _plain_subtitle_len(txt)
        if plain_len <= max_plain_chars or b_s <= a_s + 1.2:
            expanded.append(s)
            continue
        max_chunks = 3 if (b_s - a_s) >= 2.4 else 2
        parts = _split_subtitle_text_safely(txt, max_plain_chars=max_plain_chars, max_chunks=max_chunks)
        if len(parts) <= 1:
            expanded.append(s)
            continue
        total_chars = sum(max(1, len(p)) for p in parts)
        cursor = a_s
        for idx_p, part in enumerate(parts):
            seg_end = b_s if idx_p == len(parts) - 1 else round(cursor + (b_s - a_s) * (max(1, len(part)) / total_chars), 4)
            seg_s = dict(s)
            seg_s["a"] = cursor
            seg_s["b"] = seg_end
            seg_s["text"] = part
            expanded.append(seg_s)
            cursor = seg_end
        changed = True
    if not changed:
        return manifest
    out = dict(manifest)
    out["sentences"] = expanded
    return out


def compute_chapter_render_segments(
    frame_keys: list[tuple[int, bool]],
    sentences: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Partition ``frame_keys`` into contiguous segments grouped by ``chapter_id``."""
    if not frame_keys:
        return []

    def _chapter_for_state(state_key: tuple[int, bool]) -> str:
        idx = state_key[0]
        if 0 <= idx < len(sentences):
            ch = str(sentences[idx].get("chapter_id") or "").strip()
            if ch:
                return ch
        return "__default__"

    segments: list[dict[str, Any]] = []
    cur_ch = _chapter_for_state(frame_keys[0])
    cur_start = 0
    for fi in range(1, len(frame_keys)):
        ch = _chapter_for_state(frame_keys[fi])
        if ch != cur_ch:
            segments.append(
                {
                    "index": len(segments),
                    "chapter_id": cur_ch,
                    "start_frame": cur_start,
                    "end_frame": fi,
                    "frame_count": fi - cur_start,
                }
            )
            cur_ch = ch
            cur_start = fi
    segments.append(
        {
            "index": len(segments),
            "chapter_id": cur_ch,
            "start_frame": cur_start,
            "end_frame": len(frame_keys),
            "frame_count": len(frame_keys) - cur_start,
        }
    )
    return segments


def _hash_local_asset_ref(ref_val: str, *, base_dir: Optional[Path] = None) -> str:
    """Return a short deterministic fingerprint for an image or motion-clip reference."""
    import hashlib
    from urllib.parse import urlparse
    from urllib.request import url2pathname

    raw = str(ref_val or "").strip()
    if not raw:
        return ""
    if raw.startswith("data:"):
        return "data:" + hashlib.sha256(raw.encode("utf-8")).hexdigest()[:24]
    cand: Optional[Path] = None
    if raw.startswith("file://"):
        parsed = urlparse(raw)
        raw_path = url2pathname(parsed.path)
        if parsed.netloc and parsed.netloc not in ("", "localhost"):
            raw_path = f"//{parsed.netloc}{raw_path}"
        cand = Path(raw_path)
    else:
        p = Path(raw)
        cand = p if p.is_absolute() else ((base_dir / p) if base_dir is not None else p)
    if cand is not None and cand.is_file():
        h = hashlib.sha256()
        with cand.open("rb") as fh:
            for chunk in iter(lambda: fh.read(1024 * 1024), b""):
                h.update(chunk)
        return f"file:{h.hexdigest()[:24]}"
    return f"ref:{hashlib.sha256(raw.encode('utf-8')).hexdigest()[:24]}"


def compute_chapter_segment_hash(
    manifest: dict[str, Any],
    frame_keys: list[tuple[int, bool]],
    segment: dict[str, Any],
    *,
    fps: int = 30,
    width: int = 1920,
    height: int = 1080,
    base_dir: Optional[Path] = None,
) -> str:
    """Compute a deterministic SHA-256 cache key for one chapter render segment."""
    import hashlib

    sentences = manifest.get("sentences") or []
    images_map = manifest.get("images") or {}
    motion_map = manifest.get("motion_clips") or {}
    sf = int(segment["start_frame"])
    ef = int(segment["end_frame"])

    # Include boundary frame before sf so crossfade/page-turn transitions invalidate cleanly
    lo = max(0, sf - 1)
    used_sent_idxs: set[int] = set()
    for fi in range(lo, min(len(frame_keys), ef)):
        s_idx = frame_keys[fi][0]
        if 0 <= s_idx < len(sentences):
            used_sent_idxs.add(s_idx)

    used_sentences = [sentences[i] for i in sorted(used_sent_idxs)]
    used_assets: set[str] = set()
    for s in used_sentences:
        ak = str(s.get("asset_key") or "").strip()
        if ak:
            used_assets.add(ak)
    if "__host_avatar__" in images_map:
        used_assets.add("__host_avatar__")

    asset_hashes: dict[str, str] = {}
    for ak in sorted(used_assets):
        if ak in images_map:
            asset_hashes[f"img:{ak}"] = _hash_local_asset_ref(str(images_map[ak]), base_dir=base_dir)
        if isinstance(motion_map, dict) and ak in motion_map:
            asset_hashes[f"mot:{ak}"] = _hash_local_asset_ref(str(motion_map[ak]), base_dir=base_dir)

    payload = {
        "schema": "citeline_segment_cache_v1",
        "chapter_id": str(segment["chapter_id"]),
        "start_frame": sf,
        "end_frame": ef,
        "total_frames": len(frame_keys),
        "fps": int(fps),
        "width": int(width),
        "height": int(height),
        "duration": float(manifest.get("duration") or 0.0),
        "visual_theme": str(manifest.get("visual_theme") or "reference_paper"),
        "palette": manifest.get("palette") or {},
        "show_chapter_bar": bool(manifest.get("show_chapter_bar", True)),
        "show_name": str(manifest.get("show_name") or ""),
        "header_subtitle": str(manifest.get("header_subtitle") or ""),
        "badge_title": str(manifest.get("badge_title") or ""),
        "badge_subtitle": str(manifest.get("badge_subtitle") or ""),
        "chapters": manifest.get("chapters") or [],
        "frame_keys": [[int(a), bool(b)] for a, b in frame_keys[sf:ef]],
        "sentences": used_sentences,
        "assets": asset_hashes,
    }
    encoded = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _concat_segments_with_audio(
    segment_paths: list[Path],
    audio_path: Path,
    out_mp4: Path,
) -> Path:
    """Losslessly concatenate encoded video-only segment MP4s and mux ``audio_path``."""
    out_mp4.parent.mkdir(parents=True, exist_ok=True)
    concat_list_path = out_mp4.with_suffix(".concat.txt")
    lines: list[str] = []
    for sp in segment_paths:
        # FFmpeg concat demuxer prefers forward slashes and escaped single quotes
        posix_str = str(sp.resolve()).replace("\\", "/").replace("'", "'\\''")
        lines.append(f"file '{posix_str}'")
    concat_list_path.write_text("\n".join(lines) + "\n", encoding="utf-8")

    log_path = out_mp4.with_suffix(".concat.ffmpeg.log")
    cmd = [
        "ffmpeg",
        "-y",
        "-hide_banner",
        "-loglevel",
        "error",
        "-f",
        "concat",
        "-safe",
        "0",
        "-i",
        str(concat_list_path),
        "-i",
        str(audio_path),
        "-c:v",
        "copy",
        "-c:a",
        "aac",
        "-b:a",
        "192k",
        "-movflags",
        "+faststart",
        "-shortest",
        str(out_mp4),
    ]
    with log_path.open("wb") as log_fh:
        proc = subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=log_fh)
    if proc.returncode != 0:
        err_tail = log_path.read_text(encoding="utf-8", errors="replace")[-1200:]
        raise RuntimeError(f"FFmpeg concat failed (code={proc.returncode}): {err_tail}")
    return out_mp4


def _materialize_chapter_title_cards(
    manifest: dict[str, Any],
    *,
    asset_base_dir: Optional[Path] = None,
) -> dict[str, Any]:
    """Render any manifest `chapter_title_cards` HTML to crisp 1320x660 PNGs via Playwright."""
    title_cards = manifest.get("chapter_title_cards")
    if not isinstance(title_cards, dict) or not title_cards:
        return manifest
    images = dict(manifest.get("images") or {})
    to_render: list[tuple[str, str]] = []
    for k, html_doc in title_cards.items():
        if not isinstance(html_doc, str) or not html_doc.strip():
            continue
        cur_ref = str(images.get(k) or "")
        # Skip if already backed by a real PNG data URI or existing PNG file
        if cur_ref.startswith("data:image/png;base64,"):
            continue
        if cur_ref and not cur_ref.startswith("data:image/svg+xml"):
            cand = Path(cur_ref)
            if not cand.is_absolute() and asset_base_dir is not None:
                cand = asset_base_dir / cand
            if cand.is_file():
                continue
        to_render.append((str(k), html_doc))
    if not to_render:
        return manifest

    from playwright.sync_api import sync_playwright

    cards_dir = (asset_base_dir / "evidence_cards") if asset_base_dir is not None else None
    if cards_dir is not None:
        cards_dir.mkdir(parents=True, exist_ok=True)
    with sync_playwright() as pw:
        browser = pw.chromium.launch(channel="msedge", headless=True)
        page = browser.new_page(viewport={"width": 1320, "height": 660}, device_scale_factor=1)
        for k, html_doc in to_render:
            page.set_content(html_doc, wait_until="load")
            png_bytes = page.screenshot(type="png")
            if cards_dir is not None:
                png_path = cards_dir / f"{k}.png"
                png_path.write_bytes(png_bytes)
            images[k] = f"data:image/png;base64,{base64.b64encode(png_bytes).decode('ascii')}"
        browser.close()
    out = dict(manifest)
    out["images"] = images
    return out


def render_video(
    manifest: dict[str, Any],
    out_mp4: Path,
    audio_path: Path,
    *,
    fps: int = 30,
    width: int = 1920,
    height: int = 1080,
    preview_dir: Optional[Path] = None,
    player_html_path: Optional[Path] = None,
    segment_cache_dir: Optional[Path] = None,
    use_segment_cache: bool = False,
) -> Path:
    """Render deterministic Canvas base states via Playwright, stamp progress bar in NumPy, pipe to FFmpeg.

    When ``use_segment_cache=True`` or ``segment_cache_dir`` is provided, renders per-``chapter_id``
    video-only segments keyed by SHA-256 content hash and losslessly concatenates them via
    ``ffmpeg -f concat -c:v copy`` so single-card or single-sentence edits skip unchanged chapters.
    """
    import numpy as np
    from PIL import Image
    from playwright.sync_api import sync_playwright

    out_mp4.parent.mkdir(parents=True, exist_ok=True)
    asset_base_dir = player_html_path.parent if player_html_path is not None else out_mp4.parent
    render_manifest = _materialize_chapter_title_cards(manifest, asset_base_dir=asset_base_dir)
    render_manifest = _expand_long_subtitle_manifest(render_manifest)
    html_text = build_player_html(render_manifest, width=width, height=height, base_dir=asset_base_dir, inline_images=True)
    if player_html_path is not None:
        player_html_path.parent.mkdir(parents=True, exist_ok=True)
        player_html_path.write_text(html_text, encoding="utf-8")

    duration = float(render_manifest.get("duration") or 0.0)
    frame_keys, unique_keys = compute_frame_states(render_manifest, fps=fps)
    total_frames = len(frame_keys)
    manifest = render_manifest

    preview_targets: dict[int, str] = {}
    if preview_dir is not None:
        preview_dir.mkdir(parents=True, exist_ok=True)
        preview_targets = {
            max(0, int(total_frames * 0.08)): "preview_01_intro.png",
            max(0, int(total_frames * 0.45)): "preview_02_mid.png",
            max(0, int(total_frames * 0.85)): "preview_03_end.png",
        }

    def _hex_to_rgb(hex_str: str, fallback: tuple[int, int, int] = (230, 138, 62)) -> np.ndarray:
        s = (hex_str or "").strip().lstrip("#")
        if len(s) == 6:
            try:
                return np.array([int(s[0:2], 16), int(s[2:4], 16), int(s[4:6], 16)], dtype=np.uint8)
            except ValueError:
                pass
        return np.array(fallback, dtype=np.uint8)

    show_chapter_bar = manifest.get("show_chapter_bar", True)
    bar_y = height - 68
    pal_dict = manifest.get("palette") or {}
    orange_rgb = _hex_to_rgb(str(pal_dict.get("accent_color") or "#e68a3e"))
    track_rgb = np.array([43, 48, 58], dtype=np.uint8)
    visual_theme = str(manifest.get("visual_theme") or "reference_paper")
    enable_avatar_ring = bool(manifest.get("enable_avatar_audio_ring", True))
    audio_levels = (
        _compute_frame_audio_levels(audio_path, total_frames, fps)
        if enable_avatar_ring
        else None
    )
    ring_rgb = _parse_rgb_triplet(str(pal_dict.get("accent_glow_rgb") or ""), fallback=tuple(int(x) for x in orange_rgb))
    if visual_theme == "deep_dive_night":
        ring_rgb = (56, 189, 248)

    sentences = manifest.get("sentences") or []
    page_turn_frames = max(4, int(round(fps * 0.40)))
    crossfade_frames = max(3, int(round(fps * 0.17)))

    # Precompute transition windows: (kind, from_key, to_key, progress)
    transitions = _build_render_transitions(
        frame_keys,
        sentences,
        page_turn_frames=page_turn_frames,
        crossfade_frames=crossfade_frames,
    )

    motion_clips_raw = manifest.get("motion_clips") or {}
    motion_clips: dict[str, Path] = {}
    if isinstance(motion_clips_raw, dict):
        for mk, mv in motion_clips_raw.items():
            mp = Path(str(mv or ""))
            if mp.is_file() and mp.stat().st_size > 0:
                motion_clips[str(mk)] = mp

    card_x, card_y, card_w, card_h = _card_slot_rect(
        str(manifest.get("visual_theme") or "reference_paper"),
        width=width,
        height=height,
    )

    def _state_asset_key(st_key: tuple[int, bool]) -> str:
        s_idx = st_key[0]
        if s_idx < 0 or s_idx >= len(sentences):
            return ""
        s_obj = sentences[s_idx]
        if str(s_obj.get("shot_type") or "") == "host_center":
            return ""
        return str(s_obj.get("asset_key") or "")

    def _composite_card_motion(base_arr: Any, clip_frame: Any) -> Any:
        out_arr = base_arr.copy()
        out_arr[card_y : card_y + card_h, card_x : card_x + card_w] = clip_frame
        return out_arr

    def _capture_unique_states(keys_needed: list[tuple[int, bool]]) -> dict[tuple[int, bool], Any]:
        cache: dict[tuple[int, bool], Any] = {}
        if not keys_needed:
            return cache
        with sync_playwright() as pw:
            browser = pw.chromium.launch(channel="msedge", headless=True)
            page = browser.new_page(viewport={"width": width, "height": height}, device_scale_factor=1)
            page.set_content(html_text, wait_until="load")
            page.wait_for_function("() => window.__IMAGES_READY__ === true", timeout=15000)

            for active_idx, show_sub in keys_needed:
                page.evaluate("([idx, sub]) => window.renderBase(idx, sub)", [active_idx, show_sub])
                png_bytes = page.screenshot(type="png")
                arr = np.asarray(Image.open(io.BytesIO(png_bytes)).convert("RGB"), dtype=np.uint8).copy()
                cache[(active_idx, show_sub)] = arr
            browser.close()
        return cache

    def _encode_frame_range(
        start_f: int,
        end_f: int,
        target_mp4: Path,
        base_cache: dict[tuple[int, bool], Any],
        *,
        include_audio: bool,
        log_path: Path,
    ) -> None:
        encoder_args = _detect_video_encoder()
        ffmpeg_cmd: list[str] = [
            "ffmpeg",
            "-y",
            "-f",
            "rawvideo",
            "-pix_fmt",
            "rgb24",
            "-s",
            f"{width}x{height}",
            "-r",
            str(fps),
            "-i",
            "-",
        ]
        if include_audio:
            ffmpeg_cmd.extend(["-i", str(audio_path)])
        ffmpeg_cmd.extend(encoder_args)
        ffmpeg_cmd.extend(["-pix_fmt", "yuv420p"])
        if include_audio:
            ffmpeg_cmd.extend(["-c:a", "aac", "-b:a", "192k", "-movflags", "+faststart", "-shortest"])
        else:
            ffmpeg_cmd.extend(["-an", "-movflags", "+faststart"])
        ffmpeg_cmd.append(str(target_mp4))

        active_motion_key: Optional[str] = None
        active_motion_decoder: Optional[_CardMotionClipDecoder] = None
        last_motion_key: Optional[str] = None
        last_motion_frame: Any = None

        def _motion_frame_for_state(st_key: tuple[int, bool]) -> Any:
            nonlocal active_motion_key, active_motion_decoder, last_motion_key, last_motion_frame
            s_idx = st_key[0]
            if not motion_clips or s_idx < 0 or s_idx >= len(sentences):
                if active_motion_decoder is not None:
                    active_motion_decoder.close()
                    active_motion_decoder = None
                    active_motion_key = None
                return None
            s_obj = sentences[s_idx]
            if str(s_obj.get("shot_type") or "") == "host_center":
                if active_motion_decoder is not None:
                    active_motion_decoder.close()
                    active_motion_decoder = None
                    active_motion_key = None
                return None
            ak = str(s_obj.get("asset_key") or "")
            clip_p = motion_clips.get(ak)
            if clip_p is None:
                if active_motion_decoder is not None:
                    active_motion_decoder.close()
                    active_motion_decoder = None
                    active_motion_key = None
                return None
            if active_motion_key != ak or active_motion_decoder is None:
                if active_motion_decoder is not None:
                    active_motion_decoder.close()
                active_motion_key = ak
                active_motion_decoder = _CardMotionClipDecoder(
                    clip_p,
                    width=card_w,
                    height=card_h,
                    fps=fps,
                )
            frame_out = active_motion_decoder.read_frame()
            if frame_out is not None:
                last_motion_key = ak
                last_motion_frame = frame_out
            return frame_out

        with log_path.open("wb") as log_fh:
            proc = subprocess.Popen(
                ffmpeg_cmd,
                stdin=subprocess.PIPE,
                stdout=subprocess.DEVNULL,
                stderr=log_fh,
            )
            assert proc.stdin is not None
            try:
                for frame_idx in range(start_f, end_f):
                    state_key = frame_keys[frame_idx]
                    tr = transitions.get(frame_idx)
                    if tr is not None:
                        kind, from_k, to_k, prog = tr
                        from_base = base_cache[from_k]
                        if last_motion_frame is not None and _state_asset_key(from_k) == last_motion_key:
                            from_base = _composite_card_motion(from_base, last_motion_frame)
                        to_base = base_cache[to_k]
                        mc_frame = _motion_frame_for_state(to_k)
                        if mc_frame is not None:
                            to_base = _composite_card_motion(to_base, mc_frame)
                        if kind == "page_turn":
                            arr = _blend_page_turn(from_base, to_base, prog, bar_y=bar_y if show_chapter_bar else height)
                        else:
                            sub_safe_y = min(bar_y if show_chapter_bar else height, int(round(height * (872.0 / 1080.0))))
                            arr = _blend_crossfade(
                                from_base,
                                to_base,
                                prog,
                                bar_y=bar_y if show_chapter_bar else height,
                                blend_y=sub_safe_y,
                            )
                        is_ephemeral = True
                    else:
                        mc_frame = _motion_frame_for_state(state_key)
                        if mc_frame is not None:
                            arr = _composite_card_motion(base_cache[state_key], mc_frame)
                            is_ephemeral = True
                        else:
                            arr = base_cache[state_key]
                            is_ephemeral = False
                    ratio = min(1.0, max(0.0, (frame_idx / fps) / duration))
                    prog_px = int(round(width * ratio)) if show_chapter_bar else 0
                    roi_backup: Optional[tuple[int, int, int, int, Any]] = None
                    if audio_levels is not None and tr is None and frame_idx < len(audio_levels):
                        st_s = sentences[state_key[0]] if (0 <= state_key[0] < len(sentences)) else {}
                        is_hc = str(st_s.get("shot_type") or "") == "host_center"
                        cx_r, cy_r, rad_r = _avatar_circle_geometry(
                            visual_theme,
                            centered=is_hc,
                            width=width,
                            height=height,
                        )
                        if not is_ephemeral:
                            geom_r = (
                                _get_avatar_ring_geom(cx_r, cy_r, rad_r, 36, arr.shape[0], arr.shape[1])
                                if getattr(arr.flags, "writeable", True)
                                else None
                            )
                            if geom_r is not None:
                                rx0, rx1, ry0, ry1 = geom_r["x0"], geom_r["x1"], geom_r["y0"], geom_r["y1"]
                                roi_backup = (rx0, rx1, ry0, ry1, arr[ry0:ry1, rx0:rx1].copy())
                            else:
                                arr = arr.copy()
                                is_ephemeral = True
                        _draw_avatar_audio_ring(
                            arr,
                            cx=cx_r,
                            cy=cy_r,
                            r=rad_r,
                            level=float(audio_levels[frame_idx]),
                            accent_rgb=ring_rgb,
                            phase=frame_idx / float(max(1, fps)),
                        )
                    if prog_px > 0:
                        arr[bar_y : bar_y + 4, :prog_px] = orange_rgb
                    if frame_idx in preview_targets and preview_dir is not None:
                        Image.fromarray(arr).save(preview_dir / preview_targets[frame_idx])
                    proc.stdin.write(arr.tobytes())
                    if prog_px > 0 and not is_ephemeral:
                        arr[bar_y : bar_y + 4, :prog_px] = track_rgb
                    if roi_backup is not None:
                        rx0, rx1, ry0, ry1, patch = roi_backup
                        arr[ry0:ry1, rx0:rx1] = patch
                proc.stdin.close()
                ret = proc.wait()
                if ret != 0:
                    err_tail = log_path.read_text(encoding="utf-8", errors="replace")[-1200:]
                    raise RuntimeError(f"FFmpeg encode failed (code={ret}): {err_tail}")
            finally:
                if active_motion_decoder is not None:
                    active_motion_decoder.close()
                if proc.poll() is None:
                    proc.kill()

    # Segmented chapter-level hash cache + lossless ffmpeg concat mode
    if use_segment_cache or segment_cache_dir is not None:
        cache_dir = Path(segment_cache_dir) if segment_cache_dir is not None else (out_mp4.parent / ".segment_cache")
        cache_dir.mkdir(parents=True, exist_ok=True)
        segments = compute_chapter_render_segments(frame_keys, sentences)
        seg_paths: list[Path] = []
        miss_segments: list[tuple[dict[str, Any], str, Path]] = []
        needed_keys_set: set[tuple[int, bool]] = set()
        hits = 0

        for seg in segments:
            seg_hash = compute_chapter_segment_hash(
                manifest,
                frame_keys,
                seg,
                fps=fps,
                width=width,
                height=height,
                base_dir=asset_base_dir,
            )
            safe_ch = re.sub(r"[^A-Za-z0-9_-]+", "_", str(seg["chapter_id"]))[:32] or "ch"
            seg_mp4 = cache_dir / f"seg_{seg['index']:02d}_{safe_ch}_{seg_hash[:16]}.mp4"
            seg_paths.append(seg_mp4)
            if seg_mp4.is_file() and seg_mp4.stat().st_size > 0:
                hits += 1
            else:
                miss_segments.append((seg, seg_hash, seg_mp4))
                for fi in range(seg["start_frame"], seg["end_frame"]):
                    needed_keys_set.add(frame_keys[fi])
                    tr = transitions.get(fi)
                    if tr is not None:
                        needed_keys_set.add(tr[1])
                        needed_keys_set.add(tr[2])

        if miss_segments:
            keys_ordered = [k for k in unique_keys if k in needed_keys_set]
            base_cache = _capture_unique_states(keys_ordered)
            for seg, _, seg_mp4 in miss_segments:
                _encode_frame_range(
                    int(seg["start_frame"]),
                    int(seg["end_frame"]),
                    seg_mp4,
                    base_cache,
                    include_audio=False,
                    log_path=seg_mp4.with_suffix(".ffmpeg.log"),
                )

        _concat_segments_with_audio(seg_paths, audio_path, out_mp4)
        stats = {
            "segments_total": len(segments),
            "cache_hits": hits,
            "cache_misses": len(miss_segments),
            "segment_files": [str(p.name) for p in seg_paths],
        }
        (cache_dir / "last_render_stats.json").write_text(
            json.dumps(stats, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        return out_mp4

    # Default single-pass mode (100% backward compatible)
    base_cache = _capture_unique_states(unique_keys)
    _encode_frame_range(
        0,
        total_frames,
        out_mp4,
        base_cache,
        include_audio=True,
        log_path=out_mp4.with_suffix(".ffmpeg.log"),
    )
    return out_mp4
