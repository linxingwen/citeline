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
            assert "CITELINE 审核台" in html_resp.text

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
