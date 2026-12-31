"""Extensible ShowProfile templates decoupling 01/02 facts from 03_produce show formats."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Literal, Optional

import yaml
from pydantic import BaseModel, Field


class BrandPalette(BaseModel):
    """Configurable visual palette tokens for ShowProfile rendering."""

    paper_bg: str = Field(default="#e8dfd3")
    paper_grid: str = Field(default="#dcd1c1")
    accent_color: str = Field(default="#e68a3e")
    accent_glow_rgb: str = Field(default="235, 140, 58")
    title_stroke_rgba: str = Field(default="rgba(180, 105, 40, 0.58)")
    chapter_active_bg: str = Field(default="#7c1d24")


class ShowProfile(BaseModel):
    """Configurable broadcast format profile (e.g. reference, deep_dive, or custom YAML)."""

    profile_id: str = Field(default="reference")
    show_name: str = Field(default="参考信息")
    header_subtitle: str = Field(default="公开信源读报")
    badge_title: str = Field(default="参考信息")
    badge_subtitle: str = Field(default="CITELINE")
    visual_theme: Literal["reference_paper", "deep_dive_night"] = Field(default="reference_paper")
    card_render_mode: Literal["editorial_html", "live_web"] = Field(default="editorial_html")
    normalize_card_to_simplified: bool = Field(default=True)
    strict_editorial_eval: bool = Field(default=False)
    pronunciation_dict_path: Optional[str] = Field(default="config/tts_pronunciation.yaml")
    enable_audio_loudnorm: bool = Field(default=True)
    target_lufs: float = Field(default=-16.0, ge=-36.0, le=-6.0)
    restricted_visual_sources: list[str] = Field(default_factory=list)
    palette: BrandPalette = Field(default_factory=BrandPalette)
    show_chapter_bar: bool = Field(default=True)
    enable_avatar_audio_ring: bool = Field(default=True)
    enable_intro_chime: bool = Field(default=True)
    enable_page_turn_sfx: bool = Field(default=True)
    enable_remotion_data_cards: bool = Field(default=False)
    max_remotion_cards_per_episode: int = Field(default=2, ge=0, le=4)
    host_avatar_path: Optional[str] = Field(default=None)

    single_opening_template: str = Field(
        default="欢迎收看本期{show_name}。先来看{spoken_title}。",
    )
    episode_opening_template: str = Field(
        default="欢迎收看本期{show_name}，先来看第一条。{spoken_title}。",
    )
    topic_transition_template: str = Field(
        default="再来看下一条消息，{spoken_title}。",
    )
    closing_template: str = Field(
        default="好的，本期{show_name}就是这些，我们下期再见。",
    )

    feature_max_claims: int = Field(default=12, ge=1)
    brief_max_claims: int = Field(default=10, ge=1)
    story_target_chars_min: int = Field(default=220, ge=60)
    story_target_chars_max: int = Field(default=450, ge=200)
    include_stance_shifts: bool = Field(default=False)
    include_core_question: bool = Field(default=False)

    tts_engine: Literal["qwen3_tts", "indextts25", "omnivoice"] = Field(default="qwen3_tts")
    tts_ref_wav: Optional[str] = Field(default=None)
    tts_ref_text: Optional[str] = Field(default=None)
    tts_blend_ref_wav: Optional[str] = Field(default=None)
    tts_blend_ref_text: Optional[str] = Field(default=None)
    tts_blend_weight: float = Field(default=0.0, ge=0.0, le=1.0)
    tts_temperature: float = Field(default=0.45, gt=0.0, le=1.5)
    tts_subtalker_temperature: float = Field(default=0.40, gt=0.0, le=1.5)
    tts_x_vector_only: bool = Field(default=False)
    tts_top_p: Optional[float] = Field(default=None, gt=0.0, le=1.0)
    tts_duration_factor: Optional[float] = Field(default=None, gt=0.5, lt=1.6)
    tts_style_instruct: Optional[str] = Field(default=None)
    asr_engine: Literal["auto", "qwen3", "whisper"] = Field(default="auto")
    tts_voice: str = Field(default="female_news_low")
    tts_speed: float = Field(default=0.84, gt=0.4, lt=1.8)
    tts_pause_ms: int = Field(default=260, ge=0)
    tts_chapter_pause_ms: int = Field(default=580, ge=0)
    target_wpm_min: int = Field(default=240, ge=120)
    target_wpm_max: int = Field(default=300, ge=180)


REFERENCE_PROFILE = ShowProfile(
    profile_id="reference",
    show_name="参考信息",
    header_subtitle="公开信源读报",
    badge_title="参考信息",
    badge_subtitle="CITELINE",
    single_opening_template="欢迎收看本期{show_name}。先来看{spoken_title}。",
    episode_opening_template="欢迎收看本期{show_name}，先来看第一条。{spoken_title}。",
    topic_transition_template="再来看下一条消息，{spoken_title}。",
    closing_template="好的，本期{show_name}就是这些，我们下期再见。",
    feature_max_claims=12,
    brief_max_claims=10,
    story_target_chars_min=380,
    story_target_chars_max=780,
    include_stance_shifts=False,
    include_core_question=False,
    tts_speed=0.84,
    tts_pause_ms=260,
    target_wpm_min=240,
    target_wpm_max=300,
)


DEEP_DIVE_PROFILE = ShowProfile(
    profile_id="deep_dive",
    show_name="深度读报",
    header_subtitle="长线议题拆解",
    badge_title="深度读报",
    badge_subtitle="CITELINE",
    visual_theme="deep_dive_night",
    show_chapter_bar=False,
    enable_intro_chime=True,
    enable_page_turn_sfx=False,
    single_opening_template="大家好，欢迎收看本期{show_name}。今天我们重点拆解{spoken_title}。",
    episode_opening_template="大家好，欢迎收看本期{show_name}。我们先从{spoken_title}谈起。",
    topic_transition_template="接下来把视线转向另一个值得深挖的议题，{spoken_title}。",
    closing_template="感谢大家收看，本期{show_name}到此结束，我们下期再见。",
    feature_max_claims=20,
    brief_max_claims=8,
    include_stance_shifts=True,
    include_core_question=True,
    tts_speed=0.78,
    tts_pause_ms=320,
    target_wpm_min=205,
    target_wpm_max=270,
)


BUILTIN_PROFILES: dict[str, ShowProfile] = {
    "reference": REFERENCE_PROFILE,
    "deep_dive": DEEP_DIVE_PROFILE,
}


def load_show_profile(spec: Optional[str | Path] = None) -> ShowProfile:
    """Resolve a built-in profile name ('reference' / 'deep_dive') or load from YAML/JSON."""
    if spec is None:
        return REFERENCE_PROFILE.model_copy()
    spec_str = str(spec).strip()
    if spec_str in BUILTIN_PROFILES:
        return BUILTIN_PROFILES[spec_str].model_copy()
    path = Path(spec_str)
    if path.is_file():
        raw = path.read_text(encoding="utf-8")
        data = json.loads(raw) if path.suffix.lower() == ".json" else yaml.safe_load(raw)
        return ShowProfile.model_validate(data or {})
    raise ValueError(
        f"Unknown show profile {spec!r}. Expected one of {sorted(BUILTIN_PROFILES)} or an existing YAML/JSON file."
    )
