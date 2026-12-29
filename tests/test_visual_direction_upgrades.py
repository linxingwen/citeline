from __future__ import annotations

import json
from pathlib import Path

import pytest
from PIL import Image

from citeline.commentary.evidence import (
    capture_webpage_context_card,
    is_dirty_page_title,
)
from citeline.commentary.renderer import _apply_dynamic_highlight_sweep
from citeline.commentary.spec_builder import (
    compile_storyboard_from_script,
    resolve_keyword_time_sec,
    sync_motion_props_with_vo,
)
from citeline.commentary.visual_gate import (
    check_dirty_evidence_titles,
    check_entity_consistency,
    check_highlight_readability,
    check_template_repetition,
    check_visual_sync_spoilers,
)


def test_is_dirty_page_title_filters_antibot_and_errors() -> None:
    assert is_dirty_page_title("安全验证") is True
    assert is_dirty_page_title("403 Forbidden") is True
    assert is_dirty_page_title("Access Denied | Example") is True
    assert is_dirty_page_title("Just a moment...") is True
    assert is_dirty_page_title("访问受限") is True
    assert is_dirty_page_title("页面不存在 - 404") is True
    assert is_dirty_page_title("教育部关于印发通知的公告") is False
    assert is_dirty_page_title("") is False


def test_capture_fullbleed_evidence_emits_hl_json_and_blocks_dirty_title(tmp_path: Path) -> None:
    dirty_html = tmp_path / "dirty.html"
    dirty_html.write_text(
        "<!doctype html><html><head><title>安全验证</title></head><body><p>请输入验证码</p></body></html>",
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="dirty_page_title"):
        capture_webpage_context_card(
            dirty_html.resolve().as_uri(),
            ["请输入验证码"],
            "脏页测试",
            tmp_path / "dirty.png",
            fullbleed=True,
        )
    assert not (tmp_path / "dirty.png").exists()

    clean_html = tmp_path / "clean.html"
    clean_html.write_text(
        """<!doctype html><html><head><meta charset="utf-8"><title>教育部通知测试</title></head>
        <body>
          <nav>导航条噪音不应出现</nav>
          <div class="ad-banner">广告横幅噪音</div>
          <article>
            <h1>教育部办公厅关于进一步加强中小学生睡眠管理工作的通知</h1>
            <p>第一段是背景介绍，用来构成上下语境。</p>
            <p>第三、小学上午上课时间一般不早于8:20，中学一般不早于8:00。</p>
            <p>第四、防止学业过重挤占睡眠时间。</p>
          </article>
          <video></video>
        </body></html>""",
        encoding="utf-8",
    )
    out_png = tmp_path / "sleep.png"
    ok = capture_webpage_context_card(
        clean_html.resolve().as_uri(),
        ["小学上午上课时间一般不早于8:20"],
        "教育部《睡眠管理工作通知》（2021-04）",
        out_png,
        fullbleed=True,
        dynamic_highlight=True,
        emit_highlight_meta=True,
    )
    assert ok is True
    assert out_png.is_file()
    with Image.open(out_png) as im:
        assert im.size == (1920, 1080)
    hl_path = out_png.with_suffix(".hl.json")
    assert hl_path.is_file()
    meta = json.loads(hl_path.read_text(encoding="utf-8"))
    assert meta["matched_quote"] == "小学上午上课时间一般不早于8:20"
    assert len(meta["rects"]) >= 1
    assert meta["min_rect_height"] >= 32


def test_dynamic_highlight_sweep_timing() -> None:
    base = Image.new("RGBA", (400, 120), (244, 241, 234, 255))
    rects = [{"x": 40, "y": 40, "w": 200, "h": 36}]
    # Before start_sec -> image untouched
    before = _apply_dynamic_highlight_sweep(base, rects, t_sec=9.9, start_sec=10.0)
    assert before.tobytes() == base.tobytes()
    # Halfway through sweep -> left side highlighted, far right still untouched
    mid = _apply_dynamic_highlight_sweep(base, rects, t_sec=10.2, start_sec=10.0, sweep_dur=0.5)
    assert mid.getpixel((60, 56)) != base.getpixel((60, 56))
    assert mid.getpixel((238, 56)) == base.getpixel((238, 56))
    # Completed sweep -> full width highlighted + crimson underline
    done = _apply_dynamic_highlight_sweep(base, rects, t_sec=10.8, start_sec=10.0, sweep_dur=0.48)
    assert done.getpixel((235, 56)) != base.getpixel((235, 56))
    # Bottom crimson underline pixel (y = 40+36+2-1 = 77)
    r, g, b, _ = done.getpixel((120, 77))
    assert r > 180 and g < 80 and b < 80


def test_resolve_keyword_time_sec_and_spec_builder_sync(tmp_path: Path) -> None:
    vo_manifest = {
        "sentences": [
            {
                "tts_group": "S001",
                "a": 0.0,
                "b": 4.0,
                "text": "2021年教育部发布通知。",
                "words": [
                    {"word": "2021年", "start": 0.1, "end": 0.8},
                    {"word": "教育部", "start": 0.9, "end": 1.6},
                    {"word": "发布通知", "start": 1.7, "end": 3.5},
                ],
            },
            {
                "tts_group": "S002",
                "a": 4.2,
                "b": 10.2,
                "text": "明确规定小学上午上课时间一般不早于八点二十。",
                "words": [
                    {"word": "明确规定", "start": 4.3, "end": 5.2},
                    {"word": "小学上午", "start": 5.4, "end": 6.4},
                    {"word": "上课时间", "start": 6.5, "end": 7.5},
                ],
            },
        ]
    }
    t_kw = resolve_keyword_time_sec(vo_manifest, 1, 2, "小学上午")
    assert t_kw == pytest.approx(5.4, abs=0.01)

    md = tmp_path / "script.md"
    md.write_text(
        "<!-- CHAPTER: 01 底座 -->\n"
        "<!-- CARD: web_sleep -->\n"
        "**沈清**：2021年教育部发布通知。\n\n"
        "明确规定小学上午上课时间一般不早于八点二十。\n",
        encoding="utf-8",
    )
    spec = {
        "cards": [
            {
                "id": "web_sleep",
                "type": "webpage_evidence",
                "url": "https://example.gov.cn",
                "quotes": ["小学上午"],
                "highlight_trigger": "小学上午",
                "out": "cards/web_sleep.png",
            }
        ]
    }
    sb, _ = compile_storyboard_from_script(md, spec, vo_manifest=vo_manifest)
    shot = sb["shots"][0]
    assert shot["stage_mode"] == "fullbleed"
    assert shot["highlight_start_sec"] == pytest.approx(5.4, abs=0.01)
    assert shot["highlight_meta"] == "cards/web_sleep.hl.json"

    motion_entry = {
        "id": "ledger_demo",
        "type": "motion_clip",
        "props": {
            "rows": [
                {"idx": "01", "label": "第一行", "value": 100, "enterFrame": 30, "trigger_keyword": "教育部"},
                {"idx": "02", "label": "第二行", "value": 200, "enterFrame": 90, "trigger_keyword": "小学上午"},
            ]
        },
    }
    synced = sync_motion_props_with_vo(motion_entry, vo_manifest, 1, 2, fps=30)
    assert synced["rows"][0]["enterFrame"] == 27  # 0.9s * 30fps
    assert synced["rows"][1]["enterFrame"] == 162  # 5.4s * 30fps
    assert synced["rows"][0]["blurFrame"] == 158
    assert synced["rows"][1]["blurFrame"] is None


def test_visual_gate_five_new_hard_checks(tmp_path: Path) -> None:
    cards_dir = tmp_path / "cards"
    cards_dir.mkdir()
    (cards_dir / "bad_title.hl.json").write_text(
        json.dumps({"title": "安全验证", "rects": [{"x": 10, "y": 10, "w": 100, "h": 20}]}),
        encoding="utf-8",
    )
    assert any("dirty_evidence_title" in x for x in check_dirty_evidence_titles(cards_dir))
    assert any("highlight_text_too_small" in x for x in check_highlight_readability(cards_dir, min_height_px=32))

    vo = {
        "sentences": [
            {"tts_group": "S001", "a": 0.0, "b": 10.0, "text": "四川多地强调不补课不调休。"},
        ]
    }
    sb = {
        "shots": [
            {
                "from_s": 1,
                "to_s": 1,
                "asset": "cards/web_xinhua_foshan.png",
                "highlight_trigger": "不补课",
                "highlight_start_sec": 0.2,
            }
        ]
    }
    assert any("visual_spoiler_early" in x for x in check_visual_sync_spoilers(sb, vo, max_lead_sec=1.5))

    spec = {
        "cards": [
            {"id": "l1", "remotion_composition": "ProgressiveLedger"},
            {"id": "l2", "remotion_composition": "ProgressiveLedger"},
            {
                "id": "web_xinhua_foshan",
                "type": "webpage_evidence",
                "source_footer": "新华网：佛山等地探索春秋假",
                "out": "cards/web_xinhua_foshan.png",
            },
        ]
    }
    assert any("template_layout_repetition" in x for x in check_template_repetition(spec))
    assert any("source_geo_mismatch" in x for x in check_entity_consistency(sb, spec, vo))


def test_run_visual_gate_wired_and_scoped_to_storyboard(tmp_path: Path) -> None:
    from citeline.commentary.visual_gate import run_visual_gate

    ep = tmp_path / "ep"
    (ep / "cards").mkdir(parents=True)
    # Used card: clean 1920x1080 dark editorial card with high-contrast text block
    used = Image.new("RGB", (1920, 1080), (22, 24, 44))
    from PIL import ImageDraw
    ImageDraw.Draw(used).rectangle([160, 120, 1760, 820], fill=(246, 247, 249))
    used.save(ep / "cards" / "web_ok.png")
    (ep / "cards" / "web_ok.hl.json").write_text(
        json.dumps({"schema_version": 2, "title": "教育部通知", "rects": [{"x": 200, "y": 400, "w": 500, "h": 42}]}),
        encoding="utf-8",
    )
    # Unused stale waste card in same directory — must NOT inflate denominator when storyboard is supplied
    Image.new("RGB", (100, 100), (0, 0, 0)).save(ep / "cards" / "waste_old.png")

    sb = {
        "shots": [
            {
                "from_s": 1,
                "to_s": 1,
                "asset": "cards/web_ok.png",
                "highlight_trigger": "通知",
                "highlight_start_sec": 0.1,
            }
        ]
    }
    vo = {"sentences": [{"tts_group": "S001", "a": 0.0, "b": 10.0, "text": "关于发布这个通知的内容。"}]}
    spec = {
        "cards": [
            {"id": "web_ok", "type": "webpage_evidence", "out": "cards/web_ok.png"},
            {"id": "l1", "remotion_composition": "ProgressiveLedger"},
            {"id": "l2", "remotion_composition": "ProgressiveLedger"},
        ]
    }
    rep = run_visual_gate(
        cards_dir=ep / "cards",
        storyboard=sb,
        episode_dir=ep,
        cards_spec=spec,
        vo_manifest=vo,
    )
    assert rep["scoped_to_storyboard"] is True
    assert rep["total_cards"] == 1
    assert any("visual_spoiler_early" in x for x in rep["gate_issues"])
    assert any("template_layout_repetition" in x for x in rep["gate_issues"])
    assert rep["fail_count"] >= 2


def test_sync_motion_props_handles_timeline_nodes_and_pron_dict_fixes_xing() -> None:
    from citeline.commentary.audio import to_pronunciation

    vo = {
        "sentences": [
            {"tts_group": "S001", "a": 100.0, "b": 110.0, "text": "2002年启动五天学制。"},
            {"tts_group": "S002", "a": 110.0, "b": 120.0, "text": "2008年启动课纲回调。"},
        ]
    }
    entry = {
        "id": "tl",
        "type": "motion_clip",
        "props": {
            "nodes": [
                {"year": "2002", "enterFrame": 10, "trigger_keyword": "2002"},
                {"year": "2008", "enterFrame": 20, "trigger_keyword": "2008"},
            ]
        },
    }
    synced = sync_motion_props_with_vo(entry, vo, 1, 2, fps=30)
    assert synced["nodes"][0]["enterFrame"] == 6  # clamped min 6 at 0.0s
    assert synced["nodes"][1]["enterFrame"] == 300  # 10.0s * 30fps
    assert synced["nodes"][1]["blurFrame"] is None

    from citeline.commentary.audio import load_merged_pronunciation_dict, to_pronunciation
    pron_dict = load_merged_pronunciation_dict()
    assert "形，" in to_pronunciation("行，小学初中卡在没人带娃。", pron_dict)
    assert "银航" in to_pronunciation("人民银行和行长。", pron_dict)
