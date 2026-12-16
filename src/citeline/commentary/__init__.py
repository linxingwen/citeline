"""Citeline long-form commentary (《引线观察》) production toolkit.

Zero case-specific hardcoding: all episodes are driven by declarative manifests,
storyboard configs, YAML show profiles, and quantitative gates (fact_gate + visual_gate).
"""
from .approval_gate import (
    ApprovalGateError,
    check_approval,
    record_approval,
    require_approval,
)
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
from .evidence import capture_official_redline_card
from .publish_pack import build_commentary_publish_pack, compute_chapter_timestamps
from .retro import (
    bootstrap_rubric_from_archive,
    load_our_topics_from_json,
    run_commentary_retro,
    score_candidate_with_rubric,
)
from .subtitles import (
    format_broadcast_subtitle,
    rebuild_single_line_manifest,
    split_semantic_clauses,
)
from .visual_gate import audit_card, audit_rendered_video, audit_storyboard_rhythm, run_visual_gate

__all__ = [
    "ApprovalGateError",
    "audit_card",
    "audit_rendered_video",
    "audit_storyboard_rhythm",
    "build_banana_bg_prompt",
    "build_commentary_cover_html",
    "check_approval",
    "format_broadcast_subtitle",
    "generate_commentary_covers",
    "load_commentary_profile",
    "normalize_speaker_wave",
    "parse_dual_host_script",
    "produce_commentary_audio",
    "rebuild_single_line_manifest",
    "record_approval",
    "require_approval",
    "run_visual_gate",
    "split_prosodic_chunks",
    "split_semantic_clauses",
    "to_pronunciation",
]
