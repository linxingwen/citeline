"""Tests for the lightweight human review HTTP server and approval persistence."""

import threading
from datetime import datetime, timezone
from pathlib import Path

import httpx

from citeline.review.server import create_review_server
from citeline.schema.models import (
    ActorLevel,
    Channel,
    CitationSpan,
    FactClaim,
    InvestigationBrief,
    InvestigationDepth,
    StanceShift,
    UnifiedItem,
)
from citeline.storage.archive import ArchiveStore


def test_review_server_state_and_approve_flow(tmp_path: Path) -> None:
    store = ArchiveStore(tmp_path)
    now = datetime(2026, 11, 30, 10, 0, tzinfo=timezone.utc)
    raw = "紫云县2025年10月引才公告明确本科及以上可报；11月30日安顺市教育局成立联合调查组。"
    item = UnifiedItem.create(
        channel=Channel.GOV,
        actor_level=ActorLevel.LOCAL_GOV,
        source_name="安顺市教育局",
        published_at=now,
        collected_at=now,
        url="https://www.anshun.gov.cn/notice/1",
        raw_text=raw,
    )
    store.save(item)

    q1 = "引才公告明确本科及以上可报"
    q2 = "安顺市教育局成立联合调查组"
    brief = InvestigationBrief(
        topic_id="ziyun-review-test",
        title="紫云县审核测试",
        claims=[
            FactClaim(
                claim_id="C1",
                statement="公告要求本科及以上。",
                depth_level=InvestigationDepth.L1_TIMELINE,
                citations=[CitationSpan(item_id=item.item_id, char_start=raw.index(q1), char_end=raw.index(q1) + len(q1), quote=q1)],
            ),
            FactClaim(
                claim_id="C2",
                statement="安顺市教育局成立联合调查组。",
                depth_level=InvestigationDepth.L1_TIMELINE,
                citations=[CitationSpan(item_id=item.item_id, char_start=raw.index(q2), char_end=raw.index(q2) + len(q2), quote=q2)],
            ),
        ],
        stance_shifts=[
            StanceShift(shift_id="S1", actor="教育局", early_claim_id="C1", later_claim_id="C2", shift_summary="公告到调查")
        ],
    )
    brief_path = tmp_path / "brief.json"
    brief_path.write_text(brief.model_dump_json(indent=2), encoding="utf-8")

    server = create_review_server(store=store, brief_path=brief_path, port=0)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()

    try:
        with httpx.Client(trust_env=False, timeout=5.0) as client:
            html_resp = client.get(f"http://127.0.0.1:{port}/")
            assert html_resp.status_code == 200
            assert "15 分钟审核台" in html_resp.text
            assert "今日选题雷达" in html_resp.text

            state_resp = client.get(f"http://127.0.0.1:{port}/api/state")
            assert state_resp.status_code == 200
            state = state_resp.json()
            assert state["gate"]["passed"] is True
            assert len(state["brief"]["claims"]) == 2
            assert item.item_id in state["sources"]

            # Reorder (C2 first), drop C1, and tweak C2 wording
            approve_resp = client.post(
                f"http://127.0.0.1:{port}/api/approve",
                json={
                    "claims": [
                        {"claim_id": "C2", "statement": "11月30日安顺市教育局已成立联合调查组。", "kept": True},
                        {"claim_id": "C1", "statement": "公告要求本科及以上。", "kept": False},
                    ]
                },
            )
            assert approve_resp.status_code == 200
            body = approve_resp.json()
            assert body["approved"] is True
            assert body["kept_claims"] == 1
            assert body["kept_shifts"] == 0  # C1 was dropped, so S1 referencing C1 is cleanly pruned

            approved_json = tmp_path / "brief.approved.json"
            approved_md = tmp_path / "review.approved.md"
            assert approved_json.is_file()
            assert approved_md.is_file()
            saved_brief = InvestigationBrief.model_validate_json(approved_json.read_text(encoding="utf-8"))
            assert len(saved_brief.claims) == 1
            assert saved_brief.claims[0].statement == "11月30日安顺市教育局已成立联合调查组。"
    finally:
        server.shutdown()
        server.server_close()


def test_run_pipeline_and_multi_brief_switching(tmp_path: Path) -> None:
    import json
    from typing import Any
    from citeline.cli import run_pipeline_command

    store = ArchiveStore(tmp_path)
    now = datetime(2026, 12, 5, 9, 0, tzinfo=timezone.utc)
    item1 = UnifiedItem.create(
        channel=Channel.GOV,
        actor_level=ActorLevel.LOCAL_GOV,
        source_name="市教育局",
        published_at=now,
        collected_at=now,
        url="https://www.example.gov.cn/1",
        raw_text="市教育局发布引才补充公告：按规定程序办理聘用手续，保障毕业生权益。",
    )
    item2 = UnifiedItem.create(
        channel=Channel.GOV,
        actor_level=ActorLevel.CENTRAL_GOV,
        source_name="国务院法制办",
        published_at=now,
        collected_at=now,
        url="https://www.gov.cn/2",
        raw_text="国务院发布政务数据共享条例：推进政务数据安全有序高效共享利用。",
    )
    store.save(item1)
    store.save(item2)

    class _PipelineMockLLM:
        def complete_json(self, *, system_prompt: str, user_prompt: str) -> dict[str, Any]:
            if "comparing verified factual claims" in system_prompt:
                return {"stance_shifts": []}
            if "引才补充公告" in user_prompt:
                return {
                    "topic_id": "t1",
                    "title": "引才专题核查",
                    "claims": [
                        {
                            "claim_id": "C1",
                            "statement": "市教育局发布引才补充公告。",
                            "depth_level": "L1_timeline",
                            "citations": [{"item_id": "S1", "quote": "按规定程序办理聘用手续"}],
                        }
                    ],
                    "stop_reason": "done",
                }
            return {
                "topic_id": "t2",
                "title": "条例专题核查",
                "claims": [
                    {
                        "claim_id": "C1",
                        "statement": "国务院发布政务数据共享条例。",
                        "depth_level": "L2_rules",
                        "citations": [{"item_id": "S1", "quote": "推进政务数据安全有序高效共享利用"}],
                    }
                ],
                "stop_reason": "done",
            }

    briefs_dir = tmp_path / "briefs"
    code = run_pipeline_command(
        store=store,
        llm=_PipelineMockLLM(),
        keywords=("引才", "条例"),
        briefs_dir=briefs_dir,
        top_k=2,
    )
    assert code == 0
    assert (briefs_dir / "topic-01.brief.json").is_file()
    assert (briefs_dir / "topic-02.brief.json").is_file()

    server = create_review_server(store=store, briefs_dir=briefs_dir, port=0)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        with httpx.Client(trust_env=False, timeout=5.0) as client:
            s1 = client.get(f"http://127.0.0.1:{port}/api/state").json()
            assert len(s1["available_briefs"]) == 2
            second_name = s1["available_briefs"][1]["filename"]

            s2 = client.get(f"http://127.0.0.1:{port}/api/state?brief={second_name}").json()
            assert s2["brief_filename"] == second_name
            assert s2["brief"]["title"] != s1["brief"]["title"]
    finally:
        server.shutdown()
        server.server_close()

