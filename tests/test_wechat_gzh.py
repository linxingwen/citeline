"""Unit tests for WeChat Official Account (公众号) pack, inline HTML render, and draft client."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

import httpx

from citeline.ops.wechat_mp import push_wechat_draft
from citeline.produce.wechat_gzh import export_gzh_source_pack, render_gzh_article
from citeline.schema.models import UnifiedItem
from citeline.storage.archive import ArchiveStore


def test_export_gzh_source_pack_marks_restricted_sources_and_cleans_text(tmp_path: Path) -> None:
    store = ArchiveStore(tmp_path / "archive")
    items = [
        UnifiedItem(
            item_id="a1" * 16,
            channel="news_app",
            actor_level="commercial_media",
            source_name="界面新闻",
            url="https://example.com/jiemian-1",
            title="名创优品回应分层社保争议",
            published_at=datetime(2026, 12, 16, 10, 0, tzinfo=timezone.utc),
            collected_at=datetime(2026, 12, 16, 11, 0, tzinfo=timezone.utc),
            raw_text=(
                "界面新闻记者 | 张旭 界面新闻编辑 | 刘海川\n"
                "名创优品12月16日发布声明致歉。名创优品12月16日发布声明致歉。"
                "截至9月底公司内地共有4726家门店，其中合伙人门店4686家，员工由品牌统一招聘培训、加盟商发薪，行业监管要求合规缴纳社保。"
                "此外，最高法司法解释二明确约定不缴社保均属无效，企业降本不能突破用工底线。"
            ),
        ),
        UnifiedItem(
            item_id="b2" * 16,
            channel="news_app",
            actor_level="commercial_media",
            source_name="BBC中文",
            url="https://example.com/bbc-1",
            title="海外报道某贸易政策动向",
            published_at=datetime(2026, 12, 16, 9, 0, tzinfo=timezone.utc),
            collected_at=datetime(2026, 12, 16, 11, 0, tzinfo=timezone.utc),
            raw_text=(
                "当地时间12月16日，世贸组织在日内瓦举行美国贸易政策审议会议，指出2025年以来关税成为美国贸易政策核心工具。"
                "报告显示美国平均实际进口关税税率在去年10月升至11.5%峰值，随后在今年二季度回落至约7.2%。"
                "同期美国商品贸易逆差依然突破1.26万亿美元，其中计算机及办公机械因人工智能基础设施豁免成为最大进口项。"
            ),
        ),
    ]
    for it in items:
        store.save(it)

    out_md = tmp_path / "pack.md"
    res = export_gzh_source_pack(
        data_dir=tmp_path / "archive",
        out_path=out_md,
        limit=10,
        min_chars=80,
        date_label="2026-12-16",
    )
    assert res["item_count"] == 2
    txt = out_md.read_text(encoding="utf-8")
    assert "界面新闻" in txt
    assert "界面新闻记者 |" not in txt
    assert "BBC中文 [仅限交叉核验，勿作展示信源]" in txt


def test_render_gzh_article_inline_html_and_embedded_chart(tmp_path: Path) -> None:
    article_md = tmp_path / "article.md"
    article_md.write_text(
        """---
title: 下半年IPO受理骤降94.63%，363家排队企业冷热分化
subtitle: Wind数据拆解逆周期调节下的IPO新常态
column: brief
date: 2026-12-16
issue: 第06期
author: 引线编辑部
digest: 上半年受理242单，下半年仅13单，北交所占待审企业半壁江山。
---

## 01 下半年IPO受理骤降94.63%

上半年新增受理 **242单** IPO，下半年截至12月15日却只受理 **13单**，降幅高达 **94.63%**。

> 证监会明确要求：“坚持逆周期调节和改革攻坚两手抓”，深交所点明支持新型消费和现代服务业。

| 维度 | 上半年 | 下半年 |
| --- | --- | --- |
| 新增受理 | 242单 | 13单 |
| 终止审核 | 32单 | 57单 |

```citeline-chart
{
  "card_id": "ipo_trend_test",
  "card_type": "bar_chart",
  "title": "美国平均实际进口关税税率走势（%）",
  "subtitle": "2025年10月冲高至11.5%峰值",
  "source_attribution": "WTO审议报告 / 第一财经 · 2026-12-16",
  "series": [
    {"label": "2022-24均值", "value": 2.6, "unit": "%", "highlight": true},
    {"label": "2025年10月", "value": 11.5, "unit": "%"},
    {"label": "2026年二季度", "value": 7.2, "unit": "%"}
  ]
}
```

## 参考资料与信源清单

- 01：第一财经《加强IPO逆周期调节》（2026-12-16）
""",
        encoding="utf-8",
    )

    out_dir = tmp_path / "wechat_out"
    res = render_gzh_article(
        md_path=article_md,
        out_dir=out_dir,
        column="brief",
        use_playwright=False,
    )

    assert res.body_html_path.exists()
    assert res.preview_html_path.exists()
    assert res.meta_path.exists()
    assert len(res.chart_paths) == 1
    assert res.chart_paths[0].exists()

    body_html = res.body_html_path.read_text(encoding="utf-8")
    # Inline styles only (no <style> tag in body_html)
    assert "<style" not in body_html
    assert "引线简报 · CITELINE" in body_html
    assert 'border-left:3.5px solid #3730a3' in body_html
    assert 'src="charts/ipo_trend_test.png"' in body_html
    assert "<table " in body_html

    preview_html = res.preview_html_path.read_text(encoding="utf-8")
    assert "copyWechatRichText" in preview_html
    assert "data:image/png;base64," in preview_html


def test_push_wechat_draft_dry_run_and_mock_api(tmp_path: Path) -> None:
    article_md = tmp_path / "demo.md"
    article_md.write_text(
        """---
title: 测试公众号草稿推送
date: 2026-12-16
---

## 01 测试条目

测试正文内容。

```citeline-chart
{
  "card_id": "demo_chart",
  "card_type": "bar_chart",
  "title": "测试图表",
  "source_attribution": "测试信源",
  "series": [{"label": "A", "value": 10, "unit": "%"}]
}
```
""",
        encoding="utf-8",
    )
    out_dir = tmp_path / "wechat"
    res = render_gzh_article(md_path=article_md, out_dir=out_dir, use_playwright=False)

    dry = push_wechat_draft(out_dir=out_dir, thumb_path=res.chart_paths[0], dry_run=True)
    assert dry["ok"] is True
    assert dry["dry_run"] is True
    assert len(dry["local_images_to_upload"]) == 1

    calls: list[str] = []

    def _handler(request: httpx.Request) -> httpx.Response:
        calls.append(request.url.path)
        if request.url.path == "/cgi-bin/token":
            return httpx.Response(200, json={"access_token": "tok_123", "expires_in": 7200})
        if request.url.path == "/cgi-bin/media/uploadimg":
            return httpx.Response(200, json={"url": "https://mmbiz.qpic.cn/demo_chart.png"})
        if request.url.path == "/cgi-bin/material/add_material":
            return httpx.Response(200, json={"media_id": "thumb_mid_999"})
        if request.url.path == "/cgi-bin/draft/add":
            body = json.loads(request.content.decode("utf-8"))
            assert "https://mmbiz.qpic.cn/demo_chart.png" in body["articles"][0]["content"]
            assert body["articles"][0]["thumb_media_id"] == "thumb_mid_999"
            return httpx.Response(200, json={"media_id": "draft_mid_888"})
        return httpx.Response(404)

    transport = httpx.MockTransport(_handler)
    with httpx.Client(transport=transport) as client:
        live = push_wechat_draft(
            out_dir=out_dir,
            thumb_path=res.chart_paths[0],
            app_id="wx_test",
            app_secret="sec_test",
            http_client=client,
        )
    assert live["ok"] is True
    assert live["draft_media_id"] == "draft_mid_888"
    assert live["uploaded_images"] == 1
    assert "/cgi-bin/draft/add" in calls
    # Never auto-publish
    assert all("freepublish" not in c for c in calls)
