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
    highlight_assets = {k: v for k, v in assets.items() if not k.startswith("clean_")}
    clean_assets = {k: v for k, v in assets.items() if k.startswith("clean_")}
    assert len(highlight_assets) == 3
    assert len(clean_assets) == 3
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
    vo_tmp = write_vo_lines(script, tmp_path / "mock_vo_single.txt")
    vo_entries = [ln for ln in vo_tmp.read_text(encoding="utf-8").splitlines() if ln.strip() and not ln.strip().startswith("#")]
    (out_dir / "vo.wav").write_bytes(b"RIFFdemo")
    (out_dir / "timeline.json").write_text(
        json.dumps(
            {
                "voice": "male_young_low",
                "sampling_rate": 24000,
                "duration": len(vo_entries) * 1.2,
                "sentences": [
                    {"i": idx, "text": txt.split(" || ")[0], "a": idx * 1.2, "b": (idx + 1) * 1.2}
                    for idx, txt in enumerate(vo_entries)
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
                "--skip-approval-check",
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
    vo_ep_tmp = write_vo_lines(ep_script, tmp_path / "mock_vo_ep.txt")
    vo_ep_entries = [ln for ln in vo_ep_tmp.read_text(encoding="utf-8").splitlines() if ln.strip() and not ln.strip().startswith("#")]
    (out_dir / "vo.wav").write_bytes(b"RIFFep")
    (out_dir / "timeline.json").write_text(
        json.dumps(
            {
                "voice": "male_young_low",
                "sampling_rate": 24000,
                "duration": len(vo_ep_entries) * 1.0,
                "sentences": [
                    {"i": idx, "text": txt.split(" || ")[0], "a": float(idx), "b": float(idx + 1)}
                    for idx, txt in enumerate(vo_ep_entries)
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
                "--max-claims",
                "2",
                "--skip-tts",
                "--skip-live-shot",
                "--skip-approval-check",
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
    from citeline.produce.cover import build_cover_html, generate_episode_cover, generate_episode_covers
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

    html_cov = build_cover_html("主标题测试", "副标题测试", aspect_ratio="16:9")
    assert "主标题测试" in html_cov and "副标题测试" in html_cov and "width: 1920px;" in html_cov
    html_cov_43 = build_cover_html("主标题测试", "副标题测试", aspect_ratio="4:3")
    assert "主标题测试" in html_cov_43 and "width: 1440px;" in html_cov_43
    out_cov = generate_episode_cover(tmp_path / "cover.png", "主标题测试", "副标题测试", use_playwright=False)
    assert out_cov.exists()
    out_169, out_43 = generate_episode_covers(
        tmp_path / "dual_cover.png", "主标题测试", "副标题测试", use_playwright=False
    )
    assert out_169.exists() and out_43.exists() and out_43.name == "dual_cover_4x3.png"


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
    chunks.append(b"\\x00\\x10" * n)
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


def test_six_and_seven_story_episode_chapter_ordinals_compact_labels_and_adaptive_bar(tmp_path: Path) -> None:
    base_brief, store = _make_sample_brief_and_store(tmp_path / "cap_arch")
    long_titles = [
        "国家统计局：2026年11月份全国居民消费价格同比上涨0.6%",
        "关于推进县域医疗卫生服务体系高质量发展的实施意见",
        "跨境芯片出口管制新规引发全球产业链重构争议",
        "多地新能源车险定价规则调整与车主保费变化调查",
        "最高检发布金融领域新型隐性腐败职务犯罪典型案例",
        "地方国企债务置换进度与财政预算约束机制核查",
        "城市老旧小区加装电梯补贴标准与业主分摊机制纠纷",
    ]
    pairs = [
        (
            base_brief.model_copy(
                update={
                    "topic_id": f"cap_t{idx + 1}",
                    "title": title,
                    "short_label": None,
                }
            ),
            store,
        )
        for idx, title in enumerate(long_titles)
    ]

    ep6 = build_episode_script(pairs[:6], max_claims_per_topic=1)
    assert len(ep6.chapters) == 6
    assert [ch.label.split("·", 1)[0] for ch in ep6.chapters] == ["一", "二", "三", "四", "五", "六"]
    for ch in ep6.chapters:
        short_part = ch.label.split("·", 1)[1]
        assert 2 <= len(short_part) <= 7

    ep7 = build_episode_script(pairs, max_claims_per_topic=1)
    assert len(ep7.chapters) == 7
    assert [ch.label.split("·", 1)[0] for ch in ep7.chapters] == ["一", "二", "三", "四", "五", "六", "七"]
    for ch in ep7.chapters:
        short_part = ch.label.split("·", 1)[1]
        assert 2 <= len(short_part) <= 7

    assets = capture_evidence_cards(base_brief, store, tmp_path / "cap_cards", use_playwright=False)
    timeline = {
        "duration": float(len(ep7.lines)),
        "sentences": [
            {"i": ln.line_id, "text": ln.display_text, "a": float(ln.line_id), "b": float(ln.line_id + 1)}
            for ln in ep7.lines
        ],
    }
    manifest = build_render_manifest(ep7, timeline, assets)
    player_html = build_player_html(manifest)
    assert "spans.length >= 8 ? 16 : (spans.length >= 7 ? 18 : (spans.length >= 5 ? 21 : 24))" in player_html
    assert "segW < 180 ? Math.min(baseFontPx, 17) : baseFontPx" in player_html


def test_sync_script_from_vo_lines_supports_line_additions_and_deletions(tmp_path: Path) -> None:
    from citeline.produce.scriptwriter import ScriptLine, VideoScript, sync_script_from_vo_lines

    orig = VideoScript(
        topic_id="sync_ep",
        title="同步测试",
        chapters=[
            {"chapter_id": "ep_t1", "label": "一·医保结算", "title": "医保跨省结算"},
            {"chapter_id": "ep_t2", "label": "二·汽车出口", "title": "汽车出口破千万"},
        ],
        lines=[
            ScriptLine(
                line_id=0, chapter_id="ep_t1", claim_id="C1",
                display_text="欢迎收看本期引线简报", spoken_text="欢迎收看本期引线简报",
                shot_type="host_center", tts_group=0,
            ),
            ScriptLine(
                line_id=1, chapter_id="ep_t1", claim_id="C1",
                display_text="全国跨省异地就医直接结算3.4亿人次", spoken_text="全国跨省异地就医直接结算3.4亿人次",
                evidence_item_id="item_med", highlight_quote="直接结算3.4亿人次",
                shot_type="editorial_clipping", tts_group=1,
            ),
            ScriptLine(
                line_id=2, chapter_id="ep_t2", claim_id="C2",
                display_text="我国汽车出口1030.3万辆", spoken_text="我国汽车出口1030.3万辆",
                evidence_item_id="item_auto", highlight_quote="汽车出口1030.3万辆",
                shot_type="editorial_clipping", tts_group=2,
            ),
            ScriptLine(
                line_id=3, chapter_id="ep_t2", claim_id="C2",
                display_text="好的，本期引线简报就是这些，我们下期再见", spoken_text="好的，本期引线简报就是这些，我们下期再见",
                shot_type="host_center", tts_group=3,
            ),
        ],
    )
    # Web AI adds 2 extra lines (4 -> 6 lines total) across chapters
    vo_path = tmp_path / "vo_lines.txt"
    vo_path.write_text(
        "# topic: sync_ep\n"
        "# title: 同步测试\n"
        "# chapter: ep_t1\n"
        "欢迎收看本期引线简报，先看医保。 || 欢迎收看本期引线简报，先看医保。\n"
        "全国跨省异地就医直接结算3.4亿人次。 || 全国跨省异地就医直接结算3.4亿人次。\n"
        "医保钱包2.0上线后，跨省共济持续减轻群众垫付压力。 || 医保钱包2.0上线后，跨省共济持续减轻群众垫付压力。\n"
        "# chapter: ep_t2\n"
        "我国汽车出口1030.3万辆。 || 我国汽车出口1030.3万辆。\n"
        "出口结构正加速向新能源转型。 || 出口结构正加速向新能源转型。\n"
        "好的，本期引线简报就是这些，我们下期再见。 || 好的，本期引线简报就是这些，我们下期再见。\n",
        encoding="utf-8",
    )

    synced = sync_script_from_vo_lines(orig, vo_path)
    gids = sorted({ln.tts_group for ln in synced.lines})
    # Must map 1-to-1 to all 6 vo_lines entries (0..5), never silently skipping sync!
    assert gids == [0, 1, 2, 3, 4, 5]
    # Added line in ep_t1 (gid=2) inherits ep_t1 evidence card; added line in ep_t2 (gid=4) inherits ep_t2 card
    assert all(ln.chapter_id == "ep_t1" and ln.evidence_item_id == "item_med" for ln in synced.lines if ln.tts_group == 2)
    assert all(ln.chapter_id == "ep_t2" and ln.evidence_item_id == "item_auto" for ln in synced.lines if ln.tts_group == 4)
    assert synced.lines[0].shot_type == "host_center"
    assert synced.lines[-1].shot_type == "host_center"


def test_sync_vo_lines_reanchors_from_brief_claims(tmp_path: Path) -> None:
    from citeline.produce.scriptwriter import ScriptLine, VideoScript, sync_script_from_vo_lines

    store = ArchiveStore(tmp_path / "reanchor_brief_arch")
    ts = datetime(2026, 12, 9, tzinfo=timezone.utc)
    raw1 = "检察机关通报称，某国企原负责人通过影子公司非法获利520万元。"
    raw9 = "在另一起典型案例中，某地电气公司通过虚构业务合同套现1280万元，法院判处主犯有期徒刑十年。"
    item1 = UnifiedItem.create(
        channel=Channel.GOV,
        actor_level=ActorLevel.CENTRAL_GOV,
        source_name="最高检发布",
        published_at=ts,
        collected_at=ts,
        url="https://example.com/case1",
        raw_text=raw1,
    )
    item9 = UnifiedItem.create(
        channel=Channel.NEWS_APP,
        actor_level=ActorLevel.CENTRAL_MEDIA,
        source_name="新华社",
        published_at=ts,
        collected_at=ts,
        url="https://example.com/case9",
        raw_text=raw9,
    )
    store.save(item1)
    store.save(item9)

    q1 = "某国企原负责人通过影子公司非法获利520万元"
    q9 = "某地电气公司通过虚构业务合同套现1280万元，法院判处主犯有期徒刑十年"
    brief = InvestigationBrief(
        topic_id="topic_cases",
        title="最高检发布新型隐性腐败典型案例",
        claims=[
            FactClaim(
                claim_id="C1",
                statement=raw1,
                depth_level=InvestigationDepth.L1_TIMELINE,
                citations=[CitationSpan(item_id=item1.item_id, quote=q1, char_start=raw1.index(q1), char_end=raw1.index(q1) + len(q1))],
                event_time=datetime(2026, 12, 8, tzinfo=timezone.utc),
                actor="最高检",
            ),
            FactClaim(
                claim_id="C9",
                statement=raw9,
                depth_level=InvestigationDepth.L1_TIMELINE,
                citations=[CitationSpan(item_id=item9.item_id, quote=q9, char_start=raw9.index(q9), char_end=raw9.index(q9) + len(q9))],
                event_time=datetime(2026, 12, 9, tzinfo=timezone.utc),
                actor="人民法院",
            ),
        ],
        stop_reason="done",
    )

    # Initial script only picked C1 (item1); C9 was in brief.claims but not in script.lines
    orig = VideoScript(
        topic_id="ep_cases",
        title="典型案例播报",
        chapters=[{"chapter_id": "ep_t1", "label": "一·典型案例", "title": brief.title}],
        lines=[
            ScriptLine(
                line_id=0, chapter_id="ep_t1", claim_id="C1",
                display_text="欢迎收看本期引线简报", spoken_text="欢迎收看本期引线简报",
                evidence_item_id=item1.item_id, highlight_quote=q1, source_name="最高检发布",
                shot_type="host_center", tts_group=0,
            ),
            ScriptLine(
                line_id=1, chapter_id="ep_t1", claim_id="C1",
                display_text="某国企原负责人通过影子公司非法获利520万元",
                spoken_text="某国企原负责人通过影子公司非法获利520万元",
                evidence_item_id=item1.item_id, highlight_quote=q1, source_name="最高检发布",
                shot_type="editorial_clipping", tts_group=1,
            ),
            ScriptLine(
                line_id=2, chapter_id="ep_t1", claim_id="C1",
                display_text="好的，本期引线简报就是这些，我们下期再见",
                spoken_text="好的，本期引线简报就是这些，我们下期再见",
                evidence_item_id=item1.item_id, source_name="最高检发布",
                shot_type="host_center", tts_group=2,
            ),
        ],
    )

    vo_path = tmp_path / "vo_lines.txt"
    vo_path.write_text(
        "# chapter: ep_t1\n"
        "欢迎收看本期引线简报。 || 欢迎收看本期引线简报。\n"
        "某国企原负责人通过影子公司非法获利520万元。 || 某国企原负责人通过影子公司非法获利520万元。\n"
        "某地电气公司通过虚构业务合同套现1280万元，法院判处主犯有期徒刑十年。 || 某地电气公司通过虚构业务合同套现1280万元，法院判处主犯有期徒刑十年。\n"
        "好的，本期引线简报就是这些，我们下期再见。 || 好的，本期引线简报就是这些，我们下期再见。\n",
        encoding="utf-8",
    )

    synced = sync_script_from_vo_lines(orig, vo_path, briefs_and_stores=[(brief, store)])
    c9_lines = [ln for ln in synced.lines if ln.tts_group == 2]
    assert c9_lines
    assert all(ln.claim_id == "C9" for ln in c9_lines)
    assert all(ln.evidence_item_id == item9.item_id for ln in c9_lines)
    assert all(ln.source_name == "新华社" for ln in c9_lines)
    assert all(ln.shot_type == "editorial_clipping" for ln in c9_lines)
    assert any("1280万元" in (ln.highlight_quote or "") for ln in c9_lines)
    assert all("520万元" not in (ln.highlight_quote or "") for ln in c9_lines)


def test_sync_vo_lines_unmatched_falls_back_to_context_clean(tmp_path: Path) -> None:
    from citeline.produce.scriptwriter import ScriptLine, VideoScript, sync_script_from_vo_lines

    brief, store = _make_sample_brief_and_store(tmp_path / "unmatched_arch")
    first_item_id = brief.claims[0].citations[0].item_id
    first_quote = brief.claims[0].citations[0].quote

    orig = VideoScript(
        topic_id="ep_clean",
        title="洁净兜底测试",
        chapters=[{"chapter_id": "ep_t1", "label": "一·招录争议", "title": brief.title}],
        lines=[
            ScriptLine(
                line_id=0, chapter_id="ep_t1", claim_id="C1",
                display_text="欢迎收看本期引线简报", spoken_text="欢迎收看本期引线简报",
                evidence_item_id=first_item_id, highlight_quote=first_quote, source_name="澎湃新闻",
                shot_type="host_center", tts_group=0,
            ),
            ScriptLine(
                line_id=1, chapter_id="ep_t1", claim_id="C1",
                display_text="21名师范生完成招聘流程后到岗，12人被口头通知不能聘用",
                spoken_text="21名师范生完成招聘流程后到岗，12人被口头通知不能聘用",
                evidence_item_id=first_item_id, highlight_quote=first_quote, source_name="澎湃新闻",
                shot_type="editorial_clipping", tts_group=1,
            ),
            ScriptLine(
                line_id=2, chapter_id="ep_t1", claim_id="C1",
                display_text="好的，本期引线简报就是这些，我们下期再见",
                spoken_text="好的，本期引线简报就是这些，我们下期再见",
                evidence_item_id=first_item_id, source_name="澎湃新闻",
                shot_type="host_center", tts_group=2,
            ),
        ],
    )

    vo_path = tmp_path / "vo_lines.txt"
    vo_path.write_text(
        "# chapter: ep_t1\n"
        "欢迎收看本期引线简报。 || 欢迎收看本期引线简报。\n"
        "21名师范生完成招聘流程后到岗，12人被口头通知不能聘用。 || 21名师范生完成招聘流程后到岗，12人被口头通知不能聘用。\n"
        "从长远来看，基层治理仍需进一步明确权责边界。 || 从长远来看，基层治理仍需进一步明确权责边界。\n"
        "好的，本期引线简报就是这些，我们下期再见。 || 好的，本期引线简报就是这些，我们下期再见。\n",
        encoding="utf-8",
    )

    synced = sync_script_from_vo_lines(orig, vo_path, briefs_and_stores=[(brief, store)])
    summary_lines = [ln for ln in synced.lines if ln.tts_group == 2]
    assert summary_lines
    for ln in summary_lines:
        assert ln.shot_type == "context_clean"
        assert ln.highlight_quote is None
        assert ln.evidence_item_id == first_item_id
        assert ln.shot_type != "host_center"
    assert synced.lines[0].shot_type == "host_center"
    assert synced.lines[-1].shot_type == "host_center"


def test_sparse_highlight_policy_caps_red_underlines() -> None:
    from citeline.produce.scriptwriter import ScriptLine, VideoScript, _apply_sparse_highlight_policy

    script = VideoScript(
        topic_id="sparse_test",
        title="稀疏红线测试",
        chapters=[{"chapter_id": "ep_t1", "label": "一·测试", "title": "测试章节"}],
        lines=[
            ScriptLine(
                line_id=0, chapter_id="ep_t1", display_text="欢迎收看本期引线简报",
                spoken_text="欢迎收看本期引线简报", evidence_item_id="it0",
                shot_type="host_center",
            ),
            ScriptLine(
                line_id=1, chapter_id="ep_t1", display_text="先看定锚实景画面",
                spoken_text="先看定锚实景画面", evidence_item_id="it0",
                highlight_quote="导语实景图", shot_type="news_photo",
            ),
            # High-score anchor 1: numeric + ruling + contrast (2.5 + 2.0 + 1.5 = 6.0)
            ScriptLine(
                line_id=2, chapter_id="ep_t1", display_text="法院判决罚款3000万元，首次创历史新高",
                spoken_text="法院判决罚款3000万元，首次创历史新高", evidence_item_id="it1",
                highlight_quote="法院判决罚款3000万元，首次创历史新高", shot_type="editorial_clipping",
            ),
            # High-score anchor 2: numeric + contrast (2.5 + 1.5 = 4.0)
            ScriptLine(
                line_id=3, chapter_id="ep_t1", display_text="出口同比激增42.5%",
                spoken_text="出口同比激增42.5%", evidence_item_id="it2",
                highlight_quote="出口同比激增42.5%", shot_type="editorial_clipping",
            ),
            # High-score anchor 3: numeric + ruling (2.5 + 2.0 = 4.5)
            ScriptLine(
                line_id=4, chapter_id="ep_t1", display_text="监管部门通报责令整改15家企业",
                spoken_text="监管部门通报责令整改15家企业", evidence_item_id="it3",
                highlight_quote="监管部门通报责令整改15家企业", shot_type="editorial_clipping",
            ),
            # Low-score anchor 4: plain background (0.0) -> must be demoted to context_clean
            ScriptLine(
                line_id=5, chapter_id="ep_t1", display_text="多家行业协会参与了本次座谈交流",
                spoken_text="多家行业协会参与了本次座谈交流", evidence_item_id="it4",
                highlight_quote="多家行业协会参与了本次座谈交流", shot_type="editorial_clipping",
            ),
            # Low-score anchor 5: plain background (0.0) -> must be demoted to context_clean
            ScriptLine(
                line_id=6, chapter_id="ep_t1", display_text="相关工作流程正在有序推进中",
                spoken_text="相关工作流程正在有序推进中", evidence_item_id="it5",
                highlight_quote="相关工作流程正在有序推进中", shot_type="editorial_clipping",
            ),
            # Mid-story host_center -> must be demoted to context_clean
            ScriptLine(
                line_id=7, chapter_id="ep_t1", display_text="中途误标的主持人镜头",
                spoken_text="中途误标的主持人镜头", evidence_item_id="it1",
                shot_type="host_center",
            ),
            # Visual data card line -> must be preserved untouched
            ScriptLine(
                line_id=8, chapter_id="ep_t1", display_text="柱状图展示分项变化",
                spoken_text="柱状图展示分项变化", evidence_item_id="it2",
                highlight_quote="分项数据图", shot_type="editorial_clipping",
                visual_card_id="VC_1",
            ),
            ScriptLine(
                line_id=9, chapter_id="ep_t1", display_text="好的，本期引线简报就是这些，我们下期再见",
                spoken_text="好的，本期引线简报就是这些，我们下期再见", evidence_item_id="it0",
                shot_type="host_center",
            ),
        ],
    )

    capped = _apply_sparse_highlight_policy(script, max_highlights_per_chapter=3)
    kept_anchors = {
        (ln.evidence_item_id, ln.highlight_quote)
        for ln in capped.lines
        if ln.shot_type == "editorial_clipping" and not ln.visual_card_id and ln.highlight_quote
    }
    assert len(kept_anchors) == 3
    assert ("it1", "法院判决罚款3000万元，首次创历史新高") in kept_anchors
    assert ("it2", "出口同比激增42.5%") in kept_anchors
    assert ("it3", "监管部门通报责令整改15家企业") in kept_anchors

    # Non-top editorial_clipping lines demoted to context_clean with highlight_quote=None
    assert capped.lines[5].shot_type == "context_clean" and capped.lines[5].highlight_quote is None
    assert capped.lines[6].shot_type == "context_clean" and capped.lines[6].highlight_quote is None
    # Mid-story host_center demoted; opening & closing host_center preserved
    assert capped.lines[0].shot_type == "host_center"
    assert capped.lines[7].shot_type == "context_clean" and capped.lines[7].highlight_quote is None
    assert capped.lines[9].shot_type == "host_center"
    # news_photo & visual_card_id preserved
    assert capped.lines[1].shot_type == "news_photo"
    assert capped.lines[8].visual_card_id == "VC_1" and capped.lines[8].shot_type == "editorial_clipping"


def test_sync_vo_lines_heals_poisoned_existing_bindings(tmp_path: Path) -> None:
    """Even when vo_lines.txt matches existing script.json 1-to-1, poisoned stale bindings
    from an earlier run must be re-anchored against brief.claims or demoted to context_clean.
    """
    from citeline.produce.scriptwriter import ScriptLine, VideoScript, sync_script_from_vo_lines

    store = ArchiveStore(tmp_path / "heal_arch")
    ts = datetime(2026, 12, 9, tzinfo=timezone.utc)
    raw_c8 = "当地三级残联每年开展督查，确保助残政策落实到位。"
    raw_c9 = "某地电气公司因虚报安置比例被税务部门追缴税款及滞纳金480万元。"
    it8 = UnifiedItem.create(
        channel=Channel.NEWS_APP,
        actor_level=ActorLevel.CENTRAL_MEDIA,
        source_name="央视新闻",
        published_at=ts,
        collected_at=ts,
        url="https://example.com/c8",
        raw_text=raw_c8,
    )
    it9 = UnifiedItem.create(
        channel=Channel.NEWS_APP,
        actor_level=ActorLevel.CENTRAL_MEDIA,
        source_name="人民日报",
        published_at=ts,
        collected_at=ts,
        url="https://example.com/c9",
        raw_text=raw_c9,
    )
    store.save(it8)
    store.save(it9)

    brief = InvestigationBrief(
        topic_id="heal_topic",
        title="助残就业与税务核查",
        claims=[
            FactClaim(
                claim_id="C8",
                statement=raw_c8,
                depth_level=InvestigationDepth.L1_TIMELINE,
                citations=[CitationSpan(item_id=it8.item_id, quote=raw_c8, char_start=0, char_end=len(raw_c8))],
                actor="残联",
            ),
            FactClaim(
                claim_id="C9",
                statement=raw_c9,
                depth_level=InvestigationDepth.L1_TIMELINE,
                citations=[CitationSpan(item_id=it9.item_id, quote=raw_c9, char_start=0, char_end=len(raw_c9))],
                actor="税务部门",
            ),
        ],
        stop_reason="done",
    )

    # Poisoned script.json: line 1 (C9 fact) and line 2 (pure transition) both wrongly carry C8's quote!
    poisoned = VideoScript(
        topic_id="ep_heal",
        title="修复旧绑定测试",
        chapters=[{"chapter_id": "ep_t1", "label": "一·税务核查", "title": brief.title}],
        lines=[
            ScriptLine(
                line_id=0, chapter_id="ep_t1", claim_id="C8",
                display_text="欢迎收看本期引线简报", spoken_text="欢迎收看本期引线简报",
                evidence_item_id=it8.item_id, highlight_quote=raw_c8, source_name="央视新闻",
                shot_type="host_center", tts_group=0,
            ),
            ScriptLine(
                line_id=1, chapter_id="ep_t1", claim_id="C8",
                display_text="某地电气公司因虚报安置比例被税务部门追缴税款及滞纳金480万元",
                spoken_text="某地电气公司因虚报安置比例被税务部门追缴税款及滞纳金480万元",
                evidence_item_id=it8.item_id, highlight_quote=raw_c8, source_name="央视新闻",
                shot_type="editorial_clipping", tts_group=1,
            ),
            ScriptLine(
                line_id=2, chapter_id="ep_t1", claim_id="C8",
                display_text="类似的合规风险在行业内值得高度警惕",
                spoken_text="类似的合规风险在行业内值得高度警惕",
                evidence_item_id=it8.item_id, highlight_quote=raw_c8, source_name="央视新闻",
                shot_type="editorial_clipping", tts_group=2,
            ),
            ScriptLine(
                line_id=3, chapter_id="ep_t1", claim_id="C8",
                display_text="好的，本期引线简报就是这些，我们下期再见",
                spoken_text="好的，本期引线简报就是这些，我们下期再见",
                evidence_item_id=it8.item_id, source_name="央视新闻",
                shot_type="host_center", tts_group=3,
            ),
        ],
    )

    vo_path = tmp_path / "vo_lines.txt"
    vo_path.write_text(
        "# chapter: ep_t1\n"
        "欢迎收看本期引线简报。 || 欢迎收看本期引线简报。\n"
        "某地电气公司因虚报安置比例被税务部门追缴税款及滞纳金480万元。 || 某地电气公司因虚报安置比例被税务部门追缴税款及滞纳金480万元。\n"
        "类似的合规风险在行业内值得高度警惕。 || 类似的合规风险在行业内值得高度警惕。\n"
        "好的，本期引线简报就是这些，我们下期再见。 || 好的，本期引线简报就是这些，我们下期再见。\n",
        encoding="utf-8",
    )

    healed = sync_script_from_vo_lines(poisoned, vo_path, briefs_and_stores=[(brief, store)])
    # Line 1 healed from C8 -> C9 / it9
    ln1 = [ln for ln in healed.lines if ln.tts_group == 1][0]
    assert ln1.claim_id == "C9"
    assert ln1.evidence_item_id == it9.item_id
    assert "480万元" in (ln1.highlight_quote or "")
    assert ln1.shot_type == "editorial_clipping"
    # Line 2 (pure transition) demoted from poisoned C8 -> context_clean with highlight_quote=None
    ln2 = [ln for ln in healed.lines if ln.tts_group == 2][0]
    assert ln2.shot_type == "context_clean"
    assert ln2.highlight_quote is None
    assert ln2.evidence_item_id == it8.item_id


def test_normalize_spoken_text_decimals_and_polyphones() -> None:
    from citeline.produce.scriptwriter import _normalize_spoken_text

    assert "九百一十七点四吨" in _normalize_spoken_text("累计发出917.4吨猪胴体")
    assert "猪洞体" in _normalize_spoken_text("累计发出917.4吨猪胴体")
    assert "两百一十所" in _normalize_spoken_text("全县210所中小学完成排查")
    assert "五千四百多间" in _normalize_spoken_text("5400多间房屋院墙倒损")
    assert "倒塌受损" in _normalize_spoken_text("5400多间房屋院墙倒损")
    assert "互山耳光" in _normalize_spoken_text("课堂上与学生互扇耳光")


def test_write_vo_lines_respects_explicit_tts_group_and_periods(tmp_path: Path) -> None:
    from citeline.produce.scriptwriter import ScriptLine, VideoScript, write_vo_lines

    # 1. Explicit tts_group is preserved even when claim_id matches
    script_explicit = VideoScript(
        topic_id="t_explicit",
        title="显式气口测试",
        chapters=[{"chapter_id": "ep_t1", "label": "一·停课", "title": "武汉停课"}],
        lines=[
            ScriptLine(
                line_id=0, chapter_id="ep_t1", claim_id="C1", tts_group=0,
                display_text="武汉市教育局15日通知全市中小学幼儿园停课一天后，",
                spoken_text="武汉市教育局十五日，通知全市中小学幼儿园停课一天后。",
            ),
            ScriptLine(
                line_id=1, chapter_id="ep_t1", claim_id="C1", tts_group=1,
                display_text="下午又宣布16日继续停课。",
                spoken_text="下午又宣布十六日继续停课。",
            ),
        ],
    )
    vo_out = write_vo_lines(script_explicit, tmp_path / "vo_explicit.txt")
    body = [ln for ln in vo_out.read_text(encoding="utf-8").splitlines() if ln.strip() and not ln.startswith("#")]
    assert len(body) == 2
    assert script_explicit.lines[0].tts_group == 0
    assert script_explicit.lines[1].tts_group == 1

    # 2. Auto-grouping never merges across a closed sentence (。)
    script_auto = VideoScript(
        topic_id="t_auto",
        title="句号断组测试",
        chapters=[{"chapter_id": "ep_t1", "label": "一·停课", "title": "武汉停课"}],
        lines=[
            ScriptLine(
                line_id=0, chapter_id="ep_t1", claim_id="C1", tts_group=None,
                display_text="接下来关注华中地区的冬季极端天气。",
                spoken_text="接下来关注华中地区的冬季极端天气。",
            ),
            ScriptLine(
                line_id=1, chapter_id="ep_t1", claim_id="C1", tts_group=None,
                display_text="武汉市教育局通知全市停课。",
                spoken_text="武汉市教育局通知全市停课。",
            ),
        ],
    )
    vo_auto = write_vo_lines(script_auto, tmp_path / "vo_auto.txt")
    body_auto = [ln for ln in vo_auto.read_text(encoding="utf-8").splitlines() if ln.strip() and not ln.startswith("#")]
    assert len(body_auto) == 2


def test_highlight_script_prefers_body_over_headline_prefix() -> None:
    from citeline.produce.evidence_shot import _highlight_live_page_script

    js = _highlight_live_page_script("辛德豪瑟材料有限公司在被列单后，主动采取措施，消除危害后果，按要求作出并履行承诺。")
    # Outer loop iterates targets (exact/inner clause first) before textNodes, and skips headline elements in Pass 1
    assert "for (const skipHeadline of skipHeadlinePasses)" in js
    assert "for (const t of targets)" in js
    assert js.index("for (const t of targets)") < js.index("for (const node of textNodes)")
    assert "skipHeadline && isHeadline(node.parentElement)" in js


def test_script_eval_catches_midline_period_and_ungrounded_quote(tmp_path: Path) -> None:
    from citeline.produce.script_eval import evaluate_episode_script
    from citeline.produce.scriptwriter import ScriptLine, VideoScript

    brief, store = _make_sample_brief_and_store(tmp_path / "eval_arch")
    item_id = brief.claims[0].citations[0].item_id
    script = VideoScript(
        topic_id="ep_eval_block",
        title="阻断项测试",
        chapters=[{"chapter_id": "ep_t1", "label": "一·招录争议", "title": brief.title}],
        lines=[
            ScriptLine(
                line_id=0, chapter_id="ep_t1", claim_id="C1",
                display_text="转向金融监管一线。中国人民银行官网公示显示，",
                spoken_text="转向金融监管一线。中国人民银行官网公示显示，",
                evidence_item_id=item_id, source_name="澎湃新闻",
            ),
            ScriptLine(
                line_id=1, chapter_id="ep_t1", claim_id="C1",
                display_text="一名在场学生表示：“这段话完全不存在于原始报道正文中”",
                spoken_text="一名在场学生表示，这段话完全不存在于原始报道正文中",
                evidence_item_id=item_id, source_name="澎湃新闻",
            ),
        ],
    )
    report = evaluate_episode_script(script, [brief], stores=[store])
    assert any("字幕中置句号残留" in iss for iss in report.blocking_issues)
    assert any("直接引语未在对应原文命中" in iss for iss in report.dimensions[-1].issues)


def test_review_pack_renders_eval_banner(tmp_path: Path) -> None:
    from citeline.produce.script_eval import evaluate_episode_script
    from citeline.produce.scriptwriter import ScriptLine, VideoScript, write_review_pack

    brief, store = _make_sample_brief_and_store(tmp_path / "rp_arch")
    item_id = brief.claims[0].citations[0].item_id
    script = VideoScript(
        topic_id="ep_rp",
        title="审稿包测试",
        chapters=[{"chapter_id": "ep_t1", "label": "一·招录争议", "title": brief.title}],
        lines=[
            ScriptLine(
                line_id=0, chapter_id="ep_t1", claim_id="C1", tts_group=0,
                display_text="21名师范生完成招聘流程后到岗。",
                spoken_text="21名师范生完成招聘流程后到岗。",
                evidence_item_id=item_id, source_name="澎湃新闻",
            ),
        ],
    )
    report = evaluate_episode_script(script, [brief], stores=[store])
    rp = write_review_pack(script, [(brief, store)], tmp_path / "review_pack.md", eval_report=report)
    txt = rp.read_text(encoding="utf-8")
    assert "## 自动质检摘要" in txt
    assert "阻断项" in txt


def test_cli_produce_ssot_and_stage_audio(tmp_path: Path, monkeypatch) -> None:
    import citeline.cli as cli_mod
    import citeline.produce.evidence_shot as es_mod
    import citeline.produce.scriptwriter as sw_mod
    from citeline.produce.scriptwriter import ScriptLine, VideoScript

    brief, store = _make_sample_brief_and_store(tmp_path / "ssot_arch")
    brief_path = tmp_path / "brief.json"
    brief_path.write_text(brief.model_dump_json(indent=2), encoding="utf-8")
    out_dir = tmp_path / "video"
    out_dir.mkdir(parents=True, exist_ok=True)

    item_id = brief.claims[0].citations[0].item_id
    ssot_script = VideoScript(
        topic_id="ep_ssot",
        title="SSOT测试",
        chapters=[{"chapter_id": "ep_t1", "label": "一·招录争议", "title": brief.title}],
        lines=[
            ScriptLine(
                line_id=0, chapter_id="ep_t1", claim_id="C1", tts_group=0,
                display_text="21名师范生完成招聘流程后到岗。",
                spoken_text="21名师范生完成招聘流程后到岗。",
                evidence_item_id=item_id, source_name="澎湃新闻",
            ),
        ],
    )
    (out_dir / "script.json").write_text(ssot_script.model_dump_json(indent=2), encoding="utf-8")
    # Put a STALE vo_lines.txt that should be ignored unless --import-vo is passed
    (out_dir / "vo_lines.txt").write_text("旧稿子内容不应覆盖SSOT。 || 旧稿子内容不应覆盖SSOT。\n", encoding="utf-8")

    # Ensure --stage audio never calls Playwright screenshot capture
    def _forbid_shots(*args, **kwargs):
        raise AssertionError("stage=audio must not capture evidence cards")

    def _fake_tts(vo_path, out_wav, out_tl, **kwargs):
        out_wav.write_bytes(b"RIFFfake")
        out_tl.write_text('{"duration": 4.0, "sentences": [{"a": 0.0, "b": 4.0, "text": "21名师范生完成招聘流程后到岗。"}]}', encoding="utf-8")
        return out_wav, out_tl

    monkeypatch.setattr(es_mod, "capture_episode_evidence_cards", _forbid_shots)
    monkeypatch.setattr(sw_mod, "synthesize_voiceover", _fake_tts)

    rc = cli_mod.main([
        "produce",
        "--brief", str(brief_path),
        "--data-dir", str(tmp_path / "ssot_arch"),
        "--out-dir", str(out_dir),
        "--reuse-script",
        "--approve-script",
        "--stage", "audio",
    ])
    assert rc == 0
    # Verify vo_lines.txt was recompiled from script.json SSOT (stale text gone!)
    vo_text = (out_dir / "vo_lines.txt").read_text(encoding="utf-8")
    assert "旧稿子内容不应覆盖SSOT" not in vo_text
    assert "21名师范生完成招聘流程后到岗" in vo_text
    assert (out_dir / "vo.wav").is_file()


def test_p0_5_approval_v2_hash_and_v1_compat_hint(tmp_path: Path) -> None:
    from citeline.produce.scriptwriter import (
        APPROVAL_HASH_VERSION,
        ScriptLine,
        VideoScript,
        check_script_approval,
        compute_script_approval_hash,
        write_script_approval,
    )

    sc = VideoScript(
        topic_id="ep_v2",
        title="审批v2测试",
        chapters=[{"chapter_id": "ep_t1", "label": "一·测试", "title": "原标题"}],
        lines=[
            ScriptLine(
                line_id=0,
                chapter_id="ep_t1",
                claim_id="C1",
                tts_group=0,
                shot_type="context_clean",
                display_text="测试内容。",
                spoken_text="测试内容。",
                evidence_item_id="item_1",
                source_name="央视新闻",
                visual_card_id="card_a",
            )
        ],
    )
    out_dir = tmp_path / "appr"
    ap_path = write_script_approval(out_dir, sc)
    rec = json.loads(ap_path.read_text(encoding="utf-8"))
    assert rec["hash_version"] == APPROVAL_HASH_VERSION == 2
    ok, msg = check_script_approval(out_dir, sc)
    assert ok and msg == "ok"

    # Mutating shot_type, visual_card_id, source_name, or chapter.title invalidates v2 hash
    base_h = compute_script_approval_hash(sc)
    assert compute_script_approval_hash(sc.model_copy(update={"lines": [sc.lines[0].model_copy(update={"shot_type": "news_photo"})]})) != base_h
    assert compute_script_approval_hash(sc.model_copy(update={"lines": [sc.lines[0].model_copy(update={"visual_card_id": "card_b"})]})) != base_h
    assert compute_script_approval_hash(sc.model_copy(update={"lines": [sc.lines[0].model_copy(update={"source_name": "新华社"})]})) != base_h
    assert compute_script_approval_hash(sc.model_copy(update={"chapters": [sc.chapters[0].model_copy(update={"title": "新标题"})]})) != base_h

    # Legacy v1 approval.json (no hash_version) returns clear upgrade hint
    v1_rec = {"topic_id": "ep_v2", "stage": "script", "approved": True, "script_sha256": "legacy"}
    ap_path.write_text(json.dumps(v1_rec, ensure_ascii=False), encoding="utf-8")
    ok_v1, msg_v1 = check_script_approval(out_dir, sc)
    assert not ok_v1
    assert "v1 → v2" in msg_v1


def test_p0_5_reuse_script_fail_fast_never_overwrites(tmp_path: Path, capsys) -> None:
    brief, _ = _make_sample_brief_and_store(tmp_path / "rf_arch")
    brief_path = tmp_path / "brief.json"
    brief_path.write_text(brief.model_dump_json(indent=2), encoding="utf-8")
    out_dir = tmp_path / "rf_out"
    out_dir.mkdir(parents=True)

    # 1. Missing script.json -> return 2
    rc_missing = cli_main([
        "produce", "--brief", str(brief_path), "--data-dir", str(tmp_path / "rf_arch"),
        "--out-dir", str(out_dir), "--reuse-script", "--stage", "script",
    ])
    assert rc_missing == 2
    err_missing = json.loads(capsys.readouterr().out.strip().splitlines()[-1])
    assert err_missing["error"] == "reuse_script_not_found"

    # 2. Corrupt script.json -> return 2 and keep original bytes untouched
    corrupt_bytes = "{broken json!!!"
    sc_path = out_dir / "script.json"
    sc_path.write_text(corrupt_bytes, encoding="utf-8")
    rc_bad = cli_main([
        "produce", "--brief", str(brief_path), "--data-dir", str(tmp_path / "rf_arch"),
        "--out-dir", str(out_dir), "--reuse-script", "--stage", "script",
    ])
    assert rc_bad == 2
    err_bad = json.loads(capsys.readouterr().out.strip().splitlines()[-1])
    assert err_bad["error"] == "reuse_script_invalid"
    assert sc_path.read_text(encoding="utf-8") == corrupt_bytes


def test_p0_5_import_vo_preserves_explicit_spoken_text(tmp_path: Path) -> None:
    from citeline.produce.scriptwriter import ScriptLine, VideoScript, sync_script_from_vo_lines

    orig = VideoScript(
        topic_id="spk_ep",
        title="口播覆写测试",
        chapters=[{"chapter_id": "ep_t1", "label": "一·反倾销", "title": "反倾销复审"}],
        lines=[
            ScriptLine(
                line_id=0, chapter_id="ep_t1", claim_id="C1", tts_group=0,
                display_text="应国内产业申请启动复审。", spoken_text="应国内产业申请启动复审。",
                evidence_item_id="item_1", shot_type="context_clean",
            ),
            ScriptLine(
                line_id=1, chapter_id="ep_t1", claim_id="C1", tts_group=1,
                display_text="第一句展示", spoken_text="第一句展示",
                evidence_item_id="item_1", shot_type="context_clean",
            ),
            ScriptLine(
                line_id=2, chapter_id="ep_t1", claim_id="C1", tts_group=1,
                display_text="税率高达222.0%", spoken_text="税率高达222.0%",
                evidence_item_id="item_1", shot_type="context_clean",
            ),
        ],
    )
    vo_path = tmp_path / "vo_lines.txt"
    vo_path.write_text(
        "# chapter: ep_t1\n"
        "应国内产业申请启动复审。 || 根据国内产业申请启动复审。\n"
        "第一句展示，税率高达222.0%。 || 第一句念法，税率高达百分之二百二十二。\n",
        encoding="utf-8",
    )
    synced = sync_script_from_vo_lines(orig, vo_path)
    assert synced.lines[0].display_text == "应国内产业申请启动复审。"
    assert synced.lines[0].spoken_text == "根据国内产业申请启动复审。"
    assert synced.lines[1].spoken_text == "第一句念法"
    assert synced.lines[2].spoken_text == "税率高达百分之二百二十二。"


def test_p0_5_skip_tts_timeline_mismatch_guard(tmp_path: Path, capsys) -> None:
    from citeline.produce.scriptwriter import ScriptLine, VideoScript

    brief, store = _make_sample_brief_and_store(tmp_path / "st_arch")
    brief_path = tmp_path / "brief.json"
    brief_path.write_text(brief.model_dump_json(indent=2), encoding="utf-8")
    out_dir = tmp_path / "st_out"
    out_dir.mkdir(parents=True)
    item_id = brief.claims[0].citations[0].item_id
    sc = VideoScript(
        topic_id="st_ep",
        title="skip_tts守卫",
        chapters=[{"chapter_id": "ep_t1", "label": "一·测试", "title": brief.title}],
        lines=[
            ScriptLine(line_id=0, chapter_id="ep_t1", claim_id="C1", tts_group=0, display_text="第一句。", spoken_text="第一句。", evidence_item_id=item_id),
            ScriptLine(line_id=1, chapter_id="ep_t1", claim_id="C1", tts_group=1, display_text="第二句。", spoken_text="第二句。", evidence_item_id=item_id),
        ],
    )
    (out_dir / "script.json").write_text(sc.model_dump_json(indent=2), encoding="utf-8")
    (out_dir / "vo.wav").write_bytes(b"RIFFfake")
    (out_dir / "timeline.json").write_text(
        json.dumps({"duration": 2.0, "sentences": [{"a": 0.0, "b": 2.0, "text": "第一句。"}]}),
        encoding="utf-8",
    )
    rc = cli_main([
        "produce", "--brief", str(brief_path), "--data-dir", str(tmp_path / "st_arch"),
        "--out-dir", str(out_dir), "--reuse-script", "--skip-approval-check",
        "--skip-tts", "--stage", "audio",
    ])
    assert rc == 2
    payload = json.loads(capsys.readouterr().out.strip().splitlines()[-1])
    assert payload["error"] == "skip_tts_timeline_mismatch"
    assert payload["vo_lines_count"] == 2
    assert payload["timeline_sentences_count"] == 1


def test_p0_5_rerender_passes_card_texts_remixes_stale_and_deterministic_mp4(tmp_path: Path) -> None:
    import os
    import time

    out_dir = tmp_path / "rr_ep"
    cards_dir = out_dir / "evidence_cards"
    cards_dir.mkdir(parents=True)
    (cards_dir / "c1.png").write_bytes(b"\x89PNG\r\n\x1a\nDEMO")
    vo_mixed = out_dir / "vo_mixed.wav"
    vo_raw = out_dir / "vo.wav"
    vo_mixed.write_bytes(b"RIFFold")
    vo_raw.write_bytes(b"RIFFnew")
    now = time.time()
    os.utime(vo_mixed, (now - 10, now - 10))
    os.utime(vo_raw, (now, now))
    # Alphabetically earlier mp4 must NOT be hijacked as default target
    (out_dir / "aaa_backup.mp4").write_bytes(b"old")

    manifest = {
        "topic_id": "ep_target",
        "images": {"c1": "data:image/png;base64,OLD"},
        "card_texts": {"c1": "责任编辑：张三"},
        "sentences": [],
        "chapters": [],
        "duration": 1.0,
    }
    (out_dir / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False), encoding="utf-8")

    seen: dict[str, Any] = {}

    def _fake_mix(src_wav, dst_wav, mf, **kw):
        seen["remixed"] = True
        dst_wav.write_bytes(b"RIFFremixed")
        return dst_wav

    def _fake_render(mf, mp4_p, audio_p, **kw):
        seen["mp4"] = Path(mp4_p).name
        seen["audio"] = Path(audio_p).name
        return mp4_p

    with patch("citeline.produce.audio_sfx.mix_broadcast_sfx", side_effect=_fake_mix), patch(
        "citeline.produce.renderer.render_video", side_effect=_fake_render
    ):
        rc = cli_main(["rerender", "--out-dir", str(out_dir)])
    assert rc == 0
    assert seen["remixed"] is True
    assert seen["mp4"] == "ep_target.mp4"
    assert seen["audio"] == "vo_mixed.wav"
    updated = json.loads((out_dir / "manifest.json").read_text(encoding="utf-8"))
    assert len(updated["visual_audit"]["dirty_text_warnings"]) == 1
    assert updated["visual_audit"]["passed"] is False


def test_p0_followup_skip_approval_still_blocks_and_skip_tts_text_fingerprint(tmp_path: Path, capsys, monkeypatch) -> None:
    import citeline.produce.scriptwriter as sw_mod
    from citeline.produce.scriptwriter import ScriptLine, VideoScript

    def _forbid_tts(*args, **kwargs):
        raise AssertionError("Blocking/mismatch gate must prevent invoking TTS")

    monkeypatch.setattr(sw_mod, "synthesize_voiceover", _forbid_tts)

    brief, _ = _make_sample_brief_and_store(tmp_path / "pf_arch")
    arch_dir = tmp_path / "pf_arch" / "archive"
    brief_path = tmp_path / "brief.json"
    brief_path.write_text(brief.model_dump_json(indent=2), encoding="utf-8")
    out_dir = tmp_path / "pf_out"
    out_dir.mkdir(parents=True)
    item_id = brief.claims[0].citations[0].item_id

    # 1. --skip-approval-check must STILL block on hard blocking_issues (unmatched direct quote)
    bad_sc = VideoScript(
        topic_id="pf_block",
        title="阻断解耦测试",
        chapters=[{"chapter_id": "ep_t1", "label": "一·测试", "title": brief.title}],
        lines=[
            ScriptLine(
                line_id=0, chapter_id="ep_t1", claim_id="C1", tts_group=0, shot_type="editorial_clipping",
                display_text="记者称“这段直接引语完全不存在于原始信源归档文本中”。",
                spoken_text="记者称这段直接引语完全不存在于原始信源归档文本中。",
                evidence_item_id=item_id, source_name="澎湃新闻",
            ),
        ],
    )
    (out_dir / "script.json").write_text(bad_sc.model_dump_json(indent=2), encoding="utf-8")
    rc_blk = cli_main([
        "produce", "--brief", str(brief_path), "--data-dir", str(arch_dir),
        "--out-dir", str(out_dir), "--reuse-script", "--skip-approval-check", "--stage", "audio",
    ])
    assert rc_blk == 2
    p_blk = json.loads(capsys.readouterr().out.strip().splitlines()[-1])
    assert p_blk["error"] == "script_blocking_issues"

    # 2. --skip-tts must catch same line count with edited number/text
    good_sc = VideoScript(
        topic_id="pf_fp",
        title="指纹测试",
        chapters=[{"chapter_id": "ep_t1", "label": "一·测试", "title": brief.title}],
        lines=[
            ScriptLine(
                line_id=0, chapter_id="ep_t1", claim_id="C1", tts_group=0, shot_type="context_clean",
                display_text="市场监管总局通报18起地方保护典型案例。",
                spoken_text="市场监管总局通报18起地方保护典型案例。",
                evidence_item_id=item_id, source_name="澎湃新闻",
            ),
        ],
    )
    (out_dir / "script.json").write_text(good_sc.model_dump_json(indent=2), encoding="utf-8")
    (out_dir / "vo.wav").write_bytes(b"RIFFfake")
    (out_dir / "timeline.json").write_text(
        json.dumps({"duration": 3.0, "sentences": [{"a": 0.0, "b": 3.0, "text": "市场监管总局通报19起地方保护典型案例。"}]}),
        encoding="utf-8",
    )
    rc_fp = cli_main([
        "produce", "--brief", str(brief_path), "--data-dir", str(arch_dir),
        "--out-dir", str(out_dir), "--reuse-script", "--skip-approval-check",
        "--skip-tts", "--stage", "audio",
    ])
    assert rc_fp == 2
    p_fp = json.loads(capsys.readouterr().out.strip().splitlines()[-1])
    assert p_fp["error"] == "skip_tts_timeline_mismatch"
    assert p_fp["mismatch_indices"] == [0]


def test_p1_1_normalize_spoken_text_and_audio_high_risk_wavs(tmp_path: Path, monkeypatch, capsys) -> None:
    import citeline.produce.scriptwriter as sw_mod
    from citeline.produce.script_eval import _scan_high_risk_pronunciations
    from citeline.produce.scriptwriter import (
        ScriptLine,
        VideoScript,
        _normalize_spoken_text,
        _tts_utterance_key,
        apply_tts_pronunciation_map,
        load_tts_pronunciation_map,
    )

    # 1. Trailing zero (only percentages/quantities, NEVER version strings), thousands comma, negative/range, SI units, >=9-digit 亿, quote strip
    assert _normalize_spoken_text("税率222.0%") == "税率百分之两百二十二"
    assert _normalize_spoken_text("工业4.0战略与医保钱包2.0上线，发布3.0版本") == "工业四点零战略与医保钱包二点零上线，发布三点零版本"
    assert _normalize_spoken_text("金额5.0亿元，上涨2.0个百分点") == "金额五亿元，上涨二个百分点"
    assert _normalize_spoken_text("共1,234家企业") == "共一千二百三十四家企业"
    assert _normalize_spoken_text("增速-5%，气温-3.2℃") == "增速负百分之五，气温负三点二摄氏度"
    assert _normalize_spoken_text("区间8%-10%") == "区间百分之八至百分之十"
    assert _normalize_spoken_text("推力3000N，功率50kW，航程20km") == "推力三千牛顿，功率五十千瓦，航程二十公里"
    assert _normalize_spoken_text("资金100000000元") == "资金一亿元"
    assert _normalize_spoken_text("总额2300000000元") == "总额二十三亿元"
    assert _normalize_spoken_text("「罚没」资金流向莒县", pronunciation_dict_path="config/tts_pronunciation.yaml") == "罚莫资金流向举县"
    # Model codes must stay intact (not corrupted as units)
    assert "V800" in _normalize_spoken_text("尊界V800召回")
    assert "CCC" in _normalize_spoken_text("要求CCC认证")

    # 2. High-risk scanner catches single-letter digit codes (V800, 3000N) and YAML watchwords
    sc = VideoScript(
        topic_id="p11_ep",
        title="读音扫描",
        chapters=[{"chapter_id": "ep_t1", "label": "一", "title": "测试"}],
        lines=[
            ScriptLine(
                line_id=0, chapter_id="ep_t1", claim_id="C1", tts_group=0,
                display_text="尊界V800测试3000N并涉及罚没和已退还。",
                spoken_text="尊界V800测试3000N并涉及罚莫和已退还。",
                evidence_item_id="i1", source_name="新京报",
            )
        ],
    )
    hits = _scan_high_risk_pronunciations(sc, pronunciation_dict_path="config/tts_pronunciation.yaml")
    assert hits and "V800" in hits[0] and "3000N" in hits[0] and "罚没" in hits[0] and "已退还" in hits[0]

    # 3. --stage audio emits high_risk_pronunciation_wavs pointing to tts_cache/<hash>.wav
    brief, _ = _make_sample_brief_and_store(tmp_path / "p11_arch")
    arch_dir = tmp_path / "p11_arch" / "archive"
    brief_path = tmp_path / "brief.json"
    brief_path.write_text(brief.model_dump_json(indent=2), encoding="utf-8")
    out_dir = tmp_path / "p11_out"
    out_dir.mkdir(parents=True)
    item_id = brief.claims[0].citations[0].item_id
    sc_cli = VideoScript(
        topic_id="p11_cli",
        title="音频路径测试",
        chapters=[{"chapter_id": "ep_t1", "label": "一", "title": brief.title}],
        lines=[
            ScriptLine(
                line_id=0, chapter_id="ep_t1", claim_id="C1", tts_group=0, shot_type="context_clean",
                display_text="这批猪胴体相关款项已退还。",
                spoken_text="这批猪胴体相关款项已退还。",
                evidence_item_id=item_id, source_name="澎湃新闻",
            )
        ],
    )
    (out_dir / "script.json").write_text(sc_cli.model_dump_json(indent=2), encoding="utf-8")

    def _fake_tts(vo_path, out_wav, out_tl, **kwargs):
        out_wav.write_bytes(b"RIFFfake")
        out_tl.write_text('{"duration": 2.5, "sentences": [{"a": 0.0, "b": 2.5, "text": "这批猪胴体相关款项已退还。"}]}', encoding="utf-8")
        return out_wav, out_tl

    monkeypatch.setattr(sw_mod, "synthesize_voiceover", _fake_tts)
    rc = cli_main([
        "produce", "--brief", str(brief_path), "--data-dir", str(arch_dir),
        "--out-dir", str(out_dir), "--reuse-script", "--skip-approval-check", "--stage", "audio",
    ])
    assert rc == 0
    payload = json.loads(capsys.readouterr().out.strip().splitlines()[-1])
    wavs = payload["high_risk_pronunciation_wavs"]
    assert len(wavs) == 1 and wavs[0]["group"] == 0 and wavs[0]["wav_path"].endswith(".wav")
    assert "tts_cache" in wavs[0]["wav_path"]


def test_p1_3_editorial_css_quote_split_clean_budget_and_neighbor_filter() -> None:
    from citeline.produce.evidence_shot import (
        _is_related_neighbor_paragraph,
        _short_context_excerpt,
        build_clean_card_html,
        build_evidence_card_html,
    )

    # 1. _short_context_excerpt must keep closing quotes attached (no orphan leading ”)
    p = "前一句他说：“这里绝对安全。”下一句开始说明监管要求。"
    ex_tail = _short_context_excerpt(p, from_end=True, max_chars=40)
    assert not ex_tail.startswith("”")

    # 2. _is_related_neighbor_paragraph blocks unrelated subtopics (幽灵外卖, subheadings) while keeping real continuations
    focus_pig = "国务院食安办约谈哈尔滨市政府，福润食品向山东三家企业供应900余吨猪胴体。"
    assert _is_related_neighbor_paragraph(focus_pig, "同场发布会还通报了对快手平台“幽灵外卖”的行政处罚案。") is False
    assert _is_related_neighbor_paragraph(focus_pig, "小标题一：后续进展") is False
    assert _is_related_neighbor_paragraph(focus_pig, "三地调查组查明福润食品供应的900余吨猪胴体流向山东临沂。") is True

    focus_maextro = "江淮汽车就尊界制动踏板支架设计缺陷召回25321辆并公开致歉。"
    assert _is_related_neighbor_paragraph(focus_maextro, "此前报道，某测评机构发布的榜单引发网友热议。") is False

    # 3. build_clean_card_html uses full start-to-max_focus budget (no wasted left margin when hl_start=0)
    long_focus = (
        "第一句介绍了某项目背景与核心数据，总金额达到150亿元。"
        "第二句补充了地方政府配套措施以及各部门分工，确保在明年一季度完成验收。"
        "第三句进一步说明监督考核指标，包括资金使用效率和群众满意度。"
        "第四句记录了企业代表在座谈会上的反馈意见，建议简化审批流程。"
        "第五句则是尾巴内容远远超出两百一十字预算限制，应当在完整句末被优雅截断而不浪费前段空间。"
        "第六句继续延展说明后续工作计划。"
    )
    item = UnifiedItem.create(
        channel=Channel.NEWS_APP,
        actor_level=ActorLevel.CENTRAL_MEDIA,
        source_name="新京报",
        published_at=datetime(2026, 12, 19, tzinfo=timezone.utc),
        collected_at=datetime(2026, 12, 19, tzinfo=timezone.utc),
        url="https://example.com/p13",
        title="排版测试标题",
        raw_text=long_focus,
    )
    clean_html = build_clean_card_html(item, focus_paragraph=long_focus)
    assert "text-wrap: pretty;" in clean_html
    assert "line-break: strict;" in clean_html
    assert "justify-content: safe center;" in clean_html
    assert "第二句补充了地方政府配套措施" in clean_html
    assert "第三句进一步说明监督考核指标" in clean_html
    assert "第四句记录了企业代表" in clean_html

    ev_html = build_evidence_card_html(item, "第一句介绍了某项目背景与核心数据", "L1_timeline")
    assert "text-wrap: pretty;" in ev_html
    assert "line-break: strict;" in ev_html
    assert "justify-content: safe center;" in ev_html


def test_p1_4_vcard_dwell_protection_dirty_mask_fix_and_dom_audit() -> None:
    from citeline.produce.evidence_shot import _card_audit_text_for_clean
    from citeline.produce.renderer import (
        _stabilize_shot_dwell_times,
        audit_rendered_manifest,
        stabilize_manifest_dwell_times,
    )

    # 1. vcard_* runs must never be swallowed by adjacent text runs (even if < 4.5s)
    sents = [
        {"i": 0, "chapter_id": "ep_t1", "claim_id": "C1", "tts_group": 0, "a": 0.0, "b": 6.0, "asset_key": "clean_a", "shot_type": "context_clean", "text": "前句"},
        {"i": 1, "chapter_id": "ep_t1", "claim_id": "C1", "tts_group": 1, "a": 6.0, "b": 8.0, "asset_key": "vcard_chart1", "shot_type": "context_clean", "text": "图卡句"},
        {"i": 2, "chapter_id": "ep_t1", "claim_id": "C1", "tts_group": 2, "a": 8.0, "b": 10.0, "asset_key": "clean_a", "shot_type": "context_clean", "text": "短尾句"},
    ]
    stab = _stabilize_shot_dwell_times(sents, min_dwell_sec=4.5, available_assets={"clean_a", "vcard_chart1"})
    assert stab[1]["asset_key"] == "vcard_chart1"
    # Short adjacent line must NOT be absorbed INTO vcard_chart1 either
    assert stab[2]["asset_key"] == "clean_a"

    mf = stabilize_manifest_dwell_times({"images": {"clean_a": "", "vcard_chart1": ""}, "sentences": sents})
    assert mf["sentences"][1]["asset_key"] == "vcard_chart1"

    # 2. _card_audit_text_for_clean includes filtered neighbor context for dirty-text scanning
    item = UnifiedItem.create(
        channel=Channel.NEWS_APP,
        actor_level=ActorLevel.CENTRAL_MEDIA,
        source_name="新京报",
        published_at=datetime(2026, 12, 19, tzinfo=timezone.utc),
        collected_at=datetime(2026, 12, 19, tzinfo=timezone.utc),
        url="https://example.com/p14",
        title="测试标题",
        raw_text="核心段落提到尊界制动踏板支架召回25321辆。\n后续段落继续说明尊界制动踏板支架召回25321辆进展 责任编辑：王五。",
    )
    audit_txt = _card_audit_text_for_clean(item, "核心段落提到尊界制动踏板支架召回25321辆。")
    assert "后续段落继续说明尊界制动踏板支架召回25321辆进展" in audit_txt

    # 3. Duplicate lead AND byline leak must BOTH be reported (no elif masking) + DOM audit fields aggregated
    dup_byline = "这是完全重复的导语测试内容。这是完全重复的导语测试内容。 责任编辑：张三"
    report = audit_rendered_manifest(
        {"sentences": [], "chapters": []},
        card_texts={"card_dirty": dup_byline},
        card_dom_audits={
            "card_ov": {"overflow": True, "final_font_size": 18},
            "card_hl": {"missing_highlight": True},
            "card_or": {"orphan_last_line": True, "final_font_size": 24},
            "card_em": {"empty_card": True},
        },
    )
    reasons = {d["reason"] for d in report["dirty_text_warnings"]}
    assert "duplicate_lead_sentence" in reasons
    assert "editorial_byline_leak" in reasons
    assert len(report["overflow_warnings"]) == 1
    assert len(report["missing_highlight_warnings"]) == 1
    assert len(report["orphan_line_warnings"]) == 1
    assert len(report["empty_card_warnings"]) == 1
    assert report["passed"] is False


def test_p2_3_story_max_chars_cross_chapter_tts_group_and_episode_flags(tmp_path: Path, monkeypatch) -> None:
    import citeline.cli as cli_mod
    from citeline.produce.profiles import load_show_profile
    from citeline.produce.renderer import build_render_manifest
    from citeline.produce.script_eval import _scan_high_risk_pronunciations, evaluate_episode_script
    from citeline.produce.scriptwriter import ScriptLine, VideoScript

    # 1. story_target_chars_max fires warning in strict_editorial mode
    prof = load_show_profile("profiles/yinxian_brief.yaml").model_copy(
        update={"story_target_chars_min": 120, "story_target_chars_max": 180}
    )
    b, st = _make_sample_brief_and_store(tmp_path / "p23_arch")
    long_txt = "这是一段用来测试单条正文超过上限字符预算的新闻内容。" * 10
    sc_long = VideoScript(
        topic_id="p23_max",
        title="上限测试",
        chapters=[{"chapter_id": "ep_t1", "label": "一", "title": b.title}],
        lines=[
            ScriptLine(
                line_id=0, chapter_id="ep_t1", claim_id="C1", tts_group=0,
                display_text=long_txt, spoken_text=long_txt,
                evidence_item_id=b.claims[0].citations[0].item_id, source_name="澎湃新闻",
            )
        ],
    )
    rep = evaluate_episode_script(sc_long, [b], stores=[st], profile=prof)
    assert any("超过 180 字上限" in iss for iss in rep.all_issues)

    # 2. Cross-chapter identical tts_group=0 stays isolated in script_eval & renderer
    sc_coll = VideoScript(
        topic_id="p23_coll",
        title="跨章分组隔离",
        chapters=[
            {"chapter_id": "ep_t1", "label": "一", "title": "章一"},
            {"chapter_id": "ep_t2", "label": "二", "title": "章二"},
        ],
        lines=[
            ScriptLine(line_id=0, chapter_id="ep_t1", claim_id="C1", tts_group=0, display_text="猪胴体查处。", spoken_text="猪胴体查处。"),
            ScriptLine(line_id=1, chapter_id="ep_t2", claim_id="C2", tts_group=0, display_text="要求CCC认证。", spoken_text="要求CCC认证。"),
        ],
    )
    pron_hits = _scan_high_risk_pronunciations(sc_coll)
    assert len(pron_hits) == 2
    assert "胴体" in pron_hits[0] and "CCC" not in pron_hits[0]
    assert "CCC" in pron_hits[1] and "胴体" not in pron_hits[1]

    mf = build_render_manifest(
        sc_coll,
        {
            "duration": 4.0,
            "sentences": [
                {"i": 0, "a": 0.0, "b": 2.0, "text": "猪胴体查处。"},
                {"i": 1, "a": 2.0, "b": 4.0, "text": "要求CCC认证。"},
            ],
        },
        {},
    )
    assert mf["sentences"][0]["chapter_id"] == "ep_t1"
    assert mf["sentences"][1]["chapter_id"] == "ep_t2"

    # 3. citeline episode forwards --reuse-script / --approve-script / --skip-tts / --skip-live-shot / --no-align-whisper / --whisper-model
    captured: list[list[str]] = []
    real_main = cli_mod.main

    def _spy_main(argv=None):
        if argv and argv[0] == "produce":
            captured.append(list(argv))
            return 0
        return real_main(argv)

    spec = tmp_path / "ep.yaml"
    spec.write_text(f"briefs:\n  - {tmp_path / 'b.json'}\nsnapshots: false\n", encoding="utf-8")
    monkeypatch.setattr(cli_mod, "main", _spy_main)
    rc = real_main([
        "episode", "--spec", str(spec), "--no-snapshots",
        "--reuse-script", "--approve-script", "--skip-tts",
        "--skip-live-shot", "--no-align-whisper", "--whisper-model", "small",
    ])
    assert rc == 0 and len(captured) == 1
    fwd = captured[0]
    for flag in ("--reuse-script", "--approve-script", "--skip-tts", "--skip-live-shot", "--no-align-whisper", "--whisper-model"):
        assert flag in fwd
    assert "small" in fwd










