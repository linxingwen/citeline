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
