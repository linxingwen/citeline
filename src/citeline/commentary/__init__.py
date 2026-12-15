"""Citeline long-form commentary (《引线观察》) production toolkit.

Zero case-specific hardcoding: all episodes are driven by declarative manifests,
storyboard configs, YAML show profiles, and quantitative gates (fact_gate + visual_gate).
"""
from .audio import (
    load_commentary_profile,
    normalize_speaker_wave,
    parse_dual_host_script,
    produce_commentary_audio,
    split_prosodic_chunks,
    to_pronunciation,
)
from .cover import (
    build_banana_bg_prompt,
    build_commentary_cover_html,
    generate_commentary_covers,
)
from .subtitles import (
    format_broadcast_subtitle,
    rebuild_single_line_manifest,
    split_semantic_clauses,
)
from .visual_gate import audit_card, run_visual_gate

__all__ = [
    "audit_card",
    "build_banana_bg_prompt",
    "build_commentary_cover_html",
    "format_broadcast_subtitle",
    "generate_commentary_covers",
    "load_commentary_profile",
    "normalize_speaker_wave",
    "parse_dual_host_script",
    "produce_commentary_audio",
    "rebuild_single_line_manifest",
    "run_visual_gate",
    "split_prosodic_chunks",
    "split_semantic_clauses",
    "to_pronunciation",
]
