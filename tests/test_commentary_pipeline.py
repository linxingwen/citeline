"""Unit tests for src/citeline/commentary/ (single-line subtitles, cards, visual_gate, CLI)."""
from __future__ import annotations

import json
from pathlib import Path

from citeline.commentary.cards import (
    render_dark_chapter_card,
    render_horizontal_bar_chart,
    render_two_col_contrast,
)
from citeline.commentary.subtitles import (
    format_broadcast_subtitle,
    rebuild_single_line_manifest,
    split_semantic_clauses,
)
from citeline.commentary.visual_gate import audit_card, run_visual_gate


def test_format_broadcast_subtitle_strips_trailing_weak_punct_and_digit_spaces():
    assert format_broadcast_subtitle("2024 年 2 月 17 日凌晨，") == "2024年2月17日凌晨"
    assert format_broadcast_subtitle("各位观众好，欢迎收看《引线观察》。") == "各位观众好 欢迎收看《引线观察》"
    assert format_broadcast_subtitle("到底该不该用刑法兜底？") == "到底该不该用刑法兜底？"
    assert format_broadcast_subtitle("事后医院赔付 146.5 万元，") == "事后医院赔付146.5万元"


def test_split_semantic_clauses_preserves_year_range_and_classifiers():
    s1 = "罗瑶等 2024 年统计 1997 至 2023 年 80 份文书、88 名被告人："
    parts = split_semantic_clauses(s1)
    assert any("1997 至 2023 年" in p for p in parts)

    s2 = "2024 年 2 月 17 日凌晨，江西抚州民营二甲医院健强第五医院收治一名 2 岁半肠梗阻男童，"
    parts2 = split_semantic_clauses(s2)
    assert any("一名 2 岁半肠梗阻男童" in p for p in parts2)


def test_rebuild_single_line_manifest_preserves_bounds(tmp_path: Path):
    src = tmp_path / "vo_manifest.json"
    out = tmp_path / "vo_manifest_v3.json"
    src.write_text(
        json.dumps(
            {
                "duration_sec": 10.0,
                "sentences": [
                    {
                        "id": "S001_1",
                        "tts_group": "S001",
                        "turn_idx": 1,
                        "speaker": "xiaoxia",
                        "speaker_cn": "小夏",
                        "text": "罗瑶等 2024 年统计 1997 至",
                        "full_sentence": "罗瑶等 2024 年统计 1997 至 2023 年 80 份文书、88 名被告人：",
                        "a": 1.0,
                        "b": 3.0,
                    },
                    {
                        "id": "S001_2",
                        "tts_group": "S001",
                        "turn_idx": 1,
                        "speaker": "xiaoxia",
                        "speaker_cn": "小夏",
                        "text": "2023 年 80 份文书、88 名被告人：",
                        "full_sentence": "罗瑶等 2024 年统计 1997 至 2023 年 80 份文书、88 名被告人：",
                        "a": 3.0,
                        "b": 6.0,
                    },
                ],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    res = rebuild_single_line_manifest(src, out)
    assert res["new_count"] >= 1
    rebuilt = json.loads(out.read_text(encoding="utf-8"))
    assert rebuilt["sentences"][0]["a"] == 1.0
    assert rebuilt["sentences"][-1]["b"] == 6.0


def test_card_builders_pass_visual_gate(tmp_path: Path):
    cards_dir = tmp_path / "cards"
    charts_dir = tmp_path / "charts"
    cards_dir.mkdir()
    charts_dir.mkdir()

    c_dark = render_dark_chapter_card(
        num="01",
        kicker="CHAPTER 01 · 测试章节",
        headline="先还原现场事实",
        gold_lines=["核心对比一目了然", "零套娃零冗余"],
        sub_note="测试来源",
    )
    p_dark = cards_dir / "c01_dark.png"
    c_dark.save(p_dark)

    c_vs = render_two_col_contrast(
        kicker="01 · 双栏对比",
        headline="左侧方案与右侧方案清晰对照",
        left=("左侧", "标准流程", ["第一条核查要点", "第二条执行细则"], "indigo"),
        right=("右侧", "现实缺口", ["第一条漏洞表现", "第二条后果分析"], "crimson"),
        source="公开统计数据",
    )
    p_vs = cards_dir / "c02_vs.png"
    c_vs.save(p_vs)

    c_bar = render_horizontal_bar_chart(
        kicker="02 · 柱状图测试",
        title="原生 1560x796 零拉伸大字图表测试",
        items=[
            ("类别甲", "说明一", 78.5, "crimson"),
            ("类别乙", "说明二", 54.2, "navy"),
            ("类别丙", "说明三", 21.0, "teal"),
        ],
        max_val=100.0,
        source="公开公报",
        anim_t=1.0,
    )
    assert c_bar.size == (1560, 796)
    p_bar = charts_dir / "chart1_test.png"
    c_bar.save(p_bar)

    report = run_visual_gate(cards_dir=cards_dir, charts_dir=charts_dir)
    assert report["total_cards"] == 3
    assert report["fail_count"] == 0
    assert audit_card(p_bar, is_dense_chart=True)["passed"] is True


def test_audio_pronunciation_chunking_and_loudness_norm(tmp_path: Path):
    import numpy as np
    from citeline.commentary.audio import (
        load_commentary_profile,
        normalize_speaker_wave,
        parse_dual_host_script,
        to_pronunciation,
    )

    assert to_pronunciation("2024 年判医院担责 85%，收治 2 岁男童") == "二零二四年判医院担责百分之85，收治两岁男童"
    assert to_pronunciation("2月，2.0版，10.2%") == "2月，2.0版，百分之10.2"
    assert to_pronunciation("测试 BMJ Open", {"BMJ Open": "英国医学杂志开放版"}) == "测试英国医学杂志开放版"

    md = tmp_path / "script.md"
    md.write_text(
        "**小夏**：欢迎收看《引线观察》。[1]\n\n"
        "**大维**：今天聊一件重要的小事，2025 年全国统计显示 89.8% 的案件集中在基层，2 名医生在夜班同时面对多台急诊，系统压力巨大。[2]\n\n"
        "## 参考文献\n[1] test\n",
        encoding="utf-8",
    )
    items = parse_dual_host_script(md, max_tts_len=52)
    assert len(items) >= 2
    assert items[0]["speaker"] == "xiaoxia"
    assert items[1]["speaker"] == "dawei"
    assert all(len(it["display"]) <= 56 for it in items)

    # Active speech RMS loudness normalization check
    t = np.linspace(0, 1.0, 16000, dtype=np.float32)
    quiet = 0.05 * np.sin(2 * np.pi * 440 * t)
    normed = normalize_speaker_wave(quiet, target_rms_db=-18.0)
    active = normed[np.abs(normed) > 0.01]
    rms_db = 20.0 * float(np.log10(np.sqrt(np.mean(active**2))))
    assert -18.5 <= rms_db <= -17.5

    prof = load_commentary_profile(Path("profiles/yinxian_guancha.yaml"))
    assert prof["hosts"]["left"]["voice"] == "female_news_low"
    assert prof["hosts"]["right"]["voice"] == "host_user_male"
    assert prof["palette"]["paper_bg"] == "#7f7499"


def test_commentary_cover_generator_and_banana_prompt(tmp_path: Path):
    from citeline.commentary.cover import (
        build_banana_bg_prompt,
        build_commentary_cover_html,
        generate_commentary_covers,
    )

    prompt = build_banana_bg_prompt("测试选题", "医院急诊走廊夜灯下的空镜")
    assert "STRICTLY NO text" in prompt
    assert "16:9" in prompt

    html_16 = build_commentary_cover_html(
        "主标题八个字以内",
        "副标题补充核心冲突",
        badge_text="引线观察第1期",
        aspect_ratio="16:9",
    )
    assert "引线观察第1期" in html_16
    assert "主标题八个字以内" in html_16

    p16, p4 = generate_commentary_covers(
        tmp_path / "cover_16x9.png",
        "主标题测试",
        "副标题测试",
        use_playwright=False,
    )
    assert p16.is_file() and p4.is_file()
    assert p4.name == "cover_16x9_4x3.png"


def test_url_resolver_replaces_grounding_redirects_in_json(tmp_path: Path):
    from citeline.research.url_resolver import is_redirect_wrapper_url, resolve_urls_in_json

    wrapper = "https://vertexaisearch.cloud.google.com/grounding-api-redirect/AUZIYQ_TEST_TOKEN"
    direct = "https://www.thepaper.cn/newsDetail_forward_123456"
    assert is_redirect_wrapper_url(wrapper) is True
    assert is_redirect_wrapper_url(direct) is False

    src = tmp_path / "verified_facts.json"
    out = tmp_path / "verified_facts_resolved.json"
    src.write_text(
        json.dumps({"facts": [{"url": wrapper}, {"url": direct}]}, ensure_ascii=False),
        encoding="utf-8",
    )

    def fake_resolver(u: str) -> dict:
        return {"original_url": u, "resolved_url": direct, "status": "resolved", "hops": 1}

    res = resolve_urls_in_json(src, out, only_wrappers=True, resolver=fake_resolver)
    assert res["scanned_urls"] == 1
    assert res["resolved_count"] == 1
    updated = json.loads(out.read_text(encoding="utf-8"))
    assert updated["facts"][0]["url"] == direct
    assert updated["facts"][1]["url"] == direct
