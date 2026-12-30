"""Unit tests for src/citeline/commentary/script_eval.py and commentary_cmd script-eval integration."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
from unittest.mock import patch

from citeline.cli import commentary_cmd
from citeline.commentary.script_eval import (
    evaluate_commentary_episode,
    evaluate_commentary_script,
    main as script_eval_main,
    parse_commentary_script,
)
from citeline.config import CitelineConfig


_CLEAN_SCRIPT = """# 测试期次

<!-- CHAPTER: 01 开场与核心问题 -->
<!-- CARD: ch01_open focus=false -->

**小夏**：各位观众好，欢迎收看《引线观察》。今天我们要拆解一组反常识的数据：为什么政策出台后，执行成本反而落到了基层？

<!-- CARD: ch01_fact focus=false -->

**沈清**：先看原始公报。2025年3月公布的统计口径显示，全国试点覆盖15,970.54万人，其中小学上午上课时间一般不早于8:20，中学一般不早于8:00。[1] 数值摆在桌面上，账算得很明白。但落地不是填表。一旦配套预算没跟上，压力就会往下传导。

<!-- CHAPTER: 02 现实摩擦与结论 -->
<!-- CARD: ch02_ask focus=false -->

**小夏**：那问题到底卡在哪个环节？是地方财政没钱，还是考核指标没对齐？

**沈清**：两件事叠在一起。2025年全国企业周平均工时达到48.6小时，法定标准是44小时。[2] 这多出来的4.6小时，就是家庭最真实的缺口。看清了这个错位，答案就不复杂：把托管经费单列进年度预算，别再默认让老师免费顶班。

**小夏**：感谢收看本期《引线观察》，我们下期见。

---

## 参考文献

1. 测试公报
2. 测试统计
"""

_CLEAN_FACTS = {
    "facts": [
        {
            "id": "F1",
            "source": "测试公报",
            "numbers": ["2025", "3", "15970.54", "8", "20"],
            "exact_quotes": ["一般不早于8:20，中学一般不早于8:00"],
        },
        {
            "id": "F2",
            "source": "测试统计",
            "numbers": ["2025", "48.6", "44", "4.6"],
            "exact_quotes": [],
        },
    ],
    "allowed_spoken_numbers": [],
}


def test_parse_commentary_script_strips_refs_and_comments():
    parsed = parse_commentary_script(_CLEAN_SCRIPT)
    assert len(parsed["chapters"]) == 2
    assert len(parsed["turns"]) == 5
    assert parsed["turns"][0]["speaker"] == "小夏"
    assert parsed["turns"][1]["speaker"] == "沈清"
    assert "参考文献" not in parsed["clean_text"]
    assert "<!--" not in parsed["clean_text"]


def test_clean_dual_host_script_scores_100_and_passes():
    report = evaluate_commentary_script(_CLEAN_SCRIPT, verified_facts=_CLEAN_FACTS)
    assert report["ok"] is True
    assert report["passed"] is True
    assert report["total_score"] == 100.0
    assert report["blocking_issues"] == []
    assert report["stats"]["unbound_number_count"] == 0
    assert report["stats"]["ai_cliche_count"] == 0
    assert report["stats"]["cross_chapter_repeat_count"] == 0
    for dim in report["dimensions"].values():
        assert dim["score"] == 20.0
        assert dim["passed"] is True


def test_single_speaker_and_empty_script_fail_blocking():
    solo = "**沈清**：今天只由我一个人把所有观点从头讲到尾。没有搭档提问，也没有节奏切口。"
    rep_solo = evaluate_commentary_script(solo)
    assert rep_solo["passed"] is False
    assert rep_solo["dimensions"]["speaker_balance"]["passed"] is False
    assert any("单人发言" in msg for msg in rep_solo["blocking_issues"])

    rep_empty = evaluate_commentary_script("# 只有标题没有正文\n\n## 参考文献\n1. test")
    assert rep_empty["passed"] is False
    assert rep_empty["dimensions"]["speaker_balance"]["score"] == 0.0


def test_imbalanced_turns_and_long_monologue_detected():
    long_block = "这是一句用来测试超长独白的普通陈述句。" * 65  # > 1200 chars
    script = (
        "**小夏**：开场白。\n\n"
        f"**沈清**：{long_block}\n"
    )
    report = evaluate_commentary_script(script)
    bal = report["dimensions"]["speaker_balance"]
    assert bal["score"] < 10.0
    assert bal["passed"] is False
    assert len(bal["details"]["long_turns"]) == 1
    assert bal["details"]["long_turns"][0]["severity"] == "error"


def test_low_sentence_variance_triggers_rhythm_and_slop_warnings():
    uniform_sents = "".join(
        f"第{i}项统计数据清楚显示了当前政策执行过程中的客观变化。" for i in range(1, 11)
    )
    script = f"**小夏**：先看看具体的情况吧。\n\n**沈清**：{uniform_sents}"
    report = evaluate_commentary_script(script)
    assert report["dimensions"]["rhythm_cv"]["details"]["sentence_len_cv"] < 0.22
    assert report["dimensions"]["rhythm_cv"]["passed"] is False
    assert report["dimensions"]["ai_slop"]["details"]["hits"]["low_sentence_variance"] is not None


def test_cross_chapter_repeat_sentence_and_stat_cluster():
    repeated_sent = "财政没有单列公益托管预算，基层老师就成了最后的免费兜底者。"
    script = (
        "<!-- CHAPTER: 01 第一章 -->\n"
        f"**小夏**：我们看 48.6小时、62.9% 和 14.3% 这三组数。{repeated_sent}\n\n"
        "<!-- CHAPTER: 02 第二章 -->\n"
        f"**沈清**：再看 48.6小时、62.9% 和 14.3% 这三组数。{repeated_sent}\n"
    )
    report = evaluate_commentary_script(script)
    rep_dim = report["dimensions"]["cross_chapter_repeat"]
    assert rep_dim["score"] < 20.0
    assert len(rep_dim["details"]["repeated_sentences"]) == 1
    assert len(rep_dim["details"]["repeated_stat_clusters"]) == 1


def test_unbound_numbers_and_missing_facts_handling():
    script = (
        "**小夏**：昨天报道说某地补贴达到 9999元，比例是 73.5%，覆盖 128家机构。\n\n"
        "**沈清**：这些数都没进核验表，但 2025年的数据已经核验过了。"
    )
    facts = {"facts": [{"id": "F1", "numbers": ["2025"]}], "allowed_spoken_numbers": []}
    report = evaluate_commentary_script(script, verified_facts=facts)
    ub = report["dimensions"]["unbound_numbers"]
    assert ub["passed"] is False
    assert ub["details"]["unbound_count"] == 3
    assert report["passed"] is False  # >= 3 unbound numbers -> blocking error

    rep_no_facts = evaluate_commentary_script(script, verified_facts=None)
    assert rep_no_facts["dimensions"]["unbound_numbers"]["skipped"] is True
    assert rep_no_facts["dimensions"]["unbound_numbers"]["passed"] is True


def test_ai_slop_cliches_reuse_produce_linter():
    script = (
        "**小夏**：各位观众好，今天我们来看看这个议题。\n\n"
        "**沈清**：值得注意的是，不可否认，这个问题说到底还是预算缺口。"
        "总而言之，归根结底，它标志着行业迈入新阶段。"
    )
    report = evaluate_commentary_script(script)
    slop = report["dimensions"]["ai_slop"]
    assert slop["passed"] is False
    assert slop["details"]["ai_cliche_count"] >= 4
    assert slop["details"]["ai_cliche_per_1k"] > 0
    assert slop["score"] < 15.0


def test_standalone_cli_and_commentary_cmd_dispatch(tmp_path: Path, capsys):
    ep_dir = tmp_path / "ep_test"
    ep_dir.mkdir()
    script_p = ep_dir / "script_final_deai.md"
    facts_p = ep_dir / "verified_facts.json"
    out_p = ep_dir / "script_eval.json"
    script_p.write_text(_CLEAN_SCRIPT, encoding="utf-8")
    facts_p.write_text(json.dumps(_CLEAN_FACTS, ensure_ascii=False), encoding="utf-8")

    # Standalone CLI pass
    rc = script_eval_main(["--episode-dir", str(ep_dir), "--out", str(out_p)])
    assert rc == 0
    assert out_p.is_file()
    saved = json.loads(out_p.read_text(encoding="utf-8"))
    assert saved["passed"] is True
    assert saved["total_score"] == 100.0

    # Standalone CLI missing dir -> rc 2
    rc_missing = script_eval_main(["--episode-dir", str(tmp_path / "nonexistent")])
    assert rc_missing == 2

    # commentary_cmd dispatch: script-eval
    ns_eval = argparse.Namespace(
        command="commentary",
        commentary_action="script-eval",
        episode_dir=ep_dir,
        script=None,
        facts=None,
        out=tmp_path / "cmd_eval.json",
        report=None,
    )
    rc_cmd = commentary_cmd.dispatch(ns_eval, CitelineConfig(), tmp_path / ".env")
    assert rc_cmd == 0
    assert (tmp_path / "cmd_eval.json").is_file()

    # commentary_cmd dispatch: audio pre-gate attaches summary without breaking existing return
    ns_audio = argparse.Namespace(
        command="commentary",
        commentary_action="audio",
        script=script_p,
        out_dir=ep_dir / "audio",
        profile=None,
        pron_dict=None,
        omnivoice_python=None,
        omnivoice_tts=None,
        topic="测试",
        no_whisper=True,
        align_backend=None,
        external_audio=None,
        skip_approval_check=True,
        no_asr_audit=True,
    )
    with patch("citeline.commentary.audio.produce_commentary_audio", return_value={"ok": True, "duration_sec": 12.3}):
        rc_audio = commentary_cmd.dispatch(ns_audio, CitelineConfig(), tmp_path / ".env")
    assert rc_audio == 0
    captured = capsys.readouterr()
    # Last JSON payload printed to stdout contains script_eval summary
    assert "script_eval" in captured.out
    assert '"total_score": 100.0' in captured.out


def test_audio_strict_script_eval_blocks_failing_script(tmp_path: Path, capsys):
    bad_script = tmp_path / "script_final.md"
    bad_script.write_text("**沈清**：单人发言测试。", encoding="utf-8")
    ns_audio = argparse.Namespace(
        command="commentary",
        commentary_action="audio",
        script=bad_script,
        out_dir=tmp_path / "audio",
        profile=None,
        pron_dict=None,
        omnivoice_python=None,
        omnivoice_tts=None,
        topic="测试",
        no_whisper=True,
        align_backend=None,
        external_audio=None,
        skip_approval_check=True,
        no_asr_audit=True,
        strict_script_eval=True,
    )
    with patch("citeline.commentary.audio.produce_commentary_audio") as mock_prod:
        rc = commentary_cmd.dispatch(ns_audio, CitelineConfig(), tmp_path / ".env")
    assert rc == 4
    mock_prod.assert_not_called()
    err_json = json.loads(capsys.readouterr().out)
    assert err_json["ok"] is False
    assert err_json["script_eval"]["passed"] is False


def test_evaluate_commentary_episode_raises_when_missing_args():
    try:
        evaluate_commentary_episode()
        assert False, "Expected ValueError"
    except ValueError:
        pass
