"""Regression tests for P2 Bilibili performance retro sync & missing-bvid reminders."""
from __future__ import annotations

import argparse
import json
import sqlite3
from pathlib import Path

from citeline.cli import main as cli_main
from citeline.cli import commentary_cmd, memory_cmd, ops_cmd
from citeline.commentary.retro import (
    build_performance_summary,
    run_commentary_retro,
    sync_episode_performance_to_memory,
)
from citeline.config import CitelineConfig
from citeline.memory import ChannelMemoryStore, ingest_brief_episode


def _create_legacy_db(db_path: Path) -> None:
    """Create a pre-P2 legacy channel_memory.db without episode_performance or item columns."""
    conn = sqlite3.connect(str(db_path))
    conn.executescript(
        """
        CREATE TABLE episodes (
            episode_id TEXT PRIMARY KEY,
            show_type TEXT NOT NULL DEFAULT 'guancha',
            episode_num INTEGER,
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
        CREATE TABLE entities (
            entity_id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL UNIQUE,
            category TEXT NOT NULL DEFAULT 'concept',
            aliases_json TEXT NOT NULL DEFAULT '[]',
            first_seen_at TEXT NOT NULL,
            last_seen_at TEXT NOT NULL
        );
        CREATE TABLE episode_entities (
            episode_id TEXT NOT NULL,
            entity_id INTEGER NOT NULL,
            weight REAL NOT NULL DEFAULT 1.0,
            mention_count INTEGER NOT NULL DEFAULT 1,
            PRIMARY KEY (episode_id, entity_id)
        );
        CREATE TABLE claims_predictions (
            claim_id INTEGER PRIMARY KEY AUTOINCREMENT,
            episode_id TEXT NOT NULL,
            kind TEXT NOT NULL DEFAULT 'judgment',
            statement TEXT NOT NULL,
            falsifiable_condition TEXT NOT NULL DEFAULT '',
            chapter_ts TEXT NOT NULL DEFAULT '',
            valid_at TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'open',
            resolved_by_episode_id TEXT NOT NULL DEFAULT '',
            resolution_note TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );
        CREATE TABLE metrics (
            metric_id INTEGER PRIMARY KEY AUTOINCREMENT,
            episode_id TEXT NOT NULL,
            metric_key TEXT NOT NULL,
            entity_name TEXT NOT NULL DEFAULT '',
            value_num REAL,
            raw_value TEXT NOT NULL,
            unit TEXT NOT NULL DEFAULT '',
            period_label TEXT NOT NULL DEFAULT '',
            source_url TEXT NOT NULL DEFAULT '',
            valid_at TEXT NOT NULL
        );
        INSERT INTO episodes VALUES (
            'guancha_ep01_consumption_tax', 'guancha', 1, '消费税搬到4S店',
            '2026-12-15', 'BV16VUTz4ENf', 1349.0, '消费税后移分析', '[]', '',
            '2026-12-15', '2026-12-15'
        );
        INSERT INTO episodes VALUES (
            'guancha_ep02_no_bvid', 'guancha', 2, '哈尔滨濒死病猪案',
            '2026-12-18', '', 1100.0, '病猪流向追踪', '[]', '',
            '2026-12-18', '2026-12-18'
        );
        """
    )
    conn.close()


def test_backward_compatible_schema_migration_and_perf_recording(tmp_path: Path) -> None:
    db = tmp_path / "legacy_channel_memory.db"
    _create_legacy_db(db)

    # First open migrates cleanly without losing existing episodes
    store = ChannelMemoryStore(db)
    ep1 = store.get_episode("guancha_ep01_consumption_tax")
    assert ep1 is not None
    assert ep1["bvid"] == "BV16VUTz4ENf"
    assert ep1["performance"] is None

    # Record performance metrics including CTR & retention
    rec = store.record_episode_performance(
        episode_key="guancha_ep01_consumption_tax",
        snapshot_date="2026-12-20",
        views=12850,
        likes=640,
        coins=210,
        favorites=390,
        danmaku=85,
        replies=142,
        shares=95,
        ctr=0.074,
        retention=0.435,
        avg_watch_sec=412.5,
        note="首周自然流量爬坡",
    )
    assert rec["episode_key"] == "guancha_ep01_consumption_tax"
    assert rec["bvid"] == "BV16VUTz4ENf"
    assert rec["views"] == 12850
    assert rec["ctr"] == 0.074
    assert rec["retention"] == 0.435

    # Re-opening DB is 100% idempotent and preserves recorded metrics
    store2 = ChannelMemoryStore(db)
    ep1_after = store2.get_episode("guancha_ep01_consumption_tax")
    assert ep1_after is not None
    assert ep1_after["performance"] is not None
    assert ep1_after["performance"]["views"] == 12850
    assert ep1_after["performance"]["ctr"] == 0.074

    st = store2.stats()
    assert st["episodes"] == 2
    assert st["performance_records"] == 1
    assert st["performance_episodes"] == 1


def test_bilibili_analytics_sync_preserves_manual_ctr_and_handles_history_json(tmp_path: Path) -> None:
    db = tmp_path / "memory.db"
    store = ChannelMemoryStore(db)
    store.upsert_episode(
        episode_id="guancha_ep01",
        show_type="guancha",
        episode_num=1,
        title="消费税搬到4S店",
        published_at="2026-12-15",
        bvid="BV16VUTz4ENf",
    )

    # Seed manual CTR/retention on 2026-12-21
    store.record_episode_performance(
        episode_key="guancha_ep01",
        snapshot_date="2026-12-21",
        views=8000,
        ctr=0.082,
        retention=0.46,
    )

    # Sync from analytics_history.json on same day (archive API lacks ctr/retention)
    hist_path = tmp_path / "analytics_history.json"
    hist_path.write_text(
        json.dumps(
            {
                "days": {
                    "2026-12-21": {
                        "platform": "bilibili",
                        "status": "ok",
                        "archives": [
                            {
                                "bvid": "BV16VUTz4ENf",
                                "title": "消费税搬到4S店",
                                "view": 15200,
                                "like": 720,
                                "coin": 260,
                                "favorite": 410,
                                "danmaku": 92,
                                "reply": 166,
                                "share": 110,
                            },
                            {
                                "bvid": "BV1UNLINKED99",
                                "title": "尚未关联记忆库的稿件",
                                "view": 3200,
                                "like": 120,
                            },
                        ],
                    }
                }
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    sync_res = store.sync_bilibili_analytics(hist_path)
    assert sync_res["ok"] is True
    assert sync_res["snapshot_date"] == "2026-12-21"
    assert sync_res["synced_count"] == 1
    assert sync_res["unmatched_count"] == 1
    assert sync_res["unmatched_archives"][0]["bvid"] == "BV1UNLINKED99"

    perf = store.get_episode_performance("guancha_ep01")
    assert isinstance(perf, dict)
    assert perf["views"] == 15200
    assert perf["likes"] == 720
    # Previously recorded CTR & retention must NOT be wiped by archive API sync
    assert perf["ctr"] == 0.082
    assert perf["retention"] == 0.46


def test_memory_stats_missing_bvid_reminder_and_cli_roundtrip(tmp_path: Path, capsys) -> None:
    db = tmp_path / "memory.db"
    store = ChannelMemoryStore(db)

    # 1) Multi-item brief episode missing bvid (has episode_num=9)
    ep_dir = tmp_path / "yinxian9"
    (ep_dir / "briefs").mkdir(parents=True)
    (ep_dir / "briefs" / "t1_brief.json").write_text(
        json.dumps(
            {
                "topic_id": "yinxian9_t1",
                "title": "国家发改委发布电力市场现货交易新规",
                "claims": [{"statement": "跨省电力现货交易扩容"}],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    ingest_brief_episode(store, ep_dir, episode_num=9)

    # 2) Episode without episode_num missing bvid -> must use --episode-id command
    store.upsert_episode(
        episode_id="guancha_special_water",
        show_type="guancha",
        episode_num=None,
        title="水价改革特别观察",
        published_at="2026-12-21",
        bvid="",
    )

    rc = cli_main(["memory", "stats", "--db", str(db)])
    assert rc == 0
    captured = capsys.readouterr()
    payload = json.loads(captured.out)
    assert payload["missing_bvid_episodes_count"] == 2
    cmds = payload["missing_bvid_fix_commands"]
    assert "citeline memory set-bvid --show jianbao --episode-num 9 --bvid <BV号>" in cmds
    assert "citeline memory set-bvid --episode-id guancha_special_water --bvid <BV号>" in cmds
    assert "尚未补录 B 站 BV 号" in payload["missing_bvid_reminder"]
    # Stderr also surfaces the human-readable copy-pasteable reminder
    assert "citeline memory set-bvid --show jianbao --episode-num 9 --bvid <BV号>" in captured.err
    assert "citeline memory set-bvid --episode-id guancha_special_water --bvid <BV号>" in captured.err

    # Execute the exact suggested set-bvid commands and verify reminder clears
    assert cli_main(["memory", "set-bvid", "--db", str(db), "--show", "jianbao", "--episode-num", "9", "--bvid", "BV1YX09TEST"]) == 0
    assert cli_main(["memory", "set-bvid", "--db", str(db), "--episode-id", "guancha_special_water", "--bvid", "BV1WATER001"]) == 0
    capsys.readouterr()

    rc2 = cli_main(["memory", "stats", "--db", str(db)])
    assert rc2 == 0
    cap2 = capsys.readouterr()
    payload2 = json.loads(cap2.out)
    assert payload2["missing_bvid_episodes_count"] == 0
    assert payload2["missing_bvid_fix_commands"] == []
    assert payload2["missing_bvid_reminder"] == ""
    assert cap2.err == ""


def test_retro_report_and_ops_analytics_sync_integration(tmp_path: Path, monkeypatch, capsys) -> None:
    data_dir = tmp_path / "data"
    mem_db = data_dir / "memory" / "channel_memory.db"
    store = ChannelMemoryStore(mem_db)
    store.upsert_episode(
        episode_id="guancha_ep01",
        show_type="guancha",
        episode_num=1,
        title="消费税搬到4S店，地方还得继续抢工厂",
        published_at="2026-12-15",
        bvid="BV16VUTz4ENf",
    )
    store.upsert_episode(
        episode_id="guancha_ep02",
        show_type="guancha",
        episode_num=2,
        title="哈尔滨病猪流向追踪",
        published_at="2026-12-18",
        bvid="",
    )

    # 1) Test ops analytics CLI auto-syncs into channel_memory.db without network calls
    def _fake_pull_analytics(*, data_dir: Path | None = None):
        return {
            "platform": "bilibili",
            "status": "ok",
            "account": {"uname": "引线主理人", "mid": 999},
            "archive_count": 1,
            "archives": [
                {
                    "bvid": "BV16VUTz4ENf",
                    "title": "消费税搬到4S店，地方还得继续抢工厂",
                    "view": 21500,
                    "like": 980,
                    "coin": 420,
                    "favorite": 610,
                    "danmaku": 135,
                    "reply": 204,
                    "share": 150,
                }
            ],
        }

    monkeypatch.setattr("citeline.ops.bilibili.bilibili_pull_analytics", _fake_pull_analytics)
    rc = ops_cmd.dispatch(
        argparse.Namespace(command="ops", ops_action="analytics", data_dir=data_dir),
        CitelineConfig(),
        tmp_path / ".env",
    )
    assert rc == 0
    ops_out = json.loads(capsys.readouterr().out)
    assert ops_out["ok"] is True
    assert ops_out["memory_sync"]["synced_count"] == 1
    assert ops_out["missing_bvid_episodes_count"] == 1
    assert "citeline memory set-bvid --show guancha --episode-num 2 --bvid <BV号>" in ops_out["missing_bvid_fix_commands"]

    # 2) Enrich CTR & retention via retro helper, then generate retro report with performance + missing-bvid sections
    sync_episode_performance_to_memory(
        mem_db,
        episode_key="guancha_ep01",
        views=21500,
        likes=980,
        coins=420,
        favorites=610,
        ctr=0.089,
        retention=0.472,
    )

    bench = tmp_path / "golden_topics.json"
    bench.write_text(
        json.dumps(
            {
                "topics": [
                    {
                        "show_type": "main",
                        "episode_num": 900,
                        "episode_title": "消费税改革与地方财政博弈",
                        "date": "2026-12-16",
                        "summary": "财政部公告汽车消费税后移零售端，地方政府继续竞争工业产值。",
                    }
                ]
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    rubric = tmp_path / "rubric.json"
    report_md = tmp_path / "retro_report.md"
    our_topics_path = tmp_path / "our_topics.json"
    our_topics_path.write_text(
        json.dumps(
            [
                {
                    "title": "消费税搬到4S店，地方还得继续抢工厂",
                    "summary": "汽车消费税后移与4S店亏损55.7%的财政制度矛盾",
                    "date": "2026-12-15",
                }
            ],
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    rc_retro = commentary_cmd.dispatch(
        argparse.Namespace(
            command="commentary",
            commentary_action="retro",
            bootstrap=False,
            benchmark=bench,
            rubric=rubric,
            our_topics=our_topics_path,
            peer_count=5,
            apply=False,
            out=report_md,
            memory_db=mem_db,
        ),
        CitelineConfig(),
        tmp_path / ".env",
    )
    assert rc_retro == 0
    retro_out = json.loads(capsys.readouterr().out)
    assert retro_out["performance_summary"]["episodes_tracked"] == 1
    assert retro_out["performance_summary"]["total_views"] == 21500
    assert retro_out["performance_summary"]["avg_ctr"] == 0.089
    assert retro_out["performance_summary"]["avg_retention"] == 0.472
    assert retro_out["missing_bvid_episodes_count"] == 1

    md_text = report_md.read_text(encoding="utf-8")
    assert "## 4. 我方已发布期次真实表现复盘（B站数据）" in md_text
    assert "BV16VUTz4ENf" in md_text
    assert "21500" in md_text
    assert "8.9%" in md_text
    assert "47.2%" in md_text
    assert "## 5. 未补录 BV 号提醒" in md_text
    assert "citeline memory set-bvid --show guancha --episode-num 2 --bvid <BV号>" in md_text

    # Sanity check direct build_performance_summary & memory_cmd record-perf handler
    summary = build_performance_summary([{"episode_key": "ep_x", "play": 5000, "ctr": 6.5, "retention": 40.0}])
    assert summary["total_views"] == 5000
    assert summary["avg_ctr"] == 6.5
    rc_rec = memory_cmd.dispatch(
        argparse.Namespace(
            command="memory",
            memory_action="record-perf",
            db=mem_db,
            episode_id="guancha_ep01",
            bvid="BV16VUTz4ENf",
            views=22000,
            likes=1000,
            coins=430,
            favorites=620,
            ctr=0.091,
            retention=0.48,
            note="CLI补录",
        ),
        CitelineConfig(),
        tmp_path / ".env",
    )
    assert rc_rec == 0
    rec_out = json.loads(capsys.readouterr().out)
    assert rec_out["ok"] is True
    assert rec_out["performance"]["views"] == 22000
