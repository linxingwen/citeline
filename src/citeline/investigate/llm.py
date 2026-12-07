"""Pluggable LLM client protocol and OpenAI-compatible implementation."""

from __future__ import annotations

import inspect
import json
from typing import Any, Optional, Protocol
from urllib.parse import urlparse

import httpx


class LLMClient(Protocol):
    """Protocol for structured JSON completion used by Investigator."""

    def complete_json(self, *, system_prompt: str, user_prompt: str) -> dict[str, Any]: ...


def _is_loopback(url: str) -> bool:
    host = (urlparse(url).hostname or "").lower()
    return host in ("localhost", "127.0.0.1", "::1")


class OpenAICompatibleClient:
    """Lazy-importing OpenAI-compatible client (supports DeepSeek, Qwen, Ollama, OpenAI, etc.)."""

    def __init__(self, *, base_url: str, api_key: str, model: str, temperature: float = 0.0) -> None:
        if not base_url or not api_key or not model:
            raise ValueError("base_url, api_key, and model must all be non-empty")
        self.base_url = base_url
        self.api_key = api_key
        self.model = model
        self.temperature = temperature

    def complete_json(
        self,
        *,
        system_prompt: str,
        user_prompt: str,
        json_schema: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        from openai import OpenAI  # pragma: no cover - requires live SDK call

        http_client = httpx.Client(trust_env=False, timeout=120.0) if _is_loopback(self.base_url) else None
        extra_kwargs: dict[str, Any] = {}
        if _is_loopback(self.base_url):
            extra_kwargs["extra_body"] = {"options": {"num_ctx": 12288}}
        try:
            client = OpenAI(base_url=self.base_url, api_key=self.api_key, http_client=http_client)
            fmt: dict[str, Any] = (
                {
                    "type": "json_schema",
                    "json_schema": {
                        "name": "citeline_brief",
                        "schema": json_schema,
                    },
                }
                if json_schema is not None
                else {"type": "json_object"}
            )
            try:
                response = client.chat.completions.create(
                    model=self.model,
                    temperature=self.temperature,
                    response_format=fmt,  # type: ignore[arg-type]
                    messages=[
                        {"role": "system", "content": system_prompt},
                        {"role": "user", "content": user_prompt},
                    ],
                    **extra_kwargs,
                )
            except Exception:
                if json_schema is None:
                    raise
                response = client.chat.completions.create(
                    model=self.model,
                    temperature=self.temperature,
                    response_format={"type": "json_object"},
                    messages=[
                        {"role": "system", "content": system_prompt},
                        {"role": "user", "content": user_prompt},
                    ],
                    **extra_kwargs,
                )
            content = response.choices[0].message.content or "{}"
            return dict(json.loads(content))
        finally:
            if http_client is not None:
                http_client.close()


class FallbackLLMClient:
    """Try each LLM client in order and return the first successful JSON completion.

    Lets a local model (e.g. Ollama) fail over to a cloud OpenAI-compatible endpoint
    without changing any caller. Exposes `json_schema` so schema-aware callers keep working.
    """

    def __init__(self, clients: list[Any]) -> None:
        if not clients:
            raise ValueError("FallbackLLMClient requires at least one client")
        self.clients = list(clients)
        self.last_used_index: Optional[int] = None
        self.last_errors: list[str] = []

    def complete_json(
        self,
        *,
        system_prompt: str,
        user_prompt: str,
        json_schema: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        self.last_errors = []
        for idx, client in enumerate(self.clients):
            kwargs: dict[str, Any] = {"system_prompt": system_prompt, "user_prompt": user_prompt}
            if json_schema is not None and "json_schema" in inspect.signature(client.complete_json).parameters:
                kwargs["json_schema"] = json_schema
            try:
                result = client.complete_json(**kwargs)
            except Exception as exc:  # noqa: BLE001 - fail over to the next endpoint
                self.last_errors.append(f"#{idx}: {type(exc).__name__}: {exc}")
                continue
            self.last_used_index = idx
            return result
        raise RuntimeError("All LLM endpoints failed: " + " | ".join(self.last_errors))


def build_llm_client(cfg: Any) -> Optional[Any]:
    """Build primary (+ optional fallback) LLM client from CitelineConfig; None when unconfigured."""
    clients: list[Any] = []
    if cfg.llm_base_url and cfg.llm_api_key and cfg.llm_model:
        clients.append(
            OpenAICompatibleClient(base_url=cfg.llm_base_url, api_key=cfg.llm_api_key, model=cfg.llm_model)
        )
    fb_url = getattr(cfg, "llm_fallback_base_url", "")
    fb_key = getattr(cfg, "llm_fallback_api_key", "")
    fb_model = getattr(cfg, "llm_fallback_model", "")
    if fb_url and fb_key and fb_model:
        clients.append(OpenAICompatibleClient(base_url=fb_url, api_key=fb_key, model=fb_model))
    if not clients:
        return None
    return clients[0] if len(clients) == 1 else FallbackLLMClient(clients)


def build_synth_llm_client(cfg: Any) -> Optional[Any]:
    """Build Stage-3 synthesis LLM client (dedicated CITELINE_SYNTH_LLM_* if configured, else primary client)."""
    s_url = getattr(cfg, "synth_llm_base_url", "")
    s_key = getattr(cfg, "synth_llm_api_key", "")
    s_model = getattr(cfg, "synth_llm_model", "")
    primary = build_llm_client(cfg)
    if s_url and s_key and s_model:
        synth = OpenAICompatibleClient(base_url=s_url, api_key=s_key, model=s_model)
        return FallbackLLMClient([synth, primary]) if primary is not None else synth
    return primary
