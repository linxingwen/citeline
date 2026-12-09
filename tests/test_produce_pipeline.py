"""Unit tests for 03_produce scriptwriter, evidence_shot, renderer, and CLI."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

from citeline.cli import main as cli_main
from citeline.collect.video_adapter import canonicalize_video_url
from citeline.investigate.investigator import normalize_claims_timeline
from citeline.produce.evidence_shot import (
    EvidenceCardAsset,
    build_evidence_card_html,
    capture_evidence_cards,
)
from citeline.produce.renderer import build_player_html, build_render_manifest
from citeline.produce.scriptwriter import (
    build_episode_script,
    build_video_script,
    polish_script_with_llm,
    verify_no_hallucinated_facts,
    write_vo_lines,
)
from citeline.schema.models import (
    ActorLevel,
    Channel,
    CitationSpan,
    FactClaim,
    InvestigationBrief,
    InvestigationDepth,
    UnifiedItem,
)
from citeline.storage.archive import ArchiveStore


def _make_sample_brief_and_store(tmp_path: Path) -> tuple[InvestigationBrief, ArchiveStore]:
    store = ArchiveStore(tmp_path / "archive")
    raw1 = "2026年8月底，21名师范生完成招聘流程后到岗，但三个月后，12人被口头通知不能聘用。"
    raw2 = "事业单位与工作人员订立的聘用合同，期限一般不低于3年。"
    raw3 = "地区生产总值从2020年的79.59亿元跃升至2024年的103.5亿元，教育新增学位1.2万余个。"
    ts_col = datetime(2026, 12, 1, tzinfo=timezone.utc)
    item1 = UnifiedItem.create(
        channel=Channel.NEWS_APP,
        actor_level=ActorLevel.COMMERCIAL_MEDIA,
        source_name="澎湃新闻",
        published_at=datetime(2026, 11, 30, tzinfo=timezone.utc),
        collected_at=ts_col,
        url="https://example.com/news/1",
        raw_text=raw1,
    )
    item2 = UnifiedItem.create(
        channel=Channel.GOV,
        actor_level=ActorLevel.CENTRAL_GOV,
        source_name="人民网",
        published_at=datetime(2014, 6, 30, tzinfo=timezone.utc),
        collected_at=ts_col,
        url="https://example.com/rules/2",
        raw_text=raw2,
    )
    item3 = UnifiedItem.create(
        channel=Channel.NEWS_APP,
        actor_level=ActorLevel.CENTRAL_MEDIA,
        source_name="新华网",
        published_at=datetime(2025, 11, 13, tzinfo=timezone.utc),
        collected_at=ts_col,
        url="https://example.com/data/3",
        raw_text=raw3,
    )
    for it in (item1, item2, item3):
        store.save(it)

    q1 = "21名师范生完成招聘流程后到岗，但三个月后，12人被口头通知不能聘用"
    q2 = "事业单位与工作人员订立的聘用合同，期限一般不低于3年"
    q3 = "79.59亿元跃升至2024年的103.5亿元"
    brief = InvestigationBrief(
        topic_id="demo_slice",
        title="某县公费师范生招录争议",
        claims=[
            FactClaim(
                claim_id="C1",
                statement="2026年8月底，21名师范生完成招聘流程后到岗，但三个月后，12人被口头通知不能聘用。",
                depth_level=InvestigationDepth.L1_TIMELINE,
                citations=[
                    CitationSpan(
                        item_id=item1.item_id,
                        quote=q1,
                        char_start=raw1.index(q1),
                        char_end=raw1.index(q1) + len(q1),
                    )
                ],
                event_time=datetime(2026, 11, 1, tzinfo=timezone.utc),
                actor="县教育局",
            ),
            FactClaim(
                claim_id="C2",
                statement="事业单位与工作人员的聘用合同期限一般不低于三年。",
                depth_level=InvestigationDepth.L2_RULES,
                citations=[
                    CitationSpan(
                        item_id=item2.item_id,
                        quote=q2,
                        char_start=raw2.index(q2),
                        char_end=raw2.index(q2) + len(q2),
                    )
                ],
                actor="条例",
            ),
            FactClaim(
                claim_id="C3",
                statement="地区生产总值从2020年的79.59亿元跃升至2024年的103.5亿元。",
                depth_level=InvestigationDepth.L3_PUBLIC_DATA,
                citations=[
                    CitationSpan(
                        item_id=item3.item_id,
                        quote=q3,
                        char_start=raw3.index(q3),
                        char_end=raw3.index(q3) + len(q3),
                    )
                ],
                actor="统计公报",
            ),
        ],
        stop_reason="done",
    )
    return brief, store


def test_scriptwriter_dual_track_vo_lines(tmp_path: Path) -> None:
    brief, store = _make_sample_brief_and_store(tmp_path)
    script = build_video_script(brief, store)
    assert len(script.chapters) >= 3
    assert len(script.lines) >= 4
    assert all(len(ln.display_text) <= 34 for ln in script.lines)

    vo_path = write_vo_lines(script, tmp_path / "vo_lines.txt")
    content = vo_path.read_text(encoding="utf-8")
    assert "# chapter:" in content
    assert " || " in content


def test_evidence_card_html_and_fallback_capture(tmp_path: Path) -> None:
    brief, store = _make_sample_brief_and_store(tmp_path)
    first_id = brief.claims[0].citations[0].item_id
    item = store.get(first_id)
    html_doc = build_evidence_card_html(
        item,
        "12人被口头通知不能聘用",
        "L1_timeline",
    )
    assert '<mark class="hl">12人被口头通知不能聘用</mark>' in html_doc
    assert "澎湃新闻" in html_doc

    assets = capture_evidence_cards(brief, store, tmp_path / "cards", use_playwright=False)
    assert len(assets) == 3
    for asset in assets.values():
        assert Path(asset.image_path).exists()
        assert asset.capture_mode == "rendered_card"


def test_render_manifest_and_player_html(tmp_path: Path) -> None:
    brief, store = _make_sample_brief_and_store(tmp_path)
    script = build_video_script(brief, store)
    assets = capture_evidence_cards(brief, store, tmp_path / "cards", use_playwright=False)

    timeline = {
        "voice": "male_young_low",
        "sampling_rate": 24000,
        "duration": round(len(script.lines) * 1.5, 3),
        "sentences": [
            {"i": ln.line_id, "text": ln.display_text, "a": round(ln.line_id * 1.5, 3), "b": round((ln.line_id + 1) * 1.5, 3)}
            for ln in script.lines
        ],
    }
    manifest = build_render_manifest(script, timeline, assets)
    assert manifest["duration"] > 0
    assert len(manifest["sentences"]) == len(script.lines)
    assert all(val.startswith("data:image/png;base64,") for val in manifest["images"].values())

    html_player = build_player_html(manifest)
    assert "window.renderAt" in html_player
    assert "CITELINE" in html_player


def test_cli_produce_with_mocked_render(tmp_path: Path, capsys) -> None:
    brief, store = _make_sample_brief_and_store(tmp_path)
    brief_path = tmp_path / "brief.json"
    brief_path.write_text(brief.model_dump_json(indent=2), encoding="utf-8")

    out_dir = tmp_path / "out_video"
    out_dir.mkdir(parents=True, exist_ok=True)
    script = build_video_script(brief, store)
    (out_dir / "vo.wav").write_bytes(b"RIFFdemo")
    (out_dir / "timeline.json").write_text(
        json.dumps(
            {
                "voice": "male_young_low",
                "sampling_rate": 24000,
                "duration": len(script.lines) * 1.2,
                "sentences": [
                    {"i": ln.line_id, "text": ln.display_text, "a": ln.line_id * 1.2, "b": (ln.line_id + 1) * 1.2}
                    for ln in script.lines
                ],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    def _fake_render(manifest, out_mp4: Path, audio_path: Path, **kwargs):
        out_mp4.write_bytes(b"mp4-stub")
        return out_mp4

    with patch("citeline.produce.renderer.render_video", side_effect=_fake_render), patch(
        "citeline.produce.evidence_shot.capture_evidence_cards",
        side_effect=lambda b, s, d, **kw: capture_evidence_cards(b, s, d, use_playwright=False),
    ):
        rc = cli_main(
            [
                "produce",
                "--brief",
                str(brief_path),
                "--data-dir",
                str(tmp_path / "archive"),
                "--out-dir",
                str(out_dir),
                "--skip-tts",
                "--skip-live-shot",
            ]
        )

    assert rc == 0
    captured = capsys.readouterr().out
    payload = json.loads(captured.strip().splitlines()[-1])
    assert payload["topic_id"] == "demo_slice"
    assert (out_dir / "demo_slice.mp4").exists()
    assert (out_dir / "manifest.json").exists()


def test_upstream_timeline_normalization_and_video_url(tmp_path: Path) -> None:
    assert (
        canonicalize_video_url("https://www.bilibili.com/video/BV1UukkzsER8?spm_id_from=333.337")
        == "https://www.bilibili.com/video/BV1UukkzsER8/"
    )
    brief, _ = _make_sample_brief_and_store(tmp_path)
    # Reverse order + duplicate statement should be sorted chronologically and deduplicated
    reversed_claims = list(reversed(brief.claims)) + [brief.claims[0].model_copy(update={"claim_id": "C_DUP"})]
    norm = normalize_claims_timeline(reversed_claims)
    assert [c.depth_level for c in norm] == [
        InvestigationDepth.L1_TIMELINE,
        InvestigationDepth.L2_RULES,
        InvestigationDepth.L3_PUBLIC_DATA,
    ]
    assert [c.claim_id for c in norm] == ["C1", "C2", "C3"]


def test_llm_polish_zero_hallucination_guard(tmp_path: Path) -> None:
    brief, store = _make_sample_brief_and_store(tmp_path)
    script = build_video_script(brief, store)
    assert verify_no_hallucinated_facts(brief.claims, "12名师范生到岗三个月后被口头通知不能聘用。")
    assert not verify_no_hallucinated_facts(brief.claims, "999名师范生到岗后被辞退。")
    assert not verify_no_hallucinated_facts(brief.claims, "这一决定令人震惊。")

    class _MockPolishLLM:
        def complete_json(self, *, system_prompt: str, user_prompt: str) -> dict:
            data = json.loads(user_prompt)
            items = []
            for it in data["items"]:
                if it["idx"] == 1:
                    # Ungrounded number 8888 -> must be rejected and fall back
                    items.append({"idx": it["idx"], "text": "共有8888人受到影响。"})
                else:
                    items.append({"idx": it["idx"], "text": it["draft"]})
            return {"items": items}

    polished = polish_script_with_llm(script, brief.claims, _MockPolishLLM())
    joined = "\n".join(ln.display_text for ln in polished.lines)
    assert "8888" not in joined
    assert len(polished.lines) >= 4


def test_multi_brief_episode_script_and_cli(tmp_path: Path, capsys) -> None:
    brief1, store1 = _make_sample_brief_and_store(tmp_path / "t1")
    brief2 = brief1.model_copy(update={"topic_id": "demo_slice_2", "title": "第二条地方招录核查"})
    ep_script = build_episode_script([(brief1, store1), (brief2, store1)], max_claims_per_topic=2)
    assert len(ep_script.chapters) == 2
    joined = "\n".join(ln.display_text for ln in ep_script.lines)
    assert "欢迎收看本期参考信息" in joined
    assert "第二条地方招录" in joined

    b1_path = tmp_path / "b1.json"
    b2_path = tmp_path / "b2.json"
    b1_path.write_text(brief1.model_dump_json(indent=2), encoding="utf-8")
    b2_path.write_text(brief2.model_dump_json(indent=2), encoding="utf-8")

    out_dir = tmp_path / "ep_out"
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "vo.wav").write_bytes(b"RIFFep")
    (out_dir / "timeline.json").write_text(
        json.dumps(
            {
                "voice": "male_young_low",
                "sampling_rate": 24000,
                "duration": len(ep_script.lines) * 1.0,
                "sentences": [
                    {"i": ln.line_id, "text": ln.display_text, "a": float(ln.line_id), "b": float(ln.line_id + 1)}
                    for ln in ep_script.lines
                ],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    with patch("citeline.produce.renderer.render_video", side_effect=lambda m, p, a, **kw: (p.write_bytes(b"mp4"), p)[1]), patch(
        "citeline.produce.evidence_shot.capture_evidence_cards",
        side_effect=lambda b, s, d, **kw: capture_evidence_cards(b, s, d, use_playwright=False),
    ):
        rc = cli_main(
            [
                "produce",
                "--brief",
                str(b1_path),
                "--brief",
                str(b2_path),
                "--data-dir",
                str(tmp_path / "t1" / "archive"),
                "--out-dir",
                str(out_dir),
                "--skip-tts",
                "--skip-live-shot",
            ]
        )

    assert rc == 0
    payload = json.loads(capsys.readouterr().out.strip().splitlines()[-1])
    assert payload["topic_id"].startswith("ep_")
    assert Path(payload["mp4"]).exists()


def test_structural_news_worthiness_gate_blocks_stale_and_rule_only(tmp_path: Path) -> None:
    from citeline.investigate.factgate import validate_news_worthiness

    brief, store = _make_sample_brief_and_store(tmp_path)
    # Valid recent L1 brief passes when reference_time is near 2026-11-01
    ok, reasons = validate_news_worthiness(
        brief,
        store,
        max_age_days=90,
        reference_time=datetime(2026, 12, 5, tzinfo=timezone.utc),
    )
    assert ok and not reasons

    # Pure L2_rules brief (like an old regulation test file) is structurally blocked
    rule_only = brief.model_copy(update={"claims": [c for c in brief.claims if c.depth_level == InvestigationDepth.L2_RULES]})
    ok_rule, reasons_rule = validate_news_worthiness(
        rule_only,
        store,
        max_age_days=90,
        reference_time=datetime(2026, 12, 5, tzinfo=timezone.utc),
    )
    assert not ok_rule
    assert any("L1_timeline" in r for r in reasons_rule)

    # Stale >90 day old L1 brief is structurally blocked
    ok_stale, reasons_stale = validate_news_worthiness(
        brief,
        store,
        max_age_days=90,
        reference_time=datetime(2027, 6, 1, tzinfo=timezone.utc),
    )
    assert not ok_stale
    assert any("时效阈值" in r for r in reasons_stale)


def test_merged_tts_lines_split_subtitles_proportionally(tmp_path: Path) -> None:
    brief, store = _make_sample_brief_and_store(tmp_path)
    script = build_video_script(brief, store)
    assets = capture_evidence_cards(brief, store, tmp_path / "cards", use_playwright=False)

    vo_path = write_vo_lines(script, tmp_path / "vo_merged.txt", merge_sentences=True)
    vo_lines = [ln for ln in vo_path.read_text(encoding="utf-8").splitlines() if ln.strip() and not ln.startswith("#")]
    assert len(vo_lines) < len(script.lines)
    assert all(ln.tts_group is not None for ln in script.lines)

    timeline = {
        "voice": "female_news_low",
        "sampling_rate": 24000,
        "duration": len(vo_lines) * 3.0,
        "sentences": [
            {"i": idx, "text": ln.split(" || ")[0], "a": idx * 3.0, "b": (idx + 1) * 3.0}
            for idx, ln in enumerate(vo_lines)
        ],
    }
    manifest = build_render_manifest(script, timeline, assets)
    assert len(manifest["sentences"]) == len(script.lines)
    assert manifest["sentences"][0]["a"] == 0.0
    assert manifest["sentences"][-1]["b"] == len(vo_lines) * 3.0


def test_v2_funnel_latest_window_and_retriever_relevance(tmp_path: Path) -> None:
    from citeline.investigate.funnel import detect_resonance
    from citeline.investigate.investigator import ArchiveRuleRetriever

    store = ArchiveStore(tmp_path / "rel_archive")
    old_rule = UnifiedItem.create(
        channel=Channel.GOV,
        actor_level=ActorLevel.CENTRAL_GOV,
        source_name="人民网",
        published_at=datetime(2024, 5, 1, tzinfo=timezone.utc),
        collected_at=datetime(2026, 12, 5, tzinfo=timezone.utc),
        url="https://politics.people.com.cn/old.html",
        raw_text="国务院公布《政务数据共享条例》，要求各级政府加强数据治理与通报。",
    )
    new_news = UnifiedItem.create(
        channel=Channel.NEWS_APP,
        actor_level=ActorLevel.CENTRAL_MEDIA,
        source_name="新华社",
        published_at=datetime(2026, 12, 5, tzinfo=timezone.utc),
        collected_at=datetime(2026, 12, 5, tzinfo=timezone.utc),
        url="https://www.news.cn/tunnel.html",
        raw_text="国务院安委会通报福建沈海高速吉坑隧道火灾事故，决定对查处挂牌督办。",
    )
    store.save(old_rule)
    store.save(new_news)

    clusters = detect_resonance([old_rule, new_news], keywords=("通报",), window_hours=72)
    assert len(clusters) == 1
    assert len(clusters[0].items) == 1
    assert clusters[0].items[0].item_id == new_news.item_id

    retriever = ArchiveRuleRetriever(store)
    hits = retriever.retrieve(query_hints=["国务院", "隧道火灾", "吉坑隧道"], exclude_ids={new_news.item_id})
    assert hits == []


def test_v2_show_profiles_cover_and_wpm_audit(tmp_path: Path) -> None:
    from citeline.produce.cover import build_cover_html, generate_episode_cover
    from citeline.produce.profiles import load_show_profile
    from citeline.produce.scriptwriter import audit_audio_wpm, make_clean_short_label
    from citeline.schema.models import StanceShift

    ref_prof = load_show_profile("reference")
    deep_prof = load_show_profile("deep_dive")
    assert ref_prof.feature_max_claims == 12
    assert deep_prof.include_core_question and deep_prof.include_stance_shifts

    custom_yaml = tmp_path / "custom.yaml"
    custom_yaml.write_text("profile_id: tech_brief\nshow_name: 科技观察\ntts_speed: 0.86\n", encoding="utf-8")
    custom_prof = load_show_profile(custom_yaml)
    assert custom_prof.show_name == "科技观察"

    brief, store = _make_sample_brief_and_store(tmp_path)
    brief = brief.model_copy(
        update={
            "short_label": "紫云师范生",
            "core_question": "为什么到岗三个月才被口头拒聘？",
            "stance_shifts": [
                StanceShift(
                    shift_id="S1",
                    actor="县教育局",
                    early_claim_id="C1",
                    later_claim_id="C2",
                    shift_summary="从录用到岗变为口头拒聘",
                )
            ],
        }
    )
    assert make_clean_short_label(brief) == "紫云师范生"

    deep_script = build_video_script(brief, store, profile=deep_prof)
    joined = "\n".join(ln.display_text for ln in deep_script.lines)
    assert "为什么到岗三个月才被口头拒聘" in joined
    assert "前后对照来看" in joined

    vo_path = write_vo_lines(deep_script, tmp_path / "vo.txt")
    tl_path = tmp_path / "tl.json"
    tl_path.write_text(json.dumps({"duration": 35.0, "sentences": []}), encoding="utf-8")
    audit = audit_audio_wpm(vo_path, tl_path, profile=deep_prof)
    assert audit["wpm"] > 0 and "target_range" in audit

    html_cov = build_cover_html("主标题测试", "副标题测试")
    assert "主标题测试" in html_cov and "副标题测试" in html_cov
    out_cov = generate_episode_cover(tmp_path / "cover.png", "主标题测试", "副标题测试", use_playwright=False)
    assert out_cov.exists()


def test_v21_ugc_source_filter_and_bilibili_clean_script() -> None:
    from citeline.produce.evidence_shot import _highlight_live_page_script
    from citeline.produce.scriptwriter import is_low_credibility_ugc_source

    # Personal unverified Bilibili uploader -> blocked generically
    assert is_low_credibility_ugc_source("B站-随便聊聊", "https://www.bilibili.com/video/BV1xx") is True
    # Licensed media account on Bilibili -> allowed generically
    assert is_low_credibility_ugc_source("B站-闪电新闻", "https://www.bilibili.com/video/BV2xx") is False
    assert is_low_credibility_ugc_source("B站-央视新闻", "https://www.bilibili.com/video/BV3xx") is False
    # Regular news site -> allowed
    assert is_low_credibility_ugc_source("澎湃新闻", "https://www.thepaper.cn/newsDetail_forward_1") is False

    js = _highlight_live_page_script("测试高亮句子", is_bilibili=True)
    assert "white-space: normal !important" in js
    assert ".recommend-list-v1" in js
    assert "getBoundingClientRect" in js


def test_v21_tts_incremental_cache_delta_only(tmp_path: Path) -> None:
    import sys
    from citeline.produce.scriptwriter import synthesize_voiceover

    call_log = tmp_path / "tts_calls.jsonl"
    fake_tts = tmp_path / "fake_tts.py"
    fake_tts.write_text(
        """import argparse, json, wave
from pathlib import Path

p = argparse.ArgumentParser()
p.add_argument("--text-file", required=True)
p.add_argument("--voice")
p.add_argument("--speed")
p.add_argument("--pause-ms", type=int, default=120)
p.add_argument("--out", required=True)
p.add_argument("--timeline", required=True)
a = p.parse_args()

lines = [ln.strip() for ln in Path(a.text_file).read_text(encoding="utf-8").splitlines() if ln.strip() and not ln.startswith("#")]
Path(r"__LOG__").open("a", encoding="utf-8").write(json.dumps({"count": len(lines), "lines": lines}, ensure_ascii=False) + "\\n")

sr = 16000
dur_per = 0.5
sents = []
chunks = []
cur = 0.0
for idx, ln in enumerate(lines):
    n = int(sr * dur_per)
    chunks.append(b"\\x01\\x00" * n)
    sents.append({"a": cur, "b": cur + dur_per, "text": ln.split("||")[0].strip()})
    cur += dur_per
    if idx < len(lines) - 1:
        p_n = int(sr * a.pause_ms / 1000)
        chunks.append(b"\\x00\\x00" * p_n)
        cur += a.pause_ms / 1000

with wave.open(a.out, "wb") as wf:
    wf.setnchannels(1)
    wf.setsampwidth(2)
    wf.setframerate(sr)
    wf.writeframes(b"".join(chunks))
Path(a.timeline).write_text(json.dumps({"duration": cur, "sentences": sents}, ensure_ascii=False), encoding="utf-8")
""".replace("__LOG__", str(call_log)),
        encoding="utf-8",
    )

    vo_file = tmp_path / "vo_lines.txt"
    vo_file.write_text("第一句新闻。 || 第一句新闻。\n第二句新闻。 || 第二句新闻。\n", encoding="utf-8")
    out_wav = tmp_path / "vo.wav"
    out_tl = tmp_path / "timeline.json"
    cache_dir = tmp_path / "tts_cache"

    # Run 1: synthesizes both lines
    synthesize_voiceover(vo_file, out_wav, out_tl, tts_python=sys.executable, tts_script=str(fake_tts), voice="v1", cache_dir=cache_dir)
    # Run 2: edit only line 2 -> must synthesize ONLY 1 line!
    vo_file.write_text("第一句新闻。 || 第一句新闻。\n第二句已修改。 || 第二句已修改。\n", encoding="utf-8")
    synthesize_voiceover(vo_file, out_wav, out_tl, tts_python=sys.executable, tts_script=str(fake_tts), voice="v1", cache_dir=cache_dir)
    # Run 3: no changes -> 0 TTS CLI calls!
    synthesize_voiceover(vo_file, out_wav, out_tl, tts_python=sys.executable, tts_script=str(fake_tts), voice="v1", cache_dir=cache_dir)

    calls = [json.loads(x) for x in call_log.read_text(encoding="utf-8").splitlines() if x.strip()]
    assert [c["count"] for c in calls] == [2, 1]
    tl = json.loads(out_tl.read_text(encoding="utf-8"))
    assert len(tl["sentences"]) == 2
    assert tl["sentences"][1]["text"] == "第二句已修改。"


def test_v21_review_board_and_fast_renderer_state_dedup(tmp_path: Path) -> None:
    from citeline.produce.renderer import compute_frame_states
    from citeline.produce.review_board import generate_review_board_html

    brief, store = _make_sample_brief_and_store(tmp_path)
    script = build_video_script(brief, store)
    assets = capture_evidence_cards(brief, store, tmp_path / "cards", use_playwright=False)

    board_path, summary = generate_review_board_html(script, assets, tmp_path / "review_board.html")
    assert board_path.exists()
    assert summary["total_lines"] == len(script.lines)
    assert "Citeline 静态图文审片板" in board_path.read_text(encoding="utf-8")

    fake_manifest = {
        "duration": 10.0,
        "sentences": [
            {"a": 0.0, "b": 4.0, "text": "第一句"},
            {"a": 4.5, "b": 9.5, "text": "第二句"},
        ],
    }
    frame_keys, unique_keys = compute_frame_states(fake_manifest, fps=30)
    assert len(frame_keys) == 300
    assert len(unique_keys) <= 4


def test_temporal_anchor_l3_priority_nov_beats_oct(tmp_path: Path) -> None:
    store = ArchiveStore(tmp_path / "cpi_archive")
    ts_col = datetime(2026, 12, 9, tzinfo=timezone.utc)
    raw = (
        "2026年11月全国居民消费价格同比上涨0.6%。"
        "2026年11月鲜菜价格同比下降23.6%，猪肉价格同比下降9.0%。"
        "2026年11月CPI环比下降0.2%。"
        "10月份全国工业生产者出厂价格同比上涨5.7%。"
        "10月份装备制造业增加值同比增长10.6%。"
    )
    item = UnifiedItem.create(
        channel=Channel.GOV,
        actor_level=ActorLevel.CENTRAL_GOV,
        source_name="国家统计局",
        published_at=datetime(2026, 12, 9, tzinfo=timezone.utc),
        collected_at=ts_col,
        url="https://stats.gov.cn/cpi",
        raw_text=raw,
    )
    store.save(item)

    def _cit(q: str) -> list[CitationSpan]:
        return [CitationSpan(item_id=item.item_id, quote=q, char_start=raw.index(q), char_end=raw.index(q) + len(q))]

    brief = InvestigationBrief(
        topic_id="cpi_nov",
        title="2026年11月CPI同比上涨0.6%",
        claims=[
            FactClaim(
                claim_id="C1",
                statement="国家统计局数据显示，2026年11月全国居民消费价格同比上涨0.6%。",
                depth_level=InvestigationDepth.L1_TIMELINE,
                citations=_cit("2026年11月全国居民消费价格同比上涨0.6%"),
                event_time=datetime(2026, 11, 30, tzinfo=timezone.utc),
                actor="国家统计局",
            ),
            FactClaim(
                claim_id="C_OCT1",
                statement="10月份全国工业生产者出厂价格同比上涨5.7%。",
                depth_level=InvestigationDepth.L3_PUBLIC_DATA,
                citations=_cit("10月份全国工业生产者出厂价格同比上涨5.7%"),
                event_time=datetime(2026, 10, 31, tzinfo=timezone.utc),
                actor="国家统计局",
            ),
            FactClaim(
                claim_id="C_OCT2",
                statement="10月份装备制造业增加值同比增长10.6%。",
                depth_level=InvestigationDepth.L3_PUBLIC_DATA,
                citations=_cit("10月份装备制造业增加值同比增长10.6%"),
                event_time=datetime(2026, 10, 31, tzinfo=timezone.utc),
                actor="国家统计局",
            ),
            FactClaim(
                claim_id="C_NOV1",
                statement="2026年11月鲜菜价格同比下降23.6%，猪肉价格同比下降9.0%。",
                depth_level=InvestigationDepth.L3_PUBLIC_DATA,
                citations=_cit("2026年11月鲜菜价格同比下降23.6%，猪肉价格同比下降9.0%"),
                event_time=datetime(2026, 11, 30, tzinfo=timezone.utc),
                actor="国家统计局",
            ),
            FactClaim(
                claim_id="C_NOV2",
                statement="2026年11月CPI环比下降0.2%。",
                depth_level=InvestigationDepth.L3_PUBLIC_DATA,
                citations=_cit("2026年11月CPI环比下降0.2%"),
                event_time=datetime(2026, 11, 30, tzinfo=timezone.utc),
                actor="国家统计局",
            ),
        ],
        stop_reason="done",
    )
    script = build_video_script(brief, store, include_intro_outro=False)
    joined = "\n".join(ln.display_text for ln in script.lines)
    assert "23.6%" in joined
    assert "0.2%" in joined
    assert "10月份" not in joined


def test_empty_meta_filter_and_inverted_pyramid_l3_lead_promotion(tmp_path: Path) -> None:
    store = ArchiveStore(tmp_path / "med_archive")
    ts_col = datetime(2026, 12, 9, tzinfo=timezone.utc)
    raw = (
        "2026年1至11月，全国339个统筹地区医保部门累计向各定点医药机构预付医保基金927亿元。"
        "某首席统计师对2026年11月份数据进行解读。"
        "医保基金预付制度支持医院更灵活地调配资金，确保患者得到及时有效的治疗。"
        "医保基金预付制度确保定点医药机构能够及时支付药品耗材采购款，对其良性运营予以保障。"
    )
    item = UnifiedItem.create(
        channel=Channel.GOV,
        actor_level=ActorLevel.CENTRAL_GOV,
        source_name="国家医保局",
        published_at=datetime(2026, 12, 9, tzinfo=timezone.utc),
        collected_at=ts_col,
        url="https://nhsa.gov.cn/med",
        raw_text=raw,
    )
    store.save(item)

    def _cit(q: str) -> list[CitationSpan]:
        return [CitationSpan(item_id=item.item_id, quote=q, char_start=raw.index(q), char_end=raw.index(q) + len(q))]

    brief = InvestigationBrief(
        topic_id="med_prepay",
        title="2026年前11个月医保基金预付927亿元",
        claims=[
            FactClaim(
                claim_id="C_META",
                statement="某首席统计师对2026年11月份数据进行解读。",
                depth_level=InvestigationDepth.L1_TIMELINE,
                citations=_cit("某首席统计师对2026年11月份数据进行解读"),
                actor="统计师",
            ),
            FactClaim(
                claim_id="C_SLOGAN1",
                statement="医保基金预付制度支持医院更灵活地调配资金，确保患者得到及时有效的治疗。",
                depth_level=InvestigationDepth.L1_TIMELINE,
                citations=_cit("医保基金预付制度支持医院更灵活地调配资金，确保患者得到及时有效的治疗"),
                actor="国家医保局",
            ),
            FactClaim(
                claim_id="C_SLOGAN2",
                statement="医保基金预付制度确保定点医药机构能够及时支付药品耗材采购款，对其良性运营予以保障。",
                depth_level=InvestigationDepth.L1_TIMELINE,
                citations=_cit("医保基金预付制度确保定点医药机构能够及时支付药品耗材采购款，对其良性运营予以保障"),
                actor="国家医保局",
            ),
            FactClaim(
                claim_id="C_CORE",
                statement="2026年1至11月，全国339个统筹地区医保部门累计向各定点医药机构预付医保基金927亿元。",
                depth_level=InvestigationDepth.L3_PUBLIC_DATA,
                citations=_cit("2026年1至11月，全国339个统筹地区医保部门累计向各定点医药机构预付医保基金927亿元"),
                event_time=datetime(2026, 12, 9, tzinfo=timezone.utc),
                actor="国家医保局",
            ),
        ],
        stop_reason="done",
    )
    script = build_video_script(brief, store, include_intro_outro=False)
    joined = "\n".join(ln.display_text for ln in script.lines)
    # Empty meta sentence must be filtered out
    assert "进行解读" not in joined
    # Robotic bridge must not appear in reference profile
    assert "从公开数据来看" not in joined
    # Inverted pyramid: core L3 headline fact (927亿元) must lead BEFORE generic slogans
    assert script.lines[0].claim_id == "C_CORE"
    assert "927亿元" in joined


def test_no_hanging_quote_breaks_and_clean_episode_transitions(tmp_path: Path) -> None:
    store = ArchiveStore(tmp_path / "quote_archive")
    ts_col = datetime(2026, 12, 9, tzinfo=timezone.utc)
    raw = (
        "国家电网2027届高校毕业生第一批招聘笔试结束后，多名网友在社交平台发帖称，"
        "培训机构考前向付费学员发放的加密题库，与本次电工类专业笔试真题高度重合。"
        "网友发帖称，培训机构加密题库中部分题干与本次电工类专业笔试真题完全一致。"
    )
    item = UnifiedItem.create(
        channel=Channel.NEWS_APP,
        actor_level=ActorLevel.COMMERCIAL_MEDIA,
        source_name="澎湃新闻",
        published_at=datetime(2026, 12, 9, tzinfo=timezone.utc),
        collected_at=ts_col,
        url="https://example.com/grid",
        raw_text=raw,
    )
    store.save(item)
    q1 = "国家电网2027届高校毕业生第一批招聘笔试结束后，多名网友在社交平台发帖称，培训机构考前向付费学员发放的加密题库，与本次电工类专业笔试真题高度重合。"
    q2 = "网友发帖称，培训机构加密题库中部分题干与本次电工类专业笔试真题完全一致。"

    b1 = InvestigationBrief(
        topic_id="t1",
        title="精准惩治新型隐性腐败 最高检发布典型案例",
        claims=[
            FactClaim(
                claim_id="C1",
                statement=q1,
                depth_level=InvestigationDepth.L1_TIMELINE,
                citations=[CitationSpan(item_id=item.item_id, quote=q1, char_start=0, char_end=len(q1))],
                event_time=datetime(2026, 12, 8, tzinfo=timezone.utc),
                actor="网友",
            ),
            FactClaim(
                claim_id="C2",
                statement=q2,
                depth_level=InvestigationDepth.L1_TIMELINE,
                citations=[CitationSpan(item_id=item.item_id, quote=q2, char_start=raw.index(q2), char_end=raw.index(q2) + len(q2))],
                event_time=datetime(2026, 12, 8, tzinfo=timezone.utc),
                actor="网友",
            ),
        ],
        stop_reason="done",
    )
    b2 = b1.model_copy(update={"topic_id": "t2", "title": "能源早报｜某油田正式投产"})
    b3 = b1.model_copy(update={"topic_id": "t3", "title": "第三条公共政策进展"})

    ep = build_episode_script([(b1, store), (b2, store), (b3, store)], max_claims_per_topic=4)
    vo_path = write_vo_lines(ep, tmp_path / "vo_clean.txt", merge_sentences=True)
    vo_lines = [ln.split(" || ")[0].strip() for ln in vo_path.read_text(encoding="utf-8").splitlines() if ln.strip() and not ln.startswith("#")]
    joined = "\n".join(vo_lines)

    # No hanging quote verb right before sentence-ending period
    for vln in vo_lines:
        assert not vln.endswith(("发帖称。", "回应称。", "表示。", "指出。", "透露。")), f"Hanging quote break: {vln}"
    # Cleaned column prefix & double-column space
    assert "能源早报｜" not in joined
    assert "某油田正式投产" in joined
    assert "精准惩治新型隐性腐败，最高检发布典型案例" in joined
    # No verbatim repetition of boilerplate transition
    assert joined.count("再来看下一条消息，") == 0


def test_story_level_llm_composer_evidence_binding_and_hallucination_fallback(tmp_path: Path) -> None:
    from citeline.schema.models import VisualDataCardSpec

    store = ArchiveStore(tmp_path / "llm_archive")
    ts_col = datetime(2026, 12, 9, tzinfo=timezone.utc)
    raw_a = "2026年11月全国居民消费价格同比上涨0.6%，城市上涨0.7%。"
    raw_b = "2026年11月鲜菜价格同比下降23.6%，猪肉价格同比下降9.0%。"
    item_a = UnifiedItem.create(
        channel=Channel.GOV,
        actor_level=ActorLevel.CENTRAL_GOV,
        source_name="国家统计局",
        published_at=datetime(2026, 12, 9, tzinfo=timezone.utc),
        collected_at=ts_col,
        url="https://stats.gov.cn/a",
        raw_text=raw_a,
    )
    item_b = UnifiedItem.create(
        channel=Channel.NEWS_APP,
        actor_level=ActorLevel.CENTRAL_MEDIA,
        source_name="新华社",
        published_at=datetime(2026, 12, 9, tzinfo=timezone.utc),
        collected_at=ts_col,
        url="https://news.cn/b",
        raw_text=raw_b,
    )
    store.save(item_a)
    store.save(item_b)

    brief1 = InvestigationBrief(
        topic_id="story1",
        title="2026年11月CPI同比上涨0.6%",
        claims=[
            FactClaim(
                claim_id="C1",
                statement="国家统计局数据显示，2026年11月全国居民消费价格同比上涨0.6%，城市上涨0.7%。",
                depth_level=InvestigationDepth.L1_TIMELINE,
                citations=[
                    CitationSpan(item_id=item_a.item_id, quote=raw_a, char_start=0, char_end=len(raw_a)),
                    CitationSpan(item_id=item_b.item_id, quote=raw_b, char_start=0, char_end=len(raw_b)),
                ],
                event_time=datetime(2026, 11, 30, tzinfo=timezone.utc),
                actor="国家统计局",
            ),
            FactClaim(
                claim_id="C2",
                statement="2026年11月鲜菜价格同比下降23.6%，猪肉价格同比下降9.0%。",
                depth_level=InvestigationDepth.L3_PUBLIC_DATA,
                citations=[
                    CitationSpan(item_id=item_a.item_id, quote=raw_a, char_start=0, char_end=len(raw_a)),
                    CitationSpan(item_id=item_b.item_id, quote=raw_b, char_start=0, char_end=len(raw_b)),
                ],
                event_time=datetime(2026, 11, 30, tzinfo=timezone.utc),
                actor="国家统计局",
            ),
        ],
        visual_cards=[
            VisualDataCardSpec(
                card_id="VC_CPI",
                card_type="bar_chart",
                title="11月CPI分项变化",
                source_attribution="国家统计局",
                supporting_claim_ids=["C2"],
            )
        ],
        stop_reason="done",
    )
    brief2 = InvestigationBrief(
        topic_id="story2",
        title="第二条价格监测消息",
        claims=[
            FactClaim(
                claim_id="D1",
                statement="2026年11月城市消费价格上涨0.7%。",
                depth_level=InvestigationDepth.L1_TIMELINE,
                citations=[CitationSpan(item_id=item_a.item_id, quote=raw_a, char_start=0, char_end=len(raw_a))],
                event_time=datetime(2026, 11, 30, tzinfo=timezone.utc),
                actor="国家统计局",
            ),
        ],
        stop_reason="done",
    )

    ep_script = build_episode_script([(brief1, store), (brief2, store)])

    class _MockStoryComposerLLM:
        def __init__(self) -> None:
            self.calls = 0

        def complete_json(self, *, system_prompt: str, user_prompt: str) -> dict:
            self.calls += 1
            payload = json.loads(user_prompt)
            if payload["position"] == "first":
                return {
                    "lines": [
                        {"claim_id": "C1", "text": "欢迎收看本期参考信息，宏观物价方面，11月全国CPI同比上涨0.6%。"},
                        {"claim_id": "C2", "text": "分项对比看，11月鲜菜价格同比下降23.6%，猪肉价格同比下降9.0%。"},
                    ]
                }
            # Second story hallucinates ungrounded number 9999 -> must fall back cleanly!
            return {
                "lines": [
                    {"claim_id": "D1", "text": "最新监测显示，9999家门店同步调价。"},
                    {"claim_id": "D1", "text": "城市消费价格上涨0.7%。"},
                ]
            }

    mock_llm = _MockStoryComposerLLM()
    composed = polish_script_with_llm(
        ep_script,
        brief1.claims + brief2.claims,
        mock_llm,
        briefs=[brief1, brief2],
        stores=[store, store],
    )
    assert mock_llm.calls == 2
    # Shot grammar preserved: opening host_center, lead news_photo, beat 2 editorial_clipping, closing host_center
    assert composed.lines[0].shot_type == "host_center"
    assert any(ln.shot_type == "news_photo" and ln.chapter_id == "ep_t1" for ln in composed.lines)
    assert composed.lines[-1].shot_type == "host_center"

    # Story 1 beat 2 bound to C2: best citation re-bound to item_b (新华社) and visual_card_id preserved
    c2_lines = [ln for ln in composed.lines if ln.chapter_id == "ep_t1" and ln.claim_id == "C2"]
    assert c2_lines
    assert all(ln.shot_type == "editorial_clipping" for ln in c2_lines)
    assert all(ln.evidence_item_id == item_b.item_id for ln in c2_lines)
    assert all(ln.visual_card_id == "VC_CPI" for ln in c2_lines)

    # Story 2 hallucination rejected and fell back to deterministic lines
    ep_t2_text = "\n".join(ln.display_text for ln in composed.lines if ln.chapter_id == "ep_t2")
    assert "9999" not in ep_t2_text
    assert "0.7%" in ep_t2_text


def test_exact_span_reanchoring_and_tie_continuity_prevents_underline_mismatch(tmp_path: Path) -> None:
    """When a multi-citation claim has a truncated quote or tie-score follow-up clause,
    highlight_quote must re-anchor to the exact verbatim raw_text span (or preserve continuity)
    and capture_evidence_cards(..., script=script) must materialize that exact card key.
    """
    from citeline.produce.evidence_shot import capture_evidence_cards, make_asset_key

    store = ArchiveStore(tmp_path / "reanchor_archive")
    ts_col = datetime(2026, 12, 9, tzinfo=timezone.utc)
    raw = (
        "工业消费品价格上涨2.9%，涨幅比上月回落0.2个百分点。"
        "工业消费品中，汽油价格上涨23.7%，涨幅比上月扩大1.3个百分点；"
        "数据存储设备、平板电脑价格分别上涨40.3%和27.6%。"
        "食品价格下降3.7%，降幅比上月扩大0.8个百分点。"
        "食品中，鲜菜价格下降23.6%，降幅比上月扩大6.7个百分点，影响CPI同比下降约0.47个百分点。"
    )
    item = UnifiedItem.create(
        channel=Channel.NEWS_APP,
        actor_level=ActorLevel.CENTRAL_MEDIA,
        source_name="中国新闻网",
        published_at=datetime(2026, 12, 9, tzinfo=timezone.utc),
        collected_at=ts_col,
        url="https://example.com/cpi-detail",
        raw_text=raw,
    )
    store.save(item)

    def _span(q: str) -> CitationSpan:
        idx = raw.index(q)
        return CitationSpan(item_id=item.item_id, quote=q, char_start=idx, char_end=idx + len(q))

    brief = InvestigationBrief(
        topic_id="cpi_reanchor",
        title="2026年11月CPI同比上涨0.6%",
        claims=[
            FactClaim(
                claim_id="C_FOOD",
                statement="食品价格同比下降3.7%，降幅比上月扩大0.8个百分点；其中鲜菜价格下降23.6%，影响CPI同比下降约0.47个百分点。",
                depth_level=InvestigationDepth.L3_PUBLIC_DATA,
                citations=[
                    _span("食品价格下降3.7%，降幅比上月扩大0.8个百分点"),
                    _span("鲜菜价格下降23.6%，降幅比上月扩大6.7个百分点"),
                ],
                event_time=datetime(2026, 11, 30, tzinfo=timezone.utc),
                actor="国家统计局",
            ),
            FactClaim(
                claim_id="C_IND",
                statement="工业消费品价格同比上涨2.9%，其中汽油价格上涨23.7%，数据存储设备、平板电脑价格分别上涨40.3%和27.6%。",
                depth_level=InvestigationDepth.L3_PUBLIC_DATA,
                citations=[
                    _span("工业消费品价格上涨2.9%，涨幅比上月回落0.2个百分点"),
                    _span("数据存储设备、平板电脑价格分别上涨40.3%和27.6%"),
                ],
                event_time=datetime(2026, 11, 30, tzinfo=timezone.utc),
                actor="国家统计局",
            ),
        ],
        stop_reason="done",
    )

    script = build_video_script(brief, store, include_intro_outro=False)
    impact_lines = [ln for ln in script.lines if "0.47个百分点" in ln.display_text]
    gas_lines = [ln for ln in script.lines if "23.7%" in ln.display_text]
    assert impact_lines, "Expected 0.47个百分点 clause"
    assert gas_lines, "Expected 汽油 23.7% clause"
    # Must NOT fall back to 食品价格下降3.7% or 工业消费品价格上涨2.9%!
    assert "0.47个百分点" in (impact_lines[0].highlight_quote or "")
    assert "食品价格下降3.7%" not in (impact_lines[0].highlight_quote or "")
    assert "23.7%" in (gas_lines[0].highlight_quote or "")
    assert "工业消费品价格上涨2.9%" not in (gas_lines[0].highlight_quote or "")

    # Capture engine with script=script must produce asset cards for the re-anchored highlight quotes
    assets = capture_evidence_cards(
        brief,
        store,
        tmp_path / "cards",
        use_playwright=False,
        script=script,
    )
    impact_key = make_asset_key(impact_lines[0].evidence_item_id or "", impact_lines[0].highlight_quote or "")
    gas_key = make_asset_key(gas_lines[0].evidence_item_id or "", gas_lines[0].highlight_quote or "")
    assert impact_key in assets
    assert gas_key in assets

