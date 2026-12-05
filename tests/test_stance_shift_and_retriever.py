"""Unit tests for L1 stance-shift synthesis, FactGate validation, and proactive L2/L3 retrieval."""

from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from citeline.investigate.factgate import FactGate
from citeline.investigate.investigator import ArchiveRuleRetriever, Investigator
from citeline.investigate.renderer import render_brief_markdown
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


def test_factgate_validates_stance_shift_references(tmp_path: Path) -> None:
    store = ArchiveStore(tmp_path)
    now = datetime(2026, 11, 20, 9, 0, tzinfo=timezone.utc)
    text = "初期公告称纳入全额拨款事业编制；后续通报称暂按备案制人员管理。"
    item = UnifiedItem.create(
        channel=Channel.GOV,
        actor_level=ActorLevel.LOCAL_GOV,
        source_name="紫云县教育局",
        published_at=now,
        collected_at=now,
        url="https://www.ziyun.gov.cn/notice/shift",
        raw_text=text,
    )
    store.save(item)

    q1 = "纳入全额拨款事业编制"
    q2 = "暂按备案制人员管理"
    claims = [
        FactClaim(
            claim_id="C1",
            statement="初期公告称纳入全额拨款事业编制。",
            depth_level=InvestigationDepth.L1_TIMELINE,
            citations=[CitationSpan(item_id=item.item_id, char_start=text.index(q1), char_end=text.index(q1) + len(q1), quote=q1)],
        ),
        FactClaim(
            claim_id="C2",
            statement="后续通报称暂按备案制人员管理。",
            depth_level=InvestigationDepth.L1_TIMELINE,
            citations=[CitationSpan(item_id=item.item_id, char_start=text.index(q2), char_end=text.index(q2) + len(q2), quote=q2)],
        ),
    ]

    bad_brief = InvestigationBrief(
        topic_id="shift-test",
        title="口径验证",
        claims=claims,
        stance_shifts=[
            StanceShift(shift_id="S1", actor="教育局", early_claim_id="C1", later_claim_id="C99", shift_summary="非法引用")
        ],
    )
    bad_res = FactGate(store).verify_brief(bad_brief)
    assert bad_res.passed is False
    assert "unknown claim_id" in bad_res.violations[0].reason

    ok_brief = bad_brief.model_copy(
        update={
            "stance_shifts": [
                StanceShift(shift_id="S1", actor="教育局", early_claim_id="C1", later_claim_id="C2", shift_summary="由事业编制调整为备案制")
            ]
        }
    )
    ok_res = FactGate(store).verify_brief(ok_brief)
    assert ok_res.passed is True
    md = render_brief_markdown(ok_brief, store, ok_res)
    assert "L1 口径演变对比（前后对照）" in md
    assert "由事业编制调整为备案制" in md


def test_proactive_archive_rule_retriever_and_shift_synthesis(tmp_path: Path) -> None:
    store = ArchiveStore(tmp_path)
    base = datetime(2026, 11, 20, 9, 0, tzinfo=timezone.utc)

    ind_item = UnifiedItem.create(
        channel=Channel.WEIBO,
        actor_level=ActorLevel.INDIVIDUAL,
        source_name="当事毕业生",
        published_at=base,
        collected_at=base,
        url="https://weibo.com/u/1",
        raw_text="紫云县引才到岗三个月后，十二名本科生被口头告知无法办理入编。",
    )
    gov_rule_item = UnifiedItem.create(
        channel=Channel.GOV,
        actor_level=ActorLevel.CENTRAL_GOV,
        source_name="国家法规库",
        published_at=base + timedelta(days=1),
        collected_at=base + timedelta(days=1),
        url="https://www.gov.cn/zhengce/tiaoli",
        raw_text="《事业单位人事管理条例》规定公开招聘应当履行公告、考试、考察、体检、公示等法定程序。",
    )
    store.save(ind_item)
    store.save(gov_rule_item)

    class _MockPipelineLLM:
        def complete_json(self, *, system_prompt: str, user_prompt: str) -> dict[str, Any]:
            if "comparing verified factual claims" in system_prompt:
                return {
                    "stance_shifts": [
                        {
                            "shift_id": "S1",
                            "actor": "当地教育部门",
                            "early_claim_id": "C1",
                            "later_claim_id": "C2",
                            "shift_summary": "从现场口头取消入编到对照国家条例明确招聘法定程序",
                        }
                    ]
                }
            if "十二名本科生" in user_prompt:
                return {
                    "topic_id": "ziyun-proactive",
                    "title": "紫云引才核查",
                    "claims": [
                        {
                            "claim_id": "C1",
                            "statement": "当事毕业生反映到岗三个月后十二名本科生被口头告知无法入编。",
                            "depth_level": "L1_timeline",
                            "citations": [{"item_id": ind_item.item_id, "quote": "十二名本科生被口头告知无法办理入编"}],
                        }
                    ],
                    "stop_reason": "L1初筛完成",
                }
            return {
                "topic_id": "ziyun-proactive",
                "title": "紫云引才核查",
                "claims": [
                    {
                        "claim_id": "C1",
                        "statement": "《事业单位人事管理条例》规定公开招聘应履行法定程序。",
                        "depth_level": "L2_rules",
                        "citations": [{"item_id": gov_rule_item.item_id, "quote": "公开招聘应当履行公告、考试、考察、体检、公示等法定程序"}],
                    }
                ],
                "stop_reason": "L2补充完成",
            }

    outcome = Investigator(store=store, llm=_MockPipelineLLM(), max_retries=0).investigate(
        topic_id="ziyun-proactive",
        title="紫云引才核查",
        items=[ind_item],
        retriever=ArchiveRuleRetriever(store),
        detect_shifts=True,
        supplemental_hints=["条例"],
    )
    assert outcome.passed is True
    assert outcome.brief is not None
    assert len(outcome.brief.claims) == 2
    assert outcome.brief.claims[1].depth_level == InvestigationDepth.L2_RULES
    assert len(outcome.brief.stance_shifts) == 1
    assert any("L3" in g for g in outcome.brief.evidence_gaps)


def test_normalize_claim_depths_reclassifies_l3_fiscal_data(tmp_path: Path) -> None:
    from citeline.investigate.investigator import detect_evidence_gaps, normalize_claim_depths

    store = ArchiveStore(tmp_path)
    now = datetime(2026, 12, 5, 9, 0, tzinfo=timezone.utc)
    raw = "民生支出占一般公共预算支出稳定在80.5%以上。"
    item = UnifiedItem.create(
        channel=Channel.NEWS_APP,
        actor_level=ActorLevel.CENTRAL_MEDIA,
        source_name="新华网",
        published_at=now,
        collected_at=now,
        url="http://gz.news.cn/1",
        raw_text=raw,
    )
    store.save(item)
    wrong = FactClaim(
        claim_id="C1",
        statement=raw,
        depth_level=InvestigationDepth.L2_RULES,
        citations=[CitationSpan(item_id=item.item_id, char_start=0, char_end=len(raw), quote=raw)],
    )
    fixed = normalize_claim_depths([wrong], store)
    assert fixed[0].depth_level == InvestigationDepth.L3_PUBLIC_DATA
    assert "缺少 L3" not in " ".join(detect_evidence_gaps(fixed))
