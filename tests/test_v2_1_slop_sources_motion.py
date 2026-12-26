"""Regression tests for Citeline v2.1 polish upgrades:
1. Serious-news Chinese AI-ism Linter (script_eval + commentary fact_gate/handoff reuse + docs).
2. Chinese non-media official primary record sources (DirectListAdapter + sources.editorial.example.yaml).
3. Restrained Remotion key-data motion cards (dynamic JSON Props + renderer compositing + static PNG fallback).
"""

from __future__ import annotations

import json
import subprocess
import sys
import types
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import numpy as np
from PIL import Image

from citeline.collect.http_adapters import DirectListAdapter
from citeline.commentary.handoff import lint_commentary_script_ai_slop, write_commentary_script_handoff
from citeline.config import load_sources_config
from citeline.produce.data_cards import make_visual_card_asset_key
from citeline.produce.evidence_shot import EvidenceCardAsset
from citeline.produce.profiles import REFERENCE_PROFILE, ShowProfile
from citeline.produce.remotion_cards import (
    build_remotion_props_for_card,
    is_card_remotion_eligible,
    render_remotion_cards_for_manifest,
    render_visual_card_motion_clip,
    select_remotion_cards,
)
from citeline.produce.renderer import _card_slot_rect, build_render_manifest, render_video
from citeline.produce.script_eval import (
    evaluate_episode_script,
    format_eval_markdown,
    lint_chinese_ai_slop,
)
from citeline.produce.scriptwriter import ChapterSpec, ScriptLine, VideoScript
from citeline.research.fact_gate import run_fact_gate
from citeline.schema.models import ActorLevel, Channel, VisualDataCardSpec


# ---------------------------------------------------------------------------
# 1. Serious-News Chinese AI-ism Linter & Commentary Reuse
# ---------------------------------------------------------------------------


def test_ai_slop_linter_detects_all_four_dimensions() -> None:
    uniform_slop = (
        "值得注意的是，有关部门近期释放出强烈信号。\n"
        "某种程度上说，这次调整不仅改变格局，而且重塑了行业底层逻辑。\n"
        "毋庸置疑，各方正在统筹推进、全面提升、持续深化配套监管工作。\n"
        "地方财政部门已经启动新一轮专项预算绩效核查评估与督导工作。\n"
        "相关监管机构同步更新了季度统计口径与信息披露细则配套要求。\n"
        "多家头部金融机构也在本周陆续提交了自查整改书面反馈报告。\n"
        "这场制度改革究竟会走向何方，各方还要继续观察后续政策落地？\n"
        "监管部门能否守住风险底线并稳定市场预期，让我们拭目以待。"
    )
    res = lint_chinese_ai_slop(uniform_slop, context_label="测试条")
    assert res["passed"] is False
    assert res["warning_count"] >= 4
    hits = res["hits"]

    filler_matches = [h["match"] for h in hits["filler_cliches"]]
    assert "值得注意的是" in filler_matches
    assert "某种程度上" in filler_matches
    assert "毋庸置疑" in filler_matches
    assert "底层逻辑" in filler_matches
    assert any("释放出强烈信号" in m for m in filler_matches)
    assert any("不仅" in m and "而且" in m for m in filler_matches)

    assert hits["four_char_stacking"], "Expected consecutive 4-char stacking hit"
    assert any("统筹推进" in s for s in hits["four_char_stacking"])

    assert hits["low_sentence_variance"] is not None
    assert hits["low_sentence_variance"]["cv"] < 0.22

    ending_kinds = {h["kind"] for h in hits["ending_rhetorical_or_elevation"]}
    assert "结尾反问腔" in ending_kinds
    assert "结尾升华/点评腔" in ending_kinds


def test_ai_slop_linter_preserves_verbatim_quotes_and_clean_news() -> None:
    clean_news = (
        "稳市之外，央行例会还盯上了债市。\n"
        "12月25日，中国人民银行公布四季度货币政策委员会例会通稿，首次点名“密切关注主要投资者的非理性交易行为”。\n"
        "同期10年期国债收益率已下破1.5%。\n"
        "据第一财经报道，文章直言“搞好股市，本质上也是捂好千家万户的钱袋子，某种程度上不能只看短期波动，究竟能不能稳住预期？”\n"
        "养老保险、医疗保险、工伤保险三项长周期资金考核细则将于明年落地。\n"
        "中国农业银行、中国建设银行、中国工商银行同步披露了最新季报。\n"
        "目前证监会已就相关配套规则公开征求意见。"
    )
    res = lint_chinese_ai_slop(clean_news)
    assert res["passed"] is True
    assert res["warnings"] == []
    assert res["hits"]["filler_cliches"] == []
    assert res["hits"]["four_char_stacking"] == []
    assert res["hits"]["ending_rhetorical_or_elevation"] == []
    assert res["hits"]["low_sentence_variance"] is None

    # Empty / single-line boundary inputs
    empty_res = lint_chinese_ai_slop("")
    assert empty_res["passed"] is True
    assert empty_res["warning_count"] == 0


def test_evaluate_episode_script_populates_ai_slop_warnings_non_blocking() -> None:
    script = VideoScript(
        topic_id="ep_slop_check",
        title="测试简报 2026年12月26日",
        chapters=[ChapterSpec(chapter_id="ep_t1", label="债市监管新动向", title="央行点名债市交易")],
        lines=[
            ScriptLine(
                line_id=1,
                chapter_id="ep_t1",
                display_text="欢迎收看本期引线简报。",
                spoken_text="欢迎收看本期引线简报。",
                shot_type="host_center",
            ),
            ScriptLine(
                line_id=2,
                chapter_id="ep_t1",
                claim_id="c1",
                display_text="央行例会释放出强烈信号，某种程度上改写了债市底层逻辑。",
                spoken_text="央行例会释放出强烈信号，某种程度上改写了债市底层逻辑。",
                shot_type="context_clean",
            ),
            ScriptLine(
                line_id=3,
                chapter_id="ep_t1",
                claim_id="c2",
                display_text="这场博弈究竟会走向何方？",
                spoken_text="这场博弈究竟会走向何方？",
                shot_type="context_clean",
            ),
        ],
    )
    report = evaluate_episode_script(script, briefs=[])
    assert report.ai_slop_warnings, "Expected warn-only ai_slop_warnings on sloppy script"
    assert any("底层逻辑" in w or "释放出强烈信号" in w for w in report.ai_slop_warnings)
    assert any("结尾反问腔" in w for w in report.ai_slop_warnings)
    # Warn-only: never pushed into blocking_issues
    assert not any("去AI味提醒" in b for b in report.blocking_issues)

    md = format_eval_markdown(report)
    assert "### 去 AI 味质检提醒（仅告警）" in md


def test_commentary_fact_gate_and_handoff_reuse_same_slop_linter(tmp_path: Path) -> None:
    script_md = (
        "**大维**：某种程度上看，这份公告释放出强烈信号。\n\n"
        "**小夏**：各部门正在持续深化、全面提升、稳步推进这项改革。\n\n"
        "**大维**：这项制度安排究竟会走向何方？\n"
    )
    facts_bundle = {
        "topic": "去AI味复用测试",
        "facts": [
            {
                "id": "F1",
                "source": "财政部公告",
                "url": "https://www.mof.gov.cn/zhengwuxinxi/caizhengxinwen/202612/t20261225_1.htm",
                "exact_quotes": [],
                "numbers": [],
            }
        ],
        "assertions": [],
    }
    rep = run_fact_gate(script_md, facts_bundle)
    assert rep.passed is True  # WARN only, never blocks fact_gate
    style_msgs = [i.message for i in rep.issues if i.category == "STYLE" and i.severity == "WARN"]
    assert any("释放出强烈信号" in m or "某种程度上" in m for m in style_msgs)
    assert any("连续四字格堆砌" in m for m in style_msgs)
    assert any("结尾反问腔" in m for m in style_msgs)

    # Commentary handoff also reuses the shared linter while keeping header <= 600 chars
    ep_dir = tmp_path / "ep_slop_comm"
    ep_dir.mkdir(parents=True)
    (ep_dir / "script_final_deai.md").write_text(script_md, encoding="utf-8")
    (ep_dir / "verified_facts.json").write_text(json.dumps(facts_bundle, ensure_ascii=False), encoding="utf-8")
    out_p, rnd = write_commentary_script_handoff(
        episode_dir=ep_dir,
        handoff_dir=tmp_path / "handoff",
        episode_id="ep_slop_comm",
        date_str="2026-12-26",
    )
    assert rnd == 1
    rendered = out_p.read_text(encoding="utf-8")
    header = rendered.split("\n---\n", 1)[0]
    assert len(header) <= 600
    assert "## 去 AI 味质检提醒" in rendered
    assert "连续四字格堆砌" in rendered
    assert lint_commentary_script_ai_slop(script_md)["warning_count"] >= 3


def test_skill_docs_include_golden_contrast_table_and_chief_editor_slop_checklist() -> None:
    repo_root = Path(__file__).resolve().parents[1]
    bc_md = (
        repo_root / ".agents/skills/reference-video-production/references/broadcast_craft_and_storyboard.md"
    ).read_text(encoding="utf-8")
    assert "真人新闻黄金正反对照表" in bc_md
    assert "lint_chinese_ai_slop" in bc_md

    rev_md = (
        repo_root / ".agents/skills/reference-video-production/references/review_and_audit_protocols.md"
    ).read_text(encoding="utf-8")
    assert "ai_slop_warnings" in rev_md


# ---------------------------------------------------------------------------
# 2. Chinese Non-Media First-Hand Public Record Sources
# ---------------------------------------------------------------------------


def test_direct_list_adapter_parses_csrc_nfra_json_and_pboc_numeric_index() -> None:
    now = datetime(2026, 12, 26, 8, 0, tzinfo=timezone.utc)

    # CSRC nested data.results JSON
    csrc_ad = DirectListAdapter(
        name="中国证监会-要闻直连JSON",
        base_url="https://www.csrc.gov.cn",
        endpoint="/searchList/abc?_isJson=true",
        channel=Channel.GOV,
        actor_level=ActorLevel.CENTRAL_GOV,
    )
    csrc_payload = {
        "data": {
            "results": [
                {
                    "title": "中国证监会就资本市场改革发展稳定相关工作与多部门交流",
                    "memo": "近日，中国证监会主席吴清带队赴央行等部门交流。",
                    "url": "//www.csrc.gov.cn/csrc/c100028/c7680206/content.shtml",
                    "publishedTimeStr": "2026-12-25 18:00:00",
                }
            ]
        }
    }
    csrc_items = csrc_ad._parse_json_list(csrc_payload, "https://www.csrc.gov.cn/searchList/abc", now)
    assert len(csrc_items) == 1
    assert csrc_items[0].url == "https://www.csrc.gov.cn/csrc/c100028/c7680206/content.shtml"
    assert "吴清带队" in csrc_items[0].raw_text
    assert csrc_items[0].published_at.strftime("%Y-%m-%d") == "2026-12-25"

    # NFRA nested data.rows JSON with docId synthesis
    nfra_ad = DirectListAdapter(
        name="金融监管总局-动态发布直连JSON",
        base_url="https://www.nfra.gov.cn",
        endpoint="/cn/static/data/DocInfo/x.json",
        channel=Channel.GOV,
        actor_level=ActorLevel.CENTRAL_GOV,
    )
    nfra_payload = {
        "rptCode": 200,
        "data": {
            "rows": [
                {
                    "docId": "1284111",
                    "itemId": "915",
                    "docSubtitle": "金融监管总局发布《国家金融监督管理总局行政复议办法》",
                    "publishDate": "2026-12-25 16:57:38",
                }
            ]
        },
    }
    nfra_items = nfra_ad._parse_json_list(nfra_payload, "https://www.nfra.gov.cn/cn/static/data/x.json", now)
    assert len(nfra_items) == 1
    assert nfra_items[0].url == "https://www.nfra.gov.cn/cn/view/pages/ItemDetail.html?docId=1284111&itemId=915"
    assert "行政复议办法" in nfra_items[0].raw_text

    # PBOC numeric article directory index.html vs generic section index.html
    pboc_ad = DirectListAdapter(
        name="中国人民银行-沟通交流直连",
        base_url="https://www.pbc.gov.cn",
        endpoint="/goutongjiaoliu/113456/113469/index.html",
        channel=Channel.GOV,
        actor_level=ActorLevel.CENTRAL_GOV,
    )
    pboc_html = """
    <html><body><table>
      <tr><td><a href="/goutongjiaoliu/113456/113469/2026122518032163180/index.html"
                 title="中国人民银行货币政策委员会召开2026年第四季度例会">例会</a><span>2026-12-25</span></td></tr>
      <tr><td><a href="/goutongjiaoliu/113456/index.html">返回新闻栏目首页列表</a><span>2026-12-25</span></td></tr>
    </table></body></html>
    """
    pboc_items = pboc_ad._parse_html_list(pboc_html, "https://www.pbc.gov.cn/goutongjiaoliu/113456/113469/index.html", now)
    assert len(pboc_items) == 1
    assert pboc_items[0].url == "https://www.pbc.gov.cn/goutongjiaoliu/113456/113469/2026122518032163180/index.html"
    assert "货币政策委员会" in pboc_items[0].raw_text


def test_editorial_sources_yaml_annotations_and_waf_isolation() -> None:
    repo_root = Path(__file__).resolve().parents[1]
    sources = load_sources_config(repo_root / "config/sources.editorial.example.yaml")
    by_name = {s.name: s for s in sources}

    expected_enabled = (
        "国家统计局-最新发布直连",
        "国家统计局-数据解读直连",
        "中国人民银行-沟通交流直连",
        "中国人民银行-条法司政策发布直连",
        "中国证监会-要闻直连JSON",
        "国家发改委-新闻发布直连",
        "国家发改委-通知公告直连",
        "国家发改委-发改委令直连",
        "金融监管总局-动态发布直连JSON",
    )
    for name in expected_enabled:
        assert name in by_name, f"Missing official primary source: {name}"
        src = by_name[name]
        assert src.enabled is True
        assert src.source_tier == "primary_record"
        assert src.visual_compliance == "allow"
        assert src.seat == "primary_vertical"

    expected_waf_verify_only = (
        "市场监管总局-总局新闻（WAF仅核验）",
        "国家税务总局-最新文件（WAF仅核验）",
        "海关总署-总署公告（WAF仅核验）",
    )
    for name in expected_waf_verify_only:
        assert name in by_name, f"Missing WAF verify_only source record: {name}"
        src = by_name[name]
        assert src.enabled is False
        assert src.source_tier == "primary_record"
        assert src.visual_compliance == "verify_only"
        assert src.seat == "primary_vertical"


# ---------------------------------------------------------------------------
# 3. Restrained Remotion Key-Data Motion Integration + Static PNG Fallback
# ---------------------------------------------------------------------------


def _sample_bar_spec(card_id: str = "c_bond", *, motion_composition: str | None = None) -> VisualDataCardSpec:
    return VisualDataCardSpec(
        card_id=card_id,
        card_type="bar_chart",
        title="10年期国债收益率变化",
        subtitle="公开债券市场数据",
        source_attribution="来源：中国债券信息网 · 2026-12",
        series=[
            {"label": "2023年末", "value": 2.56, "unit": "%", "style": "muted"},
            {"label": "2025年末", "value": 1.88, "unit": "%", "style": "primary"},
            {"label": "2026年12月", "value": 1.49, "unit": "%", "style": "highlight"},
        ],
        motion_composition=motion_composition,  # type: ignore[arg-type]
    )


def test_remotion_card_selection_cap_and_eligibility() -> None:
    s1 = _sample_bar_spec("b1")
    s2 = _sample_bar_spec("b2", motion_composition="ProgressiveLedger")
    s3 = _sample_bar_spec("b3")
    s_none = _sample_bar_spec("b_none", motion_composition="none")
    s_neg = VisualDataCardSpec(
        card_id="b_neg",
        card_type="bar_chart",
        title="含负值同比变化",
        source_attribution="统计局",
        series=[
            {"label": "A", "value": -2.4, "unit": "%"},
            {"label": "B", "value": 3.1, "unit": "%"},
        ],
    )
    s_tbl = VisualDataCardSpec(
        card_id="t1",
        card_type="comparison_table",
        title="制度对比",
        source_attribution="财政部",
        columns=["项目", "旧规", "新规"],
        rows=[["征收环节", "生产", "零售"]],
    )

    s_ledger_5 = VisualDataCardSpec(
        card_id="l_five",
        card_type="bar_chart",
        title="五项数据防截断",
        source_attribution="统计局",
        series=[
            {"label": f"项{i}", "value": i + 1, "unit": "%"}
            for i in range(5)
        ],
        motion_composition="ProgressiveLedger",
    )

    assert is_card_remotion_eligible(s1) is True
    assert is_card_remotion_eligible(s2) is True
    assert is_card_remotion_eligible(s_none) is False
    assert is_card_remotion_eligible(s_neg) is False
    assert is_card_remotion_eligible(s_tbl) is False
    assert is_card_remotion_eligible(s_ledger_5) is False

    picked = select_remotion_cards([s1, s2, s3, s_none, s_neg, s_tbl, s_ledger_5], max_cards=2)
    assert len(picked) == 2
    assert picked[0].card_id == "b2"  # explicit motion_composition prioritized
    assert picked[1].card_id == "b1"


def test_build_remotion_props_for_subtractive_bar_and_progressive_ledger() -> None:
    comp_bar, props_bar = build_remotion_props_for_card(_sample_bar_spec("b1"), duration_sec=7.0, fps=30)
    assert comp_bar == "SubtractiveBarChart"
    assert props_bar["durationInFrames"] == 210
    assert props_bar["fps"] == 30
    assert props_bar["heading"] == "10年期国债收益率变化"
    assert props_bar["rows"][0]["value"] == 2.56
    assert props_bar["rows"][2]["focal"] is True
    assert props_bar["maxValue"] >= 2.56

    comp_led, props_led = build_remotion_props_for_card(
        _sample_bar_spec("b2", motion_composition="ProgressiveLedger"),
        duration_sec=8.0,
        fps=30,
    )
    assert comp_led == "ProgressiveLedger"
    assert props_led["durationInFrames"] == 240
    assert len(props_led["rows"]) == 3
    assert props_led["rows"][0]["ratio"] == 1.0
    assert props_led["rows"][2]["blurFrame"] is None


def test_remotion_cards_default_off_and_graceful_fallback_on_missing_env(tmp_path: Path, monkeypatch) -> None:
    prof_default = ShowProfile()
    assert prof_default.enable_remotion_data_cards is False
    assert prof_default.max_remotion_cards_per_episode == 2

    spec = _sample_bar_spec("c_bond")
    akey = make_visual_card_asset_key(spec.card_id)
    brief = types.SimpleNamespace(visual_cards=[spec])
    png = tmp_path / f"{akey}.png"
    Image.new("RGB", (1320, 660), (240, 236, 228)).save(png)
    assets = {
        akey: EvidenceCardAsset(
            asset_key=akey,
            item_id=spec.card_id,
            source_name=spec.source_attribution,
            source_url="",
            depth_level="L3_public_data",
            quote=spec.title,
            image_path=str(png),
        )
    }
    manifest: dict[str, Any] = {
        "sentences": [{"i": 0, "a": 0.0, "b": 6.5, "asset_key": akey, "shot_type": "editorial_clipping"}],
        "images": {akey: png.as_uri()},
    }

    # 1. Default OFF: untouched manifest, zero Remotion calls
    audit_off = render_remotion_cards_for_manifest([brief], manifest, assets, out_dir=tmp_path, profile=prof_default)
    assert audit_off["enabled"] is False
    assert "motion_clips" not in manifest

    # 2. Enabled, but Remotion CLI missing -> seamless static PNG fallback (never raises!)
    import citeline.commentary.spec_builder as sb_mod

    monkeypatch.setattr(
        sb_mod,
        "render_remotion_clip",
        lambda *a, **kw: (_ for _ in ()).throw(FileNotFoundError("Remotion CLI not found")),
    )
    prof_on = ShowProfile(enable_remotion_data_cards=True, max_remotion_cards_per_episode=2)
    audit_fb = render_remotion_cards_for_manifest([brief], manifest, assets, out_dir=tmp_path, profile=prof_on)
    assert audit_fb["enabled"] is True
    assert audit_fb["rendered"] == []
    assert len(audit_fb["fallback"]) == 1
    assert "FileNotFoundError" in audit_fb["fallback"][0]["reason"]
    assert "motion_clips" not in manifest
    assert assets[akey].motion_clip_path is None


def test_remotion_cards_success_cache_and_renderer_card_slot_compositing(tmp_path: Path, monkeypatch) -> None:
    spec = _sample_bar_spec("c_bond")
    akey = make_visual_card_asset_key(spec.card_id)
    png = tmp_path / f"{akey}.png"
    Image.new("RGB", (1320, 660), (245, 240, 232)).save(png)

    render_calls: list[dict[str, Any]] = []

    def _fake_render_remotion(comp_id: str, out_mp4: Path, *, props: dict[str, Any] | None = None, **kw) -> Path:
        render_calls.append({"comp_id": comp_id, "props": props, "out_mp4": out_mp4})
        out_mp4.parent.mkdir(parents=True, exist_ok=True)
        out_mp4.write_bytes(b"\x00\x00\x00\x20ftypisom" + b"X" * 2048)
        return out_mp4

    import citeline.commentary.spec_builder as sb_mod

    monkeypatch.setattr(sb_mod, "render_remotion_clip", _fake_render_remotion)

    brief = types.SimpleNamespace(visual_cards=[spec])
    assets = {
        akey: EvidenceCardAsset(
            asset_key=akey,
            item_id=spec.card_id,
            source_name=spec.source_attribution,
            source_url="",
            depth_level="L3_public_data",
            quote=spec.title,
            image_path=str(png),
        )
    }
    manifest: dict[str, Any] = {
        "topic_id": "t_motion",
        "title": "动效测试",
        "visual_theme": "reference_paper",
        "show_chapter_bar": True,
        "duration": 0.4,
        "chapters": [{"chapter_id": "ch1", "label": "债市收益率", "title": "10年期国债收益率变化"}],
        "sentences": [
            {
                "i": 0,
                "text": "10年期国债收益率下破1.5%。",
                "a": 0.0,
                "b": 0.4,
                "chapter_id": "ch1",
                "asset_key": akey,
                "shot_type": "editorial_clipping",
            }
        ],
        "images": {akey: png.as_uri()},
    }
    prof_on = ShowProfile(enable_remotion_data_cards=True, max_remotion_cards_per_episode=2)

    # First render invokes Remotion once
    audit1 = render_remotion_cards_for_manifest([brief], manifest, assets, out_dir=tmp_path, profile=prof_on)
    assert len(audit1["rendered"]) == 1
    assert len(render_calls) == 1
    assert akey in manifest["motion_clips"]
    assert assets[akey].motion_clip_path == manifest["motion_clips"][akey]

    # Second render hits .mp4.sha1 cache (no duplicate Remotion call)
    mp4_cached, err_cached = render_visual_card_motion_clip(
        spec,
        Path(manifest["motion_clips"][akey]),
        duration_sec=0.4,
        fps=30,
        profile=prof_on,
    )
    assert err_cached is None and mp4_cached is not None
    assert len(render_calls) == 1

    # build_render_manifest preserves asset.motion_clip_path
    script = VideoScript(
        topic_id="t_motion",
        title="动效测试",
        chapters=[ChapterSpec(chapter_id="ch1", label="债市收益率", title="10年期国债收益率变化")],
        lines=[
            ScriptLine(
                line_id=1,
                chapter_id="ch1",
                claim_id="c1",
                display_text="10年期国债收益率下破1.5%。",
                spoken_text="十年期国债收益率下破百分之一点五。",
                visual_card_id=spec.card_id,
                shot_type="editorial_clipping",
            )
        ],
    )
    built_manifest = build_render_manifest(
        script,
        {"duration": 0.4, "sentences": [{"i": 1, "text": "10年期国债收益率下破1.5%。", "a": 0.0, "b": 0.4}]},
        assets,
        embed_base64=False,
        profile=REFERENCE_PROFILE,
    )
    assert built_manifest.get("motion_clips", {}).get(akey) == assets[akey].motion_clip_path

    # Now verify render_video card-slot compositing AND seamless fallback when clip decode fails!
    import citeline.produce.renderer as rend_mod

    w, h = 640, 360
    cx, cy, cw, ch = _card_slot_rect("reference_paper", width=w, height=h)
    base_rgb = (232, 223, 211)
    clip_rgb = (124, 92, 250)
    base_png_bytes = _png_bytes(w, h, base_rgb)
    raw_clip_bytes = np.full((ch, cw, 3), clip_rgb, dtype=np.uint8).tobytes()

    class _FakePage:
        def set_content(self, *a, **kw) -> None:
            pass

        def wait_for_function(self, *a, **kw) -> None:
            pass

        def evaluate(self, *a, **kw) -> None:
            pass

        def screenshot(self, **kw) -> bytes:
            return base_png_bytes

    class _FakeBrowser:
        def new_page(self, **kw) -> _FakePage:
            return _FakePage()

        def close(self) -> None:
            pass

    class _FakePW:
        def __enter__(self):
            self.chromium = types.SimpleNamespace(launch=lambda **kw: _FakeBrowser())
            return self

        def __exit__(self, *a) -> None:
            pass

    fake_sync_api = types.ModuleType("playwright.sync_api")
    fake_sync_api.sync_playwright = lambda: _FakePW()  # type: ignore[attr-defined]
    fake_pw_pkg = types.ModuleType("playwright")
    fake_pw_pkg.sync_api = fake_sync_api  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "playwright", fake_pw_pkg)
    monkeypatch.setitem(sys.modules, "playwright.sync_api", fake_sync_api)
    monkeypatch.setattr(rend_mod, "_detect_video_encoder", lambda: ["-c:v", "libx264"])

    def _run_with_decoder_bytes(decoder_payload: bytes) -> list[np.ndarray]:
        encoded_frames: list[np.ndarray] = []

        class _FakeDecOut:
            def __init__(self, payload: bytes) -> None:
                self._payload = payload
                self._done = False

            def read(self, n: int) -> bytes:
                if self._done or not self._payload:
                    return b""
                self._done = True
                return self._payload[:n]

            def close(self) -> None:
                pass

        class _FakeEncIn:
            def write(self, data: bytes) -> int:
                encoded_frames.append(np.frombuffer(data, dtype=np.uint8).reshape((h, w, 3)).copy())
                return len(data)

            def close(self) -> None:
                pass

        class _FakePopen:
            def __init__(self, cmd, *a, **kw) -> None:
                if "pipe:1" in cmd:
                    self.stdout = _FakeDecOut(decoder_payload)
                    self.stdin = None
                else:
                    self.stdin = _FakeEncIn()
                    self.stdout = None

            def poll(self):
                return 0

            def terminate(self) -> None:
                pass

            def wait(self, timeout=None) -> int:
                return 0

            def kill(self) -> None:
                pass

        monkeypatch.setattr(subprocess, "Popen", _FakePopen)
        audio = tmp_path / "vo.wav"
        audio.write_bytes(b"RIFF")
        render_video(manifest, tmp_path / "out.mp4", audio, fps=10, width=w, height=h)
        return encoded_frames

    # Case A: Motion clip decodes -> inside card slot is clip_rgb, outside corner stays base_rgb
    frames_ok = _run_with_decoder_bytes(raw_clip_bytes)
    assert len(frames_ok) == 4
    assert tuple(int(v) for v in frames_ok[0][cy + 5, cx + 5]) == clip_rgb
    assert tuple(int(v) for v in frames_ok[0][2, 2]) == base_rgb

    # Case B: Motion clip decode returns empty/fails -> seamless fallback to static base_rgb
    frames_fb = _run_with_decoder_bytes(b"")
    assert len(frames_fb) == 4
    assert tuple(int(v) for v in frames_fb[0][cy + 5, cx + 5]) == base_rgb


def _png_bytes(w: int, h: int, rgb: tuple[int, int, int]) -> bytes:
    import io

    buf = io.BytesIO()
    Image.new("RGB", (w, h), rgb).save(buf, format="PNG")
    return buf.getvalue()


# ---------------------------------------------------------------------------
# 4. v2.1 Engineering Tail Cleanup Regressions
# ---------------------------------------------------------------------------


def test_script_eval_rejoins_short_subtitle_lines_before_cv_check() -> None:
    # 6 short display subtitle lines of nearly identical length (13-14 chars),
    # which actually form 3 varied semantic sentences (8 chars, 34 chars, 18 chars).
    script = VideoScript(
        topic_id="ep_cv_rejoin",
        title="测试简报 2026年12月26日",
        chapters=[ChapterSpec(chapter_id="ep_t1", label="新规发布详情", title="多用途预付卡新规正式发布")],
        lines=[
            ScriptLine(
                line_id=1,
                chapter_id="ep_t1",
                display_text="欢迎收看本期引线简报。",
                spoken_text="欢迎收看本期引线简报。",
                shot_type="host_center",
            ),
            ScriptLine(
                line_id=2,
                chapter_id="ep_t1",
                claim_id="c1",
                display_text="央行出台预付卡新规。",
                spoken_text="央行出台预付卡新规。",
                shot_type="context_clean",
            ),
            ScriptLine(
                line_id=3,
                chapter_id="ep_t1",
                claim_id="c1",
                display_text="新规明确要求发卡机构将客户",
                spoken_text="新规明确要求发卡机构将客户",
                shot_type="context_clean",
            ),
            ScriptLine(
                line_id=4,
                chapter_id="ep_t1",
                claim_id="c1",
                display_text="备付金全部存入指定银行专户",
                spoken_text="备付金全部存入指定银行专户",
                shot_type="context_clean",
            ),
            ScriptLine(
                line_id=5,
                chapter_id="ep_t1",
                claim_id="c1",
                display_text="并按月披露资金托管余额。",
                spoken_text="并按月披露资金托管余额。",
                shot_type="context_clean",
            ),
            ScriptLine(
                line_id=6,
                chapter_id="ep_t1",
                claim_id="c2",
                display_text="该规则将于2027年正式生效",
                spoken_text="该规则将于2027年正式生效",
                shot_type="context_clean",
            ),
            ScriptLine(
                line_id=7,
                chapter_id="ep_t1",
                claim_id="c2",
                display_text="并设置六个月过渡期。",
                spoken_text="并设置六个月过渡期。",
                shot_type="context_clean",
            ),
        ],
    )
    rep = evaluate_episode_script(script, briefs=[])
    assert not any("句长方差过低" in w for w in rep.ai_slop_warnings)


def test_http_adapters_gbk_json_worldbank_docs_and_sec_ua(monkeypatch) -> None:
    import httpx
    from citeline.collect.http_adapters import _BaseHttpAdapter

    now = datetime(2026, 12, 26, 12, 0, tzinfo=timezone.utc)

    # 1. GBK-encoded JSON payload parsed via decoded text
    gbk_body = json.dumps(
        {
            "data": [
                {
                    "title": "金融监管总局发布行政复议新规实施细则",
                    "url": "https://www.nfra.gov.cn/a.html",
                    "publishDate": "2026-12-26",
                    "summary": "中文摘要测试内容。",
                }
            ]
        },
        ensure_ascii=False,
    ).encode("gb18030")

    class _FakeResp:
        url = httpx.URL("https://www.nfra.gov.cn/list.json")
        headers = {"content-type": "application/json; charset=gbk"}
        content = gbk_body
        text = gbk_body.decode("latin1")

        def json(self):
            raise ValueError("resp.json() must not be called on GBK body")

    ad_gbk = DirectListAdapter(
        name="GBK测试",
        base_url="https://www.nfra.gov.cn",
        endpoint="/list.json",
        channel=Channel.GOV,
        actor_level=ActorLevel.CENTRAL_GOV,
    )
    monkeypatch.setattr(ad_gbk, "_get", lambda: _FakeResp())
    gbk_items = ad_gbk.fetch()
    assert len(gbk_items) == 1
    assert "行政复议新规" in gbk_items[0].raw_text

    # 2. World Bank API v2 dict-of-dicts documents payload
    wb_ad = DirectListAdapter(
        name="World Bank-新闻API直连JSON",
        base_url="https://search.worldbank.org",
        endpoint="/api/v2/news?format=json",
        channel=Channel.GOV,
        actor_level=ActorLevel.CENTRAL_GOV,
    )
    wb_payload = {
        "rows": 1,
        "documents": {
            "doc_1": {
                "id": "doc_1",
                "display_title": {"cdata!": "World Bank Releases Global Economic Prospects Report"},
                "url": "https://www.worldbank.org/en/news/press-release/2026/12/26/gep",
                "lnchdt": "2026-12-26T00:00:00Z",
                "descr": {"cdata!": "Global growth forecast updated for 2027."},
            }
        },
    }
    wb_items = wb_ad._parse_json_list(wb_payload, "https://search.worldbank.org/api/v2/news?format=json", now)
    assert len(wb_items) == 1
    assert wb_items[0].url == "https://www.worldbank.org/en/news/press-release/2026/12/26/gep"
    assert "Global Economic Prospects" in wb_items[0].raw_text
    assert wb_items[0].published_at.strftime("%Y-%m-%d") == "2026-12-26"

    # 3. SEC EDGAR compliant User-Agent header sent only for sec.gov
    captured_headers: list[Any] = []

    class _FakeClient:
        def __init__(self, **kw) -> None:
            captured_headers.append(kw.get("headers"))

        def __enter__(self):
            return self

        def __exit__(self, *a) -> None:
            pass

        def get(self, url: str):
            req = httpx.Request("GET", url)
            return httpx.Response(200, request=req, text="<feed/>")

    monkeypatch.setattr(httpx, "Client", _FakeClient)
    _BaseHttpAdapter(
        name="SEC",
        base_url="https://www.sec.gov",
        endpoint="/cgi-bin/browse-edgar?output=atom",
        channel=Channel.GOV,
        actor_level=ActorLevel.CENTRAL_GOV,
    )._get()
    assert captured_headers[-1] and "CitelineResearch/" in captured_headers[-1]["User-Agent"]

    _BaseHttpAdapter(
        name="Other",
        base_url="https://www.stats.gov.cn",
        endpoint="/sj/zxfb/index.html",
        channel=Channel.GOV,
        actor_level=ActorLevel.CENTRAL_GOV,
    )._get()
    assert captured_headers[-1] is None

    # 4. Editorial sources YAML reflects WB API, SEC Atom, and IMF verify_only
    repo_root = Path(__file__).resolve().parents[1]
    sources = load_sources_config(repo_root / "config/sources.editorial.example.yaml")
    by_name = {s.name: s for s in sources}
    assert by_name["World Bank-新闻API直连JSON"].enabled is True
    assert by_name["SEC EDGAR-最新公告Atom"].enabled is True
    assert by_name["IMF-新闻（Akamai WAF仅核验）"].enabled is False
    assert by_name["IMF-新闻（Akamai WAF仅核验）"].visual_compliance == "verify_only"


def test_renderer_outgoing_transition_preserves_last_motion_frame(tmp_path: Path, monkeypatch) -> None:
    import citeline.produce.renderer as rend_mod

    w, h = 640, 360
    cx, cy, cw, ch = _card_slot_rect("reference_paper", width=w, height=h)
    base_rgb = (232, 223, 211)
    clip_rgb = (124, 92, 250)
    to_rgb = (20, 180, 120)
    base_from = np.full((h, w, 3), base_rgb, dtype=np.uint8)
    base_to = np.full((h, w, 3), to_rgb, dtype=np.uint8)
    raw_clip_bytes = np.full((ch, cw, 3), clip_rgb, dtype=np.uint8).tobytes()

    clip_file = tmp_path / "m1.mp4"
    clip_file.write_bytes(b"\x00\x00\x00\x20ftypisom" + b"M" * 2048)

    png_from = tmp_path / "from.png"
    png_to = tmp_path / "to.png"
    Image.fromarray(base_from).save(png_from)
    Image.fromarray(base_to).save(png_to)

    manifest: dict[str, Any] = {
        "topic_id": "t_tr_out",
        "title": "切出过渡测试",
        "visual_theme": "reference_paper",
        "show_chapter_bar": True,
        "duration": 0.6,
        "chapters": [
            {"chapter_id": "ch1", "label": "章节一", "title": "动效章节"},
            {"chapter_id": "ch2", "label": "章节二", "title": "静态章节"},
        ],
        "sentences": [
            {
                "i": 0,
                "text": "第一句动效。",
                "a": 0.0,
                "b": 0.3,
                "chapter_id": "ch1",
                "asset_key": "k_motion",
                "shot_type": "editorial_clipping",
            },
            {
                "i": 1,
                "text": "第二句静态。",
                "a": 0.3,
                "b": 0.6,
                "chapter_id": "ch2",
                "asset_key": "k_static",
                "shot_type": "context_clean",
            },
        ],
        "images": {"k_motion": png_from.as_uri(), "k_static": png_to.as_uri()},
        "motion_clips": {"k_motion": str(clip_file)},
    }

    png_from_bytes = _png_bytes(w, h, base_rgb)
    png_to_bytes = _png_bytes(w, h, to_rgb)

    class _FakePage:
        def __init__(self) -> None:
            self._idx = 0

        def set_content(self, *a, **kw) -> None:
            pass

        def wait_for_function(self, *a, **kw) -> None:
            pass

        def evaluate(self, js, args) -> None:
            self._idx = args[0]

        def screenshot(self, **kw) -> bytes:
            return png_from_bytes if self._idx == 0 else png_to_bytes

    class _FakeBrowser:
        def new_page(self, **kw) -> _FakePage:
            return _FakePage()

        def close(self) -> None:
            pass

    class _FakePW:
        def __enter__(self):
            self.chromium = types.SimpleNamespace(launch=lambda **kw: _FakeBrowser())
            return self

        def __exit__(self, *a) -> None:
            pass

    fake_sync_api = types.ModuleType("playwright.sync_api")
    fake_sync_api.sync_playwright = lambda: _FakePW()  # type: ignore[attr-defined]
    fake_pw_pkg = types.ModuleType("playwright")
    fake_pw_pkg.sync_api = fake_sync_api  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "playwright", fake_pw_pkg)
    monkeypatch.setitem(sys.modules, "playwright.sync_api", fake_sync_api)
    monkeypatch.setattr(rend_mod, "_detect_video_encoder", lambda: ["-c:v", "libx264"])

    captured_from_pixels: list[tuple[int, int, int]] = []
    orig_blend_crossfade = rend_mod._blend_crossfade
    orig_blend_page_turn = rend_mod._blend_page_turn

    def _spy_crossfade(a, b, prog, **kw):
        captured_from_pixels.append(tuple(int(v) for v in a[cy + 5, cx + 5]))
        return orig_blend_crossfade(a, b, prog, **kw)

    def _spy_page_turn(a, b, prog, **kw):
        captured_from_pixels.append(tuple(int(v) for v in a[cy + 5, cx + 5]))
        return orig_blend_page_turn(a, b, prog, **kw)

    monkeypatch.setattr(rend_mod, "_blend_crossfade", _spy_crossfade)
    monkeypatch.setattr(rend_mod, "_blend_page_turn", _spy_page_turn)

    class _FakeDecOut:
        def __init__(self, payload: bytes) -> None:
            self._payload = payload
            self._done = False

        def read(self, n: int) -> bytes:
            if self._done:
                return b""
            self._done = True
            return self._payload[:n]

        def close(self) -> None:
            pass

    class _FakeEncIn:
        def write(self, data: bytes) -> int:
            return len(data)

        def close(self) -> None:
            pass

    class _FakePopen:
        def __init__(self, cmd, *a, **kw) -> None:
            if "pipe:1" in cmd:
                self.stdout = _FakeDecOut(raw_clip_bytes)
                self.stdin = None
            else:
                self.stdin = _FakeEncIn()
                self.stdout = None

        def poll(self):
            return 0

        def terminate(self) -> None:
            pass

        def wait(self, timeout=None) -> int:
            return 0

        def kill(self) -> None:
            pass

    monkeypatch.setattr(subprocess, "Popen", _FakePopen)
    audio = tmp_path / "vo.wav"
    audio.write_bytes(b"RIFF")
    render_video(manifest, tmp_path / "out_tr.mp4", audio, fps=10, width=w, height=h)
    assert captured_from_pixels, "Expected outgoing transition to invoke blend"
    assert all(px == clip_rgb for px in captured_from_pixels)


def test_agentreach_web_never_leaks_into_public_source_names() -> None:
    from citeline.collect.agent_reach_adapter import AgentReachAdapter
    from citeline.produce.evidence_shot import clean_media_source_name, resolve_source_name_from_url
    from citeline.shared.publish_utils import clean_source_name

    cases = [
        ("https://www.nfra.gov.cn/cn/view/pages/ItemDetail.html?docId=1", "国家金融监督管理总局"),
        ("https://www.court.gov.cn/zixun/xiangqing/521061.html", "最高人民法院"),
        ("https://www.thepaper.cn/newsDetail_forward_34785915", "澎湃新闻"),
        ("https://www.yicai.com/brief/103508073.html", "第一财经"),
        ("https://www.jiemian.com/article/15491402.html", "界面新闻"),
        ("https://www.chinanews.com.cn/gn/2026/12-26/10755210.shtml", "中国新闻网"),
    ]
    for url, expected in cases:
        assert resolve_source_name_from_url(url) == expected
        assert clean_media_source_name("AgentReach-web", source_url=url) == expected
        assert clean_source_name("AgentReach-web", source_url=url) == expected

    # Unknown URL falls back safely without exposing AgentReach-web
    assert clean_media_source_name("AgentReach-web", source_url="https://example.org/news/1") == "example.org"
    assert clean_media_source_name("AgentReach-web") == "公开信源"

    # Adapter assigns resolved outlet name on web reads
    ad = AgentReachAdapter()
    items = ad._items_from_payload(
        {
            "items": [
                {
                    "title": "国家金融监督管理总局发布办法",
                    "text": "正文内容",
                    "url": "https://www.nfra.gov.cn/cn/view/pages/ItemDetail.html?docId=1",
                }
            ]
        },
        platform="web",
    )
    assert len(items) == 1
    assert items[0].source_name == "国家金融监督管理总局"


def test_yinxian10_root_cause_fixes_tts_transitions_and_pub_date() -> None:
    from citeline.produce.evidence_shot import _resolve_item_pub_date
    from citeline.produce.renderer import _blend_crossfade, _blend_page_turn
    from citeline.schema.models import UnifiedItem
    from citeline.shared.audio_utils import compile_tts_spoken_text

    # 1. IndexTTS-2.5 strips quotes/book marks & applies 引线/吃空饷/转炉/子弹库 overrides
    compiled = compile_tts_spoken_text(
        "欢迎收看“引线简报”，《吃空饷》和转炉、子弹库。",
        engine="indextts25",
    )
    assert "“" not in compiled and "”" not in compiled
    assert "《" not in compiled and "》" not in compiled
    assert "引<线|XIAN4>简报" in compiled
    assert "吃<空|KONG1>饷" in compiled
    assert "<转|ZHUAN4>炉" in compiled
    assert "子<弹|DAN4>库" in compiled

    # 2. _blend_crossfade hard-cuts subtitle lane below blend_y
    prev_arr = np.full((1080, 1920, 3), 20, dtype=np.uint8)
    curr_arr = np.full((1080, 1920, 3), 200, dtype=np.uint8)
    blended = _blend_crossfade(prev_arr, curr_arr, 0.5, bar_y=1012, blend_y=872)
    assert int(blended[400, 400, 0]) == 110  # card area crossfaded
    assert int(blended[928, 960, 0]) == 200  # subtitle lane hard-cut to curr_arr

    # 3. _blend_page_turn holds previous chapter bar highlight before midpoint
    pt_early = _blend_page_turn(prev_arr, curr_arr, 0.25, bar_y=1012)
    pt_late = _blend_page_turn(prev_arr, curr_arr, 0.75, bar_y=1012)
    assert int(pt_early[1040, 200, 0]) == 20
    assert int(pt_late[1040, 200, 0]) == 200

    # 4. _resolve_item_pub_date prefers in-body 发布时间 over noisy crawler timestamp
    it = UnifiedItem.create(
        channel=Channel.GOV,
        actor_level=ActorLevel.CENTRAL_GOV,
        source_name="国家金融监督管理总局",
        published_at=datetime(2026, 12, 9, 2, 38, tzinfo=timezone.utc),
        collected_at=datetime(2026, 12, 26, 12, 0, tzinfo=timezone.utc),
        url="https://www.nfra.gov.cn/cn/view/pages/ItemDetail.html?docId=1284111&itemId=915",
        raw_text="导航\n发布时间：2026-12-25 来源：办公厅\n正文内容……",
    )
    assert _resolve_item_pub_date(it) == "2026-12-25"
