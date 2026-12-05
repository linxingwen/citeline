"""Pluggable LLM client protocol and OpenAI-compatible implementation."""

from __future__ import annotations

import json
from typing import Any, Protocol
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
