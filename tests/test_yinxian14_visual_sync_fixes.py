"""Regression tests for yinxian14 Mode-2 visual sync, pause hierarchy, and audit fixes."""

from __future__ import annotations

import json
import wave
from pathlib import Path
from types import SimpleNamespace

import pytest

from citeline.produce.evidence_shot import (
    EvidenceCardAsset,
    _is_bare_domain_name,
    _is_flattened_table_wall,
    _is_timestamp_only_boilerplate,
    build_clean_card_html,
    clean_media_source_name,
    resolve_source_name_from_url,
)
from citeline.produce.renderer import (
    _stabilize_shot_dwell_times,
    audit_rendered_manifest,
    build_render_manifest,
)
from citeline.produce.tts_pipeline import build_vo_group_chapter_ids, synthesize_voiceover
from datetime import datetime, timezone

from citeline.schema.models import UnifiedItem


# ---------------------------------------------------------------------------
# (a) Bare domain masthead & timestamp-only card body
# ---------------------------------------------------------------------------


def test_cls_cn_domain_and_bare_masthead_normalization() -> None:
    assert resolve_source_name_from_url("https://m.cls.cn/detail/123456") == "财联社"
    assert clean_media_source_name("m.cls.cn", source_url="https://m.cls.cn/detail/123456") == "财联社"
    assert clean_media_source_name("m.cls.cn") == "财联社"
    assert _is_bare_domain_name("m.cls.cn") is True
    assert _is_bare_domain_name("财联社") is False
    assert _is_bare_domain_name("World Bank") is False


def test_timestamp_only_boilerplate_detection() -> None:
    assert _is_timestamp_only_boilerplate("2026-12-31 17:05 星期四") is True
    assert _is_timestamp_only_boilerplate("2026年12月31日 09:30") is True
    assert _is_timestamp_only_boilerplate("发布时间：2026-12-31 17:05") is True
    assert _is_timestamp_only_boilerplate("12月31日，深圳市住房公积金管理委员会发文支持装修提取。") is False


def test_audit_manifest_visuals_flags_timestamp_and_bare_domain() -> None:
    manifest = {
        "sentences": [
            {
                "i": 0,
                "text": "12月31日深圳发布公积金新政。",
                "a": 0.0,
                "b": 5.0,
                "chapter_id": "ep_t1",
                "tts_group": 0,
                "asset_key": "clean_d696200685",
                "shot_type": "context_clean",
                "source_name": "m.cls.cn",
            }
        ],
        "card_texts": {
            "clean_d696200685": "2026-12-31 17:05 星期四",
        },
        "card_dom_audits": {},
        "images": {},
    }
    report = audit_rendered_manifest(manifest)
    reasons = {w["reason"] for w in report["dirty_text_warnings"]}
    assert "timestamp_only_card" in reasons
    assert "bare_domain_masthead" in reasons
    assert report["passed"] is False


def test_build_clean_card_html_skips_timestamp_lead_and_table_wall_focus() -> None:
    now = datetime(2026, 12, 31, 9, 5, tzinfo=timezone.utc)
    item = UnifiedItem(
        item_id="d696200685abcdef0123",
        source_name="m.cls.cn",
        channel="news_app",
        actor_level="commercial_media",
        url="https://m.cls.cn/detail/1",
        title="深圳公积金：支持装修住房提取住房公积金",
        published_at=now,
        collected_at=now,
        raw_text=(
            "2026-12-31 17:05 星期四\n\n"
            "财联社12月31日电，深圳市住房公积金管理委员会发布关于支持装修住房提取住房公积金的通知。"
            "职工及家庭成员可以申请提取住房公积金用于装修其在本市范围内拥有的住房。\n\n"
            "其他体育服务 2639 6.3 1161 6.6 体育用品及相关产品制造 16479 39.3 4545 26.0 "
            "体育场地设施建设 991 2.4 236 1.3"
        ),
    )
    lead_html = build_clean_card_html(item)
    assert "m.cls.cn" not in lead_html
    assert "财联社" in lead_html
    assert "2026-12-31 17:05 星期四" not in lead_html
    assert "深圳市住房公积金管理委员会发布" in lead_html

    cont_html = build_clean_card_html(
        item,
        focus_paragraph=(
            "体育场地设施建设增加值为 236 亿元，占体育产业增加值的比重为 1.3% ，比上年下降 0.2 个百分点。 "
            "……20.9 其他体育服务 2639 6.3 1161 6.6 体育用品及相关产品制造 16479 39.3 4545 26.0 "
            "体育场地设施建设 991 2.4 236 1.3"
        ),
        continuation=True,
    )
    assert "2639 6.3 1161 6.6" not in cont_html
    assert "深圳市住房公积金管理委员会发布" in cont_html


# ---------------------------------------------------------------------------
# (e) Headerless NBS numeric table wall detection & audit gate
# ---------------------------------------------------------------------------


def test_is_flattened_table_wall_catches_headerless_nbs_tail() -> None:
    tail_dump = (
        "体育场地设施建设增加值为 236 亿元，占体育产业增加值的比重为 1.3% ，比上年下降 0.2 个百分点。 "
        "……20.9 其他体育服务 2639 6.3 1161 6.6 体育用品及相关产品制造 16479 39.3 4545 26.0 "
        "体育场地设施建设 991 2.4 236 1.3"
    )
    prose = (
        "国家统计局国家体育总局 2026 年 12 月 31 日经核算，2025 年全国体育产业总规模（总产出）为 41891 亿元，"
        "增加值为 17509 亿元，占国内生产总值（ GDP ）的比重为 1.25% ，比上年提高 0.06 个百分点。"
    )
    assert _is_flattened_table_wall(tail_dump) is True
    assert _is_flattened_table_wall(prose) is False


def test_audit_manifest_visuals_flags_flattened_table_wall() -> None:
    manifest = {
        "sentences": [
            {
                "i": 0,
                "text": "按公告表格核对体育产业分项数据。",
                "a": 0.0,
                "b": 5.0,
                "chapter_id": "ep_t6",
                "tts_group": 0,
                "asset_key": "clean_99ca2ee82c_5141781e30",
                "shot_type": "context_clean",
                "source_name": "国家统计局",
            }
        ],
        "card_texts": {
            "clean_99ca2ee82c_5141781e30": (
                "体育场地设施建设增加值为 236 亿元，占体育产业增加值的比重为 1.3% ，比上年下降 0.2 个百分点。 "
                "……20.9 其他体育服务 2639 6.3 1161 6.6 体育用品及相关产品制造 16479 39.3 4545 26.0 "
                "体育场地设施建设 991 2.4 236 1.3"
            )
        },
        "card_dom_audits": {},
        "images": {},
    }
    report = audit_rendered_manifest(manifest)
    reasons = {w["reason"] for w in report["dirty_text_warnings"]}
    assert "flattened_table_wall" in reasons
    assert report["passed"] is False


# ---------------------------------------------------------------------------
# (c) Chapter-transition pause collapsing with grouped tts_group lines
# ---------------------------------------------------------------------------


def _write_silence_wav(path: Path, duration_sec: float, sr: int = 16000) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    n_frames = int(round(duration_sec * sr))
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sr)
        wf.writeframes(b"\x00\x00" * n_frames)


def test_build_vo_group_chapter_ids_handles_shared_tts_group() -> None:
    script = SimpleNamespace(
        lines=[
            SimpleNamespace(chapter_id="ep_t1", tts_group=0),
            SimpleNamespace(chapter_id="ep_t1", tts_group=1),
            SimpleNamespace(chapter_id="ep_t2", tts_group=2),
            SimpleNamespace(chapter_id="ep_t2", tts_group=2),  # two subtitle lines in 1 TTS utterance
            SimpleNamespace(chapter_id="ep_t3", tts_group=3),
        ]
    )
    assert build_vo_group_chapter_ids(script) == ["ep_t1", "ep_t1", "ep_t2", "ep_t3"]


def test_synthesize_voiceover_applies_chapter_pause_and_warns_on_mismatch(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    vo_lines = tmp_path / "vo_lines.txt"
    vo_lines.write_text("第一句 || 第一句\n第二句 || 第二句\n第三句 || 第三句\n", encoding="utf-8")
    out_wav = tmp_path / "vo.wav"
    out_tl = tmp_path / "timeline.json"
    cache_dir = tmp_path / "tts_cache"
    cache_dir.mkdir()

    fake_py = tmp_path / "fake_py.exe"
    fake_script = tmp_path / "fake_tts.py"
    fake_py.write_text("", encoding="utf-8")
    fake_script.write_text("", encoding="utf-8")

    # Pre-populate cache with exact keys returned by make_tts_cache_key
    from citeline.audio.tts_backend import make_tts_cache_key, resolve_tts_backend_config

    cfg = resolve_tts_backend_config(
        engine="qwen3_tts",
        tts_python=str(fake_py),
        tts_script=str(fake_script),
        voice="test_voice",
        speed=1.0,
        pause_ms=220,
    )
    for spk in ("第一句", "第二句", "第三句"):
        k = make_tts_cache_key(
            engine=cfg.engine,
            voice_or_ref=cfg.voice_or_ref,
            speed=1.0,
            spoken_text=spk,
            duration_factor=cfg.duration_factor,
            blend_ref_wav=cfg.blend_ref_wav,
            blend_weight=cfg.blend_weight,
            temperature=cfg.temperature,
            subtalker_temperature=cfg.subtalker_temperature,
            ref_text=cfg.ref_text,
            blend_ref_text=cfg.blend_ref_text,
        )
        _write_silence_wav(cache_dir / f"{k}.wav", 0.5)

    # Matching chapter_ids -> intra-chapter 220ms, inter-chapter 580ms
    synthesize_voiceover(
        vo_lines,
        out_wav,
        out_tl,
        tts_engine="qwen3_tts",
        tts_python=str(fake_py),
        tts_script=str(fake_script),
        voice="test_voice",
        speed=1.0,
        pause_ms=220,
        chapter_pause_ms=580,
        chapter_ids=["ep_t1", "ep_t1", "ep_t2"],
        cache_dir=cache_dir,
    )
    tl = json.loads(out_tl.read_text(encoding="utf-8"))
    sents = tl["sentences"]
    assert pytest.approx(sents[1]["a"] - sents[0]["b"], abs=0.005) == 0.220
    assert pytest.approx(sents[2]["a"] - sents[1]["b"], abs=0.005) == 0.580

    # Mismatched chapter_ids -> emits explicit stderr warning and falls back to 220ms
    synthesize_voiceover(
        vo_lines,
        out_wav,
        out_tl,
        tts_engine="qwen3_tts",
        tts_python=str(fake_py),
        tts_script=str(fake_script),
        voice="test_voice",
        speed=1.0,
        pause_ms=220,
        chapter_pause_ms=580,
        chapter_ids=["ep_t1", "ep_t1", "ep_t1", "ep_t2"],
        cache_dir=cache_dir,
    )
    err = capsys.readouterr().err
    assert "chapter_ids 长度(4) 与 vo_lines 条目数(3) 不一致" in err


# ---------------------------------------------------------------------------
# (d) Short-card dwell stabilization must never absorb across sources/claims
# ---------------------------------------------------------------------------


def test_stabilize_shot_dwell_times_blocks_cross_source_absorption() -> None:
    sents = [
        {
            "i": 0,
            "chapter_id": "ep_t8",
            "claim_id": "t8_c2",
            "evidence_item_id": "8e68af9192",
            "asset_key": "clean_8e68af9192_09042d08",
            "shot_type": "context_clean",
            "source_name": "白宫",
            "a": 0.0,
            "b": 6.0,
            "text": "白宫并表示将提议对铜衍生品征税。",
        },
        {
            "i": 1,
            "chapter_id": "ep_t8",
            "claim_id": "t8_c3",
            "evidence_item_id": "6990992a13",
            "asset_key": "clean_6990992a13",
            "shot_type": "context_clean",
            "source_name": "联合早报",
            "a": 6.1,
            "b": 9.5,
            "text": "汽车法案授权美商务部无限期延长禁令。",
        },
        {
            "i": 2,
            "chapter_id": "ep_t8",
            "claim_id": "t8_c4",
            "evidence_item_id": "d05a18e7ad",
            "asset_key": "clean_d05a18e7ad_09050bd6",
            "shot_type": "context_clean",
            "source_name": "联合早报",
            "a": 9.6,
            "b": 15.5,
            "text": "至于重卡与巴士节点，一篇联合早报报道写作2030年。",
        },
    ]
    out = _stabilize_shot_dwell_times(sents, min_dwell_sec=4.5)
    assert out[1]["asset_key"] == "clean_6990992a13"
    assert out[1]["source_name"] == "联合早报"


# ---------------------------------------------------------------------------
# (b) Photo-less chapter first news_photo (with claim_id) gets v11 title card
# ---------------------------------------------------------------------------


def test_photoless_chapter_with_claim_id_gets_unified_title_card() -> None:
    script = SimpleNamespace(
        topic_id="yinxian_test",
        title="测试节目",
        chapters=[
            SimpleNamespace(
                chapter_id="ep_t1",
                label="一、深圳装修",
                title="深圳支持提取公积金装修自有住房",
                model_dump=lambda: {
                    "chapter_id": "ep_t1",
                    "label": "一、深圳装修",
                    "title": "深圳支持提取公积金装修自有住房",
                },
            )
        ],
        lines=[
            SimpleNamespace(
                line_id=1,
                chapter_id="ep_t1",
                claim_id=None,
                display_text="欢迎收看本期引线简报。",
                spoken_text="欢迎收看本期引线简报。",
                evidence_item_id=None,
                highlight_quote=None,
                depth_level=None,
                actor=None,
                event_time=None,
                source_name=None,
                shot_type="host_center",
                tts_group=0,
                visual_card_id=None,
            ),
            SimpleNamespace(
                line_id=2,
                chapter_id="ep_t1",
                claim_id="t1_c1",
                display_text="12月31日深圳发布公积金新政。",
                spoken_text="十二月三十一日深圳发布公积金新政。",
                evidence_item_id="d696200685ebc363",
                highlight_quote=None,
                depth_level="L1_timeline",
                actor=None,
                event_time=None,
                source_name="财联社",
                shot_type="news_photo",
                tts_group=1,
                visual_card_id=None,
            ),
        ],
    )
    timeline = {
        "duration": 10.0,
        "sentences": [
            {"i": 0, "a": 0.0, "b": 2.0, "text": "欢迎收看本期引线简报。"},
            {"i": 1, "a": 2.1, "b": 9.8, "text": "12月31日深圳发布公积金新政。"},
        ],
    }
    assets = {
        "clean_d696200685": EvidenceCardAsset(
            asset_key="clean_d696200685",
            item_id="d696200685ebc363",
            quote="2026-12-31 17:05 星期四",
            rendered_text="2026-12-31 17:05 星期四",
            source_name="m.cls.cn",
            source_url="https://m.cls.cn/detail/1",
            depth_level="L1_timeline",
            image_path="unused.png",
        )
    }
    manifest = build_render_manifest(
        script,
        timeline,
        assets,
        chapter_title_fallback=True,
        embed_base64=False,
    )
    assert manifest["sentences"][1]["asset_key"] == "ch_title_ep_t1"
    assert manifest["sentences"][1]["shot_type"] == "news_photo"
    assert "ch_title_ep_t1" in manifest["chapter_title_cards"]


def test_editorial_focus_strips_flattened_table_wall_around_quote_and_note() -> None:
    from citeline.produce.evidence_shot import (
        _card_audit_text_for_quote,
        _extract_editorial_focus_and_context,
        _is_flattened_table_wall,
    )

    table_wall = (
        "2025 年全国体育产业状况分类名称总产出增加值总量 （亿元） 构成 （ % ） "
        "体育产业 41891 100.0 17509 100.0 "
        "体育服务业 24422 58.3 12728 72.7 "
        "体育教育与培训 3364 8.0 2692 15.4 "
        "体育用品及相关产品销售、出租与贸易代理 6122 14.6 3660 20.9 "
        "其他体育服务 2639 6.3 1161 6.6 "
        "体育用品及相关产品制造 16479 39.3 4545 26.0 "
        "体育场地设施建设 991 2.4 236 1.3 "
        "注：若数据分项合计与总计不等，是由于数值舍入误差所致，未作机械调整。"
    )
    raw_text = f"体育场地设施建设增加值为 236 亿元。\n\n{table_wall}\n\n附注：指标解释。"
    item = SimpleNamespace(
        item_id="99ca2ee82c",
        raw_text=raw_text,
        source_name="RSSHub-国家统计局",
        url="http://www.stats.gov.cn/sj/zxfb/202612/t20261231_1966221.html",
        title="2025年全国体育产业总规模与增加值数据公告",
        published_at=None,
    )

    # Case 1: note at tail of table wall must not drag in preceding numeric table rows
    note_q = "注：若数据分项合计与总计不等，是由于数值舍入误差所致，未作机械调整。"
    prev_c, bef, m, aft, next_c = _extract_editorial_focus_and_context(raw_text, note_q, item.title)
    assert bef == ""
    assert aft == ""
    assert not _is_flattened_table_wall(prev_c)
    assert not _is_flattened_table_wall(next_c)
    audit_note = _card_audit_text_for_quote(item, note_q)
    assert not _is_flattened_table_wall(audit_note)
    assert "4545" not in audit_note
    assert "数值舍入误差" in audit_note

    # Case 2: single headerless bare table row quote must be isolated AND flagged as flattened table wall
    row_q = "体育用品及相关产品销售、出租与贸易代理 6122 14.6 3660 20.9"
    prev_c, bef, m, aft, next_c = _extract_editorial_focus_and_context(raw_text, row_q, item.title)
    assert bef == ""
    assert aft == ""
    audit_row = _card_audit_text_for_quote(item, row_q)
    assert _is_flattened_table_wall(audit_row)
    assert "16479" not in audit_row
    assert "3660" in audit_row


def test_card_audit_text_for_clean_skips_timestamp_boilerplate_and_table_wall() -> None:
    from citeline.produce.evidence_shot import (
        _card_audit_text_for_clean,
        _is_flattened_table_wall,
        _is_timestamp_only_boilerplate,
    )

    item = SimpleNamespace(
        item_id="d696200685",
        raw_text="2026-12-31 17:05 星期四\n\n财联社12月31日电，深圳市住房公积金管理委员会发文支持提取公积金装修住房。",
        source_name="m.cls.cn",
        url="https://m.cls.cn/detail/1",
        title="深圳公积金：支持装修住房提取住房公积金",
        published_at=None,
    )
    txt = _card_audit_text_for_clean(item, None)
    assert not _is_timestamp_only_boilerplate(txt)
    assert "深圳市住房公积金管理委员会" in txt

    txt_focus_ts = _card_audit_text_for_clean(item, "2026-12-31 17:05 星期四")
    assert not _is_timestamp_only_boilerplate(txt_focus_ts)
    assert "深圳市住房公积金管理委员会" in txt_focus_ts

    table_wall = (
        "体育产业 41891 100.0 17509 100.0 "
        "体育服务业 24422 58.3 12728 72.7 "
        "体育用品制造 16479 39.3 4545 26.0"
    )
    txt_focus_tw = _card_audit_text_for_clean(item, table_wall)
    assert not _is_flattened_table_wall(txt_focus_tw)
    assert "深圳市住房公积金管理委员会" in txt_focus_tw


def test_resolve_source_name_from_url_prefers_most_specific_gov_subdomain() -> None:
    from citeline.produce.evidence_shot import resolve_source_name_from_url

    assert resolve_source_name_from_url("https://www.mfa.gov.cn/web/foo.shtml") == "外交部"
    assert resolve_source_name_from_url("https://www.fmprc.gov.cn/web/foo.shtml") == "外交部"
    assert resolve_source_name_from_url("https://www.mofcom.gov.cn/article/foo.html") == "商务部"
    assert resolve_source_name_from_url("https://www.mot.gov.cn/jiaotongyaowen/foo.html") == "交通运输部"
    assert resolve_source_name_from_url("https://www.mem.gov.cn/xw/foo.shtml") == "应急管理部"
    assert resolve_source_name_from_url("https://www.sport.gov.cn/n315/foo.html") == "国家体育总局"
    assert resolve_source_name_from_url("https://www.mohurd.gov.cn/gongkai/foo.html") == "住建部"
    assert resolve_source_name_from_url("https://www.gov.cn/zhengce/foo.htm") == "中国政府网"


