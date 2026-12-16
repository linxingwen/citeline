"""Unit tests for FactGate year-hallucination guard and GovWebRetriever."""

from datetime import datetime, timezone
from pathlib import Path

import httpx

from citeline.investigate.factgate import FactGate
from citeline.investigate.web_retriever import (
    GovWebRetriever,
    SearchResult,
    extract_clean_document,
    extract_clean_text,
)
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


def test_extract_clean_document_strips_nav_noise_and_supports_fallback() -> None:
    noisy_html = (
        "<html><head><title>2026年财政收支情况</title>"
        "<meta name='author' content='财政部'>"
        "<meta property='article:published_time' content='2026-04-15T08:00:00Z'></head>"
        "<body>"
        "<nav><ul><li>首页新闻联播滚动播报栏目导航</li><li>关于我们联系方式网站地图广告合作</li></ul></nav>"
        "<article><h1>2026年一季度财政收支情况</h1>"
        "<p>财政部今日公布，2026年一季度全国一般公共预算收入61230亿元，同比增长4.2%。</p>"
        "<p>其中中央一般公共预算收入27500亿元，地方一般公共预算本级收入33730亿元，税源结构保持稳定。</p>"
        "</article>"
        "<footer><p>版权所有 违者必究 订阅后继续阅读更多精彩推荐</p></footer>"
        "</body></html>"
    ).encode("utf-8")

    doc = extract_clean_document(noisy_html, url="https://www.mof.gov.cn/2026q1.html", prefer_defuddle=True)
    assert "61230亿元" in str(doc["text"])
    assert doc["extractor"] == "pydefuddle"
    assert "首页新闻联播滚动播报" not in str(doc["text"])
    assert doc["published_dt"] is not None

    fb = extract_clean_document(noisy_html, url="https://www.mof.gov.cn/2026q1.html", prefer_defuddle=False)
    assert fb["extractor"] == "regex_fallback"
    assert "61230亿元" in str(fb["text"])
