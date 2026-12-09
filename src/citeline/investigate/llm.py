"""Pluggable LLM client protocol and OpenAI-compatible implementation."""

from __future__ import annotations

import inspect
import json
import re
import sys
import time
from typing import Any, Optional, Protocol
from urllib.parse import urlparse

import httpx


class LLMClient(Protocol):
    """Protocol for structured JSON completion used by Investigator."""

    def complete_json(self, *, system_prompt: str, user_prompt: str) -> dict[str, Any]: ...


def _is_loopback(url: str) -> bool:
    host = (urlparse(url).hostname or "").lower()
    return host in ("localhost", "127.0.0.1", "::1")


def _is_ollama_endpoint(url: str) -> bool:
    parsed = urlparse(url)
    return _is_loopback(url) and (parsed.port == 11434)


def _is_atomic_local_endpoint(url: str) -> bool:
    """Detect non-Ollama local OpenAI-compatible inference engines (e.g. Atomic Engine on 8080)."""
    return _is_loopback(url) and not _is_ollama_endpoint(url)


_VALID_REASONING_EFFORTS = frozenset({"none", "off", "low", "high", "xhigh"})
_JSON_FENCE_RE = re.compile(r"```(?:json)?\s*(\{.*\})\s*```", re.DOTALL)


def _repair_json_text(raw: str) -> str:
    """Repair common LLM JSON glitches: trailing commas and unescaped ASCII quotes inside Chinese strings."""
    # 1) Remove trailing commas before } or ]
    s = re.sub(r",(\s*[}\]])", r"\1", raw)
    # 2) Escape ASCII quotes flanked by CJK/punctuation inside string values (not JSON structural delimiters)
    out: list[str] = []
    in_str = False
    escaped = False
    n = len(s)
    for i, ch in enumerate(s):
        if escaped:
            out.append(ch)
            escaped = False
            continue
        if ch == "\\":
            out.append(ch)
            escaped = True
            continue
        if ch == '"':
            if not in_str:
                in_str = True
                out.append(ch)
            else:
                # Look ahead past whitespace for valid JSON string-closing delimiters
                j = i + 1
                while j < n and s[j] in " \t\r\n":
                    j += 1
                if j >= n or s[j] in (",", "}", "]", ":"):
                    in_str = False
                    out.append(ch)
                else:
                    # Unescaped inner quote inside string value -> escape it
                    out.append('\\"')
        else:
            out.append(ch)
    return "".join(out)


def _salvage_truncated_json(raw: str) -> str | None:
    """Salvage a truncated JSON object (e.g. cut off mid-claim by max_tokens) by closing open brackets."""
    s = raw.strip()
    if not s.startswith("{"):
        return None
    # Walk backwards to find the last complete '}' inside a claims array or object
    idx = s.rfind("}")
    while idx > 0:
        prefix = s[: idx + 1]
        # Count unclosed brackets outside strings
        stack: list[str] = []
        in_str = False
        esc = False
        for ch in prefix:
            if esc:
                esc = False
                continue
            if ch == "\\":
                esc = True
                continue
            if ch == '"':
                in_str = not in_str
                continue
            if in_str:
                continue
            if ch in "{[":
                stack.append("}" if ch == "{" else "]")
            elif ch in "}]" and stack and stack[-1] == ch:
                stack.pop()
        candidate = prefix + "".join(reversed(stack))
        try:
            parsed = json.loads(_repair_json_text(candidate))
            if isinstance(parsed, dict) and parsed:
                return candidate
        except json.JSONDecodeError:
            idx = s.rfind("}", 0, idx)
    return None


def _extract_json_object(content: str) -> dict[str, Any]:
    """Robustly parse a JSON object from model output (tolerating fences, trailing commas, unescaped quotes, and truncation)."""
    text = (content or "").strip()
    if not text:
        return {}
    candidates = [text]
    m = _JSON_FENCE_RE.search(text)
    if m:
        candidates.append(m.group(1).strip())
    start = text.find("{")
    end = text.rfind("}")
    if start != -1 and end > start:
        candidates.append(text[start : end + 1])

    for cand in candidates:
        for attempt in (cand, _repair_json_text(cand)):
            try:
                parsed = json.loads(attempt)
                if isinstance(parsed, dict):
                    return dict(parsed)
            except json.JSONDecodeError:
                continue

    if start != -1:
        salvaged = _salvage_truncated_json(text[start:])
        if salvaged:
            parsed = json.loads(_repair_json_text(salvaged))
            if isinstance(parsed, dict):
                return dict(parsed)
    raise ValueError(f"Could not extract valid JSON object from response: {text[:160]}")


def list_openai_models(
    base_url: str,
    *,
    api_key: str = "",
    timeout_sec: float = 5.0,
) -> list[str]:
    """Query GET <base_url>/models and return all advertised model IDs."""
    if not base_url:
        return []
    models_url = base_url.rstrip("/") + "/models"
    headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
    with httpx.Client(trust_env=not _is_loopback(base_url), timeout=timeout_sec) as client:
        resp = client.get(models_url, headers=headers)
        resp.raise_for_status()
        data = resp.json().get("data") or []
        return [str(entry["id"]).strip() for entry in data if isinstance(entry, dict) and entry.get("id")]


def resolve_openai_model_id(
    base_url: str,
    configured_model: str,
    *,
    api_key: str = "",
    timeout_sec: float = 5.0,
) -> str:
    """Resolve 'auto' model ID by querying GET <base_url>/models on OpenAI-compatible servers."""
    if configured_model.strip().lower() != "auto":
        return configured_model.strip()
    ids = list_openai_models(base_url, api_key=api_key, timeout_sec=timeout_sec)
    if ids:
        return ids[0]
    raise RuntimeError(f"No loaded model returned by {base_url.rstrip('/')}/models")


class OpenAICompatibleClient:
    """Lazy-importing OpenAI-compatible client (supports Atomic Engine, DeepSeek, Qwen, Ollama, OpenAI, etc.)."""

    def __init__(
        self,
        *,
        base_url: str,
        api_key: str,
        model: str,
        temperature: float = 0.0,
        timeout_sec: float = 180.0,
        reasoning_effort: str = "",
    ) -> None:
        if not base_url or not api_key or not model:
            raise ValueError("base_url, api_key, and model must all be non-empty")
        effort = (reasoning_effort or "").strip().lower()
        if effort and effort not in _VALID_REASONING_EFFORTS:
            raise ValueError(
                f"Unsupported reasoning_effort={effort!r}; expected one of {sorted(_VALID_REASONING_EFFORTS)}"
            )
        self.base_url = base_url
        self.api_key = api_key
        self.model = model
        self.temperature = temperature
        self.timeout_sec = max(10.0, float(timeout_sec))
        self.reasoning_effort = effort
        self._resolved_model: Optional[str] = None

    def _effective_model(self) -> str:
        if self._resolved_model:
            return self._resolved_model
        self._resolved_model = resolve_openai_model_id(
            self.base_url,
            self.model,
            api_key=self.api_key,
        )
        return self._resolved_model

    def complete_json(
        self,
        *,
        system_prompt: str,
        user_prompt: str,
        json_schema: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        from openai import OpenAI  # pragma: no cover - requires live SDK call

        http_client = (
            httpx.Client(trust_env=False, timeout=self.timeout_sec)
            if _is_loopback(self.base_url)
            else httpx.Client(timeout=self.timeout_sec)
        )
        extra_body: dict[str, Any] = {}
        if _is_ollama_endpoint(self.base_url):
            extra_body["options"] = {"num_ctx": 12288}
        if self.reasoning_effort:
            extra_body["reasoning_effort"] = self.reasoning_effort
        extra_kwargs: dict[str, Any] = {"max_tokens": 8192}
        if extra_body:
            extra_kwargs["extra_body"] = extra_body
        model_id = self._effective_model()
        t0 = time.monotonic()
        prompt_chars = len(system_prompt) + len(user_prompt)
        print(f"[llm] calling {model_id} ({prompt_chars} chars)...", file=sys.stderr, flush=True)
        try:
            client = OpenAI(
                base_url=self.base_url,
                api_key=self.api_key,
                http_client=http_client,
                timeout=self.timeout_sec,
                max_retries=0,
            )
            messages = [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ]
            # Local Atomic Engine (strata-poly) can stall or return 502 on complex json_schema grammar;
            # use direct completion + robust JSON extraction/repair for fast, reliable local inference.
            if _is_atomic_local_endpoint(self.base_url):
                response = client.chat.completions.create(
                    model=model_id,
                    temperature=self.temperature,
                    messages=messages,
                    **extra_kwargs,
                )
            else:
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
                        model=model_id,
                        temperature=self.temperature,
                        response_format=fmt,  # type: ignore[arg-type]
                        messages=messages,
                        **extra_kwargs,
                    )
                except Exception:
                    if json_schema is not None:
                        try:
                            response = client.chat.completions.create(
                                model=model_id,
                                temperature=self.temperature,
                                response_format={"type": "json_object"},
                                messages=messages,
                                **extra_kwargs,
                            )
                        except Exception:
                            response = client.chat.completions.create(
                                model=model_id,
                                temperature=self.temperature,
                                messages=messages,
                                **extra_kwargs,
                            )
                    else:
                        response = client.chat.completions.create(
                            model=model_id,
                            temperature=self.temperature,
                            messages=messages,
                            **extra_kwargs,
                        )
            content = response.choices[0].message.content or "{}"
            elapsed = time.monotonic() - t0
            print(f"[llm] {model_id} done in {elapsed:.1f}s ({len(content)} chars)", file=sys.stderr, flush=True)
            return _extract_json_object(content)
        finally:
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
    timeout_sec = float(getattr(cfg, "llm_timeout_sec", 180.0) or 180.0)
    reasoning_effort = str(getattr(cfg, "llm_reasoning_effort", "") or "").strip().lower()
    if cfg.llm_base_url and cfg.llm_api_key and cfg.llm_model:
        clients.append(
            OpenAICompatibleClient(
                base_url=cfg.llm_base_url,
                api_key=cfg.llm_api_key,
                model=cfg.llm_model,
                timeout_sec=timeout_sec,
                reasoning_effort=reasoning_effort,
            )
        )
    fb_url = getattr(cfg, "llm_fallback_base_url", "")
    fb_key = getattr(cfg, "llm_fallback_api_key", "")
    fb_model = getattr(cfg, "llm_fallback_model", "")
    if fb_url and fb_key and fb_model:
        clients.append(
            OpenAICompatibleClient(
                base_url=fb_url,
                api_key=fb_key,
                model=fb_model,
                timeout_sec=timeout_sec,
            )
        )
    if not clients:
        return None
    return clients[0] if len(clients) == 1 else FallbackLLMClient(clients)


def build_synth_llm_client(cfg: Any) -> Optional[Any]:
    """Build Stage-3 synthesis LLM client (dedicated CITELINE_SYNTH_LLM_* if configured, else primary client)."""
    s_url = getattr(cfg, "synth_llm_base_url", "")
    s_key = getattr(cfg, "synth_llm_api_key", "")
    s_model = getattr(cfg, "synth_llm_model", "")
    timeout_sec = float(getattr(cfg, "llm_timeout_sec", 180.0) or 180.0)
    primary = build_llm_client(cfg)
    if s_url and s_key and s_model:
        synth = OpenAICompatibleClient(
            base_url=s_url,
            api_key=s_key,
            model=s_model,
            timeout_sec=timeout_sec,
        )
        return FallbackLLMClient([synth, primary]) if primary is not None else synth
    return primary
