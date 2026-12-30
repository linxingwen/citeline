"""Tests for Bilibili ops memory writeback, comment fetch, episode status hygiene,
source health degradation tracking, docs alignment, and pytest slow marker.
"""
from __future__ import annotations

import argparse
import json
import sqlite3
from pathlib import Path
from typing import Any

import pytest

from citeline.cli import collect_cmd, memory_cmd, ops_cmd
from citeline.collect.source_probe import (
    DEGRADE_AFTER_CONSECUTIVE_FAILURES,
    SourceProbeResult,
    resolve_source_health_path,
    summarize_source_health,
    update_source_health_state,
)
from citeline.config import CitelineConfig, SourceConfig
from citeline.memory import ChannelMemoryStore, classify_continuity, recall_related_memory
from citeline.memory.history import ChannelHistoryIndex
from citeline.ops.bilibili import (
    bilibili_fetch_top_comments,
    parse_bilibili_comments,
    record_published_bvid_to_memory,
)
from citeline.schema.models import ActorLevel, Channel


class _FakeResponse:
    def __init__(self, payload: dict[str, Any], status_code: int = 200) -> None:
        self._payload = payload
        self.status_code = status_code

    def json(self) -> dict[str, Any]:
        return self._payload


class _FakeHttpClient:
    def __init__(self, routes: dict[str, _FakeResponse]) -> None:
        self.routes = routes
        self.calls: list[tuple[str, dict[str, Any] | None]] = []

    def get(self, url: str, params: dict[str, Any] | None = None) -> _FakeResponse:
        self.calls.append((url, params))
        for key, resp in self.routes.items():
            if key in url:
                return resp
        return _FakeResponse({"code": -404, "message": "not found"}, status_code=404)


def _create_legacy_db_without_status(db_path: Path) -> None:
    conn = sqlite3.connect(str(db_path))
    conn.executescript(
        """
        CREATE TABLE episodes (
            episode_id TEXT PRIMARY KEY,
            show_type TEXT NOT NULL DEFAULT 'guancha',
            episode_num INTEGER,
            item_index INTEGER NOT NULL DEFAULT 0,
            item_title TEXT NOT NULL DEFAULT '',
            parent_episode_key TEXT NOT NULL DEFAULT '',
            title TEXT NOT NULL,
            published_at TEXT NOT NULL,
            bvid TEXT NOT NULL DEFAULT '',
            duration_sec REAL NOT NULL DEFAULT 0.0,
            summary TEXT NOT NULL DEFAULT '',
            chapters_json TEXT NOT NULL DEFAULT '[]',
            source_dir TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );
        INSERT INTO episodes VALUES (
            'guancha_ep01_legacy', 'guancha', 1, 0, '消费税后移分析', 'ep01',
            '消费税后移分析', '2026-12-15', '', 1200.0, '消费税后移与地方财政',
            '[]', '', '2026-12-15', '2026-12-15'
        );
        """
    )
    conn.close()


def test_episode_status_migration_missing_bvid_and_recall_exclusion(tmp_path: Path, capsys) -> None:
    db = tmp_path / "memory.db"
    _create_legacy_db_without_status(db)

    store = ChannelMemoryStore(db)
    ep = store.get_episode("guancha_ep01_legacy")
    assert ep is not None
    assert ep["status"] == "published"
    assert store.stats()["missing_bvid_episodes_count"] == 1

    # Add an episode with entities and open claim, then mark it abandoned via CLI dispatch
    store.upsert_episode(
        episode_id="jianbao_yinxian99_t01",
        show_type="jianbao",
        episode_num=99,
        item_index=1,
        item_title="国家发改委发布电网现货交易新规",
        parent_episode_key="yinxian99",
        title="国家发改委发布电网现货交易新规",
        published_at="2026-12-28",
        bvid="",
        summary="跨省电网现货交易试点扩围，影响煤电与新能源消纳",
    )
    eid = store.upsert_entity(name="电网现货交易", category="policy", seen_at="2026-12-28")
    store.link_episode_entity("jianbao_yinxian99_t01", eid, weight=2.0, mention_count=3)
    store.add_claim_prediction(
        episode_id="jianbao_yinxian99_t01",
        statement="跨省电网现货交易扩容将在一季度落地",
        valid_at="2026-12-28",
        status="open",
    )
    store.rebuild_fts_for_episode("jianbao_yinxian99_t01")

    assert store.stats()["missing_bvid_episodes_count"] == 2
    assert len(recall_related_memory(store, "国家发改委发布电网现货交易新规")) == 1

    # Mark yinxian99 abandoned using memory_cmd set-status
    rc = memory_cmd.dispatch(
        argparse.Namespace(
            command="memory",
            memory_action="set-status",
            db=db,
            show="jianbao",
            episode_num=99,
            episode_id=None,
            status="abandoned",
        ),
        CitelineConfig(),
        tmp_path / ".env",
    )
    assert rc == 0
    out = json.loads(capsys.readouterr().out)
    assert out["ok"] is True
    assert out["status"] == "abandoned"
    assert out["updated_items"] == 1

    # Abandoned episode must NOT trigger missing-bvid alert, recall, continuity duplicate, or open ledger
    st = store.stats()
    assert st["abandoned_episodes"] == 1
    assert st["missing_bvid_episodes_count"] == 1
    assert all(m["episode_num"] != 99 for m in st["missing_bvid_episodes"])
    assert recall_related_memory(store, "国家发改委发布电网现货交易新规") == []
    cont_status, cont_match = classify_continuity(
        "国家发改委发布电网现货交易新规",
        "跨省电网现货交易试点扩围",
        store,
        ref_date="2026-12-30",
    )
    assert cont_status == "NEW"
    assert cont_match is None
    assert store.list_claims(status="open") == []

    # Re-upserting without explicit status preserves 'abandoned'
    store.upsert_episode(
        episode_id="jianbao_yinxian99_t01",
        show_type="jianbao",
        episode_num=99,
        item_index=1,
        item_title="国家发改委发布电网现货交易新规",
        parent_episode_key="yinxian99",
        title="国家发改委发布电网现货交易新规",
        published_at="2026-12-28",
        bvid="",
        clear_children=False,
    )
    assert store.get_episode("jianbao_yinxian99_t01")["status"] == "abandoned"

    # Reject invalid status
    with pytest.raises(ValueError, match="Unsupported episode status"):
        store.set_episode_status("guancha_ep01_legacy", "deleted_forever")


def test_history_index_skips_abandoned_episode_dir(tmp_path: Path) -> None:
    root = tmp_path / "studio_episodes"
    ep_ab = root / "yinxian50"
    (ep_ab / "briefs").mkdir(parents=True)
    (ep_ab / "episode.json").write_text(
        json.dumps({"title": "废弃期次", "status": "abandoned", "created_at": "2026-12-29T00:00:00Z"}, ensure_ascii=False),
        encoding="utf-8",
    )
    (ep_ab / "briefs" / "t1_brief.json").write_text(
        json.dumps({"title": "国家能源局公布风电并网新政", "claims": [{"statement": "风电并网提速"}]}, ensure_ascii=False),
        encoding="utf-8",
    )
    idx = ChannelHistoryIndex.from_episodes_root(root)
    assert idx.entries == []


def test_ops_publish_auto_writeback_and_fault_tolerance(tmp_path: Path, monkeypatch, capsys) -> None:
    data_dir = tmp_path / "data"
    mem_db = data_dir / "memory" / "channel_memory.db"
    store = ChannelMemoryStore(mem_db)
    store.upsert_episode(
        episode_id="jianbao_yinxian12_t01",
        show_type="jianbao",
        episode_num=12,
        item_index=1,
        parent_episode_key="yinxian12",
        title="测试快讯条一",
        published_at="2026-12-30",
        status="draft",
    )

    out_dir = tmp_path / "video"
    out_dir.mkdir()
    (out_dir / "demo.mp4").write_bytes(b"\x00" * 1024)

    def _fake_publish(**kwargs: Any) -> dict[str, Any]:
        return {
            "platform": "bilibili",
            "ok": True,
            "status": "published",
            "bvid": "BV1WRITEBACK12",
            "title": kwargs["title"],
        }

    monkeypatch.setattr("citeline.ops.bilibili.bilibili_publish_video", _fake_publish)
    rc = ops_cmd.dispatch(
        argparse.Namespace(
            command="ops",
            ops_action="publish",
            data_dir=data_dir,
            out_dir=out_dir,
            episode_id="yinxian12",
            title="引线简报第12期",
            tags="引线简报,资讯",
            mode="publish",
            dry_run=False,
            force=False,
            allow_high_risk=False,
        ),
        CitelineConfig(),
        tmp_path / ".env",
    )
    assert rc == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["bvid"] == "BV1WRITEBACK12"
    assert payload["memory_writeback"]["ok"] is True
    assert payload["memory_writeback"]["updated_items"] == 1

    ep_after = store.get_episode("jianbao_yinxian12_t01")
    assert ep_after is not None
    assert ep_after["bvid"] == "BV1WRITEBACK12"
    assert ep_after["status"] == "published"

    # Fault tolerance: missing DB skips cleanly without raising
    wb_missing = record_published_bvid_to_memory(
        "yinxian12",
        "BV1MISSINGDB",
        memory_db=tmp_path / "nope" / "channel_memory.db",
    )
    assert wb_missing["ok"] is False
    assert wb_missing["skipped"] is True


def test_bilibili_fetch_top_comments_mocked_read_only() -> None:
    fake_client = _FakeHttpClient(
        {
            "web-interface/view": _FakeResponse(
                {"code": 0, "data": {"aid": 987654321, "title": "消费税搬到4S店"}}
            ),
            "v2/reply": _FakeResponse(
                {
                    "code": 0,
                    "data": {
                        "upper": {
                            "top": {
                                "rpid": 1001,
                                "like": 120,
                                "rcount": 10,
                                "ctime": 1767000000,
                                "member": {"uname": "引线主理人", "mid": 1},
                                "content": {"message": "置顶：完整一手信源清单"},
                            }
                        },
                        "replies": [
                            {
                                "rpid": 1002,
                                "like": 45,
                                "rcount": 3,
                                "ctime": 1767000100,
                                "member": {"uname": "观众甲", "mid": 2},
                                "content": {"message": "普通评论"},
                            },
                            {
                                "rpid": 1003,
                                "like": 880,
                                "rcount": 52,
                                "ctime": 1767000200,
                                "member": {"uname": "观众乙", "mid": 3},
                                "content": {"message": "这笔财政账算得很清楚，建议下期看医保"},
                            },
                        ],
                    },
                }
            ),
        }
    )

    res = bilibili_fetch_top_comments("BV16VUTz4ENf", limit=5, client=fake_client)
    assert res["ok"] is True
    assert res["aid"] == 987654321
    assert res["count"] == 3
    # Sorted by likes desc
    assert [c["rpid"] for c in res["comments"]] == ["1003", "1001", "1002"]
    assert res["comments"][1]["is_top"] is True
    assert len(fake_client.calls) == 2

    # Direct parser handles malformed/empty payloads safely
    assert parse_bilibili_comments({}) == []


def test_source_health_degradation_alternatives_and_collect_summary(tmp_path: Path, monkeypatch, capsys) -> None:
    data_dir = tmp_path / "data"
    health_path = resolve_source_health_path(data_dir)
    sources = [
        SourceConfig(
            name="flaky_gov_feed",
            adapter="rsshub",
            endpoint="/gov/flaky",
            channel=Channel.GOV,
            actor_level=ActorLevel.CENTRAL_GOV,
            enabled=True,
        ),
        SourceConfig(
            name="healthy_gov_backup",
            adapter="rsshub",
            endpoint="/gov/backup",
            channel=Channel.GOV,
            actor_level=ActorLevel.CENTRAL_GOV,
            enabled=True,
        ),
    ]

    def _run_probe(flaky_ok: bool) -> dict[str, Any]:
        results = [
            SourceProbeResult(
                name="flaky_gov_feed",
                adapter="rsshub",
                channel=Channel.GOV.value,
                actor_level=ActorLevel.CENTRAL_GOV.value,
                url="http://localhost:1200/gov/flaky",
                enabled=True,
                ok=flaky_ok,
                item_count=5 if flaky_ok else 0,
                elapsed_ms=120,
                error="" if flaky_ok else "timeout",
            ),
            SourceProbeResult(
                name="healthy_gov_backup",
                adapter="rsshub",
                channel=Channel.GOV.value,
                actor_level=ActorLevel.CENTRAL_GOV.value,
                url="http://localhost:1200/gov/backup",
                enabled=True,
                ok=True,
                item_count=12,
                elapsed_ms=80,
                error="",
            ),
        ]
        return update_source_health_state(
            results,
            state_path=health_path,
            degrade_threshold=DEGRADE_AFTER_CONSECUTIVE_FAILURES,
            available_sources=sources,
        )

    # First 2 failures: warning only, not yet degraded
    _run_probe(False)
    _run_probe(False)
    s2 = summarize_source_health(health_path)
    assert s2["warning"] == 1
    assert s2["degraded"] == 0

    # 3rd consecutive failure: marked degraded with healthy same-channel alternative
    _run_probe(False)
    s3 = summarize_source_health(health_path)
    assert s3["degraded"] == 1
    deg = s3["degraded_sources"][0]
    assert deg["name"] == "flaky_gov_feed"
    assert deg["consecutive_failures"] == 3
    assert "healthy_gov_backup" in deg["suggested_alternatives"]
    assert "healthy_gov_backup" in s3["summary_line"]

    # collect_cmd prints lightweight source health summary to stderr before running
    class _FakeCollectStats:
        fetched = 0
        saved = 0
        skipped_duplicates = 0
        snapshots_saved = 0
        snapshot_errors = 0
        errors: list[str] = []

    class _FakePreflight:
        started: list[str] = []
        hints: list[str] = []

    monkeypatch.setattr("citeline.cli._build_adapters", lambda *a, **kw: [])
    monkeypatch.setattr("citeline.cli.ensure_collect_services", lambda *a, **kw: _FakePreflight())
    monkeypatch.setattr("citeline.cli.collect_cmd.CollectRunner.run", lambda self, ads: _FakeCollectStats())

    rc = collect_cmd.dispatch(
        argparse.Namespace(
            command="collect",
            sources=tmp_path / "sources.yaml",
            data_dir=data_dir,
            strict=False,
            no_snapshots=True,
            no_playwright_snapshots=True,
            no_auto_start=True,
        ),
        CitelineConfig(data_dir=data_dir),
        tmp_path / ".env",
    )
    assert rc == 0
    captured = capsys.readouterr()
    assert "信源健康摘要" in captured.err
    assert "flaky_gov_feed" in captured.err
    assert "healthy_gov_backup" in captured.err
    out_json = json.loads(captured.out)
    assert out_json["fetched"] == 0

    # Recovery resets consecutive_failures and clears degraded flag
    _run_probe(True)
    s_rec = summarize_source_health(health_path)
    assert s_rec["degraded"] == 0
    assert s_rec["healthy"] == 2


def test_docs_and_pyproject_hygiene() -> None:
    root = Path(__file__).resolve().parents[1]
    spec_text = (root / "docs" / "resolve_collaboration_spec.md").read_text(encoding="utf-8")
    assert "尚未暴露 `--fcpxml-name`" not in spec_text
    assert "075f2f6" not in spec_text
    assert "补齐 `replace_clip` 后的目标态" not in spec_text
    assert "main @ 33d29bb" in spec_text

    pyproject_text = (root / "pyproject.toml").read_text(encoding="utf-8")
    assert "markers =" in pyproject_text
    assert "slow:" in pyproject_text
