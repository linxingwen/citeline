"""Unit tests for Citeline bi-temporal cross-episode memory & prediction ledger."""
from __future__ import annotations

import json
from pathlib import Path

from citeline.commentary.publish_pack import build_commentary_publish_pack
from citeline.memory import (
    ChannelMemoryStore,
    export_prediction_ledger,
    ingest_brief_episode,
    ingest_commentary_episode,
    recall_related_memory,
    render_callback_brief,
)


def _make_sample_commentary_dir(root: Path) -> Path:
    ep_dir = root / "ep01_consumption_tax"
    ep_dir.mkdir(parents=True, exist_ok=True)
    (ep_dir / "script_final_deai.md").write_text(
        "# 《引线观察》第 1 期：消费税搬到4S店，地方还得继续抢工厂\n\n"
        "> 制作日期：2026年12月15日\n\n"
        "---\n\n"
        "**小夏**：2026年12月14日，财政部发布2026年第31号公告，2027年1月1日起小汽车消费税后移零售端。\n\n"
        "**大维**：短期内地方政府不可能放弃招商引资。而且在汽车流通一线，这可能催生零公里二手车的低价关联套利风险，4S店亏损面高达55.7%。\n\n"
        "---\n\n"
        "**大维**：一旦未来消费税收入下划地方，地方政府可能通过暗中返税抢开票。\n",
        encoding="utf-8",
    )
    (ep_dir / "verified_facts.json").write_text(
        json.dumps(
            {
                "topic": "消费税搬到4S店，地方还得继续抢工厂",
                "date": "2026-12-15",
                "facts": [
                    {
                        "id": "F1",
                        "source": "财政部31号公告",
                        "claim": "2025年土地出让收入41,518亿元",
                        "quote": "",
                        "url": "https://szs.mof.gov.cn/zhengcefabu/202612/t20261214_4006479.htm",
                    },
                    {
                        "id": "F2",
                        "source": "中国汽车流通协会",
                        "claim": "2025年全国4S店亏损面高达55.7%",
                        "quote": "",
                        "url": "https://www.yicai.com/news/103100216.html",
                    },
                ],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    (ep_dir / "publish_pack.json").write_text(
        json.dumps(
            {
                "topic": "消费税搬到4S店，地方还得继续抢工厂",
                "duration_sec": 1349.0,
                "chapters": [
                    {"id": 1, "label": "01 破题纠偏", "start_ts": "00:00"},
                    {"id": 2, "label": "02 征管风险", "start_ts": "08:37"},
                ],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    return ep_dir


def test_memory_idempotent_ingest_and_bvid_preservation(tmp_path: Path):
    db = tmp_path / "memory.db"
    store = ChannelMemoryStore(db)
    ep_dir = _make_sample_commentary_dir(tmp_path)

    r1 = ingest_commentary_episode(store, ep_dir, episode_num=1, bvid="BV1TEST0001")
    assert r1["ok"] is True
    assert r1["entities_count"] >= 3
    assert r1["claims_count"] >= 2
    assert r1["metrics_count"] >= 2

    # Re-ingest without bvid -> must stay idempotent AND preserve existing bvid
    r2 = ingest_commentary_episode(store, ep_dir, episode_num=1)
    assert r2["ok"] is True
    st = store.stats()
    assert st["episodes"] == 1
    assert st["claims_total"] == r1["claims_count"]
    ep = store.get_episode("guancha_ep01_consumption_tax")
    assert ep is not None
    assert ep["bvid"] == "BV1TEST0001"


def test_memory_recall_open_prediction_boost_and_resolve(tmp_path: Path):
    store = ChannelMemoryStore(tmp_path / "memory.db")
    ep_dir = _make_sample_commentary_dir(tmp_path)
    ingest_commentary_episode(store, ep_dir, episode_num=1, bvid="BV1EP01XXXX")

    matches = recall_related_memory(
        store,
        "2027年多地查处4S店零公里二手车低价开票避税与消费税征管漏洞",
        top_k=3,
    )
    assert len(matches) == 1
    m = matches[0]
    assert m["episode_id"] == "guancha_ep01_consumption_tax"
    assert m["badge"] == "[合订本可核验]"
    assert "4S店" in m["matched_entities"] or "消费税" in m["matched_entities"]
    assert len(m["matched_open_claims"]) >= 1

    brief_md = render_callback_brief("2027年4S店零公里二手车避税", matches)
    assert "合订本可核验" in brief_md
    assert "BV1EP01XXXX" in brief_md

    # Resolve one open prediction -> status updates cleanly and ledger reflects it
    cid = m["matched_open_claims"][0]["claim_id"]
    resolved = store.resolve_claim(
        cid,
        status="verified",
        resolved_by_episode_id="guancha_ep08_auto_tax_followup",
        resolution_note="2027年Q2多省税务稽查通报印证套利风险",
    )
    assert resolved is not None and resolved["status"] == "verified"

    ledger_all = export_prediction_ledger(store, status="all")
    assert "`verified`" in ledger_all
    assert "guancha_ep08_auto_tax_followup" in ledger_all


def test_brief_episode_ingest_and_publish_pack_related_episodes(tmp_path: Path):
    store = ChannelMemoryStore(tmp_path / "memory.db")
    brief_dir = tmp_path / "brief_ep03"
    (brief_dir / "briefs").mkdir(parents=True)
    (brief_dir / "episode.json").write_text(
        json.dumps({"title": "【引线简报】第3期", "created_at": "2026-12-10", "episode_num": 3}, ensure_ascii=False),
        encoding="utf-8",
    )
    (brief_dir / "briefs" / "t1_brief.json").write_text(
        json.dumps(
            {
                "title": "国家卫健委通报民营医院医保支付违规",
                "claims": [{"statement": "医保支付与基层医院监管收紧"}],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    res = ingest_brief_episode(store, brief_dir, bvid="BV1n7CyzQE1E")
    assert res["ok"] is True
    assert res["topics_count"] == 1

    # Verify publish_pack appends 【相关往期回顾】
    ep_dir = _make_sample_commentary_dir(tmp_path)
    (ep_dir / "storyboard.json").write_text(json.dumps({"chapters": []}, ensure_ascii=False), encoding="utf-8")
    (ep_dir / "audio").mkdir(exist_ok=True)
    (ep_dir / "audio" / "vo_manifest.json").write_text(
        json.dumps({"duration_sec": 600.0, "sentences": []}, ensure_ascii=False),
        encoding="utf-8",
    )
    pack = build_commentary_publish_pack(
        ep_dir,
        related_episodes=[
            {
                "episode_label": "《引线观察》第1期",
                "title": "消费税搬到4S店，地方还得继续抢工厂",
                "bvid": "BV1EP01XXXX",
            }
        ],
    )
    desc_txt = Path(pack["description_path"]).read_text(encoding="utf-8")
    assert "【相关往期回顾】" in desc_txt
    assert "BV1EP01XXXX" in desc_txt


def test_memory_bitemporal_non_destructive_invalidation_and_migration(tmp_path: Path):
    import sqlite3

    db = tmp_path / "legacy_memory.db"
    # Simulate a legacy database without invalidated_at / superseded_by_* columns
    conn = sqlite3.connect(str(db))
    conn.executescript(
        """
        CREATE TABLE episodes (
            episode_id TEXT PRIMARY KEY, show_type TEXT NOT NULL DEFAULT 'guancha',
            episode_num INTEGER, title TEXT NOT NULL, published_at TEXT NOT NULL,
            bvid TEXT NOT NULL DEFAULT '', duration_sec REAL NOT NULL DEFAULT 0.0,
            summary TEXT NOT NULL DEFAULT '', chapters_json TEXT NOT NULL DEFAULT '[]',
            source_dir TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE TABLE entities (
            entity_id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL UNIQUE,
            category TEXT NOT NULL DEFAULT 'concept', aliases_json TEXT NOT NULL DEFAULT '[]',
            first_seen_at TEXT NOT NULL, last_seen_at TEXT NOT NULL
        );
        CREATE TABLE episode_entities (
            episode_id TEXT NOT NULL, entity_id INTEGER NOT NULL,
            weight REAL NOT NULL DEFAULT 1.0, mention_count INTEGER NOT NULL DEFAULT 1,
            PRIMARY KEY (episode_id, entity_id)
        );
        CREATE TABLE claims_predictions (
            claim_id INTEGER PRIMARY KEY AUTOINCREMENT, episode_id TEXT NOT NULL,
            kind TEXT NOT NULL DEFAULT 'judgment', statement TEXT NOT NULL,
            falsifiable_condition TEXT NOT NULL DEFAULT '', chapter_ts TEXT NOT NULL DEFAULT '',
            valid_at TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'open',
            resolved_by_episode_id TEXT NOT NULL DEFAULT '', resolution_note TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE TABLE metrics (
            metric_id INTEGER PRIMARY KEY AUTOINCREMENT, episode_id TEXT NOT NULL,
            metric_key TEXT NOT NULL, entity_name TEXT NOT NULL DEFAULT '',
            value_num REAL, raw_value TEXT NOT NULL, unit TEXT NOT NULL DEFAULT '',
            period_label TEXT NOT NULL DEFAULT '', source_url TEXT NOT NULL DEFAULT '',
            valid_at TEXT NOT NULL
        );
        """
    )
    conn.close()

    store = ChannelMemoryStore(db)
    store.upsert_episode(episode_id="ep1", show_type="guancha", title="第一期", published_at="2026-01-01")
    store.upsert_episode(episode_id="ep2", show_type="guancha", title="第二期", published_at="2026-06-01")

    c1 = store.add_claim_prediction(episode_id="ep1", statement="2026年补贴将维持不变")
    c2 = store.add_claim_prediction(episode_id="ep2", statement="2026年下半年补贴已下调20%")
    sup = store.supersede_claim(c1, c2, resolved_by_episode_id="ep2", resolution_note="政策转向")
    assert sup is not None
    assert sup["status"] == "superseded"
    assert sup["superseded_by_claim_id"] == c2
    assert sup["invalidated_at"] != ""

    m1 = store.add_metric(episode_id="ep1", metric_key="4S店亏损面", entity_name="汽车流通", raw_value="55.7%", value_num=55.7)
    m2 = store.add_metric(episode_id="ep2", metric_key="4S店亏损面", entity_name="汽车流通", raw_value="61.2%", value_num=61.2)
    ep1_data = store.get_episode("ep1")
    assert ep1_data is not None
    assert ep1_data["metrics"][0]["superseded_by_metric_id"] == m2
    assert ep1_data["metrics"][0]["invalidated_at"] != ""
    st = store.stats()
    assert st["claims_superseded"] == 1
    assert st["metrics"] == 2
    assert st["metrics_active"] == 1
