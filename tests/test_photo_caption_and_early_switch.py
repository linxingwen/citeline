"""Regression tests for news_photo lower-third captions and early card-switch visual audit."""
from __future__ import annotations

from citeline.produce.evidence_shot import build_photo_card_html
from citeline.produce.renderer import audit_rendered_manifest


def test_build_photo_card_html_default_credit_backwards_compatible() -> None:
    html_out = build_photo_card_html("data:image/png;base64,AAAA", "界面新闻", "2026-12-25")
    assert 'class="photo-credit"' in html_out
    assert 'class="photo-caption-bar"' not in html_out
    assert "图源：界面新闻 · 2026-12-25" in html_out


def test_build_photo_card_html_renders_escaped_lower_third_headline() -> None:
    html_out = build_photo_card_html(
        "data:image/png;base64,AAAA",
        "界面新闻",
        "2026-12-25",
        headline='中缅泰联合清剿妙瓦底<抓获478人> & "解救"',
        topic_label="妙瓦底再剿电诈园区",
    )
    assert 'class="photo-caption-bar"' in html_out
    assert 'class="photo-tag"' in html_out
    assert "妙瓦底再剿电诈园区" in html_out
    assert '中缅泰联合清剿妙瓦底&lt;抓获<span class="nowrap">478人</span>&gt; &amp; &quot;解救&quot;' in html_out
    assert 'class="photo-credit"' not in html_out


def test_audit_rendered_manifest_flags_early_card_switch() -> None:
    card_text = (
        "新华网2021年曾报道，国务院安委办暗查暗访组第五组在山西省运城市开展暗查暗访，"
        "暗查暗访组在通过对包括德鑫化工在内的4家企业深入检查后，共发现28处较为突出的问题隐患。"
    )
    manifest = {
        "sentences": [
            {
                "i": 0,
                "tts_group": 18,
                "chapter_id": "ep_t4",
                "shot_type": "context_clean",
                "asset_key": "clean_025e64b638_7fc72a19",
                "text": "受冲击波影响，当地已紧急转移周边群众1000多人。",
                "a": 188.0,
                "b": 192.2,
            },
            {
                "i": 1,
                "tts_group": 18,
                "chapter_id": "ep_t4",
                "shot_type": "context_clean",
                "asset_key": "clean_025e64b638_7fc72a19",
                "text": "早在2021年，国务院安委办暗查就曾在包括该厂的四家企业查出28处隐患。",
                "a": 192.2,
                "b": 198.7,
            },
        ],
        "card_texts": {"clean_025e64b638_7fc72a19": card_text},
    }
    report = audit_rendered_manifest(manifest)
    assert report["passed"] is False
    assert len(report["early_card_switch_warnings"]) == 1
    warn = report["early_card_switch_warnings"][0]
    assert warn["tts_group"] == 18
    assert warn["first_overlap"] < 0.08
    assert warn["later_overlap"] >= 0.25


def test_audit_rendered_manifest_passes_when_group_starts_on_matching_sentence() -> None:
    card_text = (
        "新华网2021年曾报道，国务院安委办暗查暗访组第五组在山西省运城市开展暗查暗访，"
        "暗查暗访组在通过对包括德鑫化工在内的4家企业深入检查后，共发现28处较为突出的问题隐患。"
    )
    manifest = {
        "sentences": [
            {
                "i": 0,
                "tts_group": 18,
                "chapter_id": "ep_t4",
                "shot_type": "context_clean",
                "asset_key": "clean_025e64b638_7fc72a19",
                "text": "早在2021年，国务院安委办暗查就曾在包括该厂的四家企业查出28处隐患。",
                "a": 192.2,
                "b": 198.7,
            },
            {
                "i": 1,
                "tts_group": 18,
                "chapter_id": "ep_t4",
                "shot_type": "context_clean",
                "asset_key": "clean_025e64b638_7fc72a19",
                "text": "尽管17日中央考核组刚反馈问题、22日县里刚开安委会，爆炸仍未避免。",
                "a": 198.7,
                "b": 204.9,
            },
        ],
        "card_texts": {"clean_025e64b638_7fc72a19": card_text},
    }
    report = audit_rendered_manifest(manifest)
    assert report["passed"] is True
    assert report["early_card_switch_warnings"] == []
