"""Regression tests for Citeline v2.2 postmortem fixes (Batch 1/2/3)."""

from __future__ import annotations

import io
import json
import math
import wave
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
from PIL import Image

from citeline.audio.indextts_cli import (
    align_subsentence_rms,
    split_indextts_sentences,
    trim_vad_edges,
)
from citeline.audio.qwen3_worker import resolve_local_hf_snapshot
from citeline.audio.tts_backend import make_tts_cache_key
from citeline.collect.http_adapters import RssHubAdapter
from citeline.produce.audio_audit import detect_audio_dropout, diff_pinyin_sequences
from citeline.produce.data_cards import _compute_nice_y_ticks, should_use_integer_ticks
from citeline.produce.evidence_shot import (
    _clean_editorial_text,
    _derive_editorial_headline,
    _resolve_item_pub_date,
    _verify_photo_bytes_to_data_uri,
)
from citeline.produce.profiles import REFERENCE_PROFILE
from citeline.produce.publish_pack import _derive_article_title
from citeline.produce.remotion_cards import build_remotion_props_for_card
from citeline.produce.renderer import audit_rendered_manifest
from citeline.produce.script_eval import evaluate_episode_script
from citeline.produce.tts_pipeline import synthesize_voiceover
from citeline.produce.scriptwriter import ChapterSpec, ScriptLine, VideoScript
from citeline.schema.models import (
    ActorLevel,
    Channel,
    UnifiedItem,
    VisualDataCardSpec,
)
from citeline.shared.audio_utils import (
    compile_tts_spoken_text,
    load_pronunciation_meta,
    load_tts_watchwords,
    normalize_indextts_dunhao,
)
from citeline.shared.publish_utils import extract_clean_tags


def _make_pcm_wav_bytes(samples: np.ndarray, sr: int = 22050) -> bytes:
    pcm16 = np.clip(samples * 32767.0, -32767, 32767).astype(np.int16)
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sr)
        wf.writeframes(pcm16.tobytes())
    return buf.getvalue()


def test_split_indextts_sentences_never_splits_mid_sentence_and_ignores_pinyin_tags() -> None:
    s = "她主张让地方政府回归公共服务、市场监管、产业培育的本位，而非成为企业风险的兜底者。第二句也很短。"
    parts = split_indextts_sentences(s, max_chars=75)
    assert len(parts) == 2
    assert "公共服务、市场监管、产业培育" in parts[0]
    assert parts[1] == "第二句也很短。"

    tagged = "去年五月，第二、第三卷已先行返<还|HUAN2>，本次回归的《四时令》促成帛书合璧。"
    assert split_indextts_sentences(tagged, max_chars=40) == [tagged]


def test_trim_vad_edges_and_align_subsentence_rms() -> None:
    sr = 16000
    t = np.arange(sr // 2) / sr
    loud = 0.20 * np.sin(2 * math.pi * 220 * t).astype(np.float32)
    quiet = 0.08 * np.sin(2 * math.pi * 220 * t).astype(np.float32)
    padded = np.concatenate([np.zeros(sr // 4, dtype=np.float32), loud, np.zeros(sr // 4, dtype=np.float32)])
    trimmed = trim_vad_edges(padded, sr, lead_ms=35, trail_ms=45)
    # 0.5s speech + ~0.08s margins (definitely much shorter than 1.0s original)
    assert 0.52 <= len(trimmed) / sr <= 0.65

    aligned = align_subsentence_rms([loud, quiet], max_gain_db=10.0)
    r1 = float(np.sqrt(np.mean(aligned[0] ** 2)))
    r2 = float(np.sqrt(np.mean(aligned[1] ** 2)))
    assert abs(20.0 * math.log10(r1 / r2)) < 0.5


def test_normalize_indextts_dunhao_and_watchwords() -> None:
    assert normalize_indextts_dunhao("12、13日召开会议") == "12和13日召开会议"
    out = compile_tts_spoken_text(
        "她主张“让地方政府回归公共服务、市场监管、产业培育的本位”，以及光伏、锂电池。",
        engine="indextts25",
    )
    assert "公共服务市场监管产业培育" in out
    assert "光伏锂电池" in out
    assert "“" not in out and "”" not in out

    # Long parallel phrases (>=7 chars on both sides) retain enumeration comma
    long_phrase = "深化资本市场全面注册制改革、完善多层次股权融资服务体系。"
    assert "、" in normalize_indextts_dunhao(long_phrase)
    assert "、" not in normalize_indextts_dunhao("覆盖贷款逾期、车险拒赔、理财纠纷和信用修复。")
    assert "、" not in normalize_indextts_dunhao("第二、第三卷已先行返还。")

    # pinyin_overrides keys merged into watchwords
    ww = load_tts_watchwords()
    meta_ww, _ = load_pronunciation_meta()
    assert "吃空饷" in ww and "引线" in ww
    assert "吃空饷" in meta_ww and "引线" in meta_ww


def test_make_tts_cache_key_versions_indextts25_without_changing_omnivoice() -> None:
    old_omni = make_tts_cache_key(engine="omnivoice", voice_or_ref="v1", speed=0.84, spoken_text="你好")
    import hashlib

    expected_omni = hashlib.sha1("v1|0.840|你好".encode("utf-8")).hexdigest()[:16]
    assert old_omni == expected_omni

    k_idx = make_tts_cache_key(engine="indextts25", voice_or_ref="female.wav", speed=0.84, spoken_text="你好")
    expected_old_idx = hashlib.sha1("indextts25|female.wav|0.900|0.840|你好".encode("utf-8")).hexdigest()[:16]
    assert k_idx != expected_old_idx


def test_detect_audio_dropout_indextts_threshold_and_exact_zero_gap() -> None:
    sr = 16000
    t = np.arange(int(0.4 * sr)) / sr
    tone = 0.15 * np.sin(2 * math.pi * 240 * t).astype(np.float32)
    zero_gap = np.zeros(int(0.20 * sr), dtype=np.float32)
    sig = np.concatenate([tone, zero_gap, tone])
    raw_pcm = np.clip(sig * 32767.0, -32767, 32767).astype(np.int16).tobytes()
    res = detect_audio_dropout((1, 2, sr, raw_pcm), "你好世界，测试。", engine="indextts25")
    assert res["flagged"] is True
    assert "exact_zero_gap" in res["reason"]
    assert res["exact_zero_gap_sec"] >= 0.18

    # 120ms intra-sentence stitch pause must NOT trigger exact_zero_gap gate
    stitch_gap = np.zeros(int(0.12 * sr), dtype=np.float32)
    sig_ok = np.concatenate([tone, stitch_gap, tone])
    raw_ok = np.clip(sig_ok * 32767.0, -32767, 32767).astype(np.int16).tobytes()
    res_ok = detect_audio_dropout((1, 2, sr, raw_ok), "第一句完成。第二句开始。", engine="indextts25")
    assert res_ok["flagged"] is False

    # BigVGAN-like noise floor (0.0035) should count as dead air under indextts25 (thresh=0.005)
    rng = np.random.default_rng(7)
    noise = (0.0035 * rng.standard_normal(int(0.60 * sr))).astype(np.float32)
    sig2 = np.concatenate([tone, noise, tone])
    raw_pcm2 = np.clip(sig2 * 32767.0, -32767, 32767).astype(np.int16).tobytes()
    res_idx = detect_audio_dropout((1, 2, sr, raw_pcm2), "无标点长句测试", engine="indextts25")
    res_omni = detect_audio_dropout((1, 2, sr, raw_pcm2), "无标点长句测试", engine="omnivoice")
    assert res_idx["flagged"] is True
    assert res_omni["flagged"] is False


def test_diff_pinyin_sequences_flags_multichar_homophone_word() -> None:
    res = diff_pinyin_sequences("三卷全部合璧。", "三卷全部何必。")
    assert res["flagged"] is False
    assert res["severity"] == "info"
    assert res["mismatch_ratio"] == 0.0
    assert res["level"] == "同音词复核提示"
    assert res["homophone_word_warnings"]
    assert res["homophone_word_warnings"][0]["expected_chars"] == "合璧"
    assert res["homophone_word_warnings"][0]["asr_chars"] == "何必"


def test_tts_pipeline_persists_flagged_wav_and_keeps_cached_warnings(tmp_path: Path) -> None:
    sr = 16000
    t = np.arange(int(0.5 * sr)) / sr
    tone = 0.15 * np.sin(2 * math.pi * 240 * t).astype(np.float32)
    bad_sig = np.concatenate([tone, np.zeros(int(0.25 * sr), dtype=np.float32), tone])
    bad_wav = _make_pcm_wav_bytes(bad_sig, sr=sr)

    mock_cli = tmp_path / "mock_tts.py"
    mock_wav = tmp_path / "bad_template.wav"
    mock_wav.write_bytes(bad_wav)
    mock_cli.write_text(
        f"""
import argparse, json
from pathlib import Path
ap = argparse.ArgumentParser()
ap.add_argument('--text-file', required=True)
ap.add_argument('--voice', required=True)
ap.add_argument('--speed', default='1.0')
ap.add_argument('--pause-ms', type=int, default=120)
ap.add_argument('--out', required=True)
ap.add_argument('--timeline', required=True)
args = ap.parse_args()
lines = [l.split('||', 1)[0].strip() for l in Path(args.text_file).read_text(encoding='utf-8').splitlines() if l.strip()]
Path(args.out).write_bytes(Path(r'{mock_wav}').read_bytes())
sents = [{{"i": i, "a": 0.0, "b": 1.25, "text": txt}} for i, txt in enumerate(lines)]
Path(args.timeline).write_text(json.dumps({{"duration": 1.25, "sentences": sents}}, ensure_ascii=False), encoding='utf-8')
""",
        encoding="utf-8",
    )

    vo_txt = tmp_path / "vo_lines.txt"
    vo_txt.write_text("这是一条触发异常停顿的测试句子。 || 这是一条触发异常停顿的测试句子。\n", encoding="utf-8")
    out_wav = tmp_path / "vo.wav"
    out_tl = tmp_path / "timeline.json"
    synthesize_voiceover(
        vo_txt,
        out_wav,
        out_tl,
        tts_python=str(Path(__file__).parents[1] / ".venv" / "Scripts" / "python.exe"),
        tts_script=str(mock_cli),
        voice="mock_v",
    )
    audit = json.loads((tmp_path / "audio_audit.json").read_text(encoding="utf-8"))
    assert audit["flagged_count"] == 1
    wav_p = Path(audit["items"][0]["wav_path"])
    assert wav_p.is_file()
    assert "_flagged" in str(wav_p)


def test_integer_ticks_and_remotion_reference_paper_props() -> None:
    assert should_use_integer_ticks([9.0, 6.0], "家") is True
    _, _, ticks = _compute_nice_y_ticks(0.0, 9.0, include_zero=True, target_intervals=4, integer_only=True)
    assert all(float(t).is_integer() for t in ticks)
    assert 2.5 not in ticks and 7.5 not in ticks

    spec = VisualDataCardSpec(
        card_id="t1_exit",
        card_type="bar_chart",
        title="年内注销支付牌照分布",
        subtitle="截至12月25日",
        note="60% (9/15); 15-9=6",
        source_attribution="第一财经",
        series=[
            {"label": "储值账户Ⅱ类", "value": 9, "unit": "家", "style": "highlight"},
            {"label": "其他类别", "value": 6, "unit": "家"},
        ],
    )
    comp_id, props = build_remotion_props_for_card(spec, profile=REFERENCE_PROFILE, duration_sec=6.0)
    assert comp_id == "SubtractiveBarChart"
    assert props["themeId"] == "reference_paper"
    assert props["noteText"] == "60% (9/15); 15-9=6"
    assert all(float(t).is_integer() for t in props["ticks"])


def test_evidence_cleaning_headline_dedup_and_logo_rejection() -> None:
    dirty = "13:55【安徽铜陵一炼钢厂转炉发生喷爆致4人死亡】正文内容。澎湃新闻记者郑朝渊编辑唐燕丽实习生徐梓骞视频来源刘更显(完)"
    cleaned = _clean_editorial_text(dirty)
    assert "13:55【" not in cleaned
    assert "郑朝渊" not in cleaned
    assert "(完)" not in cleaned
    assert "正文内容" in cleaned

    item = UnifiedItem.create(
        channel=Channel.GOV,
        actor_level=ActorLevel.CENTRAL_GOV,
        source_name="国家金融监督管理总局",
        published_at=datetime(2026, 12, 9, tzinfo=timezone.utc),
        collected_at=datetime(2026, 12, 26, tzinfo=timezone.utc),
        url="https://www.nfra.gov.cn/demo",
        title="国家金融监督管理总局",
        raw_text="发布时间：2026-12-25\n《国家金融监督管理总局行政复议办法》将自2027年2月1日起施行。",
    )
    assert _resolve_item_pub_date(item) == "2026-12-25"
    assert _derive_editorial_headline(item, clean_source="国家金融监督管理总局") == "《国家金融监督管理总局行政复议办法》"

    # White-background Logo placeholder should be rejected before download returns data URI
    img = Image.new("RGB", (800, 450), (255, 255, 255))
    for x in range(320, 480):
        for y in range(200, 250):
            img.putpixel((x, y), (20, 40, 120))
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    # Pad PNG comment/bytes to pass >8000 byte size gate and exercise pixel entropy check
    raw_logo = buf.getvalue()
    if len(raw_logo) < 9000:
        raw_logo = raw_logo + (b"\x00" * (9000 - len(raw_logo)))
    assert _verify_photo_bytes_to_data_uri(raw_logo, "image/png") is None


def test_audit_rendered_manifest_catches_dirty_text_and_long_stuck_card() -> None:
    manifest = {
        "duration": 25.0,
        "chapters": [{"chapter_id": "c1", "label": "测试"}],
        "sentences": [
            {"a": 0.0, "b": 5.0, "chapter_id": "c1", "asset_key": "clean_item1_aa", "shot_type": "editorial_clipping", "tts_group": "1"},
            {"a": 5.0, "b": 10.0, "chapter_id": "c1", "asset_key": "clean_item1_aa", "shot_type": "editorial_clipping", "tts_group": "1"},
            {"a": 10.0, "b": 16.0, "chapter_id": "c1", "asset_key": "clean_item1_aa", "shot_type": "editorial_clipping", "tts_group": "2"},
            {"a": 16.0, "b": 22.0, "chapter_id": "c1", "asset_key": "clean_item1_aa", "shot_type": "editorial_clipping", "tts_group": "2"},
        ],
        "card_texts": {
            "clean_item1_aa": "13:55【铜陵转炉喷爆】澎湃新闻记者郑朝渊编辑唐燕丽正文(完)",
        },
    }
    audit = audit_rendered_manifest(manifest)
    assert audit["passed"] is False
    assert any(w["duration_sec"] >= 21.9 for w in audit["stuck_card_warnings"])
    reasons = {w["reason"] for w in audit["dirty_text_warnings"]}
    assert "wire_timestamp_prefix" in reasons
    assert "editorial_byline_leak" in reasons
    assert "trailing_end_marker" in reasons


def test_rsshub_title_publish_title_and_8char_tags() -> None:
    xml_rss = """<?xml version="1.0" encoding="UTF-8"?>
    <rss version="2.0"><channel>
      <item>
        <title>工信部部署2027年重点任务</title>
        <link>https://example.com/1</link>
        <description>全文内容在此展开。</description>
        <pubDate>Fri, 25 Dec 2026 08:00:00 GMT</pubDate>
      </item>
    </channel></rss>"""
    import httpx

    transport = httpx.MockTransport(lambda request: httpx.Response(200, text=xml_rss))
    client = httpx.Client(transport=transport)
    adapter = RssHubAdapter(
        name="TestRSS",
        base_url="http://localhost:1200",
        endpoint="/test",
        channel=Channel.NEWS_APP,
        actor_level=ActorLevel.CENTRAL_GOV,
        client=client,
    )
    parsed = adapter.fetch()
    assert len(parsed) == 1
    assert parsed[0].title == "工信部部署2027年重点任务"

    no_title_item = UnifiedItem.create(
        channel=Channel.NEWS_APP,
        actor_level=ActorLevel.CENTRAL_GOV,
        source_name="示例媒体",
        published_at=datetime(2026, 12, 25, tzinfo=timezone.utc),
        collected_at=datetime(2026, 12, 26, tzinfo=timezone.utc),
        url="https://example.com/2",
        raw_text="央行发布新规\n正文第一句在这里展开。",
    )
    assert _derive_article_title(no_title_item, None) == "央行发布新规"

    tags = extract_clean_tags(
        corpus="多用途预付卡新规 光伏锂电产能调控",
        chapters=[{"label": "多用途预付卡新规"}, {"label": "光伏锂电产能调控"}],
        show_name="引线简报",
        domain_keywords=(),
        default_seeds=(),
        fallback_tags=(),
        max_tags=8,
    )
    assert "多用途预付卡新规" in tags
    assert "光伏锂电产能调控" in tags


def test_qwen3_resolve_local_hf_snapshot(tmp_path: Path) -> None:
    empty_root = tmp_path / "empty_hub"
    (empty_root / "models--Qwen--Qwen3-ForcedAligner-0.6B" / "snapshots" / "abc").mkdir(parents=True)
    good_root = tmp_path / "good_hub"
    good_snap = good_root / "models--Qwen--Qwen3-ForcedAligner-0.6B" / "snapshots" / "def"
    good_snap.mkdir(parents=True)
    (good_snap / "model.safetensors").write_bytes(b"ok")

    found = resolve_local_hf_snapshot("Qwen/Qwen3-ForcedAligner-0.6B", [empty_root, good_root])
    assert found == str(good_snap)


def test_script_eval_accident_exempt_and_oversized_tts_group() -> None:
    script = VideoScript(
        topic_id="ep_test",
        title="测试期",
        chapters=[ChapterSpec(chapter_id="c1", label="铜陵事故通报", title="铜陵炼钢厂事故通报")],
        lines=[
            ScriptLine(
                line_id=0,
                chapter_id="c1",
                shot_type="context_clean",
                tts_group=1,
                display_text="安徽铜陵一家炼钢厂发生转炉喷爆事故，造成4人死亡，当地应急部门已启动联合调查组。",
                spoken_text="安徽铜陵一家炼钢厂发生转炉喷爆事故，造成四人死亡，当地应急部门已启动联合调查组。",
            ),
            ScriptLine(
                line_id=1,
                chapter_id="c1",
                shot_type="context_clean",
                tts_group=1,
                display_text="同时相关部门要求对全市同类企业开展全面安全隐患排查整治工作，确保安全生产形势平稳。",
                spoken_text="同时相关部门要求对全市同类企业开展全面安全隐患排查整治工作，确保安全生产形势平稳。",
            ),
        ],
    )
    rep = evaluate_episode_script(script, [], profile=REFERENCE_PROFILE)
    assert not any("单边报喜" in iss for iss in rep.all_issues)
    assert rep.oversized_tts_group_warnings


def test_expand_long_subtitle_manifest_and_snapshot_import() -> None:
    from citeline.produce.renderer import _expand_long_subtitle_manifest
    from citeline.storage.snapshots import SnapshotStore
    import inspect

    sig = inspect.signature(SnapshotStore.capture_batch)
    assert "timeout_ms" in sig.parameters

    m = {
        "duration": 8.0,
        "sentences": [
            {
                "a": 0.0,
                "b": 8.0,
                "chapter_id": "c1",
                "asset_key": "clean_x",
                "shot_type": "editorial_clipping",
                "tts_group": 1,
                "text": "今年8月河北秦皇岛一家酒吧火灾造成8人遇难，通报称肇事员工面对火情手足无措、不会使用灭火器。",
            }
        ],
    }
    exp = _expand_long_subtitle_manifest(m)
    assert len(exp["sentences"]) == 2
    assert exp["sentences"][0]["asset_key"] == exp["sentences"][1]["asset_key"] == "clean_x"
    assert exp["sentences"][0]["b"] == exp["sentences"][1]["a"]
    assert len(exp["sentences"][0]["text"]) <= 30
    assert len(exp["sentences"][1]["text"]) <= 30
