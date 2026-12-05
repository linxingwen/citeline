"""Pluggable LLM client protocol and OpenAI-compatible implementation."""

from __future__ import annotations

import json
from typing import Any, Protocol


class LLMClient(Protocol):
    """Protocol for structured JSON completion used by Investigator."""

    def complete_json(self, *, system_prompt: str, user_prompt: str) -> dict[str, Any]: ...


class OpenAICompatibleClient:
    """Lazy-importing OpenAI-compatible client (supports DeepSeek, Qwen, OpenAI, etc.)."""

    def __init__(self, *, base_url: str, api_key: str, model: str, temperature: float = 0.0) -> None:
        if not base_url or not api_key or not model:
            raise ValueError("base_url, api_key, and model must all be non-empty")
        self.base_url = base_url
        self.api_key = api_key
        self.model = model
        self.temperature = temperature

    def complete_json(self, *, system_prompt: str, user_prompt: str) -> dict[str, Any]:
        from openai import OpenAI  # pragma: no cover - requires live SDK call

        client = OpenAI(base_url=self.base_url, api_key=self.api_key)
        response = client.chat.completions.create(
            model=self.model,
            temperature=self.temperature,
            response_format={"type": "json_object"},
            messages=[
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
        )
        content = response.choices[0].message.content or "{}"
        return dict(json.loads(content))
