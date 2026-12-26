"""Environment and YAML configuration loaders for Citeline."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import BaseModel, Field

from citeline.schema.models import ActorLevel, Channel


def load_dotenv(path: Path | str = ".env") -> dict[str, str]:
    """Load KEY=VALUE pairs from a .env file without overriding existing os.environ."""
    env_path = Path(path)
    loaded: dict[str, str] = {}
    if not env_path.is_file():
        return loaded
    for raw_line in env_path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in ('"', "'"):
            value = value[1:-1]
        if key and key not in os.environ:
            os.environ[key] = value
            loaded[key] = value
    return loaded


@dataclass(frozen=True)
class CitelineConfig:
    """Runtime service endpoints and directories loaded from environment variables."""

    data_dir: Path = Path("./data")
    profiles_dir: Path = Path("./profiles")
    dailyhot_url: str = "http://localhost:6688"
    wewerss_url: str = "http://localhost:8001"
    rsshub_url: str = "http://localhost:1200"
    bilinote_url: str = "http://127.0.0.1:8483"
    llm_base_url: str = ""
    llm_api_key: str = ""
    llm_model: str = ""
    llm_timeout_sec: float = 180.0
    llm_reasoning_effort: str = ""
    llm_start_hint: str = ""
    llm_fallback_base_url: str = ""
    llm_fallback_api_key: str = ""
    llm_fallback_model: str = ""
    synth_llm_base_url: str = ""
    synth_llm_api_key: str = ""
    synth_llm_model: str = ""
    cloud_llm_base_url: str = ""
    cloud_llm_api_key: str = ""
    cloud_llm_models: tuple[str, ...] = ()
    cloud_llm_label: str = "Cloud"
    transcript_backend: str = "auto"
    ytdlp_cookies_from_browser: str = ""

    @classmethod
    def from_env(cls, env_file: Path | str = ".env") -> "CitelineConfig":
        load_dotenv(env_file)
        return cls(
            data_dir=Path(os.getenv("CITELINE_DATA_DIR", "./data")),
            profiles_dir=Path(os.getenv("CITELINE_PROFILES_DIR", "./profiles")),
            dailyhot_url=os.getenv("CITELINE_DAILYHOT_URL", "http://localhost:6688"),
            wewerss_url=os.getenv("CITELINE_WEWERSS_URL", "http://localhost:8001"),
            rsshub_url=os.getenv("CITELINE_RSSHUB_URL", "http://localhost:1200"),
            bilinote_url=os.getenv("CITELINE_BILINOTE_URL", "http://127.0.0.1:8483"),
            llm_base_url=os.getenv("CITELINE_LLM_BASE_URL", ""),
            llm_api_key=os.getenv("CITELINE_LLM_API_KEY", ""),
            llm_model=os.getenv("CITELINE_LLM_MODEL", ""),
            llm_timeout_sec=float(os.getenv("CITELINE_LLM_TIMEOUT_SEC", "180") or "180"),
            llm_reasoning_effort=os.getenv("CITELINE_LLM_REASONING_EFFORT", "").strip().lower(),
            llm_start_hint=os.getenv("CITELINE_LLM_START_HINT", "").strip(),
            llm_fallback_base_url=os.getenv("CITELINE_LLM_FALLBACK_BASE_URL", ""),
            llm_fallback_api_key=os.getenv("CITELINE_LLM_FALLBACK_API_KEY", ""),
            llm_fallback_model=os.getenv("CITELINE_LLM_FALLBACK_MODEL", ""),
            synth_llm_base_url=os.getenv("CITELINE_SYNTH_LLM_BASE_URL", ""),
            synth_llm_api_key=os.getenv("CITELINE_SYNTH_LLM_API_KEY", ""),
            synth_llm_model=os.getenv("CITELINE_SYNTH_LLM_MODEL", ""),
            cloud_llm_base_url=os.getenv("CITELINE_CLOUD_LLM_BASE_URL", "").strip(),
            cloud_llm_api_key=os.getenv("CITELINE_CLOUD_LLM_API_KEY", "").strip(),
            cloud_llm_models=tuple(
                m.strip()
                for m in os.getenv("CITELINE_CLOUD_LLM_MODELS", "").split(",")
                if m.strip()
            ),
            cloud_llm_label=os.getenv("CITELINE_CLOUD_LLM_LABEL", "Cloud").strip() or "Cloud",
            transcript_backend=os.getenv("CITELINE_TRANSCRIPT_BACKEND", "auto"),
            ytdlp_cookies_from_browser=os.getenv("CITELINE_YTDLP_COOKIES_FROM_BROWSER", ""),
        )


class SourceConfig(BaseModel):
    """Single source subscription entry from YAML config."""

    name: str = Field(..., min_length=1)
    channel: Channel
    actor_level: ActorLevel
    adapter: str = Field(..., min_length=1)
    endpoint: str = Field(..., min_length=1)
    base_url: str | None = None
    enabled: bool = True
    location_hint: str | None = None
    source_tier: Literal["primary_record", "serious_media", "vertical_community", "overseas_reference"] = "serious_media"
    visual_compliance: Literal["allow", "verify_only"] = "allow"
    seat: Literal["mainstream", "primary_vertical"] = "mainstream"


def load_sources_config(path: Path | str) -> list[SourceConfig]:
    """Load source definitions from a YAML file."""
    raw: dict[str, Any] = yaml.safe_load(Path(path).read_text(encoding="utf-8")) or {}
    entries = raw.get("sources") or []
    return [SourceConfig.model_validate(entry) for entry in entries]


def load_keyword_pools(path: Path | str) -> dict[str, list[str]]:
    """Load named keyword pools from a YAML file."""
    raw: dict[str, Any] = yaml.safe_load(Path(path).read_text(encoding="utf-8")) or {}
    pools = raw.get("keyword_pools") or {}
    result: dict[str, list[str]] = {}
    for pool_name, body in pools.items():
        keywords = (body or {}).get("keywords") or []
        result[str(pool_name)] = [str(kw) for kw in keywords if str(kw).strip()]
    return result
