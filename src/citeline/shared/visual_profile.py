"""Shared SSOT helpers for extracting cross-episode ``visual_profile`` dicts.

Used by both ``citeline.commentary.handoff`` and ``citeline.memory.ingest`` so
SVG counts, real-media counts, Remotion composition counts, card type mixes,
``opening_style``, and ``hero_motif`` stay strictly identical across call sites.
"""

from __future__ import annotations

from collections import Counter
from typing import Any

SVG_CARD_TYPES: frozenset[str] = frozenset({"html_svg", "custom_svg"})
REAL_MEDIA_CARD_TYPES: frozenset[str] = frozenset(
    {"news_photo", "real_photo", "photo", "map", "map_anchor", "cutout_annotated"}
)


def empty_visual_profile() -> dict[str, Any]:
    """Return an empty ``visual_profile`` dict with all 6 contract keys."""
    return {
        "opening_style": "",
        "hero_motif": "",
        "remotion_mix": {},
        "card_type_mix": {},
        "custom_svg_count": 0,
        "real_media_count": 0,
    }


def normalize_cards_list(raw_cards: Any) -> list[dict[str, Any]]:
    """Normalize a cards collection from list or mapping form into a flat list of dicts."""
    if isinstance(raw_cards, list):
        return [c for c in raw_cards if isinstance(c, dict)]
    if isinstance(raw_cards, dict):
        items: list[dict[str, Any]] = []
        for k, v in raw_cards.items():
            if isinstance(v, dict):
                item = dict(v)
                item.setdefault("id", str(k))
                items.append(item)
        return items
    return []


def extract_visual_profile_from_cards(
    cards: Any,
    *,
    opening_style: str = "",
    hero_motif: str = "",
) -> dict[str, Any]:
    """Compute a normalized ``visual_profile`` dict from an iterable/mapping of cards."""
    normalized = normalize_cards_list(cards)
    card_type_mix: Counter[str] = Counter()
    remotion_mix: Counter[str] = Counter()
    custom_svg_count = 0
    real_media_count = 0
    first_opening = ""

    for card in normalized:
        raw_type = str(
            card.get("type") or card.get("card_type") or card.get("kind") or ""
        ).strip().lower()
        comp = str(
            card.get("composition")
            or card.get("remotion_composition")
            or card.get("component")
            or card.get("comp")
            or ""
        ).strip()
        ctype = raw_type or ("motion_clip" if comp else "")
        if ctype:
            card_type_mix[ctype] += 1
        if ctype in SVG_CARD_TYPES:
            custom_svg_count += 1
        if ctype in REAL_MEDIA_CARD_TYPES:
            real_media_count += 1
        if ctype == "motion_clip" or comp:
            remotion_key = comp or "motion_clip"
            remotion_mix[remotion_key] += 1
        if not first_opening and ctype:
            first_opening = f"motion_clip:{comp}" if (ctype == "motion_clip" and comp) else ctype

    return {
        "opening_style": str(opening_style or first_opening or "").strip(),
        "hero_motif": str(hero_motif or "").strip(),
        "remotion_mix": dict(remotion_mix),
        "card_type_mix": dict(card_type_mix),
        "custom_svg_count": custom_svg_count,
        "real_media_count": real_media_count,
    }


def extract_visual_profile_from_spec(
    spec: dict[str, Any] | None,
    *,
    cards: Any = None,
) -> dict[str, Any]:
    """Compute a normalized ``visual_profile`` dict from a parsed ``cards_spec`` or storyboard dict."""
    if not isinstance(spec, dict):
        if cards is None:
            return empty_visual_profile()
        return extract_visual_profile_from_cards(cards)
    vt = spec.get("visual_treatment") if isinstance(spec.get("visual_treatment"), dict) else {}
    explicit_opening = str(vt.get("opening_style") or spec.get("opening_style") or "").strip()
    hero_motif = str(vt.get("hero_motif") or spec.get("hero_motif") or "").strip()
    eff_cards = spec.get("cards") if cards is None else cards
    return extract_visual_profile_from_cards(
        eff_cards,
        opening_style=explicit_opening,
        hero_motif=hero_motif,
    )
