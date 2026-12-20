"""Tests for local Docker collect services and Ollama preflight/auto-start logic."""

from __future__ import annotations

import json
from types import SimpleNamespace
from unittest.mock import patch

from citeline.cli import main as cli_main
from citeline.collect.http_adapters import DailyHotApiAdapter, RssHubAdapter
from citeline.config import CitelineConfig
from citeline.investigate.llm import OpenAICompatibleClient, _extract_json_object
from citeline.runtime_deps import ensure_collect_services, ensure_local_llm
from citeline.schema.models import ActorLevel, Channel


def test_ensure_collect_services_auto_starts_only_down_needed_containers() -> None:
    cfg = CitelineConfig()
    adapters = [
        DailyHotApiAdapter(
            name="hot",
            base_url="http://localhost:6688",
            endpoint="/weibo",
            channel=Channel.WEIBO,
            actor_level=ActorLevel.COMMERCIAL_MEDIA,
        ),
        RssHubAdapter(
            name="rss",
            base_url="http://localhost:1200",
            endpoint="/thepaper/featured",
            channel=Channel.NEWS_APP,
            actor_level=ActorLevel.LOCAL_MEDIA,
        ),
    ]
    calls = {"rss_probes": 0, "docker_cmds": []}

    def fake_probe(url: str) -> bool:
        if ":6688" in url:
            return True
        if ":1200" in url:
            calls["rss_probes"] += 1
            return calls["rss_probes"] >= 2
        return False

    def fake_run(cmd: list[str], **kwargs) -> SimpleNamespace:
        calls["docker_cmds"].append(cmd)
        return SimpleNamespace(returncode=0, stdout="citeline-rsshub\n", stderr="")

    res = ensure_collect_services(
        cfg,
        adapters=adapters,
        auto_start=True,
        wait_timeout_s=3.0,
        probe_fn=fake_probe,
        run_fn=fake_run,
        which_fn=lambda _: "docker",
    )
    assert res.all_ready is True
    assert res.started == ["rsshub"]
    assert "dailyhot" in res.ready
    assert calls["docker_cmds"] == [["docker", "start", "citeline-rsshub"]]


def test_ensure_collect_services_returns_recovery_hint_when_docker_fails() -> None:
    cfg = CitelineConfig()
    res = ensure_collect_services(
        cfg,
        auto_start=True,
        probe_fn=lambda _: False,
        run_fn=lambda *a, **kw: SimpleNamespace(returncode=1, stdout="", stderr="Cannot connect to the Docker daemon"),
        which_fn=lambda _: "docker",
        docker_desktop_exe="",
    )
    assert res.all_ready is False
    assert set(res.still_down) == {"dailyhot", "rsshub", "wewe_rss"}
    assert res.hints and "Docker" in res.hints[0]


def test_ensure_collect_services_auto_starts_docker_desktop_when_daemon_down() -> None:
    cfg = CitelineConfig()
    adapters = [
        RssHubAdapter(
            name="rss",
            base_url="http://localhost:1200",
            endpoint="/thepaper/featured",
            channel=Channel.NEWS_APP,
            actor_level=ActorLevel.LOCAL_MEDIA,
        )
    ]
    state = {"start_calls": 0, "probes": 0, "spawned": []}

    def fake_probe(url: str) -> bool:
        state["probes"] += 1
        return state["probes"] >= 2

    def fake_run(cmd: list[str], **kwargs) -> SimpleNamespace:
        if cmd[1] == "start":
            state["start_calls"] += 1
            if state["start_calls"] == 1:
                return SimpleNamespace(returncode=1, stdout="", stderr="open //./pipe/dockerDesktopLinuxEngine: failed")
            return SimpleNamespace(returncode=0, stdout="citeline-rsshub\n", stderr="")
        if cmd[1] == "info":
            return SimpleNamespace(returncode=0, stdout="Server Version: 27.0\n", stderr="")
        return SimpleNamespace(returncode=1, stdout="", stderr="")

    def fake_popen(cmd: list[str]) -> SimpleNamespace:
        state["spawned"].append(cmd)
        return SimpleNamespace(pid=999)

    res = ensure_collect_services(
        cfg,
        adapters=adapters,
        auto_start=True,
        wait_timeout_s=3.0,
        daemon_wait_timeout_s=5.0,
        probe_fn=fake_probe,
        run_fn=fake_run,
        popen_fn=fake_popen,
        which_fn=lambda _: "docker",
        docker_desktop_exe=r"C:\Program Files\Docker\Docker\Docker Desktop.exe",
    )
    assert res.all_ready is True
    assert res.started == ["rsshub"]
    assert state["spawned"] == [[r"C:\Program Files\Docker\Docker\Docker Desktop.exe"]]
    assert state["start_calls"] == 2


def test_ensure_local_llm_auto_starts_ollama_serve() -> None:
    cfg = CitelineConfig(llm_base_url="http://localhost:11434/v1", llm_api_key="ollama", llm_model="qwen2.5:7b")
    state = {"probes": 0, "spawned": []}

    def fake_probe(url: str) -> bool:
        assert url == "http://localhost:11434/api/tags"
        state["probes"] += 1
        return state["probes"] >= 2

    def fake_popen(cmd: list[str]) -> SimpleNamespace:
        state["spawned"].append(cmd)
        return SimpleNamespace(pid=12345)

    res = ensure_local_llm(
        cfg,
        auto_start=True,
        wait_timeout_s=3.0,
        probe_fn=fake_probe,
        popen_fn=fake_popen,
        which_fn=lambda _: "ollama",
    )
    assert res.ready is True
    assert res.started is True
    assert state["spawned"] == [["ollama", "serve"]]


def test_ensure_local_llm_skips_remote_cloud_endpoint() -> None:
    cfg = CitelineConfig(llm_base_url="https://api.deepseek.com/v1", llm_api_key="sk-1", llm_model="deepseek-chat")
    res = ensure_local_llm(cfg, probe_fn=lambda _: False)
    assert res.ready is True
    assert res.started is False


def test_ensure_local_llm_atomic_engine_probes_models_and_never_spawns_ollama() -> None:
    cfg = CitelineConfig(
        llm_base_url="http://127.0.0.1:8080/v1",
        llm_api_key="local-atomic-engine",
        llm_model="auto",
        llm_start_hint=r"D:\AtomicEngine\启动Qwen4-35B.bat",
    )
    probed: list[str] = []
    spawned: list[list[str]] = []

    def fake_probe_ok(url: str) -> bool:
        probed.append(url)
        return True

    res_ok = ensure_local_llm(
        cfg,
        auto_start=True,
        probe_fn=fake_probe_ok,
        popen_fn=lambda cmd: spawned.append(cmd),
        which_fn=lambda _: "ollama",
    )
    assert res_ok.ready is True
    assert res_ok.started is False
    assert probed == ["http://127.0.0.1:8080/v1/models"]
    assert spawned == []

    # When port 8080 is offline, must return start_hint and STILL never spawn ollama (VRAM isolation!)
    res_down = ensure_local_llm(
        cfg,
        auto_start=True,
        probe_fn=lambda _: False,
        popen_fn=lambda cmd: spawned.append(cmd),
        which_fn=lambda _: "ollama",
    )
    assert res_down.ready is False
    assert spawned == []
    assert "启动Qwen4-35B.bat" in res_down.hint


def test_openai_client_validates_reasoning_effort_whitelist() -> None:
    c = OpenAICompatibleClient(
        base_url="http://127.0.0.1:8080/v1",
        api_key="local-atomic-engine",
        model="auto",
        timeout_sec=180.0,
        reasoning_effort="off",
    )
    assert c.timeout_sec == 180.0
    assert c.reasoning_effort == "off"

    import pytest

    with pytest.raises(ValueError, match="Unsupported reasoning_effort"):
        OpenAICompatibleClient(
            base_url="http://127.0.0.1:8080/v1",
            api_key="local-atomic-engine",
            model="auto",
            reasoning_effort="medium",
        )


def test_extract_json_object_repairs_unescaped_inner_chinese_quotes() -> None:
    broken = '```json\n{\n  "title": "从"吃空饷"看退而不休",\n  "score": 8.5,\n}\n```'
    parsed = _extract_json_object(broken)
    assert parsed["score"] == 8.5
    assert "吃空饷" in parsed["title"]


def test_cli_up_and_investigate_fail_fast_with_hint(capsys, tmp_path) -> None:
    env_file = tmp_path / ".env"
    env_file.write_text(
        "CITELINE_LLM_BASE_URL=http://localhost:11434/v1\nCITELINE_LLM_API_KEY=ollama\nCITELINE_LLM_MODEL=qwen2.5:7b\n",
        encoding="utf-8",
    )
    with (
        patch("citeline.cli.ensure_collect_services") as mock_svc,
        patch("citeline.cli.ensure_local_llm") as mock_llm,
    ):
        mock_svc.return_value = SimpleNamespace(ready=["dailyhot"], started=["dailyhot"], still_down=[], hints=[], all_ready=True)
        mock_llm.return_value = SimpleNamespace(ready=True, started=True, endpoint="http://localhost:11434/v1", hint="")
        rc = cli_main(["up"])
        assert rc == 0
        out = json.loads(capsys.readouterr().out)
        assert out["services"]["started"] == ["dailyhot"]
        assert out["llm"]["started"] is True

    with patch("citeline.cli.ensure_local_llm") as mock_llm:
        mock_llm.return_value = SimpleNamespace(
            ready=False,
            started=False,
            endpoint="http://localhost:11434/v1",
            hint="本地 Ollama 未启动，请先在终端执行 `ollama serve`。",
        )
        rc = cli_main(["investigate", "--topic-id", "t1", "--title", "demo", "--no-auto-start"])
        assert rc == 1
        err_out = json.loads(capsys.readouterr().out)
        assert "unreachable" in err_out["error"]
        assert "ollama serve" in err_out["hint"]


def test_is_docker_daemon_down_error_matches_modern_npipe_message() -> None:
    from citeline.runtime_deps import _is_docker_daemon_down_error

    assert _is_docker_daemon_down_error(
        "failed to connect to the docker API at npipe:////./pipe/dockerDesktopLinuxEngine"
    )
    assert _is_docker_daemon_down_error("Cannot connect to the Docker daemon")
    assert not _is_docker_daemon_down_error("Error: No such container: citeline-rsshub")


def test_shortlist_reports_preflight_still_down_and_collect_errors(capsys, tmp_path) -> None:
    src_yaml = tmp_path / "sources.yaml"
    src_yaml.write_text(
        "sources:\n"
        "  - name: broken_src\n"
        "    channel: news_app\n"
        "    actor_level: local_media\n"
        "    adapter: rsshub\n"
        "    endpoint: /yicai/news\n"
        "    enabled: true\n",
        encoding="utf-8",
    )

    class _AlwaysFailAdapter:
        name = "broken_src"

        def fetch(self):
            raise RuntimeError("502 Bad Gateway")

    with (
        patch("citeline.cli.ensure_collect_services") as mock_svc,
        patch("citeline.cli._build_adapters", return_value=[_AlwaysFailAdapter()]),
    ):
        mock_svc.return_value = SimpleNamespace(
            ready=[],
            started=[],
            still_down=["rsshub"],
            hints=["请启动 Docker"],
            all_ready=False,
        )
        rc = cli_main(
            [
                "shortlist",
                "--sources",
                str(src_yaml),
                "--data-dir",
                str(tmp_path / "data"),
                "--no-auto-start",
            ]
        )
    assert rc == 0
    captured = capsys.readouterr()
    out = json.loads(captured.out)
    assert out["collect_preflight"]["still_down"] == ["rsshub"]
    assert out["collect_preflight"]["hints"] == ["请启动 Docker"]
    assert out["collect_stats"]["total_sources"] == 1
    assert out["collect_stats"]["ok_sources"] == 0
    assert out["collect_stats"]["failed_sources"] == 1
    assert any("broken_src" in e for e in out["collect_stats"]["errors"])
    assert "[shortlist][WARN]" in captured.err
