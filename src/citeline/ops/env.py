"""Isolated single-process direct-connect environment helpers (zero system proxy mutation)."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Optional

_PROXY_ENV_KEYS = (
    "HTTP_PROXY",
    "HTTPS_PROXY",
    "ALL_PROXY",
    "http_proxy",
    "https_proxy",
    "all_proxy",
)

DIRECT_BROWSER_ARGS: tuple[str, ...] = (
    "--no-proxy-server",
    "--proxy-server=direct://",
    "--proxy-bypass-list=*",
)


def clean_direct_env(base_env: Optional[dict[str, str]] = None) -> dict[str, str]:
    """Return a copy of env with all proxy variables stripped and NO_PROXY=* for domestic creator backends."""
    env = dict(os.environ if base_env is None else base_env)
    for k in _PROXY_ENV_KEYS:
        env.pop(k, None)
    env["NO_PROXY"] = "*"
    env["no_proxy"] = "*"
    return env


def resolve_ops_state_dir(data_dir: Optional[Path] = None) -> Path:
    """Return gitignored local directory for creator cookies, publish locks, screenshots, and analytics."""
    base = Path(data_dir) if data_dir is not None else Path("data")
    state_dir = base / "ops_state"
    state_dir.mkdir(parents=True, exist_ok=True)
    return state_dir
