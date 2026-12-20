from __future__ import annotations

import json
from pathlib import Path

from citeline.commentary.audio import load_merged_pronunciation_dict, load_pronunciation_dict
from citeline.commentary.handoff import (
    DEFAULT_COMMENTARY_TEMPLATE_DIR,
    ensure_commentary_decisions_file,
    init_commentary_engine_retro,
    write_commentary_script_handoff,
    write_commentary_video_handoff,
)


def test_commentary_templates_exist() -> None:
    for name in ("decisions.md", "01_script_review.md", "02_video_review.md", "03_engine_retro.md"):
        assert (DEFAULT_COMMENTARY_TEMPLATE_DIR / name).is_file()


def test_merged_pronunciation_dict_global_plus_episode_override(tmp_path: Path) -> None:
    global_yaml = tmp_path / "global.yaml"
    global_yaml.write_text(
        "replacements:\n  胴体: 洞体\n  罚没: 罚莫\nwatchwords:\n  - 胴体\n",
        encoding="utf-8",
    )
    ep_json = tmp_path / "pron_dict.json"
    ep_json.write_text(
        json.dumps({"罚没": "罚没自定义", "4S店": "四S店"}, ensure_ascii=False),
        encoding="utf-8",
    )

    loaded_global = load_pronunciation_dict(global_yaml)
    assert loaded_global == {"胴体": "洞体", "罚没": "罚莫"}

    merged = load_merged_pronunciation_dict(ep_json, global_pron_path=global_yaml)
    assert merged["胴体"] == "洞体"          # kept from global
    assert merged["罚没"] == "罚没自定义"     # episode overrides global
    assert merged["4S店"] == "四S店"          # episode appends new term

    # None / missing episode dict still returns global replacements
    assert load_merged_pronunciation_dict(None, global_pron_path=global_yaml) == loaded_global


def test_commentary_script_handoff_header_budget_and_round_tracking(tmp_path: Path) -> None:
    ep_dir = tmp_path / "ep_comm"
    ep_dir.mkdir(parents=True)
    hdir = tmp_path / "handoff_out"
    (ep_dir / "script_final_deai.md").write_text(
        "**小夏**：大家好，这里涉及罚没金额。\n\n**大维**：我们来看真实账本。\n",
        encoding="utf-8",
    )
    (ep_dir / "verified_facts.json").write_text(
        json.dumps(
            {
                "facts": [
                    {
                        "id": "F01",
                        "source": "财政部公告",
                        "url": "https://example.com/mof",
                        "exact_quotes": ["征管环节后移至零售端。"],
                    }
                ]
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    p1, r1 = write_commentary_script_handoff(
        episode_dir=ep_dir,
        handoff_dir=hdir,
        episode_id="ep_comm",
        date_str="2026-12-20",
    )
    assert r1 == 1
    txt1 = p1.read_text(encoding="utf-8")
    header = txt1.split("\n---\n", 1)[0]
    assert len(header) <= 600
    assert "大维85%/小夏15%" in header
    assert "罚没" in txt1
    assert "F01" in txt1
    assert "财政部公告" in txt1

    # Re-run unchanged -> round stays 1
    _, r1_again = write_commentary_script_handoff(episode_dir=ep_dir, handoff_dir=hdir, episode_id="ep_comm")
    assert r1_again == 1

    # Lock decision + mutate script -> round increments to 2 and echoes lock
    dec = ensure_commentary_decisions_file(hdir, "ep_comm")
    dec.write_text(
        dec.read_text(encoding="utf-8")
        + "| D-01 | 稿件 | 保留财政部原口径 | 一手公告限定 | 收到新版答问 |\n",
        encoding="utf-8",
    )
    (ep_dir / "script_final_deai.md").write_text(
        "**小夏**：大家好，这里涉及罚没金额。\n\n**大维**：我们来看修订后的真实账本。\n",
        encoding="utf-8",
    )
    p2, r2 = write_commentary_script_handoff(episode_dir=ep_dir, handoff_dir=hdir, episode_id="ep_comm")
    assert r2 == 2
    txt2 = p2.read_text(encoding="utf-8")
    assert "D-01" in txt2
    assert "保留财政部原口径" in txt2
    assert "[修改行 #2]" in txt2


def test_commentary_video_handoff_dual_speaker_and_missing_audio_audit(tmp_path: Path) -> None:
    ep_dir = tmp_path / "ep_vid"
    (ep_dir / "audio").mkdir(parents=True)
    hdir = tmp_path / "handoff_vid"
    (ep_dir / "ep_vid.mp4").write_bytes(b"mp4")
    (ep_dir / "cover_16x9.png").write_bytes(b"png")
    (ep_dir / "cover_4x3.png").write_bytes(b"png")
    (ep_dir / "visual_gate_report.json").write_text(
        json.dumps({"total_cards": 12, "passed_count": 12, "fail_count": 0, "min_contrast": 15.2}),
        encoding="utf-8",
    )
    (ep_dir / "audio" / "vo_manifest.json").write_text(
        json.dumps(
            {
                "duration_sec": 185.5,
                "loudness_audit": {"integrated_lufs": -16.1},
                "audio_qa_report": {"total_chunks": 2, "anomaly_count": 0, "anomalies": []},
                "sentences": [
                    {
                        "id": "S001_1",
                        "tts_group": "S001",
                        "speaker": "xiaoxia",
                        "speaker_cn": "小夏",
                        "text": "这里涉及到罚没金额。",
                        "a": 12.2,
                        "b": 15.0,
                    },
                    {
                        "id": "S002_1",
                        "tts_group": "S002",
                        "speaker": "dawei",
                        "speaker_cn": "大维",
                        "text": "账面差额怎么算。",
                        "a": 85.4,
                        "b": 88.2,
                    },
                ],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    # 1. Missing audio_audit.json degrades gracefully
    assert not (ep_dir / "audio" / "audio_audit.json").exists()
    out1 = write_commentary_video_handoff(episode_dir=ep_dir, handoff_dir=hdir, episode_id="ep_vid")
    txt1 = out1.read_text(encoding="utf-8")
    assert "-16.1 LUFS" in txt1
    assert "12/12 卡通过" in txt1
    assert "ep_vid.mp4" in txt1
    assert "cover_16x9.png / cover_4x3.png" in txt1
    assert "| `00:12` | 小夏 |" in txt1
    assert "| `01:25` | 大维 |" in txt1

    # 2. Present audio_audit.json merges RMS dropout with speaker and MM:SS
    (ep_dir / "audio" / "audio_audit.json").write_text(
        json.dumps(
            {
                "flagged_count": 1,
                "items": [
                    {
                        "key": "S002",
                        "speaker": "dawei",
                        "speaker_cn": "大维",
                        "text": "账面差额怎么算。",
                        "cps": 4.1,
                        "dropout": {"flagged": True, "reason": "mid_word_gap_0.25s"},
                        "a": 85.4,
                        "b": 88.2,
                    }
                ],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    out2 = write_commentary_video_handoff(episode_dir=ep_dir, handoff_dir=hdir, episode_id="ep_vid")
    txt2 = out2.read_text(encoding="utf-8")
    assert "RMS 断拍" in txt2
    assert "mid_word_gap_0.25s" in txt2
    assert "`01:25` | 大维" in txt2


def test_commentary_retro_and_decisions_never_overwrite(tmp_path: Path) -> None:
    hdir = tmp_path / "handoff"
    dec = ensure_commentary_decisions_file(hdir, "ep_comm")
    dec_mark = "| D-02 | 音频 | 锁定双人配音 | 已听过 | 仅误读 |\n"
    dec.write_text(dec.read_text(encoding="utf-8") + dec_mark, encoding="utf-8")
    assert dec_mark in ensure_commentary_decisions_file(hdir, "ep_comm").read_text(encoding="utf-8")

    retro = init_commentary_engine_retro(handoff_dir=hdir, episode_id="ep_comm")
    retro_mark = "\n- 手工复盘结论：观察线优先补声明式图卡。\n"
    retro.write_text(retro.read_text(encoding="utf-8") + retro_mark, encoding="utf-8")
    assert retro_mark in init_commentary_engine_retro(handoff_dir=hdir, episode_id="ep_comm").read_text(encoding="utf-8")


def test_cli_commentary_handoff_subcommand(tmp_path: Path, capsys) -> None:
    import citeline.cli as cli_mod

    ep_dir = tmp_path / "ep_cli_c"
    ep_dir.mkdir()
    hdir = tmp_path / "out_handoff"
    (ep_dir / "script_final.md").write_text("**大维**：测试观察文稿。\n", encoding="utf-8")

    rc1 = cli_mod.main([
        "commentary", "handoff",
        "--episode-dir", str(ep_dir),
        "--handoff-dir", str(hdir),
        "--handoff-stage", "script",
    ])
    assert rc1 == 0
    payload1 = json.loads(capsys.readouterr().out)
    assert payload1["ok"] is True
    assert (hdir / "01_script_review.md").is_file()
    assert not (ep_dir / "handoff").exists()  # explicit --handoff-dir does not mutate source episode

    rc2 = cli_mod.main([
        "commentary", "handoff",
        "--episode-dir", str(ep_dir),
        "--handoff-dir", str(hdir),
        "--handoff-stage", "video",
    ])
    assert rc2 == 0
    payload2 = json.loads(capsys.readouterr().out)
    assert payload2["ok"] is True
    assert (hdir / "02_video_review.md").is_file()
    assert (hdir / "03_engine_retro.md").is_file()
