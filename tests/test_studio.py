"""Offline unit and API tests for Citeline Studio web workbench."""

from __future__ import annotations

import sys
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from citeline.config import CitelineConfig
from citeline.investigate.llm import OpenAICompatibleClient
from citeline.studio.jobs import JobBusyError, JobManager
from citeline.studio.server import create_studio_app
from citeline.studio.workspaces import parse_shortlist_markdown


_TINY_PNG = (
    b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
    b"\x08\x02\x00\x00\x00\x90wS\xde\x00\x00\x00\x0cIDATx\x9cc`\x00\x00\x00"
    b"\x02\x00\x01H\xaf\xa4q\x00\x00\x00\x00IEND\xaeB`\x82"
)


def _make_client(tmp_path: Path) -> TestClient:
    cfg = CitelineConfig(
        data_dir=tmp_path / "data",
        dailyhot_url="http://127.0.0.1:19991",
        rsshub_url="http://127.0.0.1:19992",
        llm_base_url="",
    )
    app = create_studio_app(cfg, repo_root=tmp_path, data_root=tmp_path / "data")
    return TestClient(app)


def test_studio_index_and_status(tmp_path: Path) -> None:
    client = _make_client(tmp_path)
    r_idx = client.get("/")
    assert r_idx.status_code == 200
    assert "CITELINE STUDIO" in r_idx.text

    r_st = client.get("/api/status")
    assert r_st.status_code == 200
    body = r_st.json()
    assert "reference" in body["track_specs"]
    assert "deep_dive" in body["track_specs"]
    assert body["track_specs"]["deep_dive"]["supports_synthesize"] is True
    assert body["active_job"] is None


def test_episode_lifecycle_and_legacy_discovery(tmp_path: Path) -> None:
    # Seed a legacy episode directory like data/yinxian_ep01
    legacy = tmp_path / "data" / "legacy_ep01"
    (legacy / "publish_pack").mkdir(parents=True)
    (legacy / "vo_lines.txt").write_text("1|这是一条测试口播。\n", encoding="utf-8")
    (legacy / "publish_pack" / "bilibili_description.txt").write_text("00:00 开场\n", encoding="utf-8")

    client = _make_client(tmp_path)
    eps = client.get("/api/episodes").json()["episodes"]
    assert any(e["episode_id"] == "legacy_ep01" and not e["managed"] for e in eps)

    # Create managed deep_dive episode
    r_new = client.post(
        "/api/episodes",
        json={"episode_id": "deep01", "title": "深度首期", "track": "deep_dive"},
    )
    assert r_new.status_code == 200
    assert r_new.json()["meta"]["track"] == "deep_dive"
    assert r_new.json()["meta"]["extensions"] == {}

    # Duplicate ID rejected
    r_dup = client.post("/api/episodes", json={"episode_id": "deep01", "title": "重复", "track": "reference"})
    assert r_dup.status_code == 409

    # Invalid ID rejected
    r_bad = client.post("/api/episodes", json={"episode_id": "../hack", "title": "bad"})
    assert r_bad.status_code == 400


def test_script_edit_long_line_warning_and_card_upload(tmp_path: Path) -> None:
    client = _make_client(tmp_path)
    client.post("/api/episodes", json={"episode_id": "ep02", "title": "第二期", "track": "reference"})

    long_sentence = "1|" + "测试" * 35  # 70 chars > 56
    r_save = client.put("/api/episodes/ep02/script", json={"text": f"0|短句测试。\n{long_sentence}\n"})
    assert r_save.status_code == 200
    vo = r_save.json()
    assert vo["exists"] is True
    assert vo["long_line_count"] == 1

    # Valid PNG upload
    r_up = client.post(
        "/api/episodes/ep02/cards/card_01.png",
        files={"file": ("card_01.png", _TINY_PNG, "image/png")},
    )
    assert r_up.status_code == 200
    assert r_up.json()["replaced"] is True

    # Non-PNG rejected
    r_bad_png = client.post(
        "/api/episodes/ep02/cards/card_01.png",
        files={"file": ("card_01.png", b"not-a-png", "image/png")},
    )
    assert r_bad_png.status_code == 400

    # Path traversal rejected
    r_trav = client.post(
        "/api/episodes/ep02/cards/..%2Fevil.png",
        files={"file": ("evil.png", _TINY_PNG, "image/png")},
    )
    assert r_trav.status_code in (400, 404)


def test_job_manager_single_concurrency_and_stream(tmp_path: Path) -> None:
    jm = JobManager(jobs_dir=tmp_path / "jobs", cwd=tmp_path)
    rec = jm.start_job(
        kind="test",
        title="短暂测试任务",
        commands=[[sys.executable, "-c", "import time; print('step1', flush=True); time.sleep(0.35); print('done')"]],
        episode_id="ep02",
    )
    # Concurrent job must be rejected to protect 8GB VRAM single-concurrency
    with pytest.raises(JobBusyError):
        jm.start_job(kind="test2", title="并发冲突", commands=[[sys.executable, "-c", "print('x')"]])

    lines = list(jm.stream_lines(rec.job_id, poll_timeout=5.0))
    assert any("step1" in ln for ln in lines)
    assert any("done" in ln for ln in lines)

    # Wait briefly for worker finally block to settle
    for _ in range(20):
        cur = jm.get_job(rec.job_id)
        if cur and cur.status != "running":
            break
        time.sleep(0.05)
    assert jm.get_job(rec.job_id).status == "succeeded"  # type: ignore[union-attr]
    bundle = jm.build_error_bundle(rec.job_id)
    assert "WEB_AI_CONTEXT.md" in bundle


def test_parse_shortlist_markdown_supports_proposals_and_candidates() -> None:
    md = """# Citeline 备选选题推荐单
### P1. 隧道安全与基建标准重构（综合分 9.2）
核心论点：四起事件指向同一套设计规范。
## 1. 精准惩治新型隐性腐败 最高检发布金融领域职务犯罪典型案例
- **综合评分**：`8.3` ｜ **建议形态**：简报快讯
- **代表性原文**：
  - 中国新闻网（2026-12-09）：[原文](https://example.gov.cn/a)
"""
    parsed = parse_shortlist_markdown(md)
    assert len(parsed["proposals"]) == 1
    assert parsed["proposals"][0]["id"] == "P1"
    assert parsed["proposals"][0]["score"] == 9.2
    assert len(parsed["candidates"]) == 1
    assert parsed["candidates"][0]["score"] == 8.3


def test_shortlist_deduplicates_same_url_and_penalizes_routine_reverse_repo() -> None:
    from datetime import datetime, timezone

    from citeline.investigate.funnel import build_event_shortlist
    from citeline.schema.models import ActorLevel, Channel, UnifiedItem

    t1 = datetime(2026, 12, 9, 1, 0, tzinfo=timezone.utc)
    t2 = datetime(2026, 12, 9, 1, 5, tzinfo=timezone.utc)
    dup1 = UnifiedItem.create(
        channel=Channel.NEWS_APP,
        actor_level=ActorLevel.CENTRAL_MEDIA,
        source_name="中国新闻网",
        published_at=t1,
        collected_at=t1,
        url="https://www.chinanews.com.cn/cj/2026/12-09/10745284.shtml",
        title="12月9日央行开展2425亿元隔夜逆回购操作",
        raw_text="12月9日央行开展2425亿元隔夜逆回购操作，利率维持不变。",
    )
    dup2 = UnifiedItem.create(
        channel=Channel.NEWS_APP,
        actor_level=ActorLevel.CENTRAL_MEDIA,
        source_name="中国新闻网",
        published_at=t2,
        collected_at=t2,
        url="https://www.chinanews.com.cn/cj/2026/12-09/10745284.shtml",
        title="12月9日央行开展2425亿元隔夜逆回购操作",
        raw_text="12月9日央行开展2425亿元隔夜逆回购操作，利率维持不变。更多详情略。",
    )
    real = UnifiedItem.create(
        channel=Channel.NEWS_APP,
        actor_level=ActorLevel.CENTRAL_MEDIA,
        source_name="中国新闻网",
        published_at=t1,
        collected_at=t1,
        url="https://www.chinanews.com.cn/gn/2026/12-09/10745323.shtml",
        title="最高检发布金融领域职务犯罪典型案例",
        raw_text="精准惩治新型隐性腐败，最高检发布金融领域职务犯罪典型案例。",
    )
    cands = build_event_shortlist([dup1, dup2, real], top_k=5, track="reference")
    repo_cand = [c for c in cands if "逆回购" in c.title][0]
    assert repo_cand.item_count == 1
    assert cands[0].title == "最高检发布金融领域职务犯罪典型案例"
    assert cands[0].score > repo_cand.score


def test_llm_reasoning_effort_accepts_none_and_rejects_medium() -> None:
    c = OpenAICompatibleClient(
        base_url="http://127.0.0.1:8080/v1",
        api_key="local-atomic-engine",
        model="auto",
        reasoning_effort="none",
    )
    assert c.reasoning_effort == "none"

    with pytest.raises(ValueError):
        OpenAICompatibleClient(
            base_url="http://127.0.0.1:8080/v1",
            api_key="local-atomic-engine",
            model="auto",
            reasoning_effort="medium",
        )


def test_gov_and_commercial_media_cluster_alignment() -> None:
    from datetime import datetime, timezone

    from citeline.investigate.events import cluster_events
    from citeline.schema.models import ActorLevel, Channel, UnifiedItem

    now = datetime(2026, 12, 8, 8, 0, tzinfo=timezone.utc)
    gov_item = UnifiedItem.create(
        channel=Channel.GOV,
        actor_level=ActorLevel.CENTRAL_GOV,
        source_name="RSSHub-国家发改委",
        published_at=now,
        collected_at=now,
        url="https://www.ndrc.gov.cn/demo-1",
        title="国家发展和改革委员会关于印发《2026年汽车以旧换新补贴实施细则》的通知",
        raw_text="为进一步推动汽车以旧换新补贴政策落地，现印发实施细则。",
    )
    media_item = UnifiedItem.create(
        channel=Channel.NEWS_APP,
        actor_level=ActorLevel.COMMERCIAL_MEDIA,
        source_name="RSSHub-财新网",
        published_at=now,
        collected_at=now,
        url="https://www.caixin.com/demo-1",
        title="发改委汽车以旧换新补贴新政落地，多地经销商反馈核销流程提速",
        raw_text="记者走访多家汽车经销商获悉，国家发改委最新一轮汽车以旧换新补贴标准已开始执行。",
    )
    clusters = cluster_events([gov_item, media_item])
    assert len(clusters) == 1
    assert not any("仅单一渠道" in g for g in clusters[0].silence_gaps)
    assert not any("缺少一线现场" in g for g in clusters[0].silence_gaps)


def test_archive_search_filters_non_official_media(tmp_path: Path) -> None:
    from datetime import datetime, timezone

    from citeline.schema.models import ActorLevel, Channel, UnifiedItem
    from citeline.storage.archive import ArchiveStore

    client = _make_client(tmp_path)
    client.post(
        "/api/episodes",
        json={"episode_id": "ep03", "title": "第三期", "track": "reference", "data_dir": str(tmp_path / "data" / "brief_live")},
    )
    store = ArchiveStore(tmp_path / "data" / "brief_live")
    now = datetime(2026, 12, 8, 10, 0, tzinfo=timezone.utc)
    store.save(
        UnifiedItem.create(
            channel=Channel.GOV,
            actor_level=ActorLevel.CENTRAL_GOV,
            source_name="国家发改委",
            published_at=now,
            collected_at=now,
            url="https://gov.cn/1",
            title="关于算力补贴的通知",
            raw_text="推进全国算力补贴政策。",
        )
    )
    store.save(
        UnifiedItem.create(
            channel=Channel.NEWS_APP,
            actor_level=ActorLevel.COMMERCIAL_MEDIA,
            source_name="财新网",
            published_at=now,
            collected_at=now,
            url="https://caixin.com/1",
            title="算力补贴落地调查：西部机房利用率分化",
            raw_text="财新调研多家数据中心发现，算力补贴在不同省份落地差异明显。",
        )
    )

    r = client.get("/api/episodes/ep03/archive-search", params={"q": "算力补贴", "non_official_only": "true"})
    assert r.status_code == 200
    body = r.json()
    assert body["total"] == 1
    assert body["items"][0]["source_name"] == "财新网"
    assert body["items"][0]["actor_level"] == "commercial_media"


def test_archive_rule_retriever_blocks_unrelated_regulation_leak(tmp_path: Path) -> None:
    from datetime import datetime, timezone

    from citeline.investigate.investigator import ArchiveRuleRetriever
    from citeline.schema.models import ActorLevel, Channel, UnifiedItem
    from citeline.storage.archive import ArchiveStore

    store = ArchiveStore(tmp_path / "archive")
    now = datetime(2026, 12, 8, 10, 0, tzinfo=timezone.utc)
    store.save(
        UnifiedItem.create(
            channel=Channel.GOV,
            actor_level=ActorLevel.CENTRAL_GOV,
            source_name="中国政府网",
            published_at=now,
            collected_at=now,
            url="https://gov.cn/reg",
            title="政务数据共享条例",
            raw_text="国务院公布《政务数据共享条例》，推进政务数据安全共享。",
        )
    )
    ret = ArchiveRuleRetriever(store)
    # Unrelated topic keyword + generic "条例"/"预算" must NOT pull unrelated 政务数据共享条例
    assert ret.retrieve(query_hints=["居民消费价格", "条例", "预算"], exclude_ids=set()) == []
    assert ret.retrieve(query_hints=["国家电网", "条例", "公告"], exclude_ids=set()) == []


def test_scriptwriter_never_splits_zhongji_or_zhongguo_and_clean_short_label() -> None:
    from citeline.produce.scriptwriter import _split_subtitle_clauses, make_clean_short_label
    from citeline.schema.models import CitationSpan, FactClaim, InvestigationBrief, InvestigationDepth

    clauses = _split_subtitle_clauses("2024年12月23日北京市人民检察院第二分院向北京市第二中级人民法院提起公诉")
    joined = "，".join(clauses)
    assert "中，级" not in joined
    clauses2 = _split_subtitle_clauses("本次交易尚需经上交所审核通过及中国证监会同意注册后方可实施")
    assert "中，国" not in "，".join(clauses2)

    dummy_claim = FactClaim(
        claim_id="C1",
        statement="测试事实陈述。",
        depth_level=InvestigationDepth.L1_TIMELINE,
        citations=[CitationSpan(item_id="a" * 32, char_start=0, char_end=6, quote="测试事实陈述")],
    )
    b1 = InvestigationBrief(topic_id="t1", title="国家统计局：2026年11月份居民消费价格同比上涨0.6%", claims=[dummy_claim])
    b2 = InvestigationBrief(topic_id="t2", title="能源早报｜国家电网纪委回应“招聘笔试被指涉嫌泄题”", claims=[dummy_claim])
    lbl1 = make_clean_short_label(b1)
    lbl2 = make_clean_short_label(b2)
    assert not lbl1.startswith("国家统计局")
    assert "2026" not in lbl1
    assert not lbl2.startswith("能源早报")


def test_cloud_llm_status_hides_key_and_env_routing(tmp_path: Path) -> None:
    from citeline.studio.server import _build_llm_env

    cfg = CitelineConfig(
        data_dir=tmp_path / "data",
        profiles_dir=tmp_path / "profiles",
        dailyhot_url="http://127.0.0.1:19991",
        rsshub_url="http://127.0.0.1:19992",
        llm_base_url="",
        cloud_llm_base_url="https://api.deepseek.com/v1",
        cloud_llm_api_key="sk-secret-do-not-leak",
        cloud_llm_models=("deepseek-chat", "deepseek-reasoner"),
        cloud_llm_label="DeepSeek",
    )
    (tmp_path / "profiles").mkdir(parents=True)
    (tmp_path / "profiles" / "yinxian_brief.yaml").write_text("profile_id: yinxian_brief\nshow_name: 引线简报\n", encoding="utf-8")
    (tmp_path / "profiles" / "host_avatar.png").write_bytes(_TINY_PNG)

    app = create_studio_app(cfg, repo_root=tmp_path, data_root=tmp_path / "data")
    client = TestClient(app)
    st = client.get("/api/status").json()
    assert st["cloud_llm"]["configured"] is True
    assert st["cloud_llm"]["models"] == ["deepseek-chat", "deepseek-reasoner"]
    assert "sk-secret" not in str(st)
    assert any(p["id"] == "yinxian_brief" for p in st["branding"]["profiles"])
    assert st["branding"]["host_avatar"].endswith("host_avatar.png")

    env = _build_llm_env("cloud:deepseek-chat", cfg)
    assert env["CITELINE_LLM_BASE_URL"] == "https://api.deepseek.com/v1"
    assert env["CITELINE_LLM_MODEL"] == "deepseek-chat"
    assert env["CITELINE_LLM_API_KEY"] == "sk-secret-do-not-leak"


def test_confirm_topics_persists_handoff_file_and_blocks_readonly_sample(tmp_path: Path) -> None:
    import json

    client = _make_client(tmp_path)
    r_new = client.post(
        "/api/episodes",
        json={"episode_id": "yinxian8", "title": "引线简报 第8期", "track": "reference"},
    )
    assert r_new.status_code == 200

    # Empty selection rejected
    r_empty = client.post("/api/episodes/yinxian8/confirm-topics", json={"topics": [], "note": ""})
    assert r_empty.status_code == 400

    # Initial status before confirm
    r_get0 = client.get("/api/episodes/yinxian8/selected-topics")
    assert r_get0.status_code == 200
    assert r_get0.json()["exists"] is False

    # Confirm valid topics
    payload = {
        "note": "优先核查两条民生政策",
        "topics": [
            {
                "title": "国家发改委发布新规",
                "keyword": "发改委 新规",
                "urls": ["https://www.ndrc.gov.cn/a"],
                "sources": ["国家发改委"],
                "topic_bucket": "民生政策",
                "score": 8.6,
            },
            {
                "title": "某车企披露季报数据",
                "keyword": "车企 季报",
                "urls": ["https://example.com/b"],
                "sources": ["财新网"],
                "topic_bucket": "宏观产业",
                "score": 7.9,
            },
        ],
    }
    r_save = client.post("/api/episodes/yinxian8/confirm-topics", json=payload)
    assert r_save.status_code == 200
    saved = r_save.json()
    assert saved["saved"] is True
    assert saved["count"] == 2
    assert saved["handoff_command"] == "yinxian8 选好了，共 2 条"

    out_file = Path(saved["path"])
    assert out_file.is_file()
    disk = json.loads(out_file.read_text(encoding="utf-8"))
    assert disk["episode_id"] == "yinxian8"
    assert disk["note"] == "优先核查两条民生政策"
    assert [t["order"] for t in disk["topics"]] == [1, 2]

    # Reload via GET
    r_get1 = client.get("/api/episodes/yinxian8/selected-topics")
    assert r_get1.status_code == 200
    assert r_get1.json()["exists"] is True
    assert r_get1.json()["count"] == 2
    assert r_get1.json()["handoff_command"] == "yinxian8 选好了，共 2 条"

    # Read-only sample protection
    r_ro = client.post("/api/episodes/yinxian7/confirm-topics", json=payload)
    assert r_ro.status_code == 403


def test_studio_shortlist_stage1_cache_and_fast_status(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from datetime import datetime, timezone

    from citeline.schema.models import ActorLevel, Channel, UnifiedItem
    from citeline.storage.archive import ArchiveStore

    calls = {"build": 0}
    import citeline.investigate.funnel as funnel_mod

    orig_build = funnel_mod.build_event_shortlist

    def _counted_build(*args, **kwargs):
        calls["build"] += 1
        return orig_build(*args, **kwargs)

    monkeypatch.setattr(funnel_mod, "build_event_shortlist", _counted_build)

    client = _make_client(tmp_path)
    arch_dir = tmp_path / "data" / "brief_live"
    client.post(
        "/api/episodes",
        json={"episode_id": "ep_cache", "title": "缓存测试", "track": "reference", "data_dir": str(arch_dir)},
    )
    store = ArchiveStore(arch_dir)
    now = datetime(2026, 12, 21, 8, 0, tzinfo=timezone.utc)
    store.save(
        UnifiedItem.create(
            channel=Channel.NEWS_APP,
            actor_level=ActorLevel.CENTRAL_MEDIA,
            source_name="中国新闻网",
            published_at=now,
            collected_at=now,
            url="https://example.com/1",
            title="缓存测试新闻标题",
            raw_text="这是一条用于验证 Studio shortlist 内存缓存命中的测试新闻正文。",
        )
    )

    r1 = client.get("/api/episodes/ep_cache/shortlist")
    r2 = client.get("/api/episodes/ep_cache/shortlist")
    assert r1.status_code == 200 and r2.status_code == 200
    assert calls["build"] == 1  # Second call hits in-memory stage1 cache
    assert r2.json()["raw_recent_count"] == 1


def test_inverted_pyramid_narrative_order_and_no_hanging_quote(tmp_path: Path) -> None:
    from datetime import datetime, timezone

    from citeline.produce.scriptwriter import _split_subtitle_clauses, build_video_script
    from citeline.schema.models import ActorLevel, Channel, CitationSpan, FactClaim, InvestigationBrief, InvestigationDepth, UnifiedItem
    from citeline.storage.archive import ArchiveStore

    # 1) Never leave a hanging quote verb like "发帖称" at clause end
    clauses = _split_subtitle_clauses("多名网友在社交平台发帖称，培训机构考前密卷与真题高度重合")
    assert not any(c.endswith("发帖称") for c in clauses)

    # 2) Undated incident must precede dated official response in narrative order
    store = ArchiveStore(tmp_path / "arch")
    now = datetime(2026, 12, 9, 8, 0, tzinfo=timezone.utc)
    raw = "笔试结束后多名网友发帖称考前密卷与真题高度重合。12月8日国家电网纪委回应称相关部门已介入调查。"
    it = UnifiedItem.create(
        channel=Channel.NEWS_APP,
        actor_level=ActorLevel.LOCAL_MEDIA,
        source_name="界面新闻",
        published_at=now,
        collected_at=now,
        url="https://example.com/sg",
        title="国家电网招聘笔试被指泄题",
        raw_text=raw,
    )
    store.save(it)
    c_resp = FactClaim(
        claim_id="C1",
        statement="12月8日国家电网纪委回应称相关部门已介入调查。",
        depth_level=InvestigationDepth.L1_TIMELINE,
        event_time=datetime(2026, 12, 8, tzinfo=timezone.utc),
        citations=[CitationSpan(item_id=it.item_id, char_start=raw.index("12月8日"), char_end=len(raw), quote=raw[raw.index("12月8日"):])],
    )
    c_inc = FactClaim(
        claim_id="C2",
        statement="笔试结束后多名网友发帖称考前密卷与真题高度重合。",
        depth_level=InvestigationDepth.L1_TIMELINE,
        event_time=None,
        citations=[CitationSpan(item_id=it.item_id, char_start=0, char_end=raw.index("12月8日"), quote=raw[:raw.index("12月8日")])],
    )
    brief = InvestigationBrief(topic_id="sg", title="国家电网招聘笔试被指泄题", claims=[c_resp, c_inc])
    script = build_video_script(brief, store, include_intro_outro=False)
    texts = [ln.display_text for ln in script.lines]
    inc_pos = next(i for i, t in enumerate(texts) if "高度重合" in t)
    resp_pos = next(i for i, t in enumerate(texts) if "介入调查" in t)
    assert inc_pos < resp_pos


def test_episode_detail_script_eval_absent_present_and_refresh(tmp_path: Path) -> None:
    from datetime import datetime, timezone

    from citeline.produce.scriptwriter import ChapterSpec, ScriptLine, VideoScript, write_vo_lines
    from citeline.schema.models import CitationSpan, FactClaim, InvestigationBrief, InvestigationDepth

    client = _make_client(tmp_path)
    r_create = client.post("/api/episodes", json={"episode_id": "ep_eval", "title": "评分测试期", "track": "reference"})
    assert r_create.status_code == 200

    # 1) Absent script.json / briefs -> script_eval is None
    r_empty = client.get("/api/episodes/ep_eval")
    assert r_empty.status_code == 200
    assert r_empty.json()["script_eval"] is None

    ep_dir = tmp_path / "data" / "studio_episodes" / "ep_eval"
    briefs_dir = ep_dir / "briefs"
    video_dir = ep_dir / "video"

    # 2) Corrupt script.json never breaks API
    (video_dir / "script.json").write_text("{broken json", encoding="utf-8")
    r_broken = client.get("/api/episodes/ep_eval")
    assert r_broken.status_code == 200
    assert r_broken.json()["script_eval"] is None

    # 3) Valid brief + script.json -> returns full ScriptEvalReport dict
    quote = "2026年11月份，全国居民消费价格同比上涨0.6%，环比下降0.1%。"
    brief = InvestigationBrief(
        topic_id="ep_eval-01",
        title="2026年11月份全国居民消费价格同比上涨0.6%",
        claims=[
            FactClaim(
                claim_id="C1",
                statement=quote,
                depth_level=InvestigationDepth.L3_PUBLIC_DATA,
                event_time=datetime(2026, 11, 15, tzinfo=timezone.utc),
                citations=[
                    CitationSpan(
                        item_id="a" * 32,
                        char_start=0,
                        char_end=len(quote),
                        quote=quote,
                    )
                ],
            )
        ],
    )
    (briefs_dir / "t01_brief.json").write_text(brief.model_dump_json(indent=2), encoding="utf-8")

    script = VideoScript(
        topic_id="ep_eval",
        title="评分测试期",
        chapters=[
            ChapterSpec(chapter_id="ch_intro", label="导语", title="开场"),
            ChapterSpec(chapter_id="ep_eval-01", label="消费价格", title=brief.title),
        ],
        lines=[
            ScriptLine(
                line_id=1,
                chapter_id="ch_intro",
                display_text="欢迎收看本期节目，先来看11月物价数据。",
                spoken_text="欢迎收看本期节目，先来看11月物价数据。",
                shot_type="host_center",
            ),
            ScriptLine(
                line_id=2,
                chapter_id="ep_eval-01",
                claim_id="C1",
                display_text="11月份全国居民消费价格同比上涨0.6%，环比下降0.1%。",
                spoken_text="11月份全国居民消费价格同比上涨0.6%，环比下降0.1%。",
                shot_type="news_photo",
            ),
        ],
    )
    vo_path = write_vo_lines(script, video_dir / "vo_lines.txt")
    (video_dir / "script.json").write_text(script.model_dump_json(indent=2), encoding="utf-8")

    r_ok = client.get("/api/episodes/ep_eval")
    assert r_ok.status_code == 200
    ev = r_ok.json()["script_eval"]
    assert isinstance(ev, dict)
    assert isinstance(ev["total_score"], (int, float))
    assert 0 <= ev["total_score"] <= 100
    assert isinstance(ev["grade"], str) and ev["grade"]
    assert isinstance(ev["dimensions"], list) and len(ev["dimensions"]) == 6
    assert isinstance(ev["topics"], list)
    assert isinstance(ev["top_issues"], list)
    assert isinstance(ev["summary"], str)

    # 4) Saving vo_lines.txt refreshes script_eval cleanly
    r_put = client.put("/api/episodes/ep_eval/script", json={"text": vo_path.read_text(encoding="utf-8")})
    assert r_put.status_code == 200
    put_body = r_put.json()
    assert put_body["exists"] is True
    assert isinstance(put_body["script_eval"], dict)
    assert isinstance(put_body["script_eval"]["total_score"], (int, float))


def test_reference_five_to_seven_capacity_prompt_and_studio_assets(tmp_path: Path) -> None:
    from citeline.studio.server import _WEB_AI_REFERENCE_PICK_PROMPT

    assert "5–7 条" in _WEB_AI_REFERENCE_PICK_PROMPT
    assert "默认推荐 6 条" in _WEB_AI_REFERENCE_PICK_PROMPT
    for bucket in ("国际与跨国科技", "民生政策", "宏观产业", "制度张力", "司法问责", "社会切面"):
        assert bucket in _WEB_AI_REFERENCE_PICK_PROMPT

    client = _make_client(tmp_path)
    st = client.get("/api/status").json()
    assert "5–7 条跨题材新闻拼盘（默认推荐 6 条）" in st["track_specs"]["reference"]["tagline"]
    assert st["track_specs"]["reference"]["default_topic_count"] == 6
    assert st["reference_pick_prompt"] == _WEB_AI_REFERENCE_PICK_PROMPT

    client.post("/api/episodes", json={"episode_id": "ep_cap", "title": "容量测试期", "track": "reference"})
    sl = client.get("/api/episodes/ep_cap/shortlist").json()
    assert sl["reference_pick_prompt"] == _WEB_AI_REFERENCE_PICK_PROMPT

    r_html = client.get("/")
    assert r_html.status_code == 200
    assert "挑 5–7 条简报拼盘（默认 6 条）" in r_html.text
    assert "5–7 条跨题材新闻拼盘 · 默认推荐 6 条" in r_html.text
    assert "4 条跨领域新闻拼盘" not in r_html.text

    r_js = client.get("/static/app.js")
    assert r_js.status_code == 200
    assert "推荐 5–7 条 · 达标" in r_js.text
    assert "capacity-badge ok" in r_js.text
    assert "capacity-badge warn" in r_js.text
    assert "capacity-badge over" in r_js.text

    r_css = client.get("/static/studio.css")
    assert r_css.status_code == 200
    assert ".capacity-badge.ok" in r_css.text
    assert ".capacity-badge.warn" in r_css.text
    assert ".capacity-badge.over" in r_css.text


def test_cloud_speedup_label_cleanup_tts_pause_and_channel_continuity(tmp_path: Path) -> None:
    import json
    from datetime import datetime, timedelta, timezone
    from citeline.investigate.continuity import ChannelHistoryIndex
    from citeline.produce.scriptwriter import (
        ChapterSpec,
        ScriptLine,
        VideoScript,
        _normalize_spoken_text,
        make_clean_short_label,
        sync_script_from_vo_lines,
        write_vo_lines,
    )
    from citeline.schema.models import CitationSpan, FactClaim, InvestigationBrief, InvestigationDepth
    from citeline.studio.workspaces import _guess_keyword, inspect_vo_lines

    # 1. Square-bracket prefix stripped cleanly (never produces "【独隧道火灾")
    b = InvestigationBrief(
        topic_id="t_tunnel",
        title="【独家】吉坑隧道火灾事故致26死：超期服役的17.5米大板车彻夜跑专线",
        claims=[
            FactClaim(
                claim_id="C1",
                statement="吉坑隧道火灾事故致26人死亡。",
                depth_level=InvestigationDepth.L1_TIMELINE,
                citations=[CitationSpan(item_id="0123456789abcdef", quote="吉坑隧道火灾事故", char_start=0, char_end=8)],
            )
        ],
        stop_reason="done",
    )
    lbl = make_clean_short_label(b, max_len=6)
    assert "【" not in lbl and "】" not in lbl and "独" not in lbl
    assert "隧道火灾" in lbl

    # 2. TTS pause between counter unit and adjacent digit (+ 3-digit CN spoken conversion)
    spk = _normalize_spoken_text("全市场974只货币基金中已有362只7日年化收益率低于1%")
    assert "三百六十二只，7日" in spk

    # 3. inspect_vo_lines ignores '#' metadata comments
    vo_f = tmp_path / "vo_lines.txt"
    vo_f.write_text(
        "# topic: ep_demo\n"
        "# title: " + "超长标题测试" * 25 + "\n"
        "# chapter: ep_t1\n"
        "这是正常的短句播报。 || 这是正常的短句播报。\n",
        encoding="utf-8",
    )
    insp = inspect_vo_lines(vo_f)
    assert insp["long_line_count"] == 0
    assert len(insp["lines"]) == 1

    # 4. Smart keyword extraction strips 【独家】 & generic lead verbs
    assert "独家" not in _guess_keyword("【独家】吉坑隧道火灾事故致26死")
    assert "吉坑隧道" in _guess_keyword("【独家】吉坑隧道火灾事故致26死")
    assert "受贿数额特别巨大" not in _guess_keyword("受贿数额特别巨大，水利部原副部长田学斌被提起公诉")
    assert "公安机关" not in _guess_keyword("公安机关成功摧毁向境外非法销售敏感化学品网络")

    # 5. sync_script_from_vo_lines preserves manual edits + evidence bindings
    sc = VideoScript(
        topic_id="ep_sync",
        title="测试",
        chapters=[ChapterSpec(chapter_id="ep_t1", label="一·测试", title="测试")],
        lines=[
            ScriptLine(
                line_id=0,
                chapter_id="ep_t1",
                claim_id="C1",
                display_text="原句内容测试",
                spoken_text="原句内容测试",
                evidence_item_id="item_1",
                highlight_quote="原句证据",
                shot_type="editorial_clipping",
            )
        ],
    )
    vo_sync = write_vo_lines(sc, tmp_path / "vo_sync.txt")
    vo_sync.write_text(
        vo_sync.read_text(encoding="utf-8").replace("原句内容测试", "原句内容测试，人工微调"),
        encoding="utf-8",
    )
    synced = sync_script_from_vo_lines(sc, vo_sync)
    assert any("原句内容测试，人工微调" in ln.display_text for ln in synced.lines)
    assert synced.lines[0].evidence_item_id == "item_1"
    assert synced.lines[0].highlight_quote == "原句证据"

    # 6. ChannelHistoryIndex detects recent duplicate & older follow-up callback
    ep_root = tmp_path / "studio_episodes"
    now = datetime(2026, 12, 9, 12, 0, tzinfo=timezone.utc)
    for ep_id, ep_title, created, b_title in (
        ("ep_recent", "引线简报2", now - timedelta(days=1), "2026年前11个月医保基金预付927亿元"),
        ("ep_old", "引线简报1", now - timedelta(days=20), "贵州兴义公费师范生引才政策违约争议调查"),
    ):
        d = ep_root / ep_id
        (d / "briefs").mkdir(parents=True)
        (d / "video").mkdir(parents=True)
        (d / "video" / "demo.mp4").write_bytes(b"mp4")
        (d / "episode.json").write_text(
            json.dumps({"episode_id": ep_id, "title": ep_title, "created_at": created.isoformat()}),
            encoding="utf-8",
        )
        (d / "briefs" / "t01_brief.json").write_text(
            json.dumps({"topic_id": f"{ep_id}-01", "title": b_title, "claims": []}),
            encoding="utf-8",
        )
    idx = ChannelHistoryIndex.from_episodes_root(ep_root, produced_only=True)
    m_dup = idx.match_topic("2026年前11个月医保基金预付927亿元", now=now)
    assert m_dup is not None and m_dup.relation == "duplicate_recent"
    assert "已播" in m_dup.badge_text
    m_fu = idx.match_topic("贵州兴义公费师范生引才违约最新处理结果通报", now=now)
    assert m_fu is not None and m_fu.relation == "followup_callback"
    assert "可接续" in m_fu.badge_text


def test_studio_three_tier_shortlist_and_raw_items_api(tmp_path: Path) -> None:
    from datetime import datetime, timezone

    from citeline.schema.models import ActorLevel, Channel, UnifiedItem
    from citeline.storage.archive import ArchiveStore

    client = _make_client(tmp_path)
    arch_dir = tmp_path / "data" / "brief_live"
    client.post(
        "/api/episodes",
        json={"episode_id": "ep_t3", "title": "三层目录测试", "track": "reference", "data_dir": str(arch_dir)},
    )
    store = ArchiveStore(arch_dir)
    now = datetime(2026, 12, 10, 6, 0, tzinfo=timezone.utc)
    store.save(
        UnifiedItem.create(
            channel=Channel.NEWS_APP,
            actor_level=ActorLevel.CENTRAL_MEDIA,
            source_name="RSSHub-中国新闻网",
            published_at=now,
            collected_at=now,
            url="https://example.com/a1",
            title="全国跨省异地就医直接结算达3.4亿人次",
            raw_text="国家医保局披露，1至11月全国跨省异地就医直接结算3.4亿人次。",
        )
    )
    store.save(
        UnifiedItem.create(
            channel=Channel.NEWS_APP,
            actor_level=ActorLevel.LOCAL_MEDIA,
            source_name="RSSHub-界面新闻中国",
            published_at=now,
            collected_at=now,
            url="https://example.com/a2",
            title="售电新规叫停场外返利，电网退出竞争性业务",
            raw_text="国家发改委等三部门修订印发《售电公司管理办法》，叫停场外返利。",
        )
    )
    # Write a Tier-1 shortlist.md containing only the first story
    (arch_dir / "shortlist.md").write_text(
        "# Citeline 备选选题推荐单\n\n## 1. 全国跨省异地就医直接结算达3.4亿人次\n- **综合评分**：`8.9`\n",
        encoding="utf-8",
    )

    r_sl = client.get("/api/episodes/ep_t3/shortlist")
    assert r_sl.status_code == 200
    body_sl = r_sl.json()
    assert len(body_sl["candidates"]) == 1
    assert any("售电新规" in c["title"] for c in body_sl["stage1_candidates"])
    assert body_sl["raw_recent_count"] == 2

    r_raw = client.get("/api/episodes/ep_t3/raw-items", params={"days": 3, "q": "售电", "source": "界面新闻中国"})
    assert r_raw.status_code == 200
    body_raw = r_raw.json()
    assert body_raw["total"] == 1
    assert "售电新规" in body_raw["items"][0]["title"]
    assert "中国新闻网" in body_raw["available_sources"]


def test_reach_ingest_binds_url_to_topic_and_reinvestigates(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from datetime import datetime, timezone

    import citeline.studio.server as studio_server
    from citeline.schema.models import ActorLevel, Channel, UnifiedItem
    from citeline.storage.archive import ArchiveStore
    from citeline.studio.jobs import JobRecord

    cfg = CitelineConfig(
        data_dir=tmp_path / "data",
        dailyhot_url="http://127.0.0.1:19991",
        rsshub_url="http://127.0.0.1:19992",
        llm_base_url="",
    )
    app = create_studio_app(cfg, repo_root=tmp_path, data_root=tmp_path / "data")
    client = TestClient(app)

    arch_dir = tmp_path / "data" / "brief_ingest"
    r_ep = client.post(
        "/api/episodes",
        json={"episode_id": "ep_ing", "title": "补证闭环测试", "track": "reference", "data_dir": str(arch_dir)},
    )
    assert r_ep.status_code == 200

    # Seed two selected topics
    r_patch = client.patch(
        "/api/episodes/ep_ing",
        json={
            "selected_topics": [
                {"title": "多地调整阶梯水价听证机制", "keyword": "阶梯水价", "urls": ["https://example.com/orig1"]},
                {"title": "新型储能并网调用细则落地", "keyword": "新型储能", "urls": []},
            ]
        },
    )
    assert r_patch.status_code == 200

    captured_jobs: list[dict] = []

    def fake_start_job(**kwargs):
        captured_jobs.append(kwargs)
        return JobRecord(
            job_id=f"job_{len(captured_jobs)}",
            kind=kwargs["kind"],
            title=kwargs["title"],
            episode_id=kwargs.get("episode_id") or "",
            status="running",
            commands=kwargs["commands"],
            log_path=str(tmp_path / "dummy.log"),
        )

    monkeypatch.setattr(app.state.jobs, "start_job", fake_start_job)

    now = datetime(2026, 12, 10, 8, 0, tzinfo=timezone.utc)

    # 1) Too-short body (< 80 chars) -> 422 and no pollution
    def fake_fetch_short(url: str) -> UnifiedItem:
        return UnifiedItem.create(
            channel=Channel.NEWS_APP,
            actor_level=ActorLevel.COMMERCIAL_MEDIA,
            source_name="paywall.example.com",
            published_at=now,
            collected_at=now,
            url=url,
            title="付费墙拦截页",
            raw_text="请登录后继续阅读全文。",
        )

    monkeypatch.setattr(studio_server, "_fetch_url_for_ingest", fake_fetch_short)
    r_short = client.post(
        "/api/episodes/ep_ing/reach-ingest",
        json={"url": "https://paywall.example.com/locked", "topic_index": 0, "auto_reinvestigate": True},
    )
    assert r_short.status_code == 422
    assert not arch_dir.exists() or len(ArchiveStore(arch_dir).list_all()) == 0
    assert len(captured_jobs) == 0

    # 2) Valid body -> archive + bind to topic 0 + single-topic reinvestigate
    long_body = (
        "记者从多省发改委获悉，本轮居民阶梯水价调整普遍引入成本监审公开和第三方听证代表抽签制度。"
        "数据显示，过去三年管网漏损率由14.2%压降至9.1%，但部分中小城市供水企业仍面临原水价格上行与老旧管网改造资金缺口。"
    )
    sup_url = "https://www.caixin.com/2026-12-10/water-pricing-audit.html"

    def fake_fetch_ok(url: str) -> UnifiedItem:
        return UnifiedItem.create(
            channel=Channel.NEWS_APP,
            actor_level=ActorLevel.LOCAL_MEDIA,
            source_name="caixin.com",
            published_at=now,
            collected_at=now,
            url=url,
            title="财新调查：多地阶梯水价听证背后的管网改造账本",
            raw_text=long_body,
        )

    monkeypatch.setattr(studio_server, "_fetch_url_for_ingest", fake_fetch_ok)
    r_ok = client.post(
        "/api/episodes/ep_ing/reach-ingest",
        json={"url": sup_url, "topic_index": 0, "auto_reinvestigate": True},
    )
    assert r_ok.status_code == 200
    body_ok = r_ok.json()
    assert body_ok["topic_index"] == 0
    assert body_ok["item"]["source_name"] == "caixin.com"
    assert body_ok["item"]["char_count"] == len(long_body)
    assert body_ok["job"]["job_id"] == "job_1"

    # Archived in ArchiveStore
    stored = ArchiveStore(arch_dir).list_all()
    assert any(it.url == sup_url for it in stored)

    # Bound to meta.selected_topics[0].urls
    ep_detail = client.get("/api/episodes/ep_ing").json()
    t0_urls = ep_detail["meta"]["selected_topics"][0]["urls"]
    assert t0_urls == ["https://example.com/orig1", sup_url]

    # Only topic 1 (t01_brief.json) was re-investigated, with both URLs passed
    assert len(captured_jobs) == 1
    cmds = captured_jobs[0]["commands"]
    assert len(cmds) == 1
    cmd_str = " ".join(cmds[0])
    assert "t01_brief.json" in cmd_str
    assert "t02_brief.json" not in cmd_str
    assert sup_url in cmds[0]

    # 3) create_new_topic=True appends a new topic and triggers t03_brief.json
    new_url = "https://www.thepaper.cn/newsDetail_forward_99999"
    r_new = client.post(
        "/api/episodes/ep_ing/reach-ingest",
        json={"url": new_url, "create_new_topic": True, "auto_reinvestigate": True},
    )
    assert r_new.status_code == 200
    assert r_new.json()["topic_index"] == 2
    assert len(captured_jobs) == 2
    assert "t03_brief.json" in " ".join(captured_jobs[1]["commands"][0])

    # 4) /investigate with topic_indices=[1] only runs t02_brief.json
    r_single = client.post(
        "/api/episodes/ep_ing/investigate",
        json={
            "topics": ep_detail["meta"]["selected_topics"],
            "topic_indices": [1],
        },
    )
    assert r_single.status_code == 200
    assert len(captured_jobs) == 3
    single_cmds = captured_jobs[2]["commands"]
    assert len(single_cmds) == 1
    assert "t02_brief.json" in " ".join(single_cmds[0])


def test_polish_bundle_enforces_closed_book_rule(tmp_path: Path) -> None:
    from datetime import datetime, timezone

    from citeline.schema.models import CitationSpan, FactClaim, InvestigationBrief, InvestigationDepth

    client = _make_client(tmp_path)
    r_ep = client.post("/api/episodes", json={"episode_id": "ep_cb", "title": "闭卷测试期", "track": "reference"})
    assert r_ep.status_code == 200

    ep_dir = tmp_path / "data" / "studio_episodes" / "ep_cb"
    briefs_dir = ep_dir / "briefs"
    video_dir = ep_dir / "video"
    quote = "2026年11月全国规上工业发电量同比增长4.8%。"
    brief = InvestigationBrief(
        topic_id="ep_cb-01",
        title="11月全国规上工业发电量同比增长4.8%",
        claims=[
            FactClaim(
                claim_id="C1",
                statement=quote,
                depth_level=InvestigationDepth.L3_PUBLIC_DATA,
                event_time=datetime(2026, 12, 10, tzinfo=timezone.utc),
                citations=[CitationSpan(item_id="b" * 32, char_start=0, char_end=len(quote), quote=quote)],
            )
        ],
    )
    (briefs_dir / "t01_brief.json").write_text(brief.model_dump_json(indent=2), encoding="utf-8")
    (video_dir / "vo_lines.txt").write_text(
        "# topic: ep_cb\n# chapter: ep_t1\n11月全国发电量同比增长4.8%。 || 11月全国发电量同比增长百分之4.8。\n",
        encoding="utf-8",
    )

    r = client.get("/api/episodes/ep_cb/polish-bundle")
    assert r.status_code == 200
    bundle = r.json()["bundle"]
    head = bundle[:220]
    assert "严禁联网检索" in head
    assert "严禁凭记忆补充" in head
    assert "100%出自下方已核验事实清单" in head
