"""Duration/volume gate sync tests: 《引线简报》 8-12 min and 《引线观察》 18-25 min targets.

These gates are non-blocking (warnings/notices); they must never alter blocking issues or scores.
"""

from __future__ import annotations

import pytest

from citeline.commentary.script_eval import (
    COMMENTARY_CHAR_RANGE,
    COMMENTARY_CHARS_PER_MIN,
    COMMENTARY_HARD_CHAR_RANGE,
    COMMENTARY_TARGET_MINUTES,
    COMMENTARY_TURN_RANGE,
    evaluate_commentary_script,
)
from citeline.produce.profiles import ShowProfile
from citeline.produce.script_eval import (
    BRIEF_SWEET_WPM,
    BRIEF_TARGET_MINUTES,
    brief_effective_story_max,
    brief_total_char_bounds,
    evaluate_episode_script,
    format_eval_markdown,
)
from citeline.produce.scriptwriter import ChapterSpec, ScriptLine, VideoScript
from citeline.schema.models import CitationSpan, FactClaim, InvestigationBrief, InvestigationDepth

_FILL = "甲乙丙丁戊己庚辛壬癸子丑寅卯辰巳午未申酉戌亥"


def _body(n: int, salt: int = 0) -> str:
    base = _FILL * (n // len(_FILL) + 2)
    off = salt % len(_FILL)
    return base[off : off + n]


def _brief_script_and_briefs(topic_count: int, chars_per_topic: int) -> tuple[VideoScript, list[InvestigationBrief]]:
    chapters = [
        ChapterSpec(chapter_id=f"ep_t{i}", label=f"第{i}条", title=f"第{i}条测试新闻")
        for i in range(1, topic_count + 1)
    ]
    briefs = []
    lines = []
    for i in range(1, topic_count + 1):
        txt = _body(chars_per_topic, i)
        stmt = f"第{i}条测试新闻核心事实说明。"
        briefs.append(
            InvestigationBrief(
                topic_id=f"t{i}",
                title=f"第{i}条测试新闻",
                claims=[
                    FactClaim(
                        claim_id=f"C{i}",
                        statement=stmt,
                        depth_level=InvestigationDepth.L1_TIMELINE,
                        citations=[
                            CitationSpan(
                                item_id="0123456789abcdef0123456789abcdef",
                                char_start=0,
                                char_end=len(stmt),
                                quote=stmt,
                            )
                        ],
                    )
                ],
            )
        )
        lines.append(
            ScriptLine(
                line_id=i,
                chapter_id=f"ep_t{i}",
                claim_id=f"C{i}",
                tts_group=i,
                shot_type="context_clean",
                display_text=txt,
                spoken_text=txt,
            )
        )
    return VideoScript(topic_id="dur_sync", title="体量测试", chapters=chapters, lines=lines), briefs


_STRICT = ShowProfile(strict_editorial_eval=True, story_target_chars_min=120)


def _brief_report(topic_count: int, chars_per_topic: int, profile=_STRICT):
    sc, briefs = _brief_script_and_briefs(topic_count, chars_per_topic)
    return evaluate_episode_script(sc, briefs, profile=profile)


# ---------------------------------------------------------------------------
# 《引线简报》 8-12 minutes
# ---------------------------------------------------------------------------


def test_brief_char_bounds_match_minutes_times_wpm() -> None:
    assert BRIEF_TARGET_MINUTES == (8.0, 12.0)
    assert BRIEF_SWEET_WPM == (255, 275)
    assert brief_total_char_bounds() == {
        "hard_min": 1920,  # 8 min x 240 WPM
        "soft_min": 2040,  # 8 min x 255 WPM
        "soft_max": 3300,  # 12 min x 275 WPM
        "hard_max": 3600,  # 12 min x 300 WPM
    }


def test_brief_effective_story_max_relaxes_smoothly_but_honours_custom_caps() -> None:
    assert brief_effective_story_max(450, 6) == 552
    assert brief_effective_story_max(450, 7) == 473
    assert brief_effective_story_max(450, 8) == 450
    assert brief_effective_story_max(450, 10) == 450
    # fewer than 6 topics never relaxes beyond the 6-topic budget
    assert brief_effective_story_max(450, 2) == 552
    # explicit custom caps are never overridden
    assert brief_effective_story_max(180, 6) == 180
    assert brief_effective_story_max(780, 6) == 780


@pytest.mark.parametrize(
    "topic_count,chars_per_topic",
    [(7, 400), (8, 330), (10, 260), (6, 500)],
)
def test_brief_in_range_has_no_duration_warnings(topic_count: int, chars_per_topic: int) -> None:
    rep = _brief_report(topic_count, chars_per_topic)
    assert rep.duration_warnings == []
    assert rep.duration_notices == []
    lo, hi = BRIEF_TARGET_MINUTES
    assert lo <= rep.estimated_duration_min <= hi
    assert rep.total_spoken_chars == topic_count * chars_per_topic


def test_brief_thick_six_topics_not_flagged_overlong_by_per_topic_cap() -> None:
    rep = _brief_report(6, 520)  # 520 > legacy 450 cap but <= relaxed 552 for 6 topics
    assert not any("字上限" in iss for iss in rep.all_issues)
    over = _brief_report(6, 600)
    assert any("超过 552 字上限" in iss for iss in over.all_issues)


def test_brief_topic_count_boundaries_warn() -> None:
    few = _brief_report(5, 480)  # 2400 chars is fine volume-wise, but only 5 topics
    assert any("仅 5 条" in w for w in few.duration_warnings)
    many = _brief_report(11, 250)  # 2750 chars, 11 topics
    assert any("达 11 条" in w for w in many.duration_warnings)
    edge_ok = _brief_report(10, 260)
    assert not any("条" in w and "达" in w for w in edge_ok.duration_warnings)


def test_brief_six_topics_must_be_thick() -> None:
    thin = _brief_report(6, 340)  # 2040 chars, avg body 340 < 380
    assert any("加厚版" in w for w in thin.duration_warnings)
    thick = _brief_report(6, 400)
    assert not any("加厚版" in w for w in thick.duration_warnings)


def test_brief_volume_hard_and_soft_boundaries() -> None:
    short = _brief_report(7, 250)  # 1750 < 1920
    assert any("体量偏短" in w for w in short.duration_warnings)
    near_low = _brief_report(7, 280)  # 1960: >= hard min, < sweet min 2040
    assert near_low.duration_warnings == []
    assert any("下沿" in n for n in near_low.duration_notices)
    near_high = _brief_report(8, 420)  # 3360 in (3300, 3600]
    assert near_high.duration_warnings == []
    assert any("上沿" in n for n in near_high.duration_notices)
    long_ = _brief_report(8, 460)  # 3680 > 3600
    assert any("体量超长" in w for w in long_.duration_warnings)
    assert long_.estimated_duration_min > BRIEF_TARGET_MINUTES[1]


def test_brief_duration_gate_is_non_blocking_and_strict_only() -> None:
    long_rep = _brief_report(8, 460)
    assert not any("体量" in b for b in long_rep.blocking_issues)
    assert any("体量超长" in iss for iss in long_rep.all_issues)
    md = format_eval_markdown(long_rep)
    assert "体量与时长提醒" in md

    sc_lax, briefs_lax = _brief_script_and_briefs(8, 460)
    lax = evaluate_episode_script(sc_lax, briefs_lax, profile=None)
    assert lax.duration_warnings == [] and lax.duration_notices == []
    assert lax.total_spoken_chars == 0


# ---------------------------------------------------------------------------
# 《引线观察》 18-25 minutes
# ---------------------------------------------------------------------------


_SENTS = (
    "这笔钱最后落在谁的口袋里。",
    "先把账摊开来算，一笔一笔对。",
    "结论很简单。",
    "公报里写得清楚，但执行层面的摩擦远比文件复杂，基层经办人手里的表格永远填不完。",
    "为什么会这样。",
)


def _para(n: int) -> str:
    out = ""
    i = 0
    while len(out) < n:
        out += _SENTS[i % len(_SENTS)]
        i += 1
    return out


def _commentary_script(turns: int, chars_per_turn: int, *, secondary: bool = False) -> str:
    parts = ["# 体量测试\n", "<!-- CHAPTER: 01 主深题 -->\n"]
    half = turns // 2
    for i in range(turns):
        if secondary and i == half:
            parts.append("<!-- CHAPTER: 02 关联副题：往期回旋镖 -->\n")
        spk = "小夏" if i % 2 == 0 else "沈清"
        parts.append(f"**{spk}**：{_para(chars_per_turn)}\n")
    return "\n".join(parts)


def _duration(script: str) -> dict:
    return evaluate_commentary_script(script)["duration_check"]


def test_commentary_constants_match_charter() -> None:
    assert COMMENTARY_TARGET_MINUTES == (18.0, 25.0)
    assert COMMENTARY_CHAR_RANGE == (7500, 10500)
    assert COMMENTARY_HARD_CHAR_RANGE == (6500, 12500)
    assert COMMENTARY_TURN_RANGE == (16, 24)
    assert COMMENTARY_CHARS_PER_MIN == pytest.approx(335.0, abs=1e-6)
    assert 7500 / COMMENTARY_CHARS_PER_MIN == pytest.approx(22.4, abs=0.1)
    assert 10500 / COMMENTARY_CHARS_PER_MIN == pytest.approx(31.3, abs=0.1)


def test_commentary_in_range_is_clean() -> None:
    d = _duration(_commentary_script(20, 430))
    assert d["warnings"] == [] and d["notices"] == []
    assert 7500 <= d["total_chars"] <= 10500
    assert 18.0 <= d["estimated_minutes"] <= 31.3
    assert d["turn_count"] == 20


def test_commentary_turn_count_boundaries() -> None:
    low_notice = _duration(_commentary_script(15, 540))
    assert low_notice["warnings"] == []
    assert any("略低于" in n for n in low_notice["notices"])
    low_warn = _duration(_commentary_script(12, 650))
    assert any("交锋偏少" in w for w in low_warn["warnings"])
    high_notice = _duration(_commentary_script(26, 330))
    assert not any("切换过碎" in w for w in high_notice["warnings"])
    assert any("略高于" in n for n in high_notice["notices"])
    high_warn = _duration(_commentary_script(28, 330))
    assert any("切换过碎" in w for w in high_warn["warnings"])


def test_commentary_char_boundaries_and_extension_zone() -> None:
    short = _duration(_commentary_script(16, 300))  # ~4,800 chars
    assert any("体量偏短" in w for w in short["warnings"])
    near_low = _duration(_commentary_script(16, 430))  # ~6,900 chars
    assert near_low["warnings"] == [] and any("常规下限" in n for n in near_low["notices"])

    ext_no_sec = _duration(_commentary_script(22, 520))  # ~11,400 chars
    assert ext_no_sec["warnings"] == []
    assert any("延展区" in n for n in ext_no_sec["notices"])
    assert any("未检测到关联副题" in n for n in ext_no_sec["notices"])
    assert ext_no_sec["has_secondary_topic"] is False

    ext_sec = _duration(_commentary_script(22, 520, secondary=True))
    assert ext_sec["has_secondary_topic"] is True
    assert ext_sec["secondary_topic_chapters"] == ["02 关联副题：往期回旋镖"]
    assert not any("未检测到关联副题" in n for n in ext_sec["notices"])

    too_long = _duration(_commentary_script(24, 600))  # ~14,400 chars
    assert any("体量超长" in w for w in too_long["warnings"])


def test_commentary_duration_gate_never_blocks_or_changes_scores() -> None:
    base = evaluate_commentary_script(_commentary_script(12, 650))
    assert any(i["dimension"] == "duration" and i["severity"] == "warning" for i in base["issues"])
    assert not any("交锋偏少" in m for m in base["blocking_issues"])
    assert all(
        i["severity"] in ("warning", "info") for i in base["issues"] if i["dimension"] == "duration"
    )
    assert set(base["dimensions"]) == {
        "speaker_balance",
        "rhythm_cv",
        "cross_chapter_repeat",
        "unbound_numbers",
        "ai_slop",
    }
    assert base["max_score"] == 100.0
