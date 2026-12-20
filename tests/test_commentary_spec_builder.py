from __future__ import annotations

import json
from pathlib import Path

import pytest
from PIL import Image

from citeline.commentary.audio import parse_dual_host_script, strip_script_anchors
from citeline.commentary.handoff import _scan_watchwords_in_text
from citeline.commentary.spec_builder import (
    build_cards_from_spec,
    compile_storyboard_from_script,
)


def test_anchors_stripped_and_speaker_preserved_across_mid_monologue_switch(tmp_path: Path) -> None:
    md = tmp_path / "script.md"
    md.write_text(
        "<!-- CHAPTER: 01 开场 -->\n"
        "<!-- CARD: intro_card -->\n"
        "**大维**：第一句讲政策背景。\n\n"
        "<!-- CARD: chart1 focus=true -->\n"
        "第二句仍在同一位大维发言里切换成图表。\n\n"
        "**小夏**：第三句轮到小夏追问。\n",
        encoding="utf-8",
    )
    chunks = parse_dual_host_script(md)
    assert len(chunks) == 3
    for ch in chunks:
        assert "CARD" not in ch["display"]
        assert "CARD" not in ch["pron"]
        assert "CHAPTER" not in ch["display"]
        assert "chart1" not in ch["display"]
    # Speaker continuity preserved across mid-monologue card switch
    assert chunks[0]["speaker"] == "dawei" and chunks[0]["turn_idx"] == 1
    assert chunks[1]["speaker"] == "dawei" and chunks[1]["turn_idx"] == 1
    assert chunks[2]["speaker"] == "xiaoxia" and chunks[2]["turn_idx"] == 2
    assert chunks[0]["card_id"] == "intro_card" and chunks[0]["card_focus"] is None
    assert chunks[1]["card_id"] == "chart1" and chunks[1]["card_focus"] is True
    assert chunks[2]["card_id"] == "chart1" and chunks[2]["card_focus"] is True


def test_pronunciation_radar_ignores_anchor_comments() -> None:
    sample = (
        "<!-- CHAPTER: 01 TEST -->\n"
        "<!-- CARD: ev01_mof31 focus=true -->\n"
        "**大维**：这里只讲正常中文句子，没有英文缩写。\n"
    )
    stripped = strip_script_anchors(sample)
    assert "ev01_mof31" not in stripped
    assert "CARD" not in stripped
    table = _scan_watchwords_in_text(sample, watchwords=["胴体"], replacement_keys=[])
    assert "ev01_mof31" not in table
    assert "CARD" not in table
    assert "CHAPTER" not in table
    assert "未检出" in table


def test_compile_storyboard_focus_precedence_and_guardrails(tmp_path: Path) -> None:
    spec = {
        "cards": [
            {"id": "c1", "type": "dark_chapter", "focus": False},
            {"id": "c2", "type": "bar_chart", "focus": True},
            {"id": "unused_card", "type": "dark_chapter"},
        ]
    }
    # 1. Valid script: omit focus -> inherits spec; explicit focus=false overrides spec True
    md = tmp_path / "ok.md"
    md.write_text(
        "<!-- CHAPTER: 01 破题 -->\n"
        "<!-- CARD: c1 -->\n"
        "**小夏**：开场句。\n\n"
        "<!-- CARD: c2 -->\n"
        "**大维**：继承 focus=true。\n\n"
        "<!-- CARD: c2 focus=false -->\n"
        "显式覆盖 focus=false。\n",
        encoding="utf-8",
    )
    sb, warns = compile_storyboard_from_script(md, spec)
    assert len(sb["shots"]) == 3
    assert sb["shots"][0] == {"from_s": 1, "to_s": 1, "asset": "cards/c1.png", "focus": False}
    assert sb["shots"][1] == {"from_s": 2, "to_s": 2, "asset": "charts/c2.png", "focus": True}
    assert sb["shots"][2] == {"from_s": 3, "to_s": 3, "asset": "charts/c2.png", "focus": False}
    assert any("unused_card" in w for w in warns)

    # 2. Missing anchor before S001 -> ValueError
    md_no_anc = tmp_path / "no_anc.md"
    md_no_anc.write_text("**小夏**：忘记写锚点了。\n", encoding="utf-8")
    with pytest.raises(ValueError, match="S001"):
        compile_storyboard_from_script(md_no_anc, spec)

    # 3. Undefined card_id -> ValueError
    md_bad_id = tmp_path / "bad_id.md"
    md_bad_id.write_text("<!-- CARD: missing_xyz -->\n**小夏**：坏卡片。\n", encoding="utf-8")
    with pytest.raises(ValueError, match="missing_xyz"):
        compile_storyboard_from_script(md_bad_id, spec)


def test_build_cards_from_spec_escape_hatch_and_redline_skip_logic(tmp_path: Path, monkeypatch) -> None:
    import citeline.commentary.spec_builder as sb_mod

    out_dir = tmp_path / "ep"
    (out_dir / "cards").mkdir(parents=True)
    (out_dir / "charts").mkdir(parents=True)

    # Pre-existing custom PNG + pre-existing official_redline PNG
    Image.new("RGB", (1560, 796), (240, 240, 245)).save(out_dir / "charts" / "custom_ok.png")
    redline_png = out_dir / "cards" / "ev_test.png"
    Image.new("RGB", (1260, 708), (255, 255, 255)).save(redline_png)

    capture_calls: list[str] = []

    def _fake_capture(url, quotes, footer, target_path, **kwargs):
        capture_calls.append(url)
        Image.new("RGB", (1260, 708), (250, 250, 250)).save(target_path)
        return True

    monkeypatch.setattr(sb_mod, "capture_official_redline_card", _fake_capture)

    spec = {
        "cards": [
            {
                "id": "ch1",
                "type": "dark_chapter",
                "num": "01",
                "kicker": "01 · 测试",
                "headline": "标题测试",
                "gold_lines": ["副标一行"],
            },
            {
                "id": "ev_test",
                "type": "official_redline",
                "url": "https://example.gov.cn/notice",
                "quotes": ["测试引文"],
                "source_footer": "示例部委",
            },
            {
                "id": "cust_ok",
                "type": "custom_png",
                "src": "charts/custom_ok.png",
                "focus": True,
            },
        ]
    }

    # 1. Default run skips existing official_redline
    r1 = build_cards_from_spec(spec, out_dir=out_dir, run_gate=False)
    assert r1["ok"] is True
    assert "ch1" in r1["generated"]
    assert "ev_test" in r1["skipped_redlines"]
    assert capture_calls == []

    # 2. --only ev_test forces recapture of just that card
    r2 = build_cards_from_spec(spec, out_dir=out_dir, only_id="ev_test", run_gate=False)
    assert r2["generated"] == ["ev_test"]
    assert len(capture_calls) == 1

    # 3. --force recaptures existing official_redline
    r3 = build_cards_from_spec(spec, out_dir=out_dir, force=True, run_gate=False)
    assert "ev_test" in r3["generated"]
    assert len(capture_calls) == 2

    # 4. Missing custom_png raises FileNotFoundError
    bad_spec = {"cards": [{"id": "bad_c", "type": "custom_png", "src": "charts/nope.png"}]}
    with pytest.raises(FileNotFoundError, match="custom_png"):
        build_cards_from_spec(bad_spec, out_dir=out_dir, run_gate=False)


def test_build_cards_from_spec_official_redline_offline_passes_visual_gate(tmp_path: Path) -> None:
    from PIL import Image

    fixture_html = tmp_path / "mock_official_spec.html"
    fixture_html.write_text(
        "<!DOCTYPE html><html lang='zh-CN'><head><meta charset='utf-8'><title>模拟条例</title></head><body>"
        "<aside class='sidebar'>右侧广告栏无关内容，包含货值金额15倍。</aside>"
        "<article class='rm_txt_con'>"
        "<h1>模拟生猪屠宰管理条例公告</h1>"
        "<p>前导条款说明：定点屠宰企业应当依法接受驻场检疫监督。</p>"
        "<p>核心罚则条款：货值金额1万元以上的，并处货值金额15倍以上30倍以下的罚款。</p>"
        "<p>配套条款说明：情节严重的，依法吊销生猪定点屠宰证书。</p>"
        "</article>"
        "<footer class='footer copyright'>版权所有 2026 模拟页脚</footer>"
        "</body></html>",
        encoding="utf-8",
    )
    spec = {
        "cards": [
            {
                "id": "ev_offline",
                "type": "official_redline",
                "url": fixture_html.as_uri(),
                "quotes": ["并处货值金额15倍以上30倍以下的罚款"],
                "source_footer": "来源：离线集成测试夹具",
            }
        ]
    }
    out_dir = tmp_path / "ep_offline"
    try:
        res = build_cards_from_spec(spec, out_dir=out_dir, run_gate=True)
    except Exception as exc:
        if "Executable doesn't exist" in str(exc) or "msedge" in str(exc).lower():
            pytest.skip(f"Headless Edge unavailable in test environment: {exc}")
        raise

    assert res["ok"] is True
    assert res["generated"] == ["ev_offline"]
    assert res["visual_gate"] is not None
    assert res["visual_gate"]["passed_count"] == 1
    assert res["visual_gate"]["fail_count"] == 0
    ev_png = out_dir / "cards" / "ev_offline.png"
    assert ev_png.is_file()
    with Image.open(ev_png) as im:
        assert im.size == (1920, 1080)
