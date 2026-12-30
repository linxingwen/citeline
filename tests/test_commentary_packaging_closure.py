"""Regression tests for 《引线观察》 cover & publish_pack maintenance closure."""

from __future__ import annotations

import json
import logging
from pathlib import Path

from citeline.commentary.cover import (
    build_commentary_cover_html,
    generate_commentary_covers,
    validate_commentary_cover_inputs,
)
from citeline.commentary.publish_pack import (
    _build_commentary_tags,
    _build_commentary_title_options,
    _strip_chapter_number,
    audit_packaging_title,
    build_commentary_publish_pack,
    clean_article_title,
)
from citeline.shared import publish_utils


def test_cover_uses_matte_editorial_frame_without_neon_glow() -> None:
    html_16 = build_commentary_cover_html(
        "消费税谁在买单",
        "地方财政账本拆解",
        aspect_ratio="16:9",
        emit_warnings=False,
    )
    assert "frame-glow" not in html_16
    assert "feGaussianBlur" not in html_16
    assert "purple-main" in html_16
    assert "引线观察" in html_16


def test_cover_warns_explicitly_on_missing_or_invalid_bg_image(tmp_path: Path, caplog) -> None:
    # Missing bg_image_path
    with caplog.at_level(logging.WARNING, logger="citeline.commentary.cover"):
        res_missing = validate_commentary_cover_inputs("消费税谁在买单", "地方账本", bg_image_path=None)
        assert res_missing["bg_status"] == "missing"
        assert any(w["code"] == "missing_bg_image" for w in res_missing["warnings"])

        html_missing = build_commentary_cover_html("消费税谁在买单", "地方账本", bg_image_path=None)
        assert 'data-bg-status="missing"' in html_missing
        assert "missing_bg_image" in html_missing
    assert "missing_bg_image" in caplog.text

    # Invalid / non-existent bg_image_path
    bad_path = tmp_path / "does_not_exist.png"
    res_invalid = validate_commentary_cover_inputs("消费税谁在买单", "地方账本", bg_image_path=bad_path)
    assert res_invalid["bg_status"] == "invalid"
    assert any(w["code"] == "invalid_bg_image" for w in res_invalid["warnings"])

    # Sidecar metadata written by generate_commentary_covers
    p16, p4 = generate_commentary_covers(
        tmp_path / "cover_16x9.png",
        "消费税谁在买单",
        "地方账本",
        bg_image_path=bad_path,
        use_playwright=False,
    )
    assert p16.is_file() and p4.is_file()
    meta_path = tmp_path / "cover_16x9_meta.json"
    assert meta_path.is_file()
    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    assert meta["ok"] is False
    assert meta["bg_status"] == "invalid"
    assert any(w["code"] == "invalid_bg_image" for w in meta["warnings"])

    # Valid bg_image_path clears bg warning
    real_bg = tmp_path / "bg.png"
    real_bg.write_bytes(b"\x89PNG\r\n\x1a\nfakebg")
    res_ok = validate_commentary_cover_inputs("消费税谁在买单", "地方账本", bg_image_path=real_bg)
    assert res_ok["bg_status"] == "ok"
    assert res_ok["warnings"] == []


def test_cover_warns_on_long_headline_lines(tmp_path: Path) -> None:
    res = validate_commentary_cover_inputs(
        "这一行主标题明显超过了十个字上限",
        "第二行副标题同样超过十个字",
        bg_image_path=None,
    )
    line_warnings = [w for w in res["warnings"] if w["code"] == "headline_line_too_long"]
    assert {w["line"] for w in line_warnings} == {1, 2}
    assert all(w["limit"] == 10 for w in line_warnings)

    html_16 = build_commentary_cover_html(
        "这一行主标题明显超过了十个字上限",
        "短副标",
        aspect_ratio="16:9",
        emit_warnings=False,
    )
    assert "headline_line_too_long" in html_16

    generate_commentary_covers(
        tmp_path / "cover_16x9.png",
        "这一行主标题明显超过了十个字上限",
        "短副标",
        use_playwright=False,
    )
    meta = json.loads((tmp_path / "cover_16x9_meta.json").read_text(encoding="utf-8"))
    assert any(w["code"] == "headline_line_too_long" and w["line"] == 1 for w in meta["warnings"])


def test_publish_pack_cover_4x3_fallback_and_priority(tmp_path: Path) -> None:
    def _setup_ep(ep_dir: Path) -> None:
        (ep_dir / "audio").mkdir(parents=True)
        (ep_dir / "storyboard.json").write_text(
            json.dumps(
                {
                    "episode_tag": "ep01",
                    "chapters": [{"id": 1, "label": "01 政策合流与地方博弈", "turns": [1]}],
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        (ep_dir / "audio" / "vo_manifest.json").write_text(
            json.dumps({"duration_sec": 300.0, "sentences": [{"turn_idx": 1, "a": 0.0, "b": 300.0}]}),
            encoding="utf-8",
        )
        (ep_dir / "verified_facts.json").write_text(
            json.dumps({"topic": "消费税搬到4S店，地方为何还得继续抢工厂？", "facts": []}, ensure_ascii=False),
            encoding="utf-8",
        )

    # Case 1: Only cover_4x3.png exists
    ep1 = tmp_path / "ep_only_4x3"
    _setup_ep(ep1)
    (ep1 / "cover_4x3.png").write_bytes(b"png")
    pack1 = build_commentary_publish_pack(ep1, out_dir=ep1 / "out")
    md1 = Path(pack1["publish_ready_path"]).read_text(encoding="utf-8")
    assert "cover_4x3.png" in md1
    assert "（未生成）" not in md1.split("**4:3 封面**")[1].splitlines()[0]

    # Case 2: Both exist -> prefer cover_16x9_4x3.png
    ep2 = tmp_path / "ep_both"
    _setup_ep(ep2)
    (ep2 / "cover_4x3.png").write_bytes(b"png")
    (ep2 / "cover_16x9_4x3.png").write_bytes(b"png")
    pack2 = build_commentary_publish_pack(ep2, out_dir=ep2 / "out")
    md2 = Path(pack2["publish_ready_path"]).read_text(encoding="utf-8")
    assert "cover_16x9_4x3.png" in md2


def test_publish_pack_reference_title_no_ellipsis_truncation(tmp_path: Path) -> None:
    assert clean_article_title is publish_utils.clean_article_title

    long_ref = "国务院办公厅印发关于提振消费专项行动方案及配套财税体制改革推进实施意见的通知全文"
    ep_dir = tmp_path / "ep_long_ref"
    (ep_dir / "audio").mkdir(parents=True)
    (ep_dir / "storyboard.json").write_text(
        json.dumps({"episode_tag": "ep01", "chapters": [{"id": 1, "label": "核心议题", "turns": [1]}]}, ensure_ascii=False),
        encoding="utf-8",
    )
    (ep_dir / "audio" / "vo_manifest.json").write_text(
        json.dumps({"duration_sec": 120.0, "sentences": [{"turn_idx": 1, "a": 0.0, "b": 120.0}]}),
        encoding="utf-8",
    )
    (ep_dir / "verified_facts.json").write_text(
        json.dumps(
            {
                "topic": "消费税搬到4S店，地方为何还得继续抢工厂？",
                "facts": [{"id": "F1", "source": long_ref, "url": "https://www.gov.cn/demo"}],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    pack = build_commentary_publish_pack(ep_dir, out_dir=tmp_path / "out")
    ref_src = pack["references"][0]["source"]
    assert "…" not in ref_src
    assert ref_src == long_ref


def test_publish_pack_filters_generic_tags_and_preserves_domain_tags() -> None:
    tags = _build_commentary_tags(
        show_name="引线观察",
        topic="消费税改革与提振消费专项行动方案落地后的地方博弈",
        facts_bundle={
            "facts": [
                {
                    "source": "财政部",
                    "claim": "专项行动方案强调提振消费与消费税征收环节后移",
                }
            ]
        },
    )
    for bad in ("消费", "专项", "行动", "方案"):
        assert bad not in tags, f"Generic stopword {bad!r} leaked into tags: {tags}"
    assert "消费税" in tags
    assert len(tags) >= 8


def test_strip_chapter_number_in_pinned_comment_and_dynamic(tmp_path: Path) -> None:
    assert _strip_chapter_number("01 政策合流与地方博弈") == "政策合流与地方博弈"
    assert _strip_chapter_number("02、账本怎么算") == "账本怎么算"
    assert _strip_chapter_number("一·紫云师范生") == "紫云师范生"
    assert _strip_chapter_number("第1章 缘起") == "缘起"
    assert _strip_chapter_number("4S店博弈") == "4S店博弈"

    ep_dir = tmp_path / "ep_ch"
    (ep_dir / "audio").mkdir(parents=True)
    (ep_dir / "storyboard.json").write_text(
        json.dumps(
            {
                "episode_tag": "ep01",
                "chapters": [
                    {"id": 1, "label": "01 政策合流与地方博弈", "turns": [1]},
                    {"id": 2, "label": "02 账本怎么算", "turns": [2]},
                ],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    (ep_dir / "audio" / "vo_manifest.json").write_text(
        json.dumps(
            {
                "duration_sec": 300.0,
                "sentences": [
                    {"turn_idx": 1, "a": 0.0, "b": 150.0},
                    {"turn_idx": 2, "a": 150.0, "b": 300.0},
                ],
            }
        ),
        encoding="utf-8",
    )
    (ep_dir / "verified_facts.json").write_text(
        json.dumps({"topic": "消费税搬到4S店，地方为何还得继续抢工厂？", "facts": []}, ensure_ascii=False),
        encoding="utf-8",
    )

    pack = build_commentary_publish_pack(ep_dir, out_dir=tmp_path / "out")
    md = Path(pack["publish_ready_path"]).read_text(encoding="utf-8")
    desc = Path(pack["description_path"]).read_text(encoding="utf-8")

    # Video description timestamps retain original numbered labels
    assert "00:00 01 政策合流与地方博弈" in desc

    # Pinned comment & dynamic text do not contain mechanical "「01 ..."
    pinned_block = md.split("## 5. 置顶评论草稿")[1].split("## 6.")[0]
    dynamic_block = md.split("## 6. B 站动态文案")[1].split("## 7.")[0]
    assert "「01 " not in pinned_block
    assert "「01 " not in dynamic_block
    assert "「政策合流与地方博弈」" in pinned_block
    assert "「政策合流与地方博弈」" in dynamic_block


def test_title_options_strip_brand_prefix_and_keep_natural_suffix() -> None:
    opts = _build_commentary_title_options(
        show_name="引线观察",
        topic="【引线观察01】消费税搬到4S店，地方为何还得继续抢工厂？",
    )
    assert len(opts) == 3
    for opt in opts:
        t = opt["title"]
        assert "【引线观察01】" not in t
        assert t.endswith("｜引线观察")
        assert len(t) <= 45
        audit = audit_packaging_title(t)
        assert audit["passed"] is True
        assert audit["front_loaded_ok"] is True

    # Override titles also strip leading 【引线观察01】
    override = _build_commentary_title_options(
        show_name="引线观察",
        topic="任意议题",
        override_titles=["【引线观察01】消费税搬到4S店，谁最先承压？｜引线观察"],
    )
    assert override[0]["title"] == "消费税搬到4S店，谁最先承压？｜引线观察"
