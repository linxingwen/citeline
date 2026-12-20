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


def test_commentary_audio_writes_audio_audit_and_loudness(tmp_path: Path, monkeypatch) -> None:
    import numpy as np
    import citeline.commentary.audio as ca_mod
    import citeline.produce.audio_sfx as sfx_mod

    script_md = tmp_path / "script_final.md"
    script_md.write_text(
        "**小夏**：欢迎收看本期没有逗号的测试台词。\n",
        encoding="utf-8",
    )
    out_dir = tmp_path / "audio"

    def _fake_synth_batch(speaker, speaker_items, **kwargs):
        sr = 24000
        t = np.linspace(0, 0.8, int(sr * 0.8), endpoint=False, dtype=np.float32)
        tone = 0.25 * np.sin(2.0 * np.pi * 220.0 * t).astype(np.float32)
        gap = np.zeros(int(sr * 0.30), dtype=np.float32)
        wave = np.concatenate([tone, gap, tone])
        wav_map = {it["id"]: {"sr": sr, "wave": wave} for it in speaker_items}
        return wav_map, []

    monkeypatch.setattr(ca_mod, "_synth_speaker_batch", _fake_synth_batch)
    monkeypatch.setattr(
        sfx_mod,
        "measure_ebur128_loudness",
        lambda *a, **kw: {"integrated_lufs": -16.2, "lra_lu": 2.4, "true_peak_dbfs": -1.3, "target_lufs": -16.0, "within_1lu": True},
    )

    res = ca_mod.produce_commentary_audio(
        script_md=script_md,
        out_dir=out_dir,
        omnivoice_python="fake_py",
        omnivoice_tts="fake_tts.py",
        run_whisper=False,
        preview_sec=0.0,
        skip_approval_check=True,
    )
    assert res["ok"] is True
    audit_path = out_dir / "audio_audit.json"
    assert audit_path.is_file()
    audit_data = json.loads(audit_path.read_text(encoding="utf-8"))
    assert "flagged_count" in audit_data and isinstance(audit_data["items"], list)
    assert audit_data["flagged_count"] >= 1
    assert audit_data["items"][0]["dropout"]["flagged"] is True

    manifest = json.loads((out_dir / "vo_manifest.json").read_text(encoding="utf-8"))
    assert manifest["loudness_audit"]["integrated_lufs"] == -16.2


def test_commentary_renderer_writes_render_audit_json(tmp_path: Path, monkeypatch) -> None:
    import subprocess
    from PIL import Image
    import citeline.commentary.renderer as cr_mod
    import citeline.produce.audio_sfx as sfx_mod

    ep_dir = tmp_path / "ep_r"
    (ep_dir / "audio").mkdir(parents=True)
    (ep_dir / "cards").mkdir(parents=True)
    Image.new("RGB", (1260, 708), (30, 35, 50)).save(ep_dir / "cards" / "c1.png")

    (ep_dir / "storyboard.json").write_text(
        json.dumps(
            {
                "show_name": "引线观察",
                "chapters": [{"id": 1, "label": "01 开场", "turns": [1]}],
                "shots": [{"from_s": 1, "to_s": 1, "asset": "cards/c1.png", "focus": False}],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    (ep_dir / "audio" / "vo_manifest.json").write_text(
        json.dumps(
            {
                "duration_sec": 0.2,
                "sentences": [
                    {"id": "S001_1", "tts_group": "S001", "turn_idx": 1, "speaker": "dawei", "speaker_cn": "大维", "text": "测试。", "a": 0.0, "b": 0.2}
                ],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    (ep_dir / "audio" / "vo_full.wav").write_bytes(b"RIFFfake")

    class _FakeStdin:
        def write(self, data):
            return len(data)
        def close(self):
            pass

    class _FakeProc:
        def __init__(self, *args, **kwargs):
            self.stdin = _FakeStdin()
        def wait(self):
            return 0

    monkeypatch.setattr(subprocess, "Popen", _FakeProc)
    monkeypatch.setattr(
        sfx_mod,
        "measure_ebur128_loudness",
        lambda *a, **kw: {"integrated_lufs": -15.9, "lra_lu": 2.1, "true_peak_dbfs": -1.4, "target_lufs": -16.0, "within_1lu": True},
    )

    out_mp4 = ep_dir / "out.mp4"
    cr_mod.render_commentary_episode(
        episode_dir=ep_dir,
        out_video=out_mp4,
        duration_sec=0.1,
        skip_approval_check=True,
    )
    ra_path = ep_dir / "render_audit.json"
    assert ra_path.is_file()
    ra = json.loads(ra_path.read_text(encoding="utf-8"))
    assert ra["video"] == str(out_mp4)
    assert ra["loudness_audit"]["integrated_lufs"] == -15.9


def test_commentary_handoff_strips_refs_detects_cliches_and_denoises_b_column(tmp_path: Path) -> None:
    root = tmp_path / "commentary"
    ep_prev = root / "ep_prev"
    ep_curr = root / "ep_curr"
    (ep_curr / "audio").mkdir(parents=True)
    ep_prev.mkdir(parents=True)

    cliche_phrase = "这就是最典型的结构漏洞"
    (ep_prev / "script_final_deai.md").write_text(
        f"**大维**：各位观众好，欢迎收看《引线观察》。{cliche_phrase}，而且反复出现。本期《引线观察》就到这里，我们下期见。\n",
        encoding="utf-8",
    )
    (ep_curr / "script_final_deai.md").write_text(
        f"**小夏**：各位观众好，欢迎收看《引线观察》。这里涉及胴体检测。\n\n"
        f"**大维**：{cliche_phrase}，{cliche_phrase}。本期《引线观察》就到这里，我们下期见。\n\n"
        "## 参考文献\n"
        "1. [来源](https://www.example.gov.cn/article/20261220.html)\n",
        encoding="utf-8",
    )
    hdir = ep_curr / "handoff"
    hdir.mkdir(parents=True)
    # Write checkbox-list style decisions.md (non-table format)
    (hdir / "decisions.md").write_text(
        "# 锁定决策\n\n- [x] **口径锁定**：917.4 吨仅为总发货量。\n- [x] **案情边界**：5 名留置人员不猜测职务。\n",
        encoding="utf-8",
    )
    p1, _ = write_commentary_script_handoff(
        episode_dir=ep_curr,
        handoff_dir=hdir,
        episode_id="ep_curr",
        date_str="2026-12-20",
    )
    t1 = p1.read_text(encoding="utf-8")
    header = t1.split("\n---\n", 1)[0]
    assert len(header) <= 600
    # Checkbox-list decisions.md must be parsed and echoed
    assert "917.4 吨仅为总发货量" in t1
    assert "5 名留置人员不猜测职务" in t1
    # References URL ASCII words must NOT pollute watch table
    watch_section = t1.split("## 高危读音扫描表", 1)[1].split("## 跨期高频套语提醒", 1)[0]
    assert "https" not in watch_section
    assert "www" not in watch_section
    assert "胴体" in watch_section
    # Cross-episode cliche alert section present and capped at Top 10
    cliche_section = t1.split("## 跨期高频套语提醒", 1)[1].split("## 一手证据摘要", 1)[0]
    assert "ep_prev" in cliche_section
    cliche_rows = [ln for ln in cliche_section.splitlines() if ln.startswith("| `")]
    assert 1 <= len(cliche_rows) <= 10

    # Video handoff B-column: filter <0.55s comma_slot_outlier noise, keep >=0.55s break + prosody_splits + watchword
    (ep_curr / "audio" / "vo_manifest.json").write_text(
        json.dumps(
            {
                "duration_sec": 30.0,
                "sentences": [
                    {"id": "S001_1", "tts_group": "S001", "turn_idx": 1, "speaker": "dawei", "speaker_cn": "大维", "text": "这里是猪胴体总发货量。", "a": 1.0, "b": 4.0}
                ],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    noisy_items = [
        {
            "key": f"S{i:03d}",
            "speaker": "dawei",
            "speaker_cn": "大维",
            "text": f"正常逗号停顿测试第{i}句",
            "cps": 5.2,
            "dropout": {"flagged": True, "reason": "comma_slot_outlier(max=0.31s,excess=0.12s)", "max_dead_air_sec": 0.31},
            "a": float(i),
            "b": float(i + 2),
        }
        for i in range(1, 28)
    ]
    noisy_items.append(
        {
            "key": "S127",
            "speaker": "dawei",
            "speaker_cn": "大维",
            "text": "这里有真实长断拍",
            "cps": 4.5,
            "dropout": {"flagged": True, "reason": "max_dead_air=0.95s>=0.55s", "max_dead_air_sec": 0.95},
            "a": 20.0,
            "b": 25.0,
        }
    )
    (ep_curr / "audio" / "audio_audit.json").write_text(
        json.dumps(
            {
                "flagged_count": len(noisy_items),
                "items": noisy_items,
                "prosody_splits": [
                    {"tts_group": "S010", "speaker": "dawei", "speaker_cn": "大维", "snippet": "归病|害猪", "gap_sec": 0.24, "t": 12.0}
                ],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    p2 = write_commentary_video_handoff(episode_dir=ep_curr, handoff_dir=hdir, episode_id="ep_curr")
    t2 = p2.read_text(encoding="utf-8")
    assert "comma_slot_outlier" not in t2
    assert "S127" in t2 and "0.95" in t2
    assert "句内劈词" in t2 and "归病" in t2
    assert "胴体" in t2 and "00:01" in t2


def test_clean_for_ngram_prevents_cross_number_gluing(tmp_path: Path) -> None:
    from citeline.commentary.handoff import _clean_for_ngram, _scan_cross_episode_cliches

    sample = "货值15万元到30万元，约200元，也就是一半，每斤10元；以上的标准。这就是最典型的结构漏洞。"
    cleaned = _clean_for_ngram(sample)
    segs = [s for s in cleaned.split("\n") if s]
    assert len(segs) >= 5
    assert not any("万元到万元" in s for s in segs)
    assert not any("元也就是" in s for s in segs)
    assert not any("元以上的" in s for s in segs)
    assert any("最典型的结构漏洞" in s for s in segs)

    root = tmp_path / "commentary"
    ep_prev = root / "ep_prev"
    ep_curr = root / "ep_curr"
    ep_prev.mkdir(parents=True)
    ep_curr.mkdir(parents=True)
    (ep_prev / "script_final_deai.md").write_text(
        "**大维**：货值15万元到30万元，约200元，也就是一半，每斤10元；以上的标准。"
        "这就是最典型的结构漏洞，最典型的结构漏洞。\n",
        encoding="utf-8",
    )
    (ep_curr / "script_final_deai.md").write_text(
        "**大维**：货值10万元到20万元，约100元，也就是一半，每斤50元；以上的标准。"
        "这就是最典型的结构漏洞。\n",
        encoding="utf-8",
    )
    out = _scan_cross_episode_cliches((ep_curr / "script_final_deai.md").read_text(encoding="utf-8"), ep_curr)
    assert "万元到万元" not in out
    assert "元也就是" not in out
    assert "元以上的" not in out
    assert "最典型的结构" in out or "结构漏洞" in out


