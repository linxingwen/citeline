"""Stateless utility modules shared across 《引线简报》 (`produce/`) and 《引线观察》 (`commentary/`).

Phase 2 boundary: ONLY stateless pure utilities live here (publish_ready rendering & tag/source
cleaning, handoff diff/lock/template helpers, pronunciation dict & EBU R128 loudnorm helpers).
Show-specific renderers (`produce/renderer.py`, `commentary/renderer.py`) and cover generators
remain strictly separate.
"""

from citeline.shared.audio_utils import (
    DEFAULT_TTS_PRONUNCIATION_MAP,
    DEFAULT_TTS_PRONUNCIATION_PATH,
    DEFAULT_TTS_WATCHWORDS,
    apply_tts_pronunciation_map,
    build_loudnorm_pass1_filter,
    build_loudnorm_pass2_filter,
    load_merged_pronunciation_dict,
    load_pronunciation_dict_file,
    load_pronunciation_meta,
    load_tts_pronunciation_map,
    load_tts_watchwords,
    parse_ebur128_summary,
    parse_loudnorm_pass1_json,
    resolve_pronunciation_dict_path,
    scan_watchwords_in_text,
)
from citeline.shared.handoff_utils import (
    DEFAULT_TEMPLATE_DIR,
    compute_round_diff_summary,
    format_mm_ss,
    load_handoff_template,
    load_locked_items_summary,
    render_handoff_template,
)
from citeline.shared.publish_utils import (
    TAG_STOPWORDS,
    TRAILING_PARTICLES,
    clean_article_title,
    clean_source_name,
    extract_clean_tags,
    extract_episode_num,
    extract_main_title_stem,
    render_publish_ready_md,
)

__all__ = [
    "DEFAULT_TEMPLATE_DIR",
    "DEFAULT_TTS_PRONUNCIATION_MAP",
    "DEFAULT_TTS_PRONUNCIATION_PATH",
    "DEFAULT_TTS_WATCHWORDS",
    "TAG_STOPWORDS",
    "TRAILING_PARTICLES",
    "apply_tts_pronunciation_map",
    "build_loudnorm_pass1_filter",
    "build_loudnorm_pass2_filter",
    "clean_article_title",
    "clean_source_name",
    "compute_round_diff_summary",
    "extract_clean_tags",
    "extract_episode_num",
    "extract_main_title_stem",
    "format_mm_ss",
    "load_handoff_template",
    "load_locked_items_summary",
    "load_merged_pronunciation_dict",
    "load_pronunciation_dict_file",
    "load_pronunciation_meta",
    "load_tts_pronunciation_map",
    "load_tts_watchwords",
    "parse_ebur128_summary",
    "parse_loudnorm_pass1_json",
    "render_handoff_template",
    "render_publish_ready_md",
    "resolve_pronunciation_dict_path",
    "scan_watchwords_in_text",
]
