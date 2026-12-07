"""Offline unit tests for on-demand read-only AgentReachAdapter (agent-reach==1.6.1) and probe."""

from __future__ import annotations

import json
import subprocess
from types import SimpleNamespace
from typing import Any

import pytest

from citeline.collect.agent_reach_adapter import AgentReachAdapter, AgentReachError
from citeline.runtime_deps import probe_agent_reach
from citeline.schema.models import ActorLevel, Channel


def test_agent_reach_read_url_and_search_return_unified_items() -> None:
    calls: list[list[str]] = []

    def fake_run(cmd: list[str], **kwargs: Any) -> SimpleNamespace:
        calls.append(cmd)
        assert isinstance(cmd, list)
        if "read" in cmd:
            payload = {
                "ok": True,
                "channel": "bilibili",
                "items": [
                    {
                        "title": "地方财政专题解读",
                        "url": "https://www.bilibili.com/video/BV1demo123/",
                        "author": "官媒蓝V",
                        "published_at": "2026-12-06T08:00:00Z",
                        "text": "完整字幕与正文内容：2026年地方一般公共预算支出统计。",
                    }
                ],
            }
            return SimpleNamespace(returncode=0, stdout=json.dumps(payload, ensure_ascii=False), stderr="")
        payload = {
            "ok": True,
            "channel": "xueqiu",
            "items": [
                {
                    "title": "芯片并购深度复盘",
                    "url": "https://xueqiu.com/123/456",
                    "author": "行业研究员",
                    "published_at": "2026-12-07T02:00:00Z",
                    "text": "本次并购对价84亿元，标的公司核心毛利率为42%。",
                }
            ],
        }
        return SimpleNamespace(returncode=0, stdout=json.dumps(payload, ensure_ascii=False), stderr="")

    adapter = AgentReachAdapter(run_fn=fake_run, which_fn=lambda _: "agent-reach")
    read_items = adapter.read_url("https://www.bilibili.com/video/BV1demo123/", backend="public-web")
    assert len(read_items) == 1
    assert read_items[0].channel == Channel.SHORT_VIDEO
    assert read_items[0].source_name == "AgentReach-bilibili-官媒蓝V"
    assert "--backend" in calls[0] and "public-web" in calls[0]

    search_items = adapter.search("xueqiu", "芯片并购", limit=3, actor_level=ActorLevel.COMMERCIAL_MEDIA)
    assert len(search_items) == 1
    assert search_items[0].channel == Channel.WEIBO
    assert search_items[0].actor_level == ActorLevel.COMMERCIAL_MEDIA
    assert "--limit" in calls[1] and "3" in calls[1]


def test_agent_reach_blocks_write_actions_and_stops_on_login_or_block() -> None:
    adapter_readonly = AgentReachAdapter(
        run_fn=lambda *a, **kw: SimpleNamespace(returncode=0, stdout='{"ok": true, "items": []}', stderr=""),
        which_fn=lambda _: "agent-reach",
    )
    with pytest.raises(AgentReachError) as exc_write:
        adapter_readonly.search("xiaohongshu", "测试", action="post")
    assert exc_write.value.code == "BAD_INPUT"

    def _blocked_run(cmd: list[str], **kwargs: Any) -> SimpleNamespace:
        payload = {
            "ok": False,
            "error": {
                "code": "NEED_LOGIN",
                "message": "login required for xiaohongshu",
                "hint": "run agent-reach login xiaohongshu",
            },
        }
        return SimpleNamespace(returncode=1, stdout=json.dumps(payload), stderr="")

    adapter_login = AgentReachAdapter(run_fn=_blocked_run, which_fn=lambda _: "agent-reach")
    with pytest.raises(AgentReachError) as exc_login:
        adapter_login.search("xiaohongshu", "社区治理")
    assert exc_login.value.code == "NEED_LOGIN"
    assert exc_login.value.must_stop is True
    assert "agent-reach login" in exc_login.value.hint


def test_agent_reach_timeout_and_missing_dependency_errors() -> None:
    def _timeout_run(cmd: list[str], **kwargs: Any) -> Any:
        raise subprocess.TimeoutExpired(cmd=cmd, timeout=5)

    adapter_to = AgentReachAdapter(timeout_s=5.0, run_fn=_timeout_run, which_fn=lambda _: "agent-reach")
    with pytest.raises(AgentReachError) as exc_to:
        adapter_to.read_url("https://v2ex.com/t/123456")
    assert exc_to.value.code == "TIMEOUT"

    adapter_missing = AgentReachAdapter(which_fn=lambda _: None, find_spec_fn=lambda _: None)
    with pytest.raises(AgentReachError) as exc_miss:
        adapter_missing.read_url("https://github.com/linxingwen/citeline")
    assert exc_miss.value.code == "NEED_SETUP"
    assert "agent-reach==1.6.1" in str(exc_miss.value)


def test_probe_agent_reach_cli_module_and_missing() -> None:
    cli_res = probe_agent_reach(which_fn=lambda _: "/usr/local/bin/agent-reach", find_spec_fn=lambda _: None)
    assert cli_res["available"] is True and cli_res["mode"] == "cli"

    mod_res = probe_agent_reach(which_fn=lambda _: None, find_spec_fn=lambda _: object())
    assert mod_res["available"] is True and mod_res["mode"] == "module"

    miss_res = probe_agent_reach(which_fn=lambda _: None, find_spec_fn=lambda _: None)
    assert miss_res["available"] is False
    assert "agent-reach==1.6.1" in miss_res["hint"]
