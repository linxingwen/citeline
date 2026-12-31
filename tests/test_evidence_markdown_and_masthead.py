from __future__ import annotations

from citeline.produce.evidence_shot import (
    EDITORIAL_CARD_RENDER_VERSION,
    _clean_editorial_text,
)
from citeline.produce.renderer import audit_rendered_manifest


def test_clean_editorial_text_strips_scraped_markdown_noise() -> None:
    raw_mof = (
        "* * *\n"
        "*   ![Image 1](https://gss.mof.gov.cn/images/czb_pop3.jpg)\n"
        "### 财政部微信\n"
        "国务院关税税则委员会决定继续不加征对原产于加拿大的油渣饼、豌豆加征的100%关税。"
    )
    cleaned_mof = _clean_editorial_text(raw_mof)
    assert "![" not in cleaned_mof
    assert "czb_pop3.jpg" not in cleaned_mof
    assert "财政部微信" not in cleaned_mof
    assert "继续不加征对原产于加拿大的油渣饼、豌豆加征的100%关税" in cleaned_mof

    raw_cn = (
        "[](https://www.chinanews.com.cn/gn/2023/03-21/9975606.shtml)\n"
        "[![Image 2: 中国新闻网](https://www.chinanews.com.cn/logo.png)](https://www.chinanews.com.cn/)\n"
        "*   [即时](https://www.chinanews.com.cn/scroll-news/news1.html)\n"
        "*   [国际](https://www.chinanews.com.cn/world/)\n"
        "*   各地[安徽](https://a.cn)|[北京](https://b.cn)|[重庆](https://c.cn)|[福建](https://d.cn)|[甘肃](https://e.cn)|[浙江](https://f.cn)\n"
        "现在，有开发者专门制定了一份新的许可协议MITNC。"
    )
    cleaned_cn = _clean_editorial_text(raw_cn)
    assert "[](" not in cleaned_cn
    assert "![" not in cleaned_cn
    assert "9975606.shtml" not in cleaned_cn
    assert "即时" not in cleaned_cn
    assert "安徽|北京" not in cleaned_cn
    assert "现在，有开发者专门制定了一份新的许可协议MITNC。" in cleaned_cn


def test_editorial_card_render_version_bumped() -> None:
    assert EDITORIAL_CARD_RENDER_VERSION >= 6


def test_visual_audit_blocks_raw_markdown_leak() -> None:
    manifest = {
        "chapters": [{"chapter_id": "ep_t1"}],
        "sentences": [
            {
                "i": 0,
                "chapter_id": "ep_t1",
                "shot_type": "context_clean",
                "asset_key": "clean_abc",
                "text": "测试正文",
                "a": 0.0,
                "b": 5.0,
            }
        ],
        "card_texts": {
            "clean_abc": "* ![Image 1](https://gss.mof.gov.cn/images/czb_pop3.jpg)",
            "clean_def": "[](https://www.chinanews.com.cn/gn/2023/03-21/9975606.shtml)",
        },
        "card_dom_audits": {},
    }
    report = audit_rendered_manifest(manifest)
    assert report["passed"] is False
    reasons = [w["reason"] for w in report["dirty_text_warnings"]]
    assert reasons.count("raw_markdown_leak") == 2


def test_split_paragraphs_skips_markdown_nav_and_keeps_body() -> None:
    from citeline.produce.evidence_shot import _split_article_paragraphs

    raw = (
        "[](https://www.chinanews.com.cn/gn/2023/03-21/9975606.shtml)\n"
        "[![Image 2: 中国新闻网](https://www.chinanews.com.cn/logo.png)](https://www.chinanews.com.cn/)\n"
        "*   [即时](https://www.chinanews.com.cn/scroll-news/news1.html)\n"
        "近期，美国人工智能公司Anthropic遭遇了一场来自全球开发者社区的抵制。"
    )
    paras = _split_article_paragraphs(raw, title="美国AI公司Anthropic遭全球开发者社区抵制")
    assert paras
    assert all("[](" not in p and "![" not in p and "9975606" not in p for p in paras)
    assert any("Anthropic" in p for p in paras)
