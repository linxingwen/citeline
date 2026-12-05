"""Unit tests for .env loading, doctor command, and investigate CLI command."""

import json
import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import httpx
import pytest

from citeline.cli import run_doctor, run_investigate_command
from citeline.config import CitelineConfig, load_dotenv
from citeline.schema.models import ActorLevel, Channel, UnifiedItem
from citeline.storage.archive import ArchiveStore


def test_load_dotenv_respects_existing_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    env_file = tmp_path / ".env"
    env_file.write_text(
        '# comment\nCITELINE_LLM_MODEL="test-model"\nCITELINE_LLM_BASE_URL=https://mock.local/v1\n',
        encoding="utf-8",
    )
    monkeypatch.setenv("CITELINE_LLM_MODEL", "already-set")
    monkeypatch.delenv("CITELINE_LLM_BASE_URL", raising=False)

    load_dotenv(env_file)
    assert os.environ["CITELINE_LLM_MODEL"] == "already-set"
    assert os.environ["CITELINE_LLM_BASE_URL"] == "https://mock.local/v1"


def test_run_doctor_with_mock_transport(tmp_path: Path) -> None:
    env_file = tmp_path / ".env"
    env_file.write_text("CITELINE_LLM_MODEL=demo\n", encoding="utf-8")

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.port == 6688:
            return httpx.Response(200, json={"ok": True})
        raise httpx.ConnectError("Connection refused", request=request)

    cfg = CitelineConfig(
        llm_base_url="https://api.example.com/v1",
        llm_api_key="sk-test",
        llm_model="demo",
    )
    client = httpx.Client(transport=httpx.MockTransport(handler))
    report = run_doctor(cfg, env_file=env_file, client=client)

    assert report["env_file_exists"] is True
    assert report["llm_configured"] is True
    assert report["services"]["dailyhot"]["reachable"] is True
    assert report["services"]["wewe_rss"]["reachable"] is False


def test_run_investigate_command_outputs_brief_and_markdown(tmp_path: Path, capsys: Any) -> None:
    store = ArchiveStore(tmp_path)
    now = datetime(2026, 12, 5, 10, 0, tzinfo=timezone.utc)
    text = "某县政务公开：2026年起公费师范生均纳入全额拨款事业编制管理。"
    item = UnifiedItem.create(
        channel=Channel.GOV,
        actor_level=ActorLevel.LOCAL_GOV,
        source_name="某县政府网",
        published_at=now,
        collected_at=now,
        url="https://www.example.gov.cn/notice/1",
        raw_text=text,
    )
    store.save(item)

    quote = "2026年起公费师范生均纳入全额拨款事业编制管理"

    class _MockLLM:
        def complete_json(self, *, system_prompt: str, user_prompt: str) -> dict[str, Any]:
            return {
                "topic_id": "demo-topic",
                "title": "公费师范生编制核查",
                "claims": [
                    {
                        "claim_id": "C1",
                        "statement": "公告明确2026年起纳入全额拨款事业编制管理。",
                        "depth_level": "L1_timeline",
                        "citations": [
                            {
                                "item_id": item.item_id,
                                "char_start": text.index(quote),
                                "char_end": text.index(quote) + len(quote),
                                "quote": quote,
                            }
                        ],
                    }
                ],
            }

    brief_out = tmp_path / "brief.json"
    md_out = tmp_path / "review.md"
    code = run_investigate_command(
        store=store,
        llm=_MockLLM(),
        topic_id="demo-topic",
        title="公费师范生编制核查",
        keyword="公费师范生",
        brief_out=brief_out,
        markdown_out=md_out,
    )
    assert code == 0
    out = json.loads(capsys.readouterr().out)
    assert out["passed"] is True
    assert brief_out.is_file()
    assert "公费师范生编制核查" in md_out.read_text(encoding="utf-8")


def test_investigator_resolves_missing_offsets_and_blocks_fake_quote(tmp_path: Path) -> None:
    from citeline.investigate.investigator import Investigator

    store = ArchiveStore(tmp_path)
    now = datetime(2026, 12, 5, 10, 0, tzinfo=timezone.utc)
    text = "某市市场监管局通报：批次抽检发现三项指标不合格，已责令下架召回。"
    item = UnifiedItem.create(
        channel=Channel.GOV,
        actor_level=ActorLevel.LOCAL_GOV,
        source_name="某市市场监管局",
        published_at=now,
        collected_at=now,
        url="https://www.example.gov.cn/samr/2",
        raw_text=text,
    )
    store.save(item)

    class _NoOffsetLLM:
        def complete_json(self, *, system_prompt: str, user_prompt: str) -> dict[str, Any]:
            return {
                "topic_id": "samr-case",
                "title": "抽检通报核查",
                "claims": [
                    {
                        "claim_id": "C1",
                        "statement": "通报指出批次抽检发现三项指标不合格。",
                        "depth_level": "L1_timeline",
                        "citations": [
                            {
                                "item_id": item.item_id,
                                "quote": "批次抽检发现三项指标不合格",
                            }
                        ],
                    }
                ],
            }

    ok_outcome = Investigator(store=store, llm=_NoOffsetLLM(), max_retries=0).investigate(
        topic_id="samr-case",
        title="抽检通报核查",
        items=[item],
    )
    assert ok_outcome.passed is True
    assert ok_outcome.brief is not None
    cit = ok_outcome.brief.claims[0].citations[0]
    assert item.slice_quote(cit.char_start, cit.char_end) == "批次抽检发现三项指标不合格"

    class _FakeQuoteNoOffsetLLM:
        def complete_json(self, *, system_prompt: str, user_prompt: str) -> dict[str, Any]:
            return {
                "topic_id": "samr-case",
                "title": "抽检通报核查",
                "claims": [
                    {
                        "claim_id": "C1",
                        "statement": "通报指出已吊销企业营业执照。",
                        "depth_level": "L1_timeline",
                        "citations": [
                            {
                                "item_id": item.item_id,
                                "quote": "已吊销企业营业执照",
                            }
                        ],
                    }
                ],
            }

    blocked = Investigator(store=store, llm=_FakeQuoteNoOffsetLLM(), max_retries=0).investigate(
        topic_id="samr-case",
        title="抽检通报核查",
        items=[item],
    )
    assert blocked.passed is False
    assert blocked.gate_result is not None
    assert "Quote mismatch" in blocked.gate_result.violations[0].reason

