"""Unit tests for 《引线观察》 packaging guide and issue-driven title templates."""

from __future__ import annotations

import json
from pathlib import Path

from citeline.commentary.publish_pack import (
    _build_commentary_title_options,
    audit_packaging_title,
    build_commentary_publish_pack,
)


def test_commentary_packaging_guide_ssot_sections_present() -> None:
    repo_root = Path(__file__).resolve().parents[1]
    guide_path = repo_root / "docs" / "commentary_packaging_guide.md"
    assert guide_path.is_file(), "docs/commentary_packaging_guide.md must exist"
    text = guide_path.read_text(encoding="utf-8")

    for required in (
        "信息缺口",
        "具象效应",
        "承诺-兑现",
        "倒金字塔",
        "标题实操规范",
        "封面规范",
        "视频简介规范",
        "置顶评论",
        "≤45 字",
        "4:3",
    ):
        assert required in text, f"Missing required SSOT concept: {required}"


def test_title_options_front_loaded_issue_driven_and_non_clickbait() -> None:
    topics = [
        "消费税搬到4S店，地方为何还得继续抢工厂？",
        "医保DRG落地后的基层医院账本",
        "哈尔滨濒死病猪非法屠宰案：假耳标如何穿透六道关，把定点屠宰场变成洗白通道？",
        "某省县域养老金统筹改革试点：财政兜底比例调整后，基层缴费意愿为何出现分化？",
    ]
    for topic in topics:
        opts = _build_commentary_title_options(show_name="引线观察", topic=topic)
        assert len(opts) == 3
        titles = [o["title"] for o in opts]
        # 3 distinct options
        assert len(set(titles)) == 3
        for opt in opts:
            t = opt["title"]
            assert opt["chars"] == len(t)
            audit = audit_packaging_title(t)
            assert audit["passed"] is True, f"Audit failed for {t!r}: {audit}"
            assert audit["front_loaded_ok"] is True, f"Title not front-loaded: {t!r}"
            assert t.endswith("｜引线观察")
            assert not t.startswith("【引线观察】")
            assert "监管漏洞" not in t


def test_long_colon_topic_preserves_concrete_subclause_and_handles_empty() -> None:
    long_topic = "某地县域医保基金清算争议：按病种付费超支分担细则落地，为什么社区医院先喊扛不住？"
    opts = _build_commentary_title_options(show_name="引线观察", topic=long_topic)
    assert len(opts) == 3
    # Option 1 should keep the concrete first clause after colon when full topic > 45 chars
    assert "按病种付费超支分担细则落地" in opts[0]["title"]
    assert all(len(o["title"]) <= 45 for o in opts)

    # Empty topic falls back cleanly without dangling punctuation
    empty_opts = _build_commentary_title_options(show_name="引线观察", topic="   ")
    assert len(empty_opts) == 3
    for o in empty_opts:
        assert o["title"].startswith("本期深度观察")
        assert audit_packaging_title(o["title"])["passed"] is True


def test_override_titles_backward_compatible_and_sanitized() -> None:
    opts = _build_commentary_title_options(
        show_name="引线观察",
        topic="任意议题",
        override_titles=[
            "  假耳标如何穿透六道关？！｜引线观察  ",
            "医保DRG账本拆解：：基层怎么扛？｜引线观察",
        ],
    )
    assert len(opts) == 2
    assert opts[0]["style"] == "精修主推"
    assert opts[0]["title"] == "假耳标如何穿透六道关？｜引线观察"
    assert opts[1]["title"] == "医保DRG账本拆解：基层怎么扛？｜引线观察"
    assert all(audit_packaging_title(o["title"])["passed"] is True for o in opts)


def test_audit_packaging_title_catches_clickbait_bureaucratic_and_punct() -> None:
    bad_clickbait = audit_packaging_title("震惊！消费税改革全网怒了｜引线观察")
    assert bad_clickbait["passed"] is False
    assert "震惊" in bad_clickbait["clickbait_hits"]
    assert "全网怒了" in bad_clickbait["clickbait_hits"]

    bad_bureaucratic = audit_packaging_title("关于加强生猪检疫监管的通知工作综述｜引线观察")
    assert bad_bureaucratic["passed"] is False
    assert len(bad_bureaucratic["bureaucratic_hits"]) >= 1

    bad_punct = audit_packaging_title("假耳标案？：到底怎么回事？！｜引线观察")
    assert bad_punct["passed"] is False
    assert "？：" in bad_punct["double_punct_hits"]
    assert "？！" in bad_punct["double_punct_hits"]

    bad_prefix = audit_packaging_title("【引线观察】医保DRG账本拆解")
    assert bad_prefix["front_loaded_ok"] is False

    bad_len = audit_packaging_title("一" * 46)
    assert bad_len["passed"] is False
    assert bad_len["within_limit"] is False


def test_build_commentary_publish_pack_preserves_7_section_contract(tmp_path: Path) -> None:
    ep_dir = tmp_path / "ep03_demo"
    (ep_dir / "audio").mkdir(parents=True)
    (ep_dir / "storyboard.json").write_text(
        json.dumps(
            {
                "episode_tag": "ep03",
                "chapters": [
                    {"id": 1, "label": "核心反差", "turns": [1]},
                    {"id": 2, "label": "账本拆解", "turns": [2]},
                ],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    (ep_dir / "audio" / "vo_manifest.json").write_text(
        json.dumps(
            {
                "duration_sec": 620.0,
                "sentences": [
                    {"turn_idx": 1, "a": 0.0, "b": 240.0},
                    {"turn_idx": 2, "a": 240.0, "b": 620.0},
                ],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    (ep_dir / "verified_facts.json").write_text(
        json.dumps(
            {
                "topic": "医保DRG落地后，基层医院的亏空账本怎么算？",
                "facts": [
                    {
                        "id": "F1",
                        "source": "国家医保局-全文",
                        "claim": "按病种付费改革与基层医疗保障基金结算",
                        "url": "https://www.nhsa.gov.cn/demo/1",
                    }
                ],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    pack = build_commentary_publish_pack(ep_dir, out_dir=tmp_path / "out", episode_num=3)
    assert pack["ok"] is True
    assert len(pack["title_options"]) == 3
    for opt in pack["title_options"]:
        assert audit_packaging_title(opt["title"])["passed"] is True

    ready_md = Path(pack["publish_ready_path"]).read_text(encoding="utf-8")
    for heading in (
        "## 1. 备选标题（3 选 1）",
        "## 2. 推荐分区",
        "## 3. 一键复制标签（Tags）",
        "## 4. 视频简介（严格 ≤1950 字）",
        "## 5. 置顶评论草稿",
        "## 6. B 站动态文案",
        "## 7. 交付资产与发片后一键命令",
    ):
        assert heading in ready_md
