"""Unit tests for FactGate year-hallucination guard and GovWebRetriever."""

from datetime import datetime, timezone
from pathlib import Path

import httpx

from citeline.investigate.factgate import FactGate
from citeline.investigate.web_retriever import GovWebRetriever, SearchResult, extract_clean_text
from citeline.schema.models import (
    ActorLevel,
    Channel,
    CitationSpan,
    FactClaim,
    InvestigationBrief,
    InvestigationDepth,
    UnifiedItem,
)
from citeline.storage.archive import ArchiveStore


def test_factgate_blocks_year_hallucination(tmp_path: Path) -> None:
    store = ArchiveStore(tmp_path)
    pub = datetime(2014, 6, 30, 8, 0, tzinfo=timezone.utc)
    raw = "我国《事业单位人事管理条例》将于明天实施，聘用合同期限一般不低于三年。"
    item = UnifiedItem.create(
        channel=Channel.GOV,
        actor_level=ActorLevel.CENTRAL_GOV,
        source_name="人民网",
        published_at=pub,
        collected_at=pub,
        url="http://politics.people.com.cn/n/2014/0630/c1001.html",
        raw_text=raw,
    )
    store.save(item)

    quote = "聘用合同期限一般不低于三年"
    bad_brief = InvestigationBrief(
        topic_id="year-guard",
        title="年份幻觉测试",
        claims=[
            FactClaim(
                claim_id="C1",
                statement="2025年8月1日起施行《事业单位人事管理条例》，聘用合同期限一般不低于三年。",
                depth_level=InvestigationDepth.L2_RULES,
                citations=[CitationSpan(item_id=item.item_id, char_start=raw.index(quote), char_end=raw.index(quote) + len(quote), quote=quote)],
            )
        ],
    )
    res = FactGate(store).verify_brief(bad_brief)
    assert res.passed is False
    assert "Year hallucination" in res.violations[0].reason


def test_gov_web_retriever_filters_authority_and_decodes_gb18030() -> None:
    class _MockSearch:
        def search(self, query: str, *, limit: int = 5) -> list[SearchResult]:
            return [
                SearchResult(title="杂项博客", url="https://random-blog.example.com/1"),
                SearchResult(title="紫云县财政决算公开", url="https://www.ziyun.gov.cn/budget/2025.html"),
            ]

    def handler(request: httpx.Request) -> httpx.Response:
        html_str = (
            "<html><head><meta charset='gbk'></head><body>"
            "<table><tr><td>紫云县2025年财政决算公开：一般公共预算支出28.5亿元，其中教育支出7.2亿元。</td></tr></table>"
            "</body></html>"
        )
        return httpx.Response(
            200,
            content=html_str.encode("gb18030"),
            headers={"content-type": "text/html"},
        )

    client = httpx.Client(transport=httpx.MockTransport(handler))
    retriever = GovWebRetriever(search_provider=_MockSearch(), client=client, max_results=2)
    items = retriever.retrieve(query_hints=["紫云", "财政决算"], exclude_ids=set())

    assert len(items) == 1
    assert items[0].channel == Channel.GOV
    assert "一般公共预算支出28.5亿元" in items[0].raw_text
    assert extract_clean_text(b"<p>123456789012</p>") == "123456789012"
