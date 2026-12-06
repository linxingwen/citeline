"""Phase 3 tests: LLM fallback chain, doctor toolchain report, and one-command episode orchestration."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any
from unittest.mock import patch

import httpx
import pytest

from citeline.cli import main as cli_main
from citeline.cli import run_doctor
from citeline.config import CitelineConfig
from citeline.investigate.llm import FallbackLLMClient, OpenAICompatibleClient, build_llm_client


class _Boom:
    def complete_json(self, *, system_prompt: str, user_prompt: str) -> dict[str, Any]:
        raise ConnectionError("local model down")


class _SchemaOk:
    def __init__(self) -> None:
        self.seen_schema: Any = "unset"

    def complete_json(self, *, system_prompt: str, user_prompt: str, json_schema: dict | None = None) -> dict[str, Any]:
        self.seen_schema = json_schema
        return {"ok": True}


def test_fallback_client_fails_over_and_passes_schema_only_when_supported() -> None:
    good = _SchemaOk()
    client = FallbackLLMClient([_Boom(), good])
    out = client.complete_json(system_prompt="s", user_prompt="u", json_schema={"type": "object"})
    assert out == {"ok": True}
    assert client.last_used_index == 1
    assert good.seen_schema == {"type": "object"}
    assert "local model down" in client.last_errors[0]


def test_fallback_client_raises_when_all_fail() -> None:
    client = FallbackLLMClient([_Boom(), _Boom()])
    with pytest.raises(RuntimeError, match="All LLM endpoints failed"):
        client.complete_json(system_prompt="s", user_prompt="u")


def test_build_llm_client_variants() -> None:
    assert build_llm_client(CitelineConfig()) is None
    primary_only = CitelineConfig(llm_base_url="http://a/v1", llm_api_key="k", llm_model="m")
    assert isinstance(build_llm_client(primary_only), OpenAICompatibleClient)
    both = CitelineConfig(
        llm_base_url="http://a/v1",
        llm_api_key="k",
        llm_model="m",
        llm_fallback_base_url="http://b/v1",
        llm_fallback_api_key="k2",
        llm_fallback_model="m2",
    )
    client = build_llm_client(both)
    assert isinstance(client, FallbackLLMClient) and len(client.clients) == 2
    fallback_only = CitelineConfig(
        llm_fallback_base_url="http://b/v1", llm_fallback_api_key="k2", llm_fallback_model="m2"
    )
    assert isinstance(build_llm_client(fallback_only), OpenAICompatibleClient)


def test_config_reads_fallback_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("CITELINE_LLM_FALLBACK_BASE_URL", "http://fb/v1")
    monkeypatch.setenv("CITELINE_LLM_FALLBACK_API_KEY", "fk")
    monkeypatch.setenv("CITELINE_LLM_FALLBACK_MODEL", "fm")
    cfg = CitelineConfig.from_env(env_file=tmp_path / "missing.env")
    assert (cfg.llm_fallback_base_url, cfg.llm_fallback_api_key, cfg.llm_fallback_model) == ("http://fb/v1", "fk", "fm")


def test_doctor_reports_toolchain_and_fallback(tmp_path: Path) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused", request=request)

    cfg = CitelineConfig(
        llm_base_url="http://a/v1",
        llm_api_key="k",
        llm_model="m",
        llm_fallback_base_url="http://b/v1",
        llm_fallback_api_key="k2",
        llm_fallback_model="m2",
    )
    client = httpx.Client(transport=httpx.MockTransport(handler))
    report = run_doctor(cfg, env_file=tmp_path / ".env", client=client)
    assert report["llm_fallback_configured"] is True
    assert set(report["llm_endpoints"]) == {"primary", "fallback"}
    # light mode must not make network calls to LLM endpoints
    assert "reachable" not in report["llm_endpoints"]["primary"]
    tc = report["toolchain"]
    assert {"ffmpeg", "tts", "playwright"} <= set(tc)
    assert "h264_nvenc" in tc["ffmpeg"]


def test_episode_command_builds_produce_argv(tmp_path: Path, capsys: Any) -> None:
    brief = tmp_path / "b1.json"
    brief.write_text("{}", encoding="utf-8")
    spec = tmp_path / "ep.yaml"
    spec.write_text(
        "\n".join(
            [
                "profile: reference",
                "episode_title: 测试期",
                f"out_dir: {(tmp_path / 'video').as_posix()}",
                f"data_dir: {tmp_path.as_posix()}",
                "cover: true",
                "voice: female_news_low",
                "snapshots: false",
                "briefs:",
                f"  - brief: {brief.as_posix()}",
            ]
        ),
        encoding="utf-8",
    )
    captured: dict[str, list[str]] = {}

    real_main = cli_main

    def fake_main(argv: list[str] | None = None) -> int:
        if argv and argv[0] == "produce":
            captured["argv"] = list(argv)
            return 0
        return real_main(argv)

    with patch("citeline.cli.main", side_effect=fake_main):
        rc = cli_main(["episode", "--spec", str(spec), "--stage", "review"])
    assert rc == 0
    argv = captured["argv"]
    assert argv[:3] == ["produce", "--stage", "review"]
    assert "--cover" in argv
    assert argv[argv.index("--profile") + 1] == "reference"
    assert argv[argv.index("--voice") + 1] == "female_news_low"
    assert argv[argv.index("--episode-title") + 1] == "测试期"
    assert argv[argv.index("--brief") + 1] == str(brief)


def test_episode_command_rejects_empty_briefs(tmp_path: Path, capsys: Any) -> None:
    spec = tmp_path / "empty.yaml"
    spec.write_text("profile: reference\nbriefs: []\n", encoding="utf-8")
    assert cli_main(["episode", "--spec", str(spec)]) == 1
    assert "briefs" in json.loads(capsys.readouterr().out)["error"]
