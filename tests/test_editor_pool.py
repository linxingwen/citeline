"""Tests for deterministic high-signal editor pool export (《引线观察》)."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

from citeline.investigate.editor_pool import build_editor_pool, render_editor_pool_markdown
from citeline.schema.models import ActorLevel, Channel, UnifiedItem


def _item(
    *,
    url: str,
    title: str,
    raw_text: str,
    source: str = "澎湃新闻",
    days_ago: int = 1,
    actor_level: ActorLevel = ActorLevel.LOCAL_MEDIA,
) -> UnifiedItem:
    now = datetime(2026, 12, 22, 8, 0, tzinfo=timezone.utc) - timedelta(days=days_ago)
    return UnifiedItem.create(
        channel=Channel.NEWS_APP,
        actor_level=actor_level,
        source_name=f"RSSHub-{source}",
        published_at=now,
        collected_at=now,
        url=url,
        title=title,
        raw_text=raw_text,
    )


def test_editor_pool_vetoes_fluff_and_ranks_accountability_signals() -> None:
    items = [
        _item(
            url="https://www.nhsa.gov.cn/m1",
            title="2026年全国医疗保障工作会议在北京召开",
            raw_text="2026年全国医疗保障工作会议在北京召开，部署明年重点工作任务。",
            source="国家医保局新闻直连",
            actor_level=ActorLevel.CENTRAL_GOV,
        ),
        _item(
            url="https://www.chinanews.com.cn/mem",
            title="沈阳“九·一八”历史博物馆公祭悼念南京大屠杀死难者",
            raw_text="各界人士齐聚公祭悼念南京大屠杀死难者，寄托哀思。",
            source="中国新闻网",
            actor_level=ActorLevel.CENTRAL_MEDIA,
        ),
        _item(
            url="https://www.jiemian.com/official",
            title="某局原副局长胡某某被查，曾分管办公室",
            raw_text="中央纪委国家监委通报，某局原副局长胡某某涉嫌严重违纪违法接受审查调查。",
            source="界面新闻中国",
        ),
        _item(
            url="https://www.yicai.com/car",
            title="起底汽检行业隐秘规则：两个月前的第三方检测报告为何与调查结果截然不同",
            raw_text="三部门联合调查组通报后，记者发现检测费用高达数十万元，存在明显利益冲突与造假质疑。" * 6,
            source="第一财经新闻",
        ),
        _item(
            url="https://new.qq.com/charity",
            title="10万元善款患者仅能留下1.5万元？起底大病筹款灰色利益链",
            raw_text="多名患者反映善款被高额抽成，平台分账规则不透明引发广泛质疑。" * 6,
            source="腾讯新闻",
        ),
        _item(
            url="https://www.bjnews.com.cn/stale",
            title="起底旧年某地乱收费调查组通报",
            raw_text="这是一条35天前的旧新闻，应该被21天窗口过滤掉。",
            days_ago=35,
        ),
    ]
    pool = build_editor_pool(items, max_age_days=21, limit=10)
    titles = [e.title for e in pool]
    assert len(pool) == 2
    assert any("汽检行业" in t for t in titles)
    assert any("10万元善款" in t for t in titles)
    md = render_editor_pool_markdown(pool, max_age_days=21)
    assert "《引线观察》高信号待选池" in md
    assert "汽检行业" in md
