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


def test_item_level_brief_ingest_idempotency_batch_bvid_and_migration(tmp_path: Path):
    import sqlite3

    # 1. Legacy DB with 2 existing guancha episodes (no item_index/item_title/parent_episode_key)
    db = tmp_path / "legacy_two_guancha.db"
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
        INSERT INTO episodes VALUES
          ('guancha_ep01', 'guancha', 1, '消费税改革', '2026-12-15', 'BV1EP01', 1200.0, '消费税后移', '[]', '', '2026-12-15', '2026-12-15'),
          ('guancha_ep02', 'guancha', 2, '哈尔滨濒死病猪案', '2026-12-20', 'BV1EP02', 1100.0, '病猪胴体流向山东', '[]', '', '2026-12-20', '2026-12-20');
        """
    )
    conn.close()

    store = ChannelMemoryStore(db)
    ep1 = store.get_episode("guancha_ep01")
    ep2 = store.get_episode("guancha_ep02")
    assert ep1 is not None and ep1["item_index"] == 0 and ep1["bvid"] == "BV1EP01"
    assert ep2 is not None and ep2["item_index"] == 0 and ep2["bvid"] == "BV1EP02"

    # 2. Multi-item brief episode ingested at single-news-item granularity (without bvid)
    ep_dir = tmp_path / "yinxian7"
    (ep_dir / "briefs").mkdir(parents=True)
    for idx, (title, stmt) in enumerate(
        [
            ("国务院食安办约谈哈尔滨市政府：涉事屠宰厂向山东供应900余吨猪胴体", "哈尔滨涉事屠宰厂4个月发往山东900余吨猪胴体"),
            ("武汉降雪刷新65年极值三大站停运85个车次", "武汉汉口武昌站受降雪影响停运85车次"),
            ("塞尔维亚军工厂连环爆炸致11死超1700人就医", "爆炸波及周边中资企业"),
        ],
        start=1,
    ):
        (ep_dir / "briefs" / f"t{idx}_brief.json").write_text(
            json.dumps({"topic_id": f"yinxian7_t{idx}", "title": title, "claims": [{"statement": stmt}]}, ensure_ascii=False),
            encoding="utf-8",
        )

    r1 = ingest_brief_episode(store, ep_dir)
    assert r1["ok"] is True
    assert r1["show_type"] == "jianbao"
    assert r1["episode_num"] == 7
    assert r1["topics_count"] == 3
    assert r1["episode_ids"] == ["jianbao_yinxian7_t01", "jianbao_yinxian7_t02", "jianbao_yinxian7_t03"]

    st1 = store.stats()
    assert st1["episodes"] == 5  # 2 guancha + 3 jianbao items
    assert st1["missing_bvid_episodes_count"] == 1  # yinxian7 missing bvid

    # 3. Idempotent re-ingest must not duplicate rows or claims
    r2 = ingest_brief_episode(store, ep_dir)
    assert r2["topics_count"] == 3
    assert store.stats()["episodes"] == 5

    # 4. Batch set-bvid by (show_type, episode_num) updates all 3 items at once
    updated = store.set_episode_bvid_by_show_num("jianbao", 7, "BV1YINXIAN07")
    assert updated == 3
    for eid in r1["episode_ids"]:
        row = store.get_episode(eid)
        assert row is not None and row["bvid"] == "BV1YINXIAN07"
    assert store.stats()["missing_bvid_episodes_count"] == 0


def test_general_news_entity_extractor_jieba_regex_denoise_and_caps():
    from citeline.memory.ingest import extract_entities

    text = (
        "记者今日报道，国务院食安办依据国务院令第742号与财建〔2011〕599号，"
        "对哈尔滨市政府及《生猪屠宰管理条例》落实情况启动“飞行检查”。"
        "涉事企业雨润食品在哈尔滨经开区涉嫌违规屠宰病害猪胴体，流向山东省三家加工厂。"
        "2026年12月20日，相关部门表示情况正在调查中，网友高度关注，记者持续跟踪。"
        "此外，国家药监局、最高人民检察院、国家医保局、深圳市卫健委、成都市教育局、"
        "杭州市文旅局、广州市财政局、南京市税务局、苏州市人社局、合肥市发改委、"
        "郑州铁路局、武汉地铁集团、长沙市市场监管局、青岛港集团、宁德时代、比亚迪均在讨论之列。"
    )
    brief_ents = extract_entities(text, title="国务院食安办约谈哈尔滨市政府：飞行检查涉事屠宰厂", max_entities=10)
    guancha_ents = extract_entities(text, title="国务院食安办约谈哈尔滨市政府：飞行检查涉事屠宰厂", max_entities=18)

    assert len(brief_ents) <= 10
    assert len(guancha_ents) <= 18
    names_g = {n for n, _, _ in guancha_ents}
    assert "国务院令第742号" in names_g or "财建〔2011〕599号" in names_g
    assert "飞行检查" in names_g or "哈尔滨" in names_g or "哈尔滨市" in names_g
    # Generic stopwords and pure dates/numbers must be filtered out
    for forbidden in ("记者", "报道", "网友", "部门", "情况", "2026年", "12月", "20日", "大维", "小夏"):
        assert forbidden not in names_g


def test_cross_show_bidirectional_recall_undiluted_and_handoff_notes(tmp_path: Path):
    from types import SimpleNamespace
    from citeline.produce.handoff import build_continuity_notes_section

    db = tmp_path / "memory.db"
    store = ChannelMemoryStore(db)

    # Ingest 1 guancha episode + 1 multi-item jianbao episode with 1 matching item + 4 unrelated items
    ep_dir = _make_sample_commentary_dir(tmp_path)
    ingest_commentary_episode(store, ep_dir, episode_num=1, bvid="BV1GC01")

    jb_dir = tmp_path / "yinxian7"
    (jb_dir / "briefs").mkdir(parents=True)
    stories = [
        ("国务院食安办约谈哈尔滨市政府：涉事屠宰厂向山东供应900余吨猪胴体", "哈尔滨涉事屠宰厂4个月发往山东900余吨猪胴体"),
        ("武汉降雪刷新65年同期极值三大站停运85个车次", "武汉铁路局应急停运85趟列车"),
        ("塞尔维亚军工厂连环爆炸致11死超1700人就医", "贝尔格莱德附近工厂发生爆炸"),
        ("甘肃会宁5.8级地震两部门紧急拨付1.4亿元救灾资金", "财政部应急管理部下拨1.4亿元"),
        ("欧盟通过新一轮人工智能监管细则", "布鲁塞尔发布AI算力合规指引"),
    ]
    for i, (t, s) in enumerate(stories, start=1):
        (jb_dir / "briefs" / f"t{i}_brief.json").write_text(
            json.dumps({"topic_id": f"yinxian7_t{i}", "title": t, "claims": [{"statement": s}]}, ensure_ascii=False),
            encoding="utf-8",
        )
    ingest_brief_episode(store, jb_dir, bvid="BV1JB07")

    # Query about Harbin sick pig -> must hit jianbao_yinxian7_t01 with high undiluted score
    hits = recall_related_memory(store, "哈尔滨涉事屠宰厂向山东供应猪胴体被国务院食安办约谈后续通报", top_k=3)
    assert len(hits) >= 1
    assert hits[0]["episode_id"] == "jianbao_yinxian7_t01"
    assert hits[0]["source_badge"] == "[引线简报·第7期]"
    assert hits[0]["score"] >= 0.45

    # Cross-show recall: brief query hitting guancha episode + jianbao item via produce/handoff.py
    fake_script = SimpleNamespace(
        title="引线简报 第8期",
        chapters=[
            {"chapter_id": "t1", "label": "哈尔滨病猪追踪", "title": "哈尔滨涉事屠宰厂病猪胴体流向山东案提级调查最新通报"},
            {"chapter_id": "t2", "label": "汽车消费税后续", "title": "2027年小汽车消费税后移4S店零售端征管配套细则落地"},
        ],
    )
    notes_md = build_continuity_notes_section(fake_script, memory_db=db, exclude_episode_id="yinxian8")
    assert "[引线简报·第7期]" in notes_md
    assert "[引线观察·第1期]" in notes_md
    assert "channel_memory.db" in notes_md


def test_shortlist_three_state_classification_and_markdown_rendering(tmp_path: Path):
    from datetime import datetime, timezone
    from citeline.investigate.funnel import build_event_shortlist, render_shortlist_markdown
    from citeline.schema.models import ActorLevel, Channel, UnifiedItem

    store = ChannelMemoryStore(tmp_path / "mem.db")
    # Seed 2 prior items in channel_memory.db (Dec 18 and Dec 01)
    jb_dir = tmp_path / "yinxian7"
    (jb_dir / "briefs").mkdir(parents=True)
    (jb_dir / "episode.json").write_text(
        json.dumps({"title": "引线简报 第7期", "created_at": "2026-12-18", "episode_num": 7}, ensure_ascii=False),
        encoding="utf-8",
    )
    (jb_dir / "briefs" / "t1_brief.json").write_text(
        json.dumps(
            {
                "topic_id": "yinxian7_t1",
                "title": "哈尔滨涉事屠宰厂4个月向山东供应900余吨猪胴体",
                "claims": [{"statement": "涉事屠宰厂发往山东900余吨猪胴体，检疫流程存重大隐患"}],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    (jb_dir / "briefs" / "t2_brief.json").write_text(
        json.dumps(
            {
                "topic_id": "yinxian7_t2",
                "title": "武汉降雪刷新65年来同期极值三大站停运85个车次",
                "claims": [{"statement": "武汉汉口武昌站受降雪影响停运85车次"}],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    ingest_brief_episode(store, jb_dir, bvid="BV1JB07")

    # Seed an older item (>14 days ago: Dec 01) to test time-window -> FOLLOWUP_CANDIDATE (not DUPLICATE_SUSPECT)
    jb_old = tmp_path / "yinxian1"
    (jb_old / "briefs").mkdir(parents=True)
    (jb_old / "episode.json").write_text(
        json.dumps({"title": "引线简报 第1期", "created_at": "2026-12-01", "episode_num": 1}, ensure_ascii=False),
        encoding="utf-8",
    )
    (jb_old / "briefs" / "t1_brief.json").write_text(
        json.dumps(
            {
                "topic_id": "yinxian1_t1",
                "title": "塞尔维亚军工厂连环爆炸致11死超1700人就医",
                "claims": [{"statement": "塞尔维亚军工厂爆炸波及周边中资企业"}],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    ingest_brief_episode(store, jb_old, bvid="BV1JB01")

    now = datetime(2026, 12, 20, 8, 0, tzinfo=timezone.utc)
    def _mk_item(iid: str, title: str, summary: str) -> UnifiedItem:
        return UnifiedItem.create(
            channel=Channel.NEWS_APP,
            actor_level=ActorLevel.LOCAL_MEDIA,
            source_name="澎湃新闻",
            published_at=now,
            collected_at=now,
            url=f"https://www.thepaper.cn/{iid}",
            title=title,
            raw_text=summary,
        )

    items = [
        # 1. Duplicate suspect (within 14d, high similarity, NO progress cue)
        _mk_item("i_dup", "武汉降雪刷新65年来同期极值三大站停运85个车次", "武汉三大站受暴雪影响停运85个车次"),
        # 2. Followup candidate (progress cue: 提级 / 留置 / 通报)
        _mk_item("i_fup", "哈尔滨涉事屠宰厂向山东供应猪胴体案提级调查通报：5人被留置", "黑龙江提级调查并留置5名公职人员"),
        # 3. Older >14d topic -> FOLLOWUP_CANDIDATE (not DUPLICATE_SUSPECT)
        _mk_item(
            "i_old",
            "塞尔维亚军工厂连环爆炸事故伤员救治情况更新",
            "塞尔维亚军工厂连环爆炸事故造成11人死亡、超1700人就医，当地政府与中资企业正开展联合善后与安全评估。",
        ),
        # 4. Brand new unrelated topic -> NEW
        _mk_item(
            "i_new",
            "全国多地试点中小学春秋假引发家长与学校托育讨论",
            "浙江、广东、四川等多省市教育与文旅部门发布中小学春秋假试点安排，引发双职工家庭托管与休假讨论。",
        ),
    ]

    cands = build_event_shortlist(items, track="reference", top_k=10, memory_store=store, ref_date=now)
    by_title = {c.title: c for c in cands}

    assert by_title["武汉降雪刷新65年来同期极值三大站停运85个车次"].continuity_status == "DUPLICATE_SUSPECT"
    assert by_title["哈尔滨涉事屠宰厂向山东供应猪胴体案提级调查通报：5人被留置"].continuity_status == "FOLLOWUP_CANDIDATE"
    assert by_title["塞尔维亚军工厂连环爆炸事故伤员救治情况更新"].continuity_status == "FOLLOWUP_CANDIDATE"
    assert by_title["全国多地试点中小学春秋假引发家长与学校托育讨论"].continuity_status == "NEW"

    # DUPLICATE_SUSPECT must be demoted to bottom in markdown, NEVER deleted; FOLLOWUP_CANDIDATE gets [续集候选] + 1-line link
    md = render_shortlist_markdown(cands, generated_at=now)
    assert "[续集候选] 哈尔滨涉事屠宰厂向山东供应猪胴体案提级调查通报：5人被留置" in md
    assert "↳ 往期关联：[引线简报·第7期]" in md
    assert "⚠️ 疑似冷饭 / 近期已报" in md
    dup_pos = md.index("⚠️ 疑似冷饭 / 近期已报")
    assert "武汉降雪刷新65年来同期极值三大站停运85个车次" in md[dup_pos:]


def test_investigation_brief_compat_and_delta_fact_gate_matrix(tmp_path: Path):
    from citeline.produce.script_eval import evaluate_continuity_delta_gate
    from citeline.schema.models import CitationSpan, FactClaim, InvestigationBrief, InvestigationDepth

    # 1. Backward compatibility: legacy InvestigationBrief dict without continuity fields validates cleanly
    legacy = InvestigationBrief.model_validate(
        {
            "topic_id": "t_old",
            "title": "旧版简报结构",
            "claims": [
                {
                    "claim_id": "c1",
                    "statement": "旧版断言内容",
                    "depth_level": "L1_timeline",
                    "citations": [{"item_id": "item_legacy_000001", "char_start": 0, "char_end": 6, "quote": "旧版断言内容"}],
                }
            ],
        }
    )
    assert legacy.continuity_status is None
    assert legacy.continuity_ref is None
    assert legacy.delta_fact is None

    # 2. Seed recent memory item (2026-12-18)
    store = ChannelMemoryStore(tmp_path / "gate.db")
    jb_dir = tmp_path / "yinxian7"
    (jb_dir / "briefs").mkdir(parents=True)
    (jb_dir / "episode.json").write_text(
        json.dumps({"title": "引线简报 第7期", "created_at": "2026-12-18", "episode_num": 7}, ensure_ascii=False),
        encoding="utf-8",
    )
    (jb_dir / "briefs" / "t1_brief.json").write_text(
        json.dumps(
            {
                "topic_id": "yinxian7_t1",
                "title": "哈尔滨涉事屠宰厂4个月向山东供应900余吨猪胴体",
                "claims": [{"statement": "哈尔滨涉事屠宰厂4个月向山东供应900余吨猪胴体，四部门约谈市政府"}],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    ingest_brief_episode(store, jb_dir, bvid="BV1JB07")

    def _mk_brief(tid: str, title: str, stmt: str, **kw) -> InvestigationBrief:
        return InvestigationBrief(
            topic_id=tid,
            title=title,
            claims=[
                FactClaim(
                    claim_id="c1",
                    statement=stmt,
                    depth_level=InvestigationDepth.L1_TIMELINE,
                    citations=[CitationSpan(item_id="item_sample_000001", char_start=0, char_end=max(1, len(stmt)), quote=stmt)],
                )
            ],
            **kw,
        )

    # Case A: High-risk duplicate within 14d, undeclared -> FAIL
    b_fail_un = _mk_brief("t_a", "哈尔滨涉事屠宰厂4个月向山东供应900余吨猪胴体", "四部门约谈哈尔滨市政府")
    recs, fails, _ = evaluate_continuity_delta_gate([b_fail_un], store, ref_date="2026-12-20")
    assert len(fails) == 1 and recs[0]["level"] == "FAIL"

    # Case B: Declared followup with missing ref / too-short delta_fact / rehashed delta_fact -> FAIL
    b_fail_short = _mk_brief(
        "t_b1", "哈尔滨病猪后续", "涉事屠宰厂后续",
        continuity_status="followup", continuity_ref="jianbao_yinxian7_t01", delta_fact="今天有新进展",
    )
    _, fails_b1, _ = evaluate_continuity_delta_gate([b_fail_short], store, ref_date="2026-12-20")
    assert len(fails_b1) == 1

    b_fail_rehash = _mk_brief(
        "t_b2", "哈尔滨病猪后续", "涉事屠宰厂后续",
        continuity_status="followup", continuity_ref="jianbao_yinxian7_t01",
        delta_fact="哈尔滨涉事屠宰厂4个月向山东供应900余吨猪胴体，四部门约谈市政府",
    )
    _, fails_b2, _ = evaluate_continuity_delta_gate([b_fail_rehash], store, ref_date="2026-12-20")
    assert len(fails_b2) == 1 and "重合度过高" in fails_b2[0]

    # Case C: Valid followup with substantive delta_fact -> PASS
    b_pass_fup = _mk_brief(
        "t_c", "哈尔滨病猪案提级调查：5名公职人员被留置", "省纪委监委对5名监管人员采取留置措施",
        continuity_status="followup", continuity_ref="jianbao_yinxian7_t01",
        delta_fact="黑龙江省联合调查组提级查办，已对5名公职人员采取留置措施并封存涉事冷库",
    )
    recs_c, fails_c, _ = evaluate_continuity_delta_gate([b_pass_fup], store, ref_date="2026-12-20")
    assert len(fails_c) == 0 and recs_c[0]["level"] == "PASS"

    # Case D: distinct_same_entity with >=8 CJK chars -> PASS (INFO); empty -> FAIL
    b_distinct_ok = _mk_brief(
        "t_d1", "哈尔滨冰雪大世界正式开园", "冰雪旅游季启动",
        continuity_status="distinct_same_entity",
        delta_fact="同属哈尔滨地域但系冬季文旅开园报道，与屠宰食安案完全无关",
    )
    recs_d1, fails_d1, _ = evaluate_continuity_delta_gate([b_distinct_ok], store, ref_date="2026-12-20")
    assert len(fails_d1) == 0 and recs_d1[0]["level"] == "INFO"

    b_distinct_bad = _mk_brief(
        "t_d2", "哈尔滨冰雪大世界正式开园", "冰雪旅游季启动",
        continuity_status="distinct_same_entity", delta_fact="",
    )
    _, fails_d2, _ = evaluate_continuity_delta_gate([b_distinct_bad], store, ref_date="2026-12-20")
    assert len(fails_d2) == 1

    # Case E: Medium-score (0.35 <= score < 0.55) undeclared -> WARN (non-blocking)
    b_warn = _mk_brief("t_e", "哈尔滨生猪屠宰行业冬季合规抽查启动", "黑龙江省开展生猪屠宰检疫排查")
    recs_e, fails_e, warns_e = evaluate_continuity_delta_gate([b_warn], store, ref_date="2026-12-20")
    assert len(fails_e) == 0 and len(warns_e) == 1 and recs_e[0]["level"] == "WARN"


def test_e2e_pre_ingest_without_bvid_next_day_shortlist_and_set_bvid(tmp_path: Path):
    from datetime import datetime, timezone
    from citeline.investigate.funnel import build_event_shortlist
    from citeline.produce.handoff import write_video_handoff
    from citeline.schema.models import ActorLevel, Channel, UnifiedItem

    db = tmp_path / "channel_memory.db"
    ep_dir = tmp_path / "yinxian8"
    (ep_dir / "briefs").mkdir(parents=True)
    (ep_dir / "video").mkdir(parents=True)
    (ep_dir / "episode.json").write_text(
        json.dumps({"title": "引线简报 第8期", "created_at": "2026-12-20", "episode_num": 8}, ensure_ascii=False),
        encoding="utf-8",
    )
    (ep_dir / "briefs" / "t1_brief.json").write_text(
        json.dumps(
            {
                "topic_id": "yinxian8_t1",
                "title": "名创优品分层社保引发加盟商合规风波",
                "claims": [{"statement": "内地4726家门店逾九成由合伙人运营"}],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    # Step 1: Video handoff triggers pre-ingest WITHOUT bvid
    vh = write_video_handoff(
        handoff_dir=ep_dir / "handoff",
        video_dir=ep_dir / "video",
        episode_id="yinxian8",
        manifest={"duration": 360.0, "visual_audit": {"passed": True}},
        auto_ingest_memory=True,
        memory_db=db,
    )
    vh_txt = vh.read_text(encoding="utf-8")
    assert "set-bvid --show jianbao --episode-num 8 --bvid" in vh_txt

    store = ChannelMemoryStore(db)
    assert store.stats()["missing_bvid_episodes_count"] == 1

    # Step 2: Next-day shortlist immediately flags duplicate without waiting for BV ID
    next_day = datetime(2026, 12, 21, 9, 0, tzinfo=timezone.utc)
    cand = build_event_shortlist(
        [
            UnifiedItem.create(
                channel=Channel.NEWS_APP,
                actor_level=ActorLevel.LOCAL_MEDIA,
                source_name="财新网",
                published_at=next_day,
                collected_at=next_day,
                url="https://www.caixin.com/next_1",
                title="名创优品分层社保引发加盟商合规风波",
                raw_text="内地4726家门店合伙人社保缴纳情况",
            )
        ],
        track="reference",
        memory_store=store,
        ref_date=next_day,
    )
    assert cand[0].continuity_status == "DUPLICATE_SUSPECT"

    # Step 3: Batch set-bvid closes the loop
    n_upd = store.set_episode_bvid_by_show_num("jianbao", 8, "BV1YINXIAN08")
    assert n_upd == 1
    assert store.stats()["missing_bvid_episodes_count"] == 0


