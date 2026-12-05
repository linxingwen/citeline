"""End-to-end offline benchmark test: Ziyun County public-funded normal-university recruitment case."""

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from citeline.cli import main as cli_main
from citeline.investigate.funnel import RuleBasedTopicScorer, detect_resonance, prefilter_items
from citeline.investigate.investigator import Investigator
from citeline.investigate.renderer import render_brief_markdown
from citeline.schema.models import ActorLevel, Channel, UnifiedItem
from citeline.storage.archive import ArchiveStore


def _seed_ziyun_archive(store: ArchiveStore) -> dict[str, UnifiedItem]:
    base = datetime(2026, 11, 20, 9, 0, tzinfo=timezone.utc)
    corpus = {
        "gov_2023": UnifiedItem.create(
            channel=Channel.GOV,
            actor_level=ActorLevel.LOCAL_GOV,
            source_name="紫云县人民政府网",
            published_at=base,
            collected_at=base,
            url="https://www.ziyun.gov.cn/notice/2023-recruit",
            location_hint="贵州省/安顺市/紫云县",
            raw_text="紫云县2023年部属公费师范生引才公告：经考核合格者按程序办理聘用手续，纳入全额拨款事业编制管理。",
        ),
        "gov_shift": UnifiedItem.create(
            channel=Channel.GOV,
            actor_level=ActorLevel.LOCAL_GOV,
            source_name="紫云县教育局通报",
            published_at=base + timedelta(hours=24),
            collected_at=base + timedelta(hours=24),
            url="https://www.ziyun.gov.cn/notice/2026-clarification",
            location_hint="贵州省/安顺市/紫云县",
            raw_text="紫云县情况通报：因县域编制总量统筹调整，部分2023年引才人员暂按备案制人员管理，后续逐步消化。",
        ),
        "central_rule": UnifiedItem.create(
            channel=Channel.GOV,
            actor_level=ActorLevel.CENTRAL_GOV,
            source_name="国务院法制信息库",
            published_at=base + timedelta(hours=30),
            collected_at=base + timedelta(hours=30),
            url="https://www.gov.cn/zhengce/syry-tiaoli",
            raw_text="《事业单位人事管理条例》第十七条：事业单位工作人员提前30日书面通知事业单位，可以解除聘用合同。",
        ),
        "budget_data": UnifiedItem.create(
            channel=Channel.GOV,
            actor_level=ActorLevel.LOCAL_GOV,
            source_name="紫云县财政局预决算公开",
            published_at=base + timedelta(hours=36),
            collected_at=base + timedelta(hours=36),
            url="https://www.ziyun.gov.cn/xxgk/budget-2025",
            location_hint="贵州省/安顺市/紫云县",
            raw_text="紫云县2025年财政决算公开表显示，一般公共预算支出中人员经费支出占比达68.4%，财政自给率低于15%。",
        ),
        "video_现场": UnifiedItem.create(
            channel=Channel.SHORT_VIDEO,
            actor_level=ActorLevel.INDIVIDUAL,
            source_name="当事毕业生抖音访谈",
            published_at=base + timedelta(hours=40),
            collected_at=base + timedelta(hours=40),
            url="https://www.douyin.com/video/778899",
            location_hint="贵州省/安顺市/紫云县",
            raw_text="我们当年签约引才公告写明纳入全额拨款事业编制，现在通知改签备案制，大家对违约责任认定有疑问。",
        ),
    }
    for item in corpus.values():
        store.save(item)
    return corpus


class _MockHallucinateThenFixLLM:
    """First response has a verbatim quote mismatch; second response fixes it."""

    def __init__(self, corpus: dict[str, UnifiedItem]) -> None:
        self.corpus = corpus
        self.calls = 0

    def complete_json(self, *, system_prompt: str, user_prompt: str) -> dict[str, Any]:
        self.calls += 1
        gov_2023 = self.corpus["gov_2023"]
        gov_shift = self.corpus["gov_shift"]
        central_rule = self.corpus["central_rule"]
        budget_data = self.corpus["budget_data"]

        q1 = "纳入全额拨款事业编制管理"
        q2 = "暂按备案制人员管理"
        q3 = "事业单位工作人员提前30日书面通知事业单位，可以解除聘用合同"
        q4 = "人员经费支出占比达68.4%，财政自给率低于15%"

        # Inject a 1-char hallucination on attempt 1 to verify FactGate catches and triggers retry
        q1_used = "纳入全额拨款行政编制管理" if self.calls == 1 else q1

        return {
            "topic_id": "ziyun-2026",
            "title": "紫云县部属师范生引才争议事实核查",
            "claims": [
                {
                    "claim_id": "C1",
                    "statement": "2023年引才公告明确承诺纳入全额拨款事业编制管理。",
                    "depth_level": "L1_timeline",
                    "event_time": "2026-11-20T09:00:00Z",
                    "actor": "紫云县人民政府",
                    "citations": [
                        {
                            "item_id": gov_2023.item_id,
                            "char_start": gov_2023.raw_text.index(q1),
                            "char_end": gov_2023.raw_text.index(q1) + len(q1),
                            "quote": q1_used,
                        }
                    ],
                },
                {
                    "claim_id": "C2",
                    "statement": "2026年通报口径调整为暂按备案制人员管理。",
                    "depth_level": "L1_timeline",
                    "event_time": "2026-11-21T09:00:00Z",
                    "actor": "紫云县教育局",
                    "citations": [
                        {
                            "item_id": gov_shift.item_id,
                            "char_start": gov_shift.raw_text.index(q2),
                            "char_end": gov_shift.raw_text.index(q2) + len(q2),
                            "quote": q2,
                        }
                    ],
                },
                {
                    "claim_id": "C3",
                    "statement": "国家条例明确工作人员提前30日书面通知可解除聘用合同。",
                    "depth_level": "L2_rules",
                    "actor": "国务院",
                    "citations": [
                        {
                            "item_id": central_rule.item_id,
                            "char_start": central_rule.raw_text.index(q3),
                            "char_end": central_rule.raw_text.index(q3) + len(q3),
                            "quote": q3,
                        }
                    ],
                },
                {
                    "claim_id": "C4",
                    "statement": "当地财政决算公开显示人员经费占比68.4%，财政自给率低于15%。",
                    "depth_level": "L3_public_data",
                    "actor": "紫云县财政局",
                    "citations": [
                        {
                            "item_id": budget_data.item_id,
                            "char_start": budget_data.raw_text.index(q4),
                            "char_end": budget_data.raw_text.index(q4) + len(q4),
                            "quote": q4,
                        }
                    ],
                },
            ],
            "stop_reason": "L1时间轴、L2条例对照与L3财政决算公开数据已闭环，不推测主观动机。",
        }


def test_ziyun_end_to_end_pipeline_and_cli(tmp_path: Path, capsys: Any) -> None:
    store = ArchiveStore(tmp_path)
    corpus = _seed_ziyun_archive(store)

    # 1. Funnel resonance
    filtered = prefilter_items(store.list_all())
    assert len(filtered) == 5
    clusters = detect_resonance(filtered)
    assert clusters[0].keyword == "引才"
    assert len(clusters[0].distinct_channels) >= 2
    assert RuleBasedTopicScorer().score(clusters[0]) > 0

    # 2. Investigator + FactGate self-correction loop
    llm = _MockHallucinateThenFixLLM(corpus)
    investigator = Investigator(store=store, llm=llm, max_retries=1)
    outcome = investigator.investigate(
        topic_id="ziyun-2026",
        title="紫云县部属师范生引才争议事实核查",
        items=clusters[0].items,
    )
    assert outcome.passed is True
    assert outcome.attempts == 2
    assert outcome.brief is not None
    assert outcome.gate_result is not None
    assert outcome.gate_result.verified_claims == 4
    assert outcome.gate_result.average_authority >= 0.9

    # 3. Markdown dossier rendering + CLI verify
    brief_path = tmp_path / "brief.json"
    md_path = tmp_path / "review.md"
    brief_path.write_text(outcome.brief.model_dump_json(indent=2), encoding="utf-8")

    exit_code = cli_main(["verify", "--brief", str(brief_path), "--data-dir", str(tmp_path), "--markdown-out", str(md_path)])
    assert exit_code == 0
    cli_out = json.loads(capsys.readouterr().out)
    assert cli_out["passed"] is True

    rendered = md_path.read_text(encoding="utf-8")
    assert "L1 事实时间轴与演变" in rendered
    assert "L2 显性规则对照" in rendered
    assert "L3 公开结构数据关联" in rendered
    assert "纳入全额拨款事业编制管理" in rendered
    assert render_brief_markdown(outcome.brief, store, outcome.gate_result) == rendered
