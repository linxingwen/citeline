"""On-demand read-only Agent Reach (agent-reach==1.6.1) collector adapter for 01_collect."""

from __future__ import annotations

import importlib.util
import json
import shutil
import subprocess
import sys
from datetime import datetime, timezone
from typing import Any, Callable, Optional

from citeline.collect.http_adapters import parse_timestamp
from citeline.schema.models import ActorLevel, Channel, UnifiedItem

_READONLY_ACTIONS = frozenset(
    {
        "read",
        "search",
        "hot",
        "subtitle",
        "transcribe",
        "tweets",
        "thread",
        "profile",
        "comments",
        "quote",
        "hot_posts",
        "hot_stocks",
        "node",
        "user",
        "subreddit",
        "jobs",
        "posts",
    }
)
_STOP_ERROR_CODES = frozenset({"PLATFORM_BLOCKED", "RATE_LIMITED", "NEED_LOGIN", "BUSY"})

_CHANNEL_MAP: dict[str, Channel] = {
    "bilibili": Channel.SHORT_VIDEO,
    "youtube": Channel.SHORT_VIDEO,
    "xiaoyuzhou": Channel.SHORT_VIDEO,
    "twitter": Channel.WEIBO,
    "xiaohongshu": Channel.WEIBO,
    "reddit": Channel.WEIBO,
    "v2ex": Channel.WEIBO,
    "xueqiu": Channel.WEIBO,
    "facebook": Channel.WEIBO,
    "instagram": Channel.WEIBO,
    "github": Channel.NEWS_APP,
    "web": Channel.NEWS_APP,
    "linkedin": Channel.NEWS_APP,
    "boss": Channel.NEWS_APP,
}


class AgentReachError(RuntimeError):
    """Structured error surfaced from an agent-reach JSON response (never retried on block/login/rate-limit)."""

    def __init__(
        self,
        message: str,
        *,
        code: str = "UPSTREAM_BROKEN",
        hint: str = "",
        retry_after_seconds: Optional[int] = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.hint = hint
        self.retry_after_seconds = retry_after_seconds

    @property
    def must_stop(self) -> bool:
        return self.code in _STOP_ERROR_CODES


def resolve_agent_reach_command(
    *,
    which_fn: Callable[[str], Optional[str]] = shutil.which,
    find_spec_fn: Callable[[str], Any] = importlib.util.find_spec,
) -> Optional[list[str]]:
    """Resolve `agent-reach` CLI or module invocation without polluting global base environments."""
    exe = which_fn("agent-reach")
    if exe:
        return [exe]
    if find_spec_fn("agent_reach") is not None:
        return [sys.executable, "-m", "agent_reach"]
    return None


def _parse_json_line(stdout: str) -> dict[str, Any]:
    text = (stdout or "").strip()
    if not text:
        raise AgentReachError("agent-reach returned empty output", code="UPSTREAM_BROKEN")
    for line in reversed(text.splitlines()):
        s = line.strip()
        if s.startswith("{") and s.endswith("}"):
            try:
                return dict(json.loads(s))
            except json.JSONDecodeError:
                continue
    raise AgentReachError(f"agent-reach returned non-JSON output: {text[:160]}", code="UPSTREAM_BROKEN")


class AgentReachAdapter:
    """On-demand, read-only adapter wrapping `agent-reach==1.6.1` CLI into Citeline UnifiedItems."""

    def __init__(
        self,
        *,
        name: str = "AgentReach",
        default_channel: str = "web",
        default_query: str = "",
        default_action: str = "search",
        limit: int = 5,
        backend: Optional[str] = None,
        actor_level: ActorLevel = ActorLevel.INDIVIDUAL,
        timeout_s: float = 60.0,
        run_fn: Callable[..., Any] = subprocess.run,
        which_fn: Callable[[str], Optional[str]] = shutil.which,
        find_spec_fn: Callable[[str], Any] = importlib.util.find_spec,
    ) -> None:
        self.name = name
        self.default_channel = default_channel
        self.default_query = default_query
        self.default_action = default_action
        self.limit = limit
        self.backend = backend
        self.actor_level = actor_level
        self.timeout_s = timeout_s
        self._run_fn = run_fn
        self._which_fn = which_fn
        self._find_spec_fn = find_spec_fn

    def _base_cmd(self) -> list[str]:
        cmd = resolve_agent_reach_command(which_fn=self._which_fn, find_spec_fn=self._find_spec_fn)
        if not cmd:
            raise AgentReachError(
                "agent-reach is not installed in the active Python environment. "
                "Install it in your project venv via `pip install agent-reach==1.6.1` (or `pip install -e .[reach]`).",
                code="NEED_SETUP",
                hint="pip install agent-reach==1.6.1",
            )
        return cmd

    def _run_json(self, argv_tail: list[str]) -> dict[str, Any]:
        cmd = [*self._base_cmd(), *argv_tail]
        try:
            proc = self._run_fn(
                cmd,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=self.timeout_s,
            )
        except subprocess.TimeoutExpired as exc:
            raise AgentReachError(f"agent-reach timed out after {self.timeout_s}s", code="TIMEOUT") from exc

        stdout = getattr(proc, "stdout", "") or ""
        stderr = getattr(proc, "stderr", "") or ""
        if stdout.strip():
            payload = _parse_json_line(stdout)
            if payload.get("ok") is False:
                err = payload.get("error") if isinstance(payload.get("error"), dict) else {}
                code = str(err.get("code") or "UPSTREAM_BROKEN").strip()
                msg = str(err.get("message") or stderr or "agent-reach request failed").strip()
                hint = str(err.get("hint") or "").strip()
                retry_after = err.get("retry_after_seconds")
                raise AgentReachError(
                    f"[{code}] {msg}" + (f" (hint: {hint})" if hint else ""),
                    code=code,
                    hint=hint,
                    retry_after_seconds=int(retry_after) if isinstance(retry_after, (int, float)) else None,
                )
            return payload

        if getattr(proc, "returncode", 1) != 0:
            raise AgentReachError(
                f"agent-reach exited with code {getattr(proc, 'returncode', 1)}: {stderr[:220]}",
                code="UPSTREAM_BROKEN",
            )
        raise AgentReachError("agent-reach produced empty response", code="UPSTREAM_BROKEN")

    def _items_from_payload(
        self,
        payload: dict[str, Any],
        *,
        platform: str,
        fallback_url: str = "",
        actor_level: Optional[ActorLevel] = None,
    ) -> list[UnifiedItem]:
        now = datetime.now(timezone.utc)
        eff_level = actor_level or self.actor_level
        citeline_channel = _CHANNEL_MAP.get(platform.lower(), Channel.NEWS_APP)
        raw_items = payload.get("items") or []
        if not isinstance(raw_items, list):
            return []

        results: list[UnifiedItem] = []
        for entry in raw_items:
            if not isinstance(entry, dict):
                continue
            title = str(entry.get("title") or "").strip()
            text = str(entry.get("text") or "").strip()
            url = str(entry.get("url") or fallback_url).strip()
            author = str(entry.get("author") or "").strip()
            body = text or title
            if not body or not url:
                continue
            pub_dt = parse_timestamp(entry.get("published_at"), now)
            if platform.lower() == "web" and not author:
                from citeline.produce.evidence_shot import resolve_source_name_from_url

                resolved_src = resolve_source_name_from_url(url)
                src_label = resolved_src or f"AgentReach-{platform}"
            else:
                src_label = f"AgentReach-{platform}" + (f"-{author}" if author else "")
            results.append(
                UnifiedItem.create(
                    channel=citeline_channel,
                    actor_level=eff_level,
                    source_name=src_label,
                    published_at=pub_dt,
                    collected_at=now,
                    url=url,
                    title=title or None,
                    raw_text=body,
                )
            )
        return results

    def read_url(
        self,
        url: str,
        *,
        backend: Optional[str] = None,
        actor_level: Optional[ActorLevel] = None,
    ) -> list[UnifiedItem]:
        """On-demand read of a single platform URL via `agent-reach read <url>`."""
        clean_url = (url or "").strip()
        if not clean_url:
            raise AgentReachError("URL must not be empty", code="BAD_INPUT")
        argv = ["read", clean_url]
        eff_backend = backend or self.backend
        if eff_backend:
            argv.extend(["--backend", eff_backend])
        payload = self._run_json(argv)
        platform = str(payload.get("channel") or "web").strip() or "web"
        return self._items_from_payload(payload, platform=platform, fallback_url=clean_url, actor_level=actor_level)

    def search(
        self,
        channel: str,
        query: str,
        *,
        action: str = "search",
        limit: int = 5,
        backend: Optional[str] = None,
        actor_level: Optional[ActorLevel] = None,
    ) -> list[UnifiedItem]:
        """On-demand read-only platform search/query via `agent-reach <channel> <action> <query>`."""
        act = (action or "search").strip().lower()
        if act not in _READONLY_ACTIONS:
            raise AgentReachError(
                f"Blocked non-readonly action {action!r}; AgentReachAdapter is strictly read-only.",
                code="BAD_INPUT",
            )
        ch = (channel or "").strip().lower()
        q = (query or "").strip()
        if not ch:
            raise AgentReachError("channel must not be empty", code="BAD_INPUT")
        argv = [ch, act]
        if q:
            argv.append(q)
        if limit > 0 and act in ("search", "hot", "hot_posts", "hot_stocks", "tweets", "posts"):
            argv.extend(["--limit", str(limit)])
        eff_backend = backend or self.backend
        if eff_backend:
            argv.extend(["--backend", eff_backend])
        payload = self._run_json(argv)
        return self._items_from_payload(payload, platform=ch, actor_level=actor_level)

    def fetch(self) -> list[UnifiedItem]:
        """Implement CollectorAdapter protocol for optional on-demand YAML subscriptions."""
        if self.default_action == "read":
            return self.read_url(self.default_query)
        return self.search(
            self.default_channel,
            self.default_query,
            action=self.default_action,
            limit=self.limit,
        )
