"""Regression tests for yinxian12 Charter editorial depth, chart consistency, and watchwords."""

from __future__ import annotations

from pathlib import Path
import yaml

from citeline.produce.profiles import ShowProfile
from citeline.produce.script_eval import (
    _has_real_spoken_quote,
    evaluate_episode_script,
    format_eval_markdown,
)
from citeline.produce.scriptwriter import ChapterSpec, ScriptLine, VideoScript, load_tts_watchwords
from citeline.schema.models import (
    CitationSpan,
    FactClaim,
    InvestigationBrief,
    InvestigationDepth,
    VisualDataCardSpec,
)

REPO_ROOT = Path(__file__).resolve().parents[1]


def _make_claim(claim_id: str, statement: str) -> FactClaim:
    return FactClaim(
        claim_id=claim_id,
        statement=statement,
        depth_level=InvestigationDepth.L1_TIMELINE,
        citations=[
            CitationSpan(
                item_id="0123456789abcdef0123456789abcdef",
                char_start=0,
                char_end=len(statement),
                quote=statement,
            )
        ],
    )


def _make_line(
    line_id: int,
    chapter_id: str,
    display_text: str,
    *,
    spoken_text: str | None = None,
    claim_id: str | None = "C1",
    visual_card_id: str | None = None,
    tts_group: int | None = None,
) -> ScriptLine:
    return ScriptLine(
        line_id=line_id,
        chapter_id=chapter_id,
        claim_id=claim_id,
        display_text=display_text,
        spoken_text=spoken_text or display_text,
        visual_card_id=visual_card_id,
        tts_group=tts_group,
    )


def test_visual_card_date_consistency_catches_yinxian12_contradiction_and_allows_valid_dates() -> None:
    bad_card = VisualDataCardSpec(
        card_id="card_date_bad",
        card_type="bar_chart",
        title="消费品以旧换新补贴标准",
        subtitle="2026年12月29日政策发布",
        source_attribution="国家发改委 2025-12-29",
        series=[
            {"label": "汽车报废", "value": 20000, "unit": "元", "style": "highlight"},
            {"label": "家电补贴", "value": 2000, "unit": "元", "style": "muted"},
        ],
    )
    same_md_bad_card = VisualDataCardSpec(
        card_id="card_same_md_bad",
        card_type="bar_chart",
        title="年度补贴对比",
        subtitle="2025年12月29日发布",
        source_attribution="财政部 2026-12-29",
        series=[
            {"label": "项目甲", "value": 100, "unit": "亿元", "style": "highlight"},
            {"label": "项目乙", "value": 80, "unit": "亿元", "style": "muted"},
        ],
    )
    valid_same_year = VisualDataCardSpec(
        card_id="card_ok_same",
        card_type="bar_chart",
        title="年末利率对比",
        subtitle="2026年12月29日公布",
        source_attribution="中国人民银行 2026-12-29",
        series=[
            {"label": "2023年末", "value": 2.56, "unit": "%", "style": "muted"},
            {"label": "2026年12月", "value": 1.49, "unit": "%", "style": "highlight"},
        ],
    )
    valid_prior_year_stats = VisualDataCardSpec(
        card_id="card_ok_prior_stats",
        card_type="bar_chart",
        title="2025年全年工业增速",
        subtitle="2025年全年统计口径",
        source_attribution="国家统计局 2026-01-17",
        series=[
            {"label": "高技术制造", "value": 8.9, "unit": "%", "style": "highlight"},
            {"label": "规上工业", "value": 5.8, "unit": "%", "style": "muted"},
        ],
    )
    valid_range_card = VisualDataCardSpec(
        card_id="card_ok_range",
        card_type="line_chart",
        title="三年走势",
        subtitle="2023—2026年变化",
        source_attribution="国家统计局 2026-12-29",
        series=[
            {"label": "2023年", "value": 10, "unit": "%", "style": "muted"},
            {"label": "2026年", "value": 15, "unit": "%", "style": "highlight"},
        ],
    )

    brief = InvestigationBrief(
        topic_id="t1",
        title="消费品补贴政策调整",
        claims=[_make_claim("C1", "汽车报废更新最高补贴20000元，家电补贴上限2000元。")],
        visual_cards=[bad_card, same_md_bad_card, valid_same_year, valid_prior_year_stats, valid_range_card],
    )
    script = VideoScript(
        topic_id="ep_date",
        title="测试期",
        chapters=[ChapterSpec(chapter_id="ep_t1", label="补贴政策调整", title=brief.title)],
        lines=[
            _make_line(1, "ep_t1", "汽车报废更新最高补贴20000元", visual_card_id="card_date_bad"),
            _make_line(2, "ep_t1", "2026年12月利率降至1.49%", visual_card_id="card_ok_same"),
        ],
    )

    report = evaluate_episode_script(script, [brief])
    date_warns = [w for w in report.visual_card_warnings if "图卡日期口径冲突" in w]
    assert len(date_warns) == 2
    assert any("card_date_bad" in w for w in date_warns)
    assert any("card_same_md_bad" in w for w in date_warns)
    assert not any("card_ok_same" in w for w in date_warns)
    assert not any("card_ok_prior_stats" in w for w in date_warns)
    assert not any("card_ok_range" in w for w in date_warns)
    md = format_eval_markdown(report)
    assert "数据图卡一致性提醒" in md


def test_visual_card_highlight_alignment_warning_for_bar_and_table() -> None:
    bar_card = VisualDataCardSpec(
        card_id="card_bar_mismatch",
        card_type="bar_chart",
        title="两类补贴对比",
        subtitle="2026年12月29日",
        source_attribution="国家发改委 2026-12-29",
        series=[
            {"label": "汽车报废补贴", "value": 20000, "unit": "元", "style": "muted"},
            {"label": "家电以旧换新", "value": 2000, "unit": "元", "style": "highlight"},
        ],
    )
    table_card = VisualDataCardSpec(
        card_id="card_table_mismatch",
        card_type="comparison_table",
        title="两地处罚标准对照",
        subtitle="2026年12月",
        source_attribution="教育部 2026-12-28",
        series=[
            {"label": "甲省上限", "value": 50, "unit": "万元", "style": "muted"},
            {"label": "乙省上限", "value": 120, "unit": "万元", "style": "highlight"},
        ],
    )
    aligned_card = VisualDataCardSpec(
        card_id="card_bar_aligned",
        card_type="bar_chart",
        title="存款利率变化",
        subtitle="2026年12月",
        source_attribution="央行 2026-12-29",
        series=[
            {"label": "2023年末", "value": 2.56, "unit": "%", "style": "muted"},
            {"label": "2026年12月", "value": 1.49, "unit": "%", "style": "highlight"},
        ],
    )
    neutral_card = VisualDataCardSpec(
        card_id="card_bar_neutral",
        card_type="bar_chart",
        title="地区补贴",
        subtitle="2026年12月",
        source_attribution="财政部 2026-12-29",
        series=[
            {"label": "东部地区", "value": 30, "unit": "亿元", "style": "muted"},
            {"label": "西部地区", "value": 45, "unit": "亿元", "style": "highlight"},
        ],
    )

    brief = InvestigationBrief(
        topic_id="t1",
        title="补贴与利率对比",
        claims=[_make_claim("C1", "政策涉及多类补贴与处罚标准。")],
        visual_cards=[bar_card, table_card, aligned_card, neutral_card],
    )
    script = VideoScript(
        topic_id="ep_hl",
        title="测试期",
        chapters=[ChapterSpec(chapter_id="ep_t1", label="补贴对比", title=brief.title)],
        lines=[
            # Emphasizes 汽车报废补贴 (20000元), NOT the highlighted 家电以旧换新 (2000元)
            _make_line(
                1,
                "ep_t1",
                "报废更新汽车报废补贴最高可达2万元",
                spoken_text="报废更新汽车报废补贴最高可达两万元",
                visual_card_id="card_bar_mismatch",
            ),
            # Emphasizes 甲省上限 50万元, NOT highlighted 乙省上限 120万元
            _make_line(
                2,
                "ep_t1",
                "新规下甲省上限设定在50万元",
                visual_card_id="card_table_mismatch",
            ),
            # Properly mentions highlighted 2026年12月 / 1.49%
            _make_line(
                3,
                "ep_t1",
                "截至2026年12月，该指标已回落至1.49%",
                spoken_text="截至二零二六年十二月，该指标已回落至百分之一点四九",
                visual_card_id="card_bar_aligned",
            ),
            # General overview mentioning neither item -> should NOT warn
            _make_line(
                4,
                "ep_t1",
                "新方案对不同区域的资金分配作出了细化调整",
                visual_card_id="card_bar_neutral",
            ),
        ],
    )

    report = evaluate_episode_script(script, [brief])
    hl_warns = [w for w in report.visual_card_warnings if "图卡高亮焦点与首句错位" in w]
    assert len(hl_warns) == 2
    assert any("card_bar_mismatch" in w for w in hl_warns)
    assert any("card_table_mismatch" in w for w in hl_warns)
    assert not any("card_bar_aligned" in w for w in hl_warns)
    assert not any("card_bar_neutral" in w for w in hl_warns)


def test_real_spoken_quote_distinguishes_short_term_quotes_from_attributed_quotes() -> None:
    assert _has_real_spoken_quote("国家发改委推进“两新”政策，工会发出“一函两书”提醒。") is False
    assert _has_real_spoken_quote("有关部门实施“大规模设备更新”行动。") is False
    assert _has_real_spoken_quote("专家李明表示，“这笔补贴很难覆盖全部成本”。") is True
    assert _has_real_spoken_quote("报道当时还总结了三句话：“监管无盲区，值守不断档”") is True

    brief = InvestigationBrief(
        topic_id="t_term",
        title="推进两新政策与一函两书机制",
        claims=[_make_claim("C1", "发改委推进两新政策，工会推广一函两书制度。")],
    )
    script_term_only = VideoScript(
        topic_id="ep_term",
        title="术语引号测试",
        chapters=[ChapterSpec(chapter_id="ep_t1", label="两新政策推进", title=brief.title)],
        lines=[
            _make_line(1, "ep_t1", "国家发改委公布“两新”政策细则，明确支持范围。"),
            _make_line(2, "ep_t1", "同时工会系统推广“一函两书”机制，强化劳动保障。"),
        ],
    )
    strict_prof = ShowProfile(strict_editorial_eval=True, story_target_chars_min=120)
    rep_term = evaluate_episode_script(script_term_only, [brief], profile=strict_prof)
    assert rep_term.direct_quote_ratio == 0.0
    assert any("原话直引覆盖率" in iss for iss in rep_term.all_issues)

    script_real_quote = VideoScript(
        topic_id="ep_real_q",
        title="真实原话测试",
        chapters=[ChapterSpec(chapter_id="ep_t1", label="两新政策推进", title=brief.title)],
        lines=[
            _make_line(1, "ep_t1", "国家发改委公布“两新”政策细则，明确支持范围。"),
            _make_line(2, "ep_t1", "业内分析师直言，“中小门店垫资周期拉长是最大痛点”。"),
        ],
    )
    rep_real = evaluate_episode_script(script_real_quote, [brief], profile=strict_prof)
    assert rep_real.direct_quote_ratio == 1.0


def test_episode_warns_when_more_than_two_pure_one_sided_official_press_release_chapters() -> None:
    briefs = [
        InvestigationBrief(topic_id="t1", title="部门发布消费新规", claims=[_make_claim("C1", "国家发改委印发新规，消费同比增长6%。")]),
        InvestigationBrief(topic_id="t2", title="财政部下达资金", claims=[_make_claim("C2", "财政部印发通知，投资同比增长8%。")]),
        InvestigationBrief(topic_id="t3", title="商务部召开会议", claims=[_make_claim("C3", "商务部召开工作会议，外贸营收同比增长5%。")]),
    ]
    script_3_press = VideoScript(
        topic_id="ep_3press",
        title="三条纯通稿测试",
        chapters=[
            ChapterSpec(chapter_id="ep_t1", label="消费新规印发", title=briefs[0].title),
            ChapterSpec(chapter_id="ep_t2", label="财政资金下达", title=briefs[1].title),
            ChapterSpec(chapter_id="ep_t3", label="商务工作部署", title=briefs[2].title),
        ],
        lines=[
            _make_line(1, "ep_t1", "国家发改委印发通知，推动消费同比增长6%。", claim_id="C1"),
            _make_line(2, "ep_t2", "财政部印发通知，支持基础设施投资同比增长8%。", claim_id="C2"),
            _make_line(3, "ep_t3", "商务部召开工作会议，外贸营收同比增长5%。", claim_id="C3"),
        ],
    )
    rep_3 = evaluate_episode_script(script_3_press, briefs)
    assert len(rep_3.editorial_depth_warnings) == 1
    assert "超过宪法上限 2 条" in rep_3.editorial_depth_warnings[0]
    md = format_eval_markdown(rep_3)
    assert "编辑深度与反纯通稿提醒" in md

    # Adding counter-side tension to chapter 3 brings pure one-sided chapters down to 2 -> no warning
    script_2_press = VideoScript(
        topic_id="ep_2press",
        title="两条通稿加一条对照",
        chapters=script_3_press.chapters,
        lines=[
            _make_line(1, "ep_t1", "国家发改委印发通知，推动消费同比增长6%。", claim_id="C1"),
            _make_line(2, "ep_t2", "财政部印发通知，支持基础设施投资同比增长8%。", claim_id="C2"),
            _make_line(3, "ep_t3", "商务部公布外贸营收同比增长5%，但中小企业承压且订单增速回落。", claim_id="C3"),
        ],
    )
    rep_2 = evaluate_episode_script(script_2_press, briefs)
    assert rep_2.editorial_depth_warnings == []


def test_pronunciation_watchwords_updated_without_speculative_replacements() -> None:
    yaml_path = REPO_ROOT / "config" / "tts_pronunciation.yaml"
    data = yaml.safe_load(yaml_path.read_text(encoding="utf-8"))
    expected = ("湾沚", "司长", "惩戒", "任教", "指称")
    watchwords = data.get("watchwords") or []
    replacements = data.get("replacements") or {}

    for word in expected:
        assert word in watchwords, f"{word} must be in watchwords:"
        assert word not in replacements, f"{word} must NOT be in replacements:"

    loaded_watchwords = load_tts_watchwords(yaml_path)
    for word in expected:
        assert word in loaded_watchwords


def test_workflow_sop_embeds_charter_and_yinxian12_guardrails() -> None:
    skill_md = (REPO_ROOT / ".agents" / "skills" / "reference-video-production" / "SKILL.md").read_text(encoding="utf-8")
    craft_md = (
        REPO_ROOT / ".agents" / "skills" / "reference-video-production" / "references" / "broadcast_craft_and_storyboard.md"
    ).read_text(encoding="utf-8")
    review_md = (
        REPO_ROOT / ".agents" / "skills" / "reference-video-production" / "references" / "review_and_audit_protocols.md"
    ).read_text(encoding="utf-8")

    for doc in (skill_md, craft_md, review_md):
        assert "docs/yinxian_brief_charter.md" in doc
        assert "≤ 2" in doc
        assert "一函两书" in doc
        assert "visual_card_warnings" in doc
        assert "拍平" in doc
        assert "非师范生" in doc
        assert "都江堰" in doc
