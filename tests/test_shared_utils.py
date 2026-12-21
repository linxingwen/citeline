"""Unit tests for Phase 2 `citeline.shared` stateless utility modules & dual-show reuse."""

from __future__ import annotations

from pathlib import Path

from citeline.commentary import audio as commentary_audio
from citeline.commentary import handoff as commentary_handoff
from citeline.commentary import publish_pack as commentary_publish
from citeline.produce import audio_sfx as produce_audio_sfx
from citeline.produce import handoff as produce_handoff
from citeline.produce import publish_pack as produce_publish
from citeline.produce import scriptwriter as produce_scriptwriter
from citeline.shared import audio_utils, handoff_utils, publish_utils


def test_publish_utils_cleaning_stem_tags_and_7_blocks() -> None:
    # 1. Source name & article title cleaning
    assert publish_utils.clean_source_name("澎湃新闻-全文") == "澎湃新闻"
    assert publish_utils.clean_source_name("界面新闻(全文)") == "界面新闻"
    cleaned_title = publish_utils.clean_article_title("新华社权威快报｜全国查处基层问题 本文来自微信公众号某账号")
    assert "新华社权威快报" not in cleaned_title
    assert "微信公众号" not in cleaned_title
    assert cleaned_title == "全国查处基层问题"

    # 2. Long colon title stem extraction (zero double punctuation, no dangling particle)
    stem = publish_utils.extract_main_title_stem("《引线观察》哈尔滨濒死病猪事件：一头病猪如何穿透八道关口？")
    assert stem == "哈尔滨濒死病猪事件"
    assert "：" not in stem and "？" not in stem

    # 3. Clean tags (filters stopwords & trailing particles, enforces bounds)
    tags = publish_utils.extract_clean_tags(
        show_name="引线观察",
        corpus="哈尔滨濒死病猪 平台哑巴与 监管漏洞 假耳标",
        domain_keywords=(("病猪", "食品安全"), ("假耳标", "假耳标"), ("监管", "行业监管")),
        default_seeds=("深度评述", "社会观察"),
        fallback_tags=("公共治理", "制度分析", "财经观察", "时事评论", "深度解析"),
        min_len=2,
        max_len=6,
        max_tags=10,
    )
    assert 8 <= len(tags) <= 10
    assert all(2 <= len(t) <= 6 for t in tags)
    assert all(t[-1] not in publish_utils.TRAILING_PARTICLES for t in tags)
    assert "食品安全" in tags and "假耳标" in tags

    # 4. Unified 7-block publish_ready.md
    md = publish_utils.render_publish_ready_md(
        show_type="jianbao",
        show_name="引线简报",
        topic_id="yinxian9",
        title_options=[
            {"style": "热点直击", "title": "测试标题一", "chars": 5},
            {"style": "宏观民生", "title": "测试标题二", "chars": 5},
            {"style": "悬念提问", "title": "测试标题三", "chars": 5},
        ],
        recommended_zone="资讯 · 社会",
        recommended_tags=tags,
        description_text="测试简介正文",
        chapters=[{"label": "基层整治", "title": "基层整治"}],
        mp4_path="out/yinxian9.mp4",
    )
    for heading in (
        "## 1. 备选标题",
        "## 2. 推荐分区",
        "## 3. 一键复制标签",
        "## 4. 视频简介",
        "## 5. 置顶评论草稿",
        "## 6. B 站动态文案",
        "## 7. 交付资产与发片后一键命令",
    ):
        assert heading in md
    assert "--show jianbao --episode-num 9 --bvid <BV...>" in md


def test_handoff_utils_diff_locks_and_templates(tmp_path: Path) -> None:
    # 1. Template rendering preserves unrelated braces
    rendered = handoff_utils.render_handoff_template(
        "Hello {name}, keep {unknown} and {a: 1}",
        {"name": "Citeline"},
    )
    assert rendered == "Hello Citeline, keep {unknown} and {a: 1}"
    assert handoff_utils.format_mm_ss(125.4) == "02:05"

    # 2. Decisions parsing (supports 4-column table AND bullet/checkbox list, skips example row)
    dec = tmp_path / "decisions.md"
    dec.write_text(
        "| ID | 阶段 | 锁定项 | 原因 |\n"
        "| --- | --- | --- | --- |\n"
        "| L0 | 示例 | 示例项（待按本期实际补充） | 模板 |\n"
        "| L1 | 审稿 | 保留 4.6% 口径 | 央行/财办一手原文 |\n"
        "- [x] 封面保留滚装船实景图\n",
        encoding="utf-8",
    )
    locked = handoff_utils.load_locked_items_summary(dec)
    assert "L0" not in locked
    assert "`L1`（审稿）保留 4.6% 口径 — 央行/财办一手原文" in locked
    assert "封面保留滚装船实景图" in locked

    # 3. difflib round diff summary
    prev_snap = {
        "title": "旧标题",
        "lines": [{"chapter_id": "t1", "text": "旧句子一", "spoken_text": "旧句子一"}],
    }
    curr_snap = {
        "title": "新标题",
        "lines": [
            {"chapter_id": "t1", "text": "新句子一", "spoken_text": "新句子一"},
            {"chapter_id": "t2", "text": "新增句子二", "spoken_text": "新增句子二"},
        ],
    }
    diff_md = handoff_utils.compute_round_diff_summary(prev_snap, curr_snap)
    assert "标题变更" in diff_md
    assert "[修改 #0 · t1]" in diff_md and "新句子一" in diff_md and "旧句子一" in diff_md
    assert "[新增 #1 · t2]" in diff_md


def test_audio_utils_pronunciation_watchwords_and_ebur128(tmp_path: Path) -> None:
    # 1. Longest-match-first replacement & YAML loading
    pron_yaml = tmp_path / "pron.yaml"
    pron_yaml.write_text(
        "replacements:\n"
        "  世界银行: 世界银航\n"
        "  银行: 银航\n"
        "watchwords:\n"
        "  - 飞行检查\n",
        encoding="utf-8",
    )
    mapping = audio_utils.load_tts_pronunciation_map(pron_yaml)
    assert mapping["世界银行"] == "世界银航"
    assert audio_utils.apply_tts_pronunciation_map("世界银行和商业银行均已表态", pronunciation_map=mapping) == (
        "世界银航和商业银航均已表态"
    )

    # 2. Watchwords & ASCII code scanning
    hits = audio_utils.scan_watchwords_in_text(
        "开展飞行检查并核查世界银行与 GDP 数据",
        watchwords=["飞行检查"],
        replacement_keys=["世界银行"],
    )
    terms = [h["term"] for h in hits]
    assert terms == ["飞行检查", "世界银行", "GDP"]

    # 3. EBU R128 pass-1/pass-2 filter building & parsing
    f1 = audio_utils.build_loudnorm_pass1_filter(target_lufs=-16.0, true_peak=-1.5, lra=11.0)
    assert "loudnorm=I=-16.00:TP=-1.50:LRA=11.00:print_format=json" == f1

    pass1_stderr = (
        '{\n'
        '  "input_i" : "-18.42",\n'
        '  "input_tp" : "-2.10",\n'
        '  "input_lra" : "6.50",\n'
        '  "input_thresh" : "-28.80",\n'
        '  "target_offset" : "0.12"\n'
        '}\n'
    )
    metrics = audio_utils.parse_loudnorm_pass1_json(pass1_stderr)
    assert metrics is not None and metrics["input_i"] == -18.42
    f2 = audio_utils.build_loudnorm_pass2_filter(metrics, target_lufs=-16.0, true_peak=-1.5, lra=11.0)
    assert "measured_I=-18.4200" in f2 and "linear=true" in f2

    ebur_stderr = (
        "Summary:\n"
        "  Integrated loudness:\n"
        "    I:         -15.8 LUFS\n"
        "  Loudness range:\n"
        "    LRA:         5.2 LU\n"
        "  True peak:\n"
        "    Peak:       -1.6 dBFS\n"
    )
    summary = audio_utils.parse_ebur128_summary(ebur_stderr, target_lufs=-16.0)
    assert summary is not None
    assert summary["integrated_lufs"] == -15.8
    assert summary["within_1lu"] is True


def test_produce_and_commentary_reuse_shared_implementations() -> None:
    """Verify both shows actually share the exact same underlying utility functions in `citeline.shared`."""
    # Publish utilities
    assert produce_publish.render_publish_ready_md is publish_utils.render_publish_ready_md
    assert commentary_publish.render_publish_ready_md is publish_utils.render_publish_ready_md
    assert produce_publish._clean_source_name is publish_utils.clean_source_name
    assert commentary_publish.clean_source_name is publish_utils.clean_source_name
    assert produce_publish._clean_article_title is publish_utils.clean_article_title
    assert commentary_publish.clean_article_title is publish_utils.clean_article_title
    assert commentary_publish._extract_commentary_main_stem is publish_utils.extract_main_title_stem

    # Handoff utilities
    assert produce_handoff.format_mm_ss is handoff_utils.format_mm_ss
    assert commentary_handoff.format_mm_ss is handoff_utils.format_mm_ss
    assert produce_handoff.load_locked_items_summary is handoff_utils.load_locked_items_summary
    assert commentary_handoff.load_locked_items_summary is handoff_utils.load_locked_items_summary
    assert produce_handoff._compute_round_diff_summary is handoff_utils.compute_round_diff_summary
    assert produce_handoff._render_template is handoff_utils.render_handoff_template
    assert commentary_handoff._render_template is handoff_utils.render_handoff_template

    # Audio & pronunciation utilities
    assert produce_scriptwriter.load_tts_pronunciation_map is audio_utils.load_tts_pronunciation_map
    assert produce_scriptwriter.apply_tts_pronunciation_map is audio_utils.apply_tts_pronunciation_map
    assert produce_scriptwriter.load_tts_watchwords is audio_utils.load_tts_watchwords
    assert commentary_audio.load_pronunciation_dict is audio_utils.load_pronunciation_dict_file
    assert commentary_audio.load_merged_pronunciation_dict is audio_utils.load_merged_pronunciation_dict
    assert commentary_handoff._load_pronunciation_meta is audio_utils.load_pronunciation_meta
    assert produce_audio_sfx.parse_ebur128_summary is audio_utils.parse_ebur128_summary
