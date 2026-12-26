"""Regression tests for Citeline 2.0 Phase A3 fixes and core guardrails."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

from PIL import Image

from citeline.produce.audio_audit import diff_pinyin_sequences, text_to_pinyin_tokens
from citeline.produce.cover import (
    _prefer_clean_photo,
    resolve_auto_cover_headlines,
    select_cover_background,
)
from citeline.produce.evidence_shot import _save_clean_photo_from_data_uri
from citeline.produce.renderer import _stabilize_shot_dwell_times
from citeline.produce.script_eval import evaluate_episode_script
from citeline.produce.scriptwriter import ChapterSpec, ScriptLine, VideoScript


def test_audio_audit_word_level_pinyin_numbers_and_traditional() -> None:
    # 1) Word-level pinyin must resolve 央行/银行 as hang, not xing
    toks_bank = text_to_pinyin_tokens("央行和人民银行")
    py_map = [p for _, p in toks_bank]
    assert py_map.count("hang") == 2
    assert "xing" not in py_map

    # 2) 1-2 digit Arabic numbers, dates, and decimals match Chinese readings
    r_num = diff_pinyin_sequences("事发时当班15人，9人获救。", "事发时当班十五人，九人获救。")
    assert r_num["flagged"] is False, r_num

    r_date = diff_pinyin_sequences("12月26日增速为0.55%。", "十二月二十六日增速为百分之零点五五。")
    assert r_date["flagged"] is False, r_date

    # 3) Traditional -> Simplified normalization
    r_trad = diff_pinyin_sequences("证监会发布稳市通知", "證監會發布穩市通知")
    assert r_trad["flagged"] is False, r_trad

    # 4) Real syllable drop/substitution must still be flagged
    r_real = diff_pinyin_sequences("公安部通报最新进展", "公安部播最新进展")
    assert r_real["flagged"] is True


def test_script_eval_no_penalty_for_hard_fact_ending_but_keeps_hollow_elevation_penalty() -> None:
    base_kwargs = dict(
        topic_id="t_eval",
        title="引线简报测试",
        chapters=[ChapterSpec(chapter_id="c1", label="新绛化工厂爆炸排查", title="新绛化工厂爆炸致5人失联")],
    )
    prof = SimpleNamespace(strict_editorial_eval=True, story_target_chars_min=220, story_target_chars_max=450)
    script_fact_end = VideoScript(
        **base_kwargs,
        lines=[
            ScriptLine(
                line_id=1,
                chapter_id="c1",
                claim_id="cl_1",
                tts_group=1,
                shot_type="context_clean",
                display_text="12月25日，山西新绛一家化工厂发生爆炸，当班的15名工人中有9人获救。",
                spoken_text="12月25日，山西新绛一家化工厂发生爆炸，当班的15名工人中有9人获救。",
            ),
            ScriptLine(
                line_id=2,
                chapter_id="c1",
                claim_id="cl_2",
                tts_group=2,
                shot_type="context_clean",
                display_text="当地已紧急转移周边群众1000多人。",
                spoken_text="当地已紧急转移周边群众1000多人。",
            ),
        ],
    )
    rep_fact = evaluate_episode_script(script_fact_end, [], profile=prof)
    assert not any("悬空结束" in iss for iss in rep_fact.all_issues)

    script_hollow = VideoScript(
        **base_kwargs,
        lines=[
            ScriptLine(
                line_id=1,
                chapter_id="c1",
                claim_id="cl_1",
                tts_group=1,
                shot_type="context_clean",
                display_text="12月25日，山西新绛一家化工厂发生爆炸，当班的15名工人中有9人获救。",
                spoken_text="12月25日，山西新绛一家化工厂发生爆炸，当班的15名工人中有9人获救。",
            ),
            ScriptLine(
                line_id=2,
                chapter_id="c1",
                claim_id="cl_2",
                tts_group=2,
                shot_type="context_clean",
                display_text="这起事故再次敲响了警钟，值得我们持续关注。",
                spoken_text="这起事故再次敲响了警钟，值得我们持续关注。",
            ),
        ],
    )
    rep_hollow = evaluate_episode_script(script_hollow, [], profile=prof)
    assert any("空洞升华" in iss for iss in rep_hollow.all_issues)


def _write_rich_photo(path: Path, size: tuple[int, int] = (320, 180)) -> None:
    im = Image.new("RGB", size)
    px = im.load()
    for y in range(size[1]):
        for x in range(size[0]):
            px[x, y] = ((x * 5 + y) % 256, (y * 3 + x) % 256, ((x + y) * 7) % 256)
    im.save(path)


def test_cover_prefers_clean_photo_and_auto_promotes_chapter_with_photo(tmp_path: Path) -> None:
    ev_dir = tmp_path / "evidence_cards"
    ev_dir.mkdir()
    p_captioned = ev_dir / "photo_abc123.png"
    p_clean = ev_dir / "photo_abc123_clean.png"
    _write_rich_photo(p_captioned)
    _write_rich_photo(p_clean, (400, 225))
    assert _prefer_clean_photo(p_captioned) == p_clean

    chapters = [
        SimpleNamespace(chapter_id="c1", label="四部门会商稳市机制", title="四部门会商稳市机制"),
        SimpleNamespace(chapter_id="c2", label="新绛化工厂爆炸排查", title="新绛化工厂爆炸致5人失联"),
    ]
    sentences = [
        {"chapter_id": "c1", "asset_key": "clean_111"},
        {"chapter_id": "c2", "asset_key": "photo_abc123"},
    ]
    assets = {"photo_abc123": SimpleNamespace(image_path=str(p_captioned))}

    hl1, hl2 = resolve_auto_cover_headlines(
        chapters, sentences, assets, ev_dir,
        fallback_hl1="四部门会商稳市机制",
        fallback_hl2="央行紧盯债市交易",
    )
    assert hl1 == "新绛化工厂爆炸排查"
    assert hl2 == "四部门会商稳市机制"

    bg, warn = select_cover_background(hl1, chapters=chapters, sentences=sentences, assets=assets, evidence_dir=ev_dir)
    assert bg == p_clean
    assert warn is None


def test_save_clean_photo_from_data_uri(tmp_path: Path) -> None:
    import base64

    payload = b"\x89PNG\r\n\x1a\n" + (b"x" * 600)
    uri = "data:image/png;base64," + base64.b64encode(payload).decode("ascii")
    out = tmp_path / "photo_test_clean.png"
    assert _save_clean_photo_from_data_uri(uri, out) is True
    assert out.read_bytes() == payload


def test_renderer_class_c_blocks_short_clean_absorption_into_unrelated_redline() -> None:
    sents = [
        {
            "chapter_id": "c3",
            "asset_key": "vcard_t3",
            "shot_type": "visual_card",
            "evidence_item_id": "item_a",
            "claim_id": "cl_1",
            "text": "前置图表。",
            "a": 0.0,
            "b": 5.0,
        },
        {
            "chapter_id": "c3",
            "asset_key": "clean_starlink",
            "shot_type": "context_clean",
            "evidence_item_id": "item_starlink",
            "claim_id": "cl_1",
            "text": "部分园区改用星链设备维持网络通信。",
            "a": 5.0,
            "b": 8.0,  # 3.0s < 4.5s
        },
        {
            "chapter_id": "c3",
            "asset_key": "item_lyg_deadbeef01",
            "shot_type": "editorial_clipping",
            "evidence_item_id": "item_lyg",
            "claim_id": "cl_1",
            "highlight_quote": "今年9月国际打击电诈联盟在连云港成立。",
            "text": "今年9月国际打击电诈联盟在连云港成立。",
            "a": 8.0,
            "b": 14.0,
        },
    ]
    out = _stabilize_shot_dwell_times(sents, min_dwell_sec=4.5)
    assert out[1]["asset_key"] == "clean_starlink"
    assert out[1]["shot_type"] == "context_clean"


def test_commentary_audio_source_guards_no_double_lead_and_has_asr_fields() -> None:
    src = Path("src/citeline/commentary/audio.py").read_text(encoding="utf-8")
    assert "aligned_ok = bool((manifest.get(\"align_stats\") or {}).get(\"aligned\"))" in src
    assert "if is_group_start and lead_sec > 0 and (not aligned_ok or idx == 0):" in src
    assert '"asr_flagged_count": len(asr_anomalies)' in src
    assert '"asr_anomalies": asr_anomalies' in src


def test_produce_cmd_persists_wpm_audit_in_manifest() -> None:
    src = Path("src/citeline/cli/produce_cmd.py").read_text(encoding="utf-8")
    assert 'manifest["wpm_audit"] = wpm_audit' in src
