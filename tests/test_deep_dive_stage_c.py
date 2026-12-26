"""Tests for Stage C: deep_dive 3-question inquiry loop, zero-hallucination data card extractor, and card rendering."""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from PIL import Image

from citeline.investigate.investigator import ArchiveRuleRetriever, Investigator
from citeline.investigate.renderer import render_brief_markdown
from citeline.produce.data_cards import (
    build_data_card_html,
    make_visual_card_asset_key,
    render_data_card_png,
)
from citeline.produce.evidence_shot import capture_evidence_cards
from citeline.produce.profiles import DEEP_DIVE_PROFILE, REFERENCE_PROFILE
from citeline.produce.renderer import build_render_manifest
from citeline.produce.scriptwriter import build_video_script
from citeline.schema.models import (
    ActorLevel,
    Channel,
    CitationSpan,
    FactClaim,
    InvestigationDepth,
    UnifiedItem,
    VisualDataCardSpec,
)
from citeline.storage.archive import ArchiveStore


def _make_item(
    *,
    source_name: str,
    url: str,
    title: str,
    raw_text: str,
    level: ActorLevel = ActorLevel.CENTRAL_GOV,
    channel: Channel = Channel.GOV,
) -> UnifiedItem:
    dt = datetime(2026, 11, 16, 8, 0, tzinfo=timezone.utc)
    return UnifiedItem.create(
        channel=channel,
        actor_level=level,
        source_name=source_name,
        published_at=dt,
        collected_at=dt,
        url=url,
        title=title,
        raw_text=raw_text,
    )






def test_render_data_cards_html_and_pillow_png_dimensions(tmp_path: Path) -> None:
    specs = [
        VisualDataCardSpec(
            card_id="bar_01",
            card_type="bar_chart",
            title="核心宏观指标对比",
            subtitle="单位：%",
            source_attribution="信源：国家统计局 · 2026-11-16",
            supporting_claim_ids=["C1"],
            series=[
                {"label": "社零总额", "value": 1.0, "unit": "%"},
                {"label": "制造业投资", "value": 6.4, "unit": "%"},
                {"label": "高技术产业", "value": 9.2, "unit": "%"},
            ],
        ),
        VisualDataCardSpec(
            card_id="line_01",
            card_type="line_chart",
            title="财政自给率五年走势",
            subtitle="单位：%",
            source_attribution="信源：地方财政局 · 2026-11-16",
            supporting_claim_ids=["C2"],
            series=[
                {"label": "2022", "value": 41.2, "unit": "%"},
                {"label": "2023", "value": 38.5, "unit": "%"},
                {"label": "2024", "value": 36.1, "unit": "%"},
            ],
        ),
        VisualDataCardSpec(
            card_id="tbl_01",
            card_type="comparison_table",
            title="跨区域治理方案对照",
            subtitle="公开政策文本对比",
            source_attribution="信源：联合早报 · 2026-11-16",
            supporting_claim_ids=["C3"],
            columns=["维度", "方案A", "方案B"],
            rows=[
                ["财政分摊", "市级统筹70%", "区县自筹为主"],
                ["执行效果", "覆盖率92%", "覆盖率61%"],
            ],
        ),
    ]
    for sp in specs:
        html_night = build_data_card_html(sp, profile=DEEP_DIVE_PROFILE)
        html_paper = build_data_card_html(sp, profile=REFERENCE_PROFILE)
        assert sp.title in html_night
        assert sp.source_attribution in html_night
        assert "#141619" in html_night
        assert "#f7f4ee" in html_paper

        png = render_data_card_png(sp, tmp_path / f"{sp.card_id}.png", profile=DEEP_DIVE_PROFILE, card_page=None)
        assert png.is_file()
        with Image.open(png) as im:
            assert im.size == (1320, 660)




def test_visual_card_sha1_sidecar_invalidates_stale_cache(tmp_path: Path) -> None:
    from citeline.produce.data_cards import (
        compute_visual_card_spec_hash,
        is_visual_card_cache_fresh,
    )

    spec = VisualDataCardSpec(
        card_id="tariff_refund",
        card_type="bar_chart",
        title="美国关税退款账本",
        subtitle="单位：亿美元（不含利息）",
        source_attribution="信源：联合早报",
        supporting_claim_ids=["C1"],
        series=[
            {"label": "总征收", "value": 1660.0, "unit": "亿美元"},
            {"label": "已退还", "value": 1380.0, "unit": "亿美元"},
        ],
    )
    key = make_visual_card_asset_key(spec.card_id)
    assert key == "vcard_tariff_refund"
    png = tmp_path / f"{key}.png"
    sidecar = png.with_suffix(".png.sha1")

    assert not is_visual_card_cache_fresh(png, spec, profile=REFERENCE_PROFILE)
    render_data_card_png(spec, png, profile=REFERENCE_PROFILE, card_page=None)
    assert png.is_file()
    assert sidecar.is_file()
    assert sidecar.read_text(encoding="utf-8").strip() == compute_visual_card_spec_hash(spec, profile=REFERENCE_PROFILE)
    assert is_visual_card_cache_fresh(png, spec, profile=REFERENCE_PROFILE)

    # Theme change invalidates cache
    assert not is_visual_card_cache_fresh(png, spec, profile=DEEP_DIVE_PROFILE)

    # Subtitle edit invalidates cache
    spec_sub = spec.model_copy(update={"subtitle": "单位：亿美元（是否含息待明确）"})
    assert not is_visual_card_cache_fresh(png, spec_sub, profile=REFERENCE_PROFILE)

    # Series value edit invalidates cache
    spec_val = spec.model_copy(
        update={
            "series": [
                {"label": "总征收", "value": 1660.0, "unit": "亿美元"},
                {"label": "已退还", "value": 1400.0, "unit": "亿美元"},
            ]
        }
    )
    assert not is_visual_card_cache_fresh(png, spec_val, profile=REFERENCE_PROFILE)

    # Re-render refreshes sidecar
    render_data_card_png(spec_sub, png, profile=REFERENCE_PROFILE, card_page=None)
    assert is_visual_card_cache_fresh(png, spec_sub, profile=REFERENCE_PROFILE)

    # Missing sidecar (legacy PNG) invalidates cache
    sidecar.unlink()
    assert not is_visual_card_cache_fresh(png, spec_sub, profile=REFERENCE_PROFILE)


def test_render_version_constants_invalidate_data_and_editorial_caches(tmp_path: Path, monkeypatch) -> None:
    import citeline.produce.data_cards as dc_mod
    import citeline.produce.evidence_shot as es_mod

    spec = VisualDataCardSpec(
        card_id="ver_card",
        card_type="bar_chart",
        title="版本校验",
        subtitle="单位：%",
        source_attribution="信源：国家统计局",
        supporting_claim_ids=["C1"],
        series=[{"label": "A", "value": 10.0, "unit": "%"}],
    )
    h_v1 = dc_mod.compute_visual_card_spec_hash(spec, profile=REFERENCE_PROFILE)
    monkeypatch.setattr(dc_mod, "DATA_CARD_RENDER_VERSION", dc_mod.DATA_CARD_RENDER_VERSION + 1)
    h_v2 = dc_mod.compute_visual_card_spec_hash(spec, profile=REFERENCE_PROFILE)
    assert h_v1 != h_v2

    # Editorial HTML cache sidecar check (fake PNG > 1024 bytes, non-transparent RGB)
    ed_png = tmp_path / "ed_card.png"
    img = Image.new("RGB", (64, 64), (255, 255, 255))
    img.save(ed_png, format="PNG")
    # Pad PNG comment bytes? Just create 128x128 noisy RGB PNG > 1024 bytes
    ed_png.write_bytes(ed_png.read_bytes() + b"\x00" * 1200)
    html_v1 = "<html><style>.x{font-size:24px}</style><body>hi</body></html>"
    html_v2 = "<html><style>.x{font-size:22px}</style><body>hi</body></html>"
    eh1 = es_mod.compute_editorial_card_hash(html_v1, transparent=False)
    ed_png.with_suffix(".png.sha1").write_text(eh1, encoding="utf-8")
    assert es_mod.is_editorial_card_cache_fresh(ed_png, html_v1, transparent=False) is True
    assert es_mod.is_editorial_card_cache_fresh(ed_png, html_v2, transparent=False) is False
    monkeypatch.setattr(es_mod, "EDITORIAL_CARD_RENDER_VERSION", es_mod.EDITORIAL_CARD_RENDER_VERSION + 1)
    assert es_mod.is_editorial_card_cache_fresh(ed_png, html_v1, transparent=False) is False


def test_p2_1_data_cards_note_styles_wrapping_empty_and_theme_sizing(tmp_path: Path) -> None:
    import io
    from citeline.produce.data_cards import (
        _render_bar_chart_svg,
        _render_line_chart_svg,
        _target_png_size_for_theme,
        _theme_tokens,
    )

    # 1. Empty series protection
    tok = _theme_tokens(REFERENCE_PROFILE)
    assert "暂无结构化数据" in _render_bar_chart_svg([], tok)
    assert "暂无结构化数据" in _render_line_chart_svg([], tok)

    # 2. Per-bar styles (lead / muted / dashed) + note footnote + 7-bar X-label 2-line wrap + CJK Y unit padding
    spec = VisualDataCardSpec(
        card_id="t5_style",
        card_type="bar_chart",
        title="七柱反倾销与虚线样式测试",
        subtitle="单位：亿美元",
        source_attribution="信源：商务部公告",
        note="注：已退金额据称含息，潜在上限待官方细则明确。",
        series=[
            {"label": "陶氏/其他美企", "value": 222.0, "unit": "%", "style": "lead"},
            {"label": "阿朗新科(美)", "value": 219.8, "unit": "%", "style": "lead"},
            {"label": "埃克森美孚(美)", "value": 214.9, "unit": "%", "style": "lead"},
            {"label": "其他欧盟公司", "value": 31.7, "unit": "%", "style": "muted"},
            {"label": "其他韩国公司", "value": 24.5, "unit": "%", "style": "muted"},
            {"label": "埃克森美孚(法)", "value": 14.7, "unit": "%", "style": "muted"},
            {"label": "锦湖POLYCHEM株式会社", "value": 12.5, "unit": "%", "style": "dashed"},
        ],
    )
    html_out = build_data_card_html(spec, profile=REFERENCE_PROFILE)
    assert "card-note" in html_out and "已退金额据称含息" in html_out
    assert "stroke-dasharray=\"8 5\"" in html_out
    assert "<tspan" in html_out  # long 7-bar label wrapped onto 2 lines

    # 3. Line chart draws zero line when spanning negative to positive (not hardcoded step_idx==0)
    line_svg = _render_line_chart_svg(
        [{"label": "Q1", "value": -10.0, "unit": "亿元"}, {"label": "Q2", "value": 20.0, "unit": "亿元"}],
        tok,
    )
    assert tok["zero"] in line_svg

    # 4. Theme-aware Playwright downsampling sizes match 1080p Canvas display slots
    assert _target_png_size_for_theme(REFERENCE_PROFILE) == (1320, 660)
    assert _target_png_size_for_theme(DEEP_DIVE_PROFILE) == (1660, 830)

    class _FakePage:
        def set_content(self, html_str, wait_until="load"):
            pass

        def screenshot(self, type="png"):
            buf = io.BytesIO()
            Image.new("RGB", (2640, 1320), (247, 244, 238)).save(buf, format="PNG")
            return buf.getvalue()

    p_paper = render_data_card_png(spec, tmp_path / "paper.png", profile=REFERENCE_PROFILE, card_page=_FakePage())
    assert Image.open(p_paper).size == (1320, 660)
    p_night = render_data_card_png(spec, tmp_path / "night.png", profile=DEEP_DIVE_PROFILE, card_page=_FakePage())
    assert Image.open(p_night).size == (1660, 830)


