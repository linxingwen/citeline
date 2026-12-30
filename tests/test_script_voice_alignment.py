"""Regression tests for strict display_text vs spoken_text alignment gate (check 5c)."""

from __future__ import annotations

from citeline.produce.script_eval import evaluate_episode_script
from citeline.produce.scriptwriter import ChapterSpec, ScriptLine, VideoScript


def _build_script(display_text: str, spoken_text: str) -> VideoScript:
    return VideoScript(
        topic_id="ep_align_test",
        title="对齐测试",
        chapters=[
            ChapterSpec(
                chapter_id="ep_t1",
                label="测试",
                title="对齐测试章节",
                theme="test",
            )
        ],
        lines=[
            ScriptLine(
                line_id=1,
                chapter_id="ep_t1",
                display_text=display_text,
                spoken_text=spoken_text,
                shot_type="editorial_clipping",
            )
        ],
    )


def test_severe_divergence_triggers_blocking_issue() -> None:
    """Non-numeric Chinese core similarity < 0.78 must be promoted to blocking_issues."""
    script = _build_script(
        display_text="监管部门通报这家企业存在严重违规问题",
        spoken_text="行业协会发布季度调研显示出口订单有所回升",
    )
    report = evaluate_episode_script(script, briefs=[])
    assert any("字幕与口播严重不一致" in iss for iss in report.blocking_issues)
    assert any("字幕与口播严重不一致" in iss for iss in report.all_issues)
    assert not any("字幕与口播措辞偏差较大" in iss for iss in report.all_issues)


def test_mild_divergence_triggers_warning_only() -> None:
    """Similarity in [0.78, 0.88) must warn without blocking."""
    # Core lengths: 13 chars each, 11 matching -> 22/26 = 0.846
    script = _build_script(
        display_text="监管部门近日通报该平台存在问题",
        spoken_text="监管部门近期通报此平台存在问题",
    )
    report = evaluate_episode_script(script, briefs=[])
    assert not any("字幕与口播" in iss for iss in report.blocking_issues)
    assert any("字幕与口播措辞偏差较大" in iss for iss in report.all_issues)
    assert not any("字幕与口播严重不一致" in iss for iss in report.all_issues)


def test_normal_digit_percent_year_quote_conversion_passes() -> None:
    """Arabic/Chinese numbers, percentages, years, quotes, book-title marks, and 360->三六零 pass cleanly."""
    cases = [
        (
            "2026年居民消费价格同比上涨4.5%",
            "二零二六年居民消费价格同比上涨百分之四点五",
        ),
        (
            "2026年营收规模达1250万元",
            "二〇二六年营收规模达一千二百五十万元",
        ),
        (
            "《市场观察》引述称“360安全大脑已拦截”",
            "市场观察引述称三六零安全大脑已拦截",
        ),
        (
            "「年度报告」提到首批257家企业纳入试点",
            "年度报告提到首批两百五十七家企业纳入试点",
        ),
        (
            "该项补贴覆盖约360个社区、占比12.8%",
            "该项补贴覆盖约三六零个社区占比百分之十二点八",
        ),
    ]
    for disp, spk in cases:
        report = evaluate_episode_script(_build_script(disp, spk), briefs=[])
        assert not any(
            ("字幕与口播严重不一致" in iss or "字幕与口播措辞偏差较大" in iss)
            for iss in report.blocking_issues
        ), (
            f"Unexpected blocking issue for {disp!r} vs {spk!r}: {report.blocking_issues}"
        )
        assert not any(
            ("字幕与口播严重不一致" in iss or "字幕与口播措辞偏差较大" in iss)
            for iss in report.all_issues
        ), (
            f"Unexpected alignment warning for {disp!r} vs {spk!r}: {report.all_issues}"
        )
