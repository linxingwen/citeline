"""Regression tests for Mode 2 Layer-4 guards and 《引线简报》->《引线观察》 cross-pollination fixes."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from unittest.mock import patch

import numpy as np
import soundfile as sf

from citeline.commentary.audio import _compute_item_cache_key, _synth_speaker_batch
from citeline.commentary.cover import _compute_cover_text_layout
from citeline.commentary.subtitles import split_semantic_clauses
from citeline.produce.evidence_shot import _is_flattened_table_wall
from citeline.produce.script_eval import evaluate_episode_script
from citeline.produce.scriptwriter import ChapterSpec, ScriptLine, VideoScript


def test_commentary_cache_key_and_cmd_passthrough_xvec_and_top_p(tmp_path: Path) -> None:
    ref_wav = tmp_path / "shenqing_serena_ref.wav"
    blend_wav = tmp_path / "xiaoxia_p1_ref.wav"
    sf.write(str(ref_wav), np.zeros(2400, dtype=np.float32), 24000, subtype="PCM_16")
    sf.write(str(blend_wav), np.zeros(2400, dtype=np.float32), 24000, subtype="PCM_16")

    it = {"id": "c1", "display": "测试句子。", "pron": "测试句子。"}
    base_cfg = {
        "tts_engine": "qwen3_tts",
        "ref_wav": str(ref_wav),
        "ref_text": "参考文本甲。",
        "blend_ref_wav": str(blend_wav),
        "blend_ref_text": "参考文本乙。",
        "blend_weight": 0.30,
        "temperature": 0.85,
        "subtalker_temperature": 0.85,
        "speed": 1.08,
        "pause_ms": 200,
    }
    xvec_cfg = {**base_cfg, "x_vector_only": True, "top_p": 0.98}

    k_base = _compute_item_cache_key(it, base_cfg)
    k_xvec = _compute_item_cache_key(it, xvec_cfg)
    assert k_base != k_xvec

    captured_cmds: list[list[str]] = []

    def fake_run(cmd, stdout=None, stderr=None, check=False):
        captured_cmds.append(list(cmd))
        out_wav = Path(cmd[cmd.index("--out") + 1])
        out_tl = Path(cmd[cmd.index("--timeline") + 1])
        sf.write(str(out_wav), np.zeros(12000, dtype=np.float32), 24000, subtype="PCM_16")
        out_tl.write_text(
            json.dumps({"sentences": [{"text": "测试句子。", "spoken": "测试句子。", "a": 0.0, "b": 0.5}]}),
            encoding="utf-8",
        )
        return subprocess.CompletedProcess(cmd, 0)

    audio_dir = tmp_path / "audio"
    audio_dir.mkdir(parents=True, exist_ok=True)
    with patch("citeline.commentary.audio.subprocess.run", side_effect=fake_run):
        _synth_speaker_batch(
            "right",
            [it],
            host_cfg=xvec_cfg,
            audio_dir=audio_dir,
            cache_dir=tmp_path / "cache",
            omnivoice_python="",
            omnivoice_tts="",
            allow_retry=False,
            max_retries=0,
        )

    assert len(captured_cmds) == 1
    cmd = captured_cmds[0]
    assert "--x-vector-only" in cmd
    assert "--top-p" in cmd and cmd[cmd.index("--top-p") + 1] == "0.98"
    assert "--blend-ref-wav" in cmd


def test_commentary_cover_stickers_clear_bilibili_duration_badge() -> None:
    l16 = _compute_cover_text_layout("假耳标穿透六道关", "拆解哈尔滨濒死病猪案", "16:9")
    assert l16["duo_bottom"] >= 130
    assert l16["host_bottom"] >= 130
    assert l16["cohost_bottom"] >= 130
    assert l16["ty2"] <= l16["safe_bottom"] < (1080 - l16["duo_bottom"] - l16["duo_h"])

    l43 = _compute_cover_text_layout("假耳标穿透六道关", "拆解哈尔滨濒死病猪案", "4:3")
    assert l43["duo_bottom"] >= 130
    assert l43["host_bottom"] >= 130
    assert l43["cohost_bottom"] >= 130
    assert l43["ty1"] == 472 and l43["ty2"] == 602
    assert l43["ty2"] < (1080 - l43["duo_bottom"] - l43["duo_h"])


def test_commentary_subtitles_prefer_safe_semantic_boundary_over_dunhao() -> None:
    sent = "相关部门统筹推进教育、医疗、养老以及住房补贴等政策并且要求各地限期落地落实"
    parts = split_semantic_clauses(sent, max_len=24)
    assert len(parts) == 2
    assert parts[1].startswith(("以及", "并且"))
    assert not parts[0].endswith("、")


def test_is_flattened_table_wall_catches_5_token_bare_stat_row_and_blocks_in_eval() -> None:
    bare_row = "体育用品及相关产品销售、出租与贸易代理 6122 14.6 3660 20.9"
    assert _is_flattened_table_wall(bare_row) is True

    normal_prose = "2025年全国体育产业总规模达41891亿元，增加值17509亿元，占GDP比重为1.25%，比上年提高0.06个百分点。"
    assert _is_flattened_table_wall(normal_prose) is False

    script = VideoScript(
        topic_id="t_bare_row",
        title="裸表行拦截测试",
        chapters=[ChapterSpec(chapter_id="c1", label="体育产业核算", title="2025年体育产业核算数据")],
        lines=[
            ScriptLine(
                line_id=1,
                chapter_id="c1",
                display_text="服务业内部体育用品销售出租与贸易代理达3660亿元，占20.9%。",
                spoken_text="服务业内部体育用品销售出租与贸易代理达三千六百六十亿元，占百分之二十点九。",
                source_name="国家统计局",
                shot_type="editorial_clipping",
                highlight_quote=bare_row,
                tts_group=0,
            )
        ],
    )
    report = evaluate_episode_script(script, briefs=[])
    assert any("红线卡绑定无表头裸统计表行" in b for b in report.blocking_issues), report.blocking_issues


def test_produce_cli_defines_force_cover_flag() -> None:
    from citeline import cli as citeline_cli
    from citeline.cli import produce_cmd

    captured = []

    def fake_dispatch(args, _cfg, _env_file):
        captured.append(args)
        return 0

    with patch.object(produce_cmd, "dispatch", side_effect=fake_dispatch):
        rc = citeline_cli.main(
            ["produce", "--brief", "dummy.json", "--cover", "--force-cover"]
        )
    assert rc == 0
    assert len(captured) == 1
    assert captured[0].cover is True
    assert captured[0].force_cover is True
