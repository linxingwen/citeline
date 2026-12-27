"""Unit tests for src/citeline/commentary/ (single-line subtitles, cards, visual_gate, CLI)."""
from __future__ import annotations

import json
from datetime import date, timedelta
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
        apply_edge_fade,
        check_chunk_speech_rate,
        load_commentary_profile,
        normalize_speaker_wave,
        parse_dual_host_script,
        split_prosodic_chunks,
        to_pronunciation,
        trim_edge_silence,
    )

    assert to_pronunciation("2024 年判医院担责 85%，收治 2 岁男童") == "二零二四年判医院担责百分之八十五，收治两岁男童"
    assert to_pronunciation("2月，2.0版，10.2%") == "二月，二点零版，百分之十点二"
    assert to_pronunciation("国务院国发85号文把消费税划为100%中央固定收入") == "国务院国发八十五号文把消费税划为百分之一百中央固定收入"
    assert to_pronunciation("50%增值税按生产地征收、40%企业所得税") == "百分之五十增值税按生产地征收、百分之四十企业所得税"
    assert to_pronunciation("87,051亿元，5–8米，2023—2025年，-25.5%") == "八万七千零五十一亿元，五到八米，二零二三到二零二五年，负百分之二十五点五"
    assert to_pronunciation("测试 BMJ Open", {"BMJ Open": "英国医学杂志开放版"}) == "测试英国医学杂志开放版"

    # Colon should NOT hard-split a <= 72 char sentence into two TTS calls
    colon_chunks = split_prosodic_chunks("先说结论，这种判断漏掉了最关键的前提：2027年1月1日落地的是征收环节后移。", max_tts_len=72)
    assert len(colon_chunks) == 1

    # Silence trim & edge fade check
    sr = 16000
    t = np.linspace(0, 0.5, sr // 2, dtype=np.float32)
    tone = 0.2 * np.sin(2 * np.pi * 440 * t)
    padded = np.concatenate([np.zeros(sr // 2, dtype=np.float32), tone, np.zeros(sr // 2, dtype=np.float32)])
    trimmed = trim_edge_silence(padded, sr, threshold_db=-40.0, pad_ms=20.0)
    assert len(trimmed) < len(padded) * 0.7
    faded = apply_edge_fade(trimmed, sr, fade_ms=10.0)
    assert abs(float(faded[0])) < 1e-6 and abs(float(faded[-1])) < 1e-6

    # Speech-rate anomaly guard check
    assert check_chunk_speech_rate("这是一句正常语速的中文播报句子。", 3.2)[0] is False
    assert check_chunk_speech_rate("这是一句被吞掉很多字的极快异常测试句。", 1.0)[0] is True
    assert check_chunk_speech_rate("这是一句出现复读拖音的超慢测试句。", 12.0)[0] is True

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
    assert prof["hosts"]["left"]["voice"] in ("female_news_low", "xiaoxia_p1_ref")
    assert prof["hosts"]["right"]["voice"] in ("host_user_male", "shenqing_w4")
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


def test_commentary_retro_bootstrap_and_dynamic_rubric_update(tmp_path: Path):
    from citeline.commentary.retro import (
        bootstrap_rubric_from_archive,
        run_commentary_retro,
        score_candidate_with_rubric,
    )

    bench = tmp_path / "golden_topics.json"
    bench.write_text(
        json.dumps(
            {
                "topics": [
                    {
                        "show_type": "main",
                        "episode_num": 1139,
                        "episode_title": "【睡前消息1139】国民党选举惨败 怪不了别人",
                        "date": "2026-12-04",
                        "summary": "国民党九合一选举貌似11:10胜利，实则卖掉了未来",
                    },
                    {
                        "show_type": "main",
                        "episode_num": 1138,
                        "episode_title": "【睡前消息1138】美帝国撤退 1岁婴儿硬扛埃博拉",
                        "date": "2026-12-04",
                        "summary": "乌干达招募埃博拉疫苗I期志愿者，年龄下限1岁",
                    },
                    {
                        "show_type": "main",
                        "episode_num": 1137,
                        "episode_title": "【睡前消息1137】电池配维C 国产AI审论文",
                        "date": "2026-12-04",
                        "summary": "上海人工智能实验室书生AI发现储能电池加维生素C提升性能，获科技奖",
                    },
                ]
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    rubric_path = tmp_path / "commentary_rubric.json"
    rubric = bootstrap_rubric_from_archive(bench, rubric_path)
    assert rubric["version"] == 1
    assert rubric["source_episodes_analyzed"] == 3
    assert rubric_path.is_file()

    ours = [
        {
            "title": "国产AI实验室给储能电池配维C拿了科技奖，科研范式真变了吗",
            "summary": "上海人工智能实验室书生AI发现电池添加剂，引发学界关于AI科研效率与制度考核的争议",
            "date": (date.today() - timedelta(days=4)).isoformat(),
        },
        {
            "title": "全国医保DRG2.0改革落地：基层医院亏损30%与财政补贴缺口谁来兜底",
            "summary": "医保支付制度改革与财政预算博弈导致多地医院出现亏损反差",
            "date": (date.today() - timedelta(days=2)).isoformat(),
        },
    ]
    sc = score_candidate_with_rubric(ours[1], rubric)
    assert sc["score"] >= 45.0
    assert sc["stale_warning"] is False

    report_md = tmp_path / "retro.md"
    res = run_commentary_retro(
        ours,
        benchmark_path=bench,
        rubric_path=rubric_path,
        peer_count=3,
        apply_update=True,
        report_md_path=report_md,
    )
    assert res["rubric_version"] == 2
    assert len(res["matched_hits"]) == 1
    assert len(res["peer_blind_spots"]) == 2
    assert len(res["differentiation_wins"]) == 1
    assert report_md.is_file()
    updated_rubric = json.loads(rubric_path.read_text(encoding="utf-8"))
    assert updated_rubric["version"] == 2
    assert len(updated_rubric["history_log"]) == 2


def test_commentary_publish_pack_and_shortlist_retro_loader(tmp_path: Path):
    from citeline.commentary.publish_pack import build_commentary_publish_pack
    from citeline.commentary.retro import load_our_topics_from_json

    ep_dir = tmp_path / "ep01"
    (ep_dir / "audio").mkdir(parents=True)
    (ep_dir / "storyboard.json").write_text(
        json.dumps(
            {
                "chapters": [
                    {"id": 1, "label": "核心冲突", "turns": [1]},
                    {"id": 2, "label": "数据算账", "turns": [2]},
                ]
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    (ep_dir / "audio/vo_manifest.json").write_text(
        json.dumps(
            {
                "topic": "测试深度社论",
                "duration_sec": 300.0,
                "sentences": [
                    {"id": "S001_1", "turn_idx": 1, "a": 0.0, "b": 125.0, "text": "开场"},
                    {"id": "S002_1", "turn_idx": 2, "a": 125.0, "b": 300.0, "text": "算账"},
                ],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    (ep_dir / "verified_facts.json").write_text(
        json.dumps(
            {
                "topic": "测试深度社论",
                "facts": [
                    {"id": "F1", "source": "国家卫健委公报", "url": "https://www.nhc.gov.cn/demo/2025.html"},
                    {"id": "F2", "source": "重复链接测试", "url": "https://www.nhc.gov.cn/demo/2025.html"},
                ],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    pack = build_commentary_publish_pack(ep_dir)
    assert pack["chapter_count"] == 2
    assert pack["reference_count"] == 1
    desc = Path(pack["description_path"]).read_text(encoding="utf-8")
    assert "00:00 核心冲突" in desc
    assert "02:05 数据算账" in desc
    assert "[1] 国家卫健委公报 https://www.nhc.gov.cn/demo/2025.html" in desc

    # Verify shortlist raw JSON format loads directly into retro
    sl_json = tmp_path / "shortlist.json"
    sl_json.write_text(
        json.dumps(
            {
                "candidates": [
                    {
                        "headline": "医保DRG改革新规落地",
                        "rationale": "全国基层医院财政补贴反差",
                        "latest_at": "2026-12-14T08:00:00Z",
                    }
                ]
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    loaded = load_our_topics_from_json(sl_json)
    assert len(loaded) == 1
    assert loaded[0]["title"] == "医保DRG改革新规落地"
    assert loaded[0]["date"] == "2026-12-14"


def test_approval_gate_blocks_unapproved_and_invalidates_on_edit(tmp_path: Path):
    import pytest
    from citeline.commentary.approval_gate import (
        ApprovalGateError,
        check_approval,
        record_approval,
        require_approval,
    )

    ep_dir = tmp_path / "ep_gate"
    ep_dir.mkdir()
    sc = ep_dir / "script_final_deai.md"
    sc.write_text("**小夏**：测试开场。\n\n**大维**：测试正文。\n", encoding="utf-8")

    with pytest.raises(ApprovalGateError):
        require_approval(ep_dir, stage="script")

    rec = record_approval(ep_dir, stage="script", note="人工定稿放行")
    assert rec["stages"]["script"]["approved"] is True
    assert check_approval(ep_dir, stage="script")["approved"] is True

    # Editing script must automatically invalidate previous approval
    sc.write_text("**小夏**：测试开场（已修改）。\n\n**大维**：测试正文。\n", encoding="utf-8")
    chk = check_approval(ep_dir, stage="script")
    assert chk["approved"] is False
    assert "changed after approval" in chk["reason"]


def test_visual_gate_slideshow_risk_scoring_and_external_audio_relay(tmp_path: Path):
    import numpy as np
    from citeline.commentary.audio import produce_commentary_audio, write_wav_mono
    from citeline.commentary.visual_gate import audit_storyboard_rhythm

    # High-risk static PPT storyboard (overlong hold + repetitive text cards + stagnant chapter)
    risky_sb = [
        {"asset_path": "cards/c01_title.png", "a": 0.0, "b": 35.0, "chapter_id": 1},
        {"asset_path": "cards/c01_title.png", "a": 35.0, "b": 37.0, "chapter_id": 2},
        {"asset_path": "cards/c02_text.png", "a": 37.0, "b": 39.0, "chapter_id": 2},
        {"asset_path": "cards/c01_title.png", "a": 39.0, "b": 41.0, "chapter_id": 2},
    ]
    r_high = audit_storyboard_rhythm(risky_sb)
    assert r_high["slideshow_risk_score"] >= 40
    assert len(r_high["findings"]) >= 2

    # External human-audio relay skips TTS and builds valid vo_manifest.json
    ep_dir = tmp_path / "ep_relay"
    ep_dir.mkdir()
    sc = ep_dir / "script_final.md"
    sc.write_text("**小夏**：今天我们来看一组最新财政公开数据。\n\n**大维**：核心矛盾其实藏在基层转移支付里。\n", encoding="utf-8")
    ext_wav = ep_dir / "human_take.wav"
    sr = 16000
    t = np.linspace(0, 4.0, sr * 4, dtype=np.float32)
    write_wav_mono(ext_wav, sr, 0.15 * np.sin(2 * np.pi * 220 * t))

    res = produce_commentary_audio(
        sc,
        ep_dir / "audio",
        external_audio_path=ext_wav,
        run_whisper=False,
        skip_approval_check=True,
    )
    assert res["ok"] is True
    assert Path(res["vo_full"]).is_file()
    assert res["duration_sec"] >= 3.9
    assert res["subtitle_clauses"] >= 2


def test_audio_chunking_conjunction_leading_absorb_and_anchor_isolation(tmp_path: Path):
    from citeline.commentary.audio import parse_dual_host_script, split_prosodic_chunks

    # Leading <=12 char signpost must forward-absorb within the same paragraph
    chunks = split_prosodic_chunks(
        "先说那枚粉色假耳标。电子耳标设计的本意是给每头猪发一张全国唯一的身份证。",
        max_tts_len=72,
    )
    assert len(chunks) == 1
    assert chunks[0][0].startswith("先说那枚粉色假耳标。")

    # Long sentence with non-conjunction comma alternative must avoid splitting right before 以及/但是
    long_sent = (
        "在正常的商业运行里，一家屠宰场每天都会统计入厂生猪头数和耳标激活率，"
        "电子检疫证开具速度，以及跨省冷链发运量，这几组数据之间应当保持严丝合缝。"
    )
    lchunks = split_prosodic_chunks(long_sent, max_tts_len=48)
    assert len(lchunks) >= 2
    assert not any(t.startswith(("但", "而", "而且", "以及", "不过")) for t, _ in lchunks[1:]), lchunks

    # Leading short sentence AND conjunction-led sentence MUST NOT merge across
    # <!-- CARD -->, <!-- CHAPTER -->, paragraph break, or speaker switch
    md = tmp_path / "anchor_iso.md"
    md.write_text(
        "**小夏**：先看开场。\n\n"
        "<!-- CARD: card_a -->\n"
        "但是这条规则不能跨卡片合并到上一句。\n\n"
        "<!-- CHAPTER: 02 第二章 -->\n"
        "而且跨章节时同样不能往前合并。\n\n"
        "**大维**：再看这里。\n\n"
        "不过换段之后也不能往前合并到短句里。\n\n"
        "**小夏**：但换了说话人绝不能合并。\n",
        encoding="utf-8",
    )
    items = parse_dual_host_script(md, max_tts_len=72)
    assert len(items) == 6
    assert items[0]["speaker"] == "xiaoxia" and items[0]["display"] == "先看开场。"
    assert items[1]["card_id"] == "card_a" and items[1]["display"].startswith("但是这条规则")
    assert items[2]["chapter_label"] == "02 第二章" and items[2]["display"].startswith("而且跨章节时")
    assert items[3]["speaker"] == "dawei" and items[3]["display"] == "再看这里。"
    assert items[4]["speaker"] == "dawei" and items[4]["display"].startswith("不过换段之后")
    assert items[5]["speaker"] == "xiaoxia" and items[5]["display"].startswith("但换了说话人")


def test_audio_dead_air_retry_capped_at_2_and_picks_smallest_gap(tmp_path: Path):
    import sys
    from citeline.commentary.audio import _synth_speaker_batch

    counter_file = tmp_path / "calls.txt"
    mock_tts = tmp_path / "mock_dead_air_tts.py"
    mock_tts.write_text(
        "import argparse, json, wave, numpy as np\n"
        "from pathlib import Path\n"
        "ap = argparse.ArgumentParser()\n"
        "ap.add_argument('--text-file'); ap.add_argument('--voice'); ap.add_argument('--speed');\n"
        "ap.add_argument('--pause-ms'); ap.add_argument('--cache-dir'); ap.add_argument('--out'); ap.add_argument('--timeline');\n"
        "a = ap.parse_args()\n"
        f"cf = Path({str(counter_file)!r})\n"
        "n = int(cf.read_text()) if cf.exists() else 0\n"
        "n += 1; cf.write_text(str(n))\n"
        "# Call 1: 0.95s dead air, Call 2: 0.78s dead air (still >=0.7s), Call 3: 0.82s (worse than call 2)\n"
        "gaps = {1: 0.95, 2: 0.78, 3: 0.82}\n"
        "gap = gaps.get(n, 0.82)\n"
        "sr = 24000\n"
        "def mk(d, amp):\n"
        "    k = int(round(d * sr))\n"
        "    return np.zeros(k, dtype=np.int16) if amp <= 0 else (amp * np.sin(2*np.pi*220*np.arange(k)/sr) * 32767).astype(np.int16)\n"
        "sig = np.concatenate([mk(1.2, 0.25), mk(gap, 0.0), mk(1.2, 0.25)])\n"
        "with wave.open(a.out, 'wb') as wf:\n"
        "    wf.setnchannels(1); wf.setsampwidth(2); wf.setframerate(sr); wf.writeframes(sig.tobytes())\n"
        "Path(a.timeline).write_text(json.dumps([{'start': 0.0, 'end': len(sig)/sr}]), encoding='utf-8')\n",
        encoding="utf-8",
    )

    items = [{"id": "S001", "display": "测试长断拍自动重试上限。", "pron": "测试长断拍自动重试上限。"}]
    host_cfg = {"voice": "test", "speed": 1.0, "pause_ms": 160, "target_rms_db": -18.0}
    out_map, anoms = _synth_speaker_batch(
        "dawei",
        items,
        host_cfg=host_cfg,
        audio_dir=tmp_path,
        cache_dir=tmp_path / "cache",
        omnivoice_python=sys.executable,
        omnivoice_tts=str(mock_tts),
        max_retries=2,
        dead_air_retry_sec=0.7,
    )
    # Strictly 1 initial + 2 retries = 3 calls total (never loops forever)
    assert int(counter_file.read_text()) == 3
    assert len(anoms) == 1
    assert anoms[0]["trigger"] == "dead_air"
    assert anoms[0]["retry_attempts"] == 2
    assert anoms[0]["adopted_retry"] is True
    # Best candidate chosen is call 2 (0.78s), NOT call 1 (0.95s) or call 3 (0.82s)
    assert 0.74 <= out_map["S001"]["max_dead_air_sec"] <= 0.82


def test_subtitles_no_short_leading_fragments_or_solo_conjunctions():
    for sent in (
        "第一条，把夜间屠宰和耳标核验做成硬联锁。",
        "第二，定点屠宰厂如果频繁申报病害猪就会引来排查。",
        "当然，这条补贴方案在财政官员眼里也有明显风险。",
        "人员上，不能再让同一个兽医常年固定盯同一家厂子。",
        "而对猪，法律并没有一刀切禁止所有无法站立的猪。",
    ):
        parts = split_semantic_clauses(sent, max_len=29)
        assert len(parts) >= 1
        assert all(len(p.replace("，", "").replace("。", "")) >= 6 for p in parts), parts

    # Solo `和` / `但` / `而` must not strand at the start of a continuation clause
    p_conj = split_semantic_clauses("哈尔滨福润食品有限公司，和哈尔滨华康肉制品加工有限责任公司。", max_len=29)
    assert not any(p.startswith("和") for p in p_conj[1:]), p_conj


def test_evidence_offline_fixture_and_mount_pass_visual_gate(tmp_path: Path):
    from PIL import Image, ImageDraw
    from citeline.commentary.evidence import (
        build_evidence_extract_js,
        capture_official_redline_card,
        mount_evidence_card,
    )

    # 1. Verify mounted synthetic screenshot passes visual_gate strictly at 1920x1080
    shot = Image.new("RGB", (1280, 620), (255, 255, 255))
    dr = ImageDraw.Draw(shot)
    dr.rectangle((56, 48, 1224, 52), fill=(220, 226, 234))
    dr.rectangle((56, 110, 980, 148), fill=(15, 23, 42))
    dr.rectangle((56, 196, 1180, 230), fill=(30, 41, 59))
    dr.rectangle((56, 270, 640, 304), fill=(185, 28, 28))
    dr.rectangle((56, 350, 1140, 384), fill=(30, 41, 59))

    mounted = mount_evidence_card(
        shot,
        "来源：模拟官方公告（offline fixture）",
        title_hint="生猪屠宰管理条例（测试）",
    )
    assert mounted.size == (1920, 1080)
    out_png = tmp_path / "ev_mounted.png"
    mounted.save(out_png)
    audit = audit_card(out_png, is_dense_chart=False)
    assert audit["passed"] is True, audit

    # 2. Offline Playwright file:// fixture (zero network) verifying sidebar/footer filtering
    js_src = build_evidence_extract_js()
    assert "sidebar" in js_src and "footer" in js_src and "article" in js_src
    fixture_html = tmp_path / "mock_official.html"
    fixture_html.write_text(
        "<!DOCTYPE html><html lang='zh-CN'><head><meta charset='utf-8'><title>模拟通报</title></head><body>"
        "<aside class='sidebar'>右侧广告栏无关内容，包含货值金额15倍。</aside>"
        "<article class='rm_txt_con'>"
        "<h1>模拟官方条例公告</h1>"
        "<p>前导条款说明：定点屠宰企业应当依法接受驻场检疫监督。</p>"
        "<p>核心罚则条款：货值金额1万元以上的，并处货值金额15倍以上30倍以下的罚款。</p>"
        "<p>配套条款说明：情节严重的，依法吊销生猪定点屠宰证书。</p>"
        "</article>"
        "<footer class='footer copyright'>版权所有 2026 模拟页脚</footer>"
        "</body></html>",
        encoding="utf-8",
    )
    cap_png = tmp_path / "ev_fixture.png"
    try:
        ok = capture_official_redline_card(
            fixture_html.as_uri(),
            ["并处货值金额15倍以上30倍以下的罚款"],
            "来源：本地离线夹具",
            cap_png,
        )
        assert ok is True
        cap_audit = audit_card(cap_png, is_dense_chart=False)
        assert cap_audit["size"] == "1920x1080"
        assert cap_audit["passed"] is True, cap_audit
    except Exception as exc:
        # Only allow skip if headless Edge binary is genuinely unavailable in test env
        assert "Executable doesn't exist" in str(exc) or "msedge" in str(exc).lower()


def test_renderer_chapter_bar_6_chapters_short_outro_no_clip():
    from PIL import Image, ImageDraw
    from citeline.commentary.renderer import _compute_chapter_slots, _fit_chapter_label

    spans = [
        {"cid": 1, "label": "01 案情与反差", "start": 0.0, "end": 180.0},
        {"cid": 2, "label": "02 法规与套利", "start": 180.0, "end": 440.0},
        {"cid": 3, "label": "03 假耳标与时间差", "start": 440.0, "end": 660.0},
        {"cid": 4, "label": "04 平台哑巴与基层困境", "start": 660.0, "end": 860.0},
        {"cid": 5, "label": "05 工程防呆与制度补丁", "start": 860.0, "end": 1078.0},
        {"cid": 6, "label": "06 收尾总结与观察", "start": 1078.0, "end": 1108.0},
    ]
    slots = _compute_chapter_slots(spans, 1108.0, bar_w=1920, min_slot_w=140)
    assert len(slots) == 6
    assert slots[0][0] == 0 and slots[-1][1] == 1920
    # Short 30s outro chapter still gets >=140px floor
    assert (slots[-1][1] - slots[-1][0]) >= 140
    # Narrow bar edge-case: min_slot_w clamps to bar_w // n_chapters without overflow
    narrow = _compute_chapter_slots(spans, 1108.0, bar_w=600, min_slot_w=140)
    assert narrow[0][0] == 0 and narrow[-1][1] == 600
    assert all((ex - sx) >= 100 for sx, ex in narrow)

    img = Image.new("RGB", (1920, 68), (20, 22, 26))
    dr = ImageDraw.Draw(img)
    cache = {}
    for sp, (sx, ex) in zip(spans, slots):
        sw = ex - sx
        txt, fnt, tw, th = _fit_chapter_label(dr, sp["label"], sw, cache)
        assert tw <= sw - 12 or txt == "…"
        tx = max(sx + 6.0, min(ex - 6.0 - tw, sx + (sw - tw) / 2.0))
        assert tx >= sx and (tx + tw) <= ex


def test_cover_16x9_and_4x3_safe_box_no_sticker_collision():
    from citeline.commentary.cover import _compute_cover_text_layout

    l16 = _compute_cover_text_layout("假耳标穿透六道关", "拆解哈尔滨濒死病猪案", "16:9")
    duo_top_16 = 1080 - l16["duo_bottom"] - l16["duo_h"]
    assert l16["ty2"] <= l16["safe_bottom"] < duo_top_16
    assert l16["ty1"] < l16["ty2"]

    # Ultra-long headline auto-shrinks inside frame right margin
    l16_long = _compute_cover_text_layout("非常长的一行主标题测试防溢出", "非常长的一行副标题用来检验自动缩字号", "16:9")
    max_right = l16_long["fx"] + l16_long["fw"] - 40
    est_w2 = len("非常长的一行副标题用来检验自动缩字号") * l16_long["hl2_size"] + l16_long["stroke2"]
    assert l16_long["tx"] + est_w2 <= max_right + 40

    # 4:3 regression: preserves original positions and stays clear of duo sticker
    l43 = _compute_cover_text_layout("假耳标穿透六道关", "拆解哈尔滨濒死病猪案", "4:3")
    duo_top_43 = 1080 - l43["duo_bottom"] - l43["duo_h"]
    assert l43["ty1"] == 472 and l43["ty2"] == 602
    assert l43["ty2"] < duo_top_43
