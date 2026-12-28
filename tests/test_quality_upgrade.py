"""Offline regression tests for Batch 2 quality/gate upgrades and Studio caching."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest
from PIL import Image, ImageDraw

from citeline.produce.cover import select_cover_background
from citeline.produce.data_cards import build_data_card_html, validate_visual_card_spec
from citeline.produce.handoff import _compute_round_diff_summary, _script_snapshot
from citeline.produce.renderer import audit_rendered_manifest, inspect_news_photo_quality
from citeline.produce.script_eval import _extract_core_numbers, _number_present_in_text
from citeline.schema.models import VisualDataCardSpec


def test_validate_visual_card_spec_blocks_nested_all_zero_and_flat_line() -> None:
    nested = VisualDataCardSpec(
        card_id="bad_nested",
        card_type="bar_chart",
        title="嵌套错误",
        source_attribution="测试",
        series=[{"name": "A", "labels": ["9月", "11月"], "values": [10, 20]}],
    )
    errs = validate_visual_card_spec(nested)
    assert errs and any("嵌套" in e for e in errs)
    with pytest.raises(ValueError, match="VisualDataCardSpec 校验失败"):
        build_data_card_html(nested)

    all_zero = VisualDataCardSpec(
        card_id="bad_zero",
        card_type="bar_chart",
        title="全零错误",
        source_attribution="测试",
        series=[{"label": "A", "value": 0}, {"label": "B", "value": 0.0}],
    )
    assert any("全零" in e for e in validate_visual_card_spec(all_zero))

    flat_line = VisualDataCardSpec(
        card_id="bad_flat",
        card_type="line_chart",
        title="零跨度折线",
        source_attribution="测试",
        series=[{"label": "2026", "value": 4.5}, {"label": "2027", "value": 4.5}],
    )
    assert any("零跨度" in e for e in validate_visual_card_spec(flat_line))

    valid = VisualDataCardSpec(
        card_id="ok_bar",
        card_type="bar_chart",
        title="合法柱图",
        source_attribution="测试",
        series=[
            {"label": "2026年9月", "value": 2304.8, "unit": "亿元", "style": "muted"},
            {"label": "2026年11月", "value": 3132.1, "unit": "亿元", "style": "highlight"},
        ],
    )
    assert validate_visual_card_spec(valid) == []
    html_out = build_data_card_html(valid)
    assert "3132.1亿元" in html_out


def test_inspect_news_photo_quality_flags_white_logo_and_tiny_table_allows_real_photo(tmp_path: Path) -> None:
    # 1) White-bg logo placeholder
    logo = tmp_path / "photo_logo.png"
    im = Image.new("RGB", (600, 340), (255, 255, 255))
    d = ImageDraw.Draw(im)
    d.rectangle((240, 140, 360, 200), fill=(180, 20, 20))
    im.save(logo)
    res_logo = inspect_news_photo_quality(logo)
    assert res_logo is not None and "white_bg_logo_placeholder" in res_logo

    # 2) Tiny centered graphic with huge uniform beige margin
    tiny = tmp_path / "photo_tiny.png"
    im2 = Image.new("RGB", (600, 340), (242, 238, 228))
    d2 = ImageDraw.Draw(im2)
    for y in range(120, 210, 12):
        for x in range(210, 390, 15):
            d2.rectangle((x, y, x + 10, y + 8), fill=((x * 3) % 200, (y * 5) % 200, 90))
    im2.save(tiny)
    res_tiny = inspect_news_photo_quality(tiny)
    assert res_tiny is not None and ("tiny_bordered_graphic" in res_tiny or "solid_banner_placeholder" in res_tiny)

    # 3) Rich natural-like gradient + texture photo should pass
    real = tmp_path / "photo_real.png"
    im3 = Image.new("RGB", (400, 240))
    px = im3.load()
    for y in range(240):
        for x in range(400):
            px[x, y] = ((x * 2 + y) % 256, (y * 3 + (x // 3)) % 256, ((x ^ y) * 2) % 256)
    im3.save(real)
    assert inspect_news_photo_quality(real) is None

    # audit_rendered_manifest fails when bad photo or invalid chart exists
    report = audit_rendered_manifest(
        {"sentences": []},
        assets={"photo_logo": SimpleNamespace(image_path=str(logo))},
    )
    assert report["passed"] is False
    assert len(report["bad_photo_warnings"]) == 1


def test_select_cover_background_prefers_primary_chapter_and_warns_on_cross_chapter(tmp_path: Path) -> None:
    def _make_rich_photo(path: Path, size: tuple[int, int]) -> None:
        im = Image.new("RGB", size)
        px = im.load()
        for y in range(size[1]):
            for x in range(size[0]):
                px[x, y] = ((x * 5 + y) % 256, (y * 3 + x) % 256, ((x + y) * 7) % 256)
        im.save(path)

    ev_dir = tmp_path / "evidence_cards"
    ev_dir.mkdir()
    p_ch1 = ev_dir / "photo_ch1.png"
    p_ch3 = ev_dir / "photo_ch3.png"
    _make_rich_photo(p_ch1, (320, 180))  # smaller file
    _make_rich_photo(p_ch3, (800, 450))  # larger file in ch3

    chapters = [
        SimpleNamespace(chapter_id="ep_t1", label="基层整治两百多万起", title="集中整治查处257万起"),
        SimpleNamespace(chapter_id="ep_t3", label="世行上调今年增速", title="世界银行上调增速至4.5%"),
    ]
    sentences = [
        {"chapter_id": "ep_t1", "asset_key": "photo_ch1"},
        {"chapter_id": "ep_t3", "asset_key": "photo_ch3"},
    ]
    assets = {
        "photo_ch1": SimpleNamespace(image_path=str(p_ch1)),
        "photo_ch3": SimpleNamespace(image_path=str(p_ch3)),
    }

    # Even though photo_ch3 is larger, primary headline matches ep_t1 -> must pick photo_ch1 with no warning
    bg1, warn1 = select_cover_background("基层整治两百多万起", chapters=chapters, sentences=sentences, assets=assets, evidence_dir=ev_dir)
    assert bg1 == p_ch1
    assert warn1 is None

    # If ep_t1 has no photo, fallback to photo_ch3 WITH explicit cross-chapter warning
    bg2, warn2 = select_cover_background(
        "基层整治两百多万起",
        chapters=chapters,
        sentences=[{"chapter_id": "ep_t3", "asset_key": "photo_ch3"}],
        assets={"photo_ch3": SimpleNamespace(image_path=str(p_ch3))},
        evidence_dir=ev_dir,
    )
    assert bg2 == p_ch3
    assert warn2 is not None and "跨章借图" in warn2


def test_script_eval_title_numbers_chinese_and_quoted_years() -> None:
    assert "2026" not in _extract_core_numbers("“汉语盘点2026”揭晓年度字词")
    assert "257" in _extract_core_numbers("全国查处问题257万起")
    assert "4.5%" in _extract_core_numbers("世界银行上调2026年中国经济增速预期至4.5%")
    assert _number_present_in_text("257", "全国已查处两百五十七万起。")
    assert _number_present_in_text("4.5%", "上调至百分之四点五。")


def test_handoff_difflib_round_diff_shows_old_to_new_on_display_text() -> None:
    s1 = SimpleNamespace(
        title="引线简报 第8期",
        lines=[
            SimpleNamespace(chapter_id="ep_t1", display_text="基层风腐集中整治查处257万起。", spoken_text="a"),
            SimpleNamespace(chapter_id="ep_t2", display_text="保持不变的一句。", spoken_text="b"),
        ],
    )
    s2 = SimpleNamespace(
        title="引线简报 第8期",
        lines=[
            SimpleNamespace(chapter_id="ep_t1", display_text="集中整治以来全国查处257万起。", spoken_text="a2"),
            SimpleNamespace(chapter_id="ep_t2", display_text="保持不变的一句。", spoken_text="b"),
        ],
    )
    diff_md = _compute_round_diff_summary(_script_snapshot(s1), _script_snapshot(s2))
    assert "基层风腐集中整治" in diff_md
    assert "集中整治以来全国查处" in diff_md
    assert "原：" in diff_md


def test_pronunciation_dict_bank_replacements_do_not_harm_xing_words() -> None:
    import yaml

    data = yaml.safe_load(Path("config/tts_pronunciation.yaml").read_text(encoding="utf-8"))
    repls = data["replacements"]
    # Apply longest-first just like _normalize_spoken_text
    def _apply(s: str) -> str:
        for k in sorted(repls.keys(), key=len, reverse=True):
            s = s.replace(k, repls[k])
        return s

    assert _apply("世界银行与人民银行和世行央行") == "世界银航与人民银航和世航央航"
    assert _apply("绿色出行与稳定运行和重点行业") == "绿色出行与稳定运行和重点行业"


def test_publish_ready_md_for_jianbao_and_guancha_all_7_blocks_and_clean_tags(tmp_path: Path) -> None:
    import json
    from datetime import datetime, timezone

    from citeline.commentary.publish_pack import build_commentary_publish_pack
    from citeline.produce.publish_pack import _clean_article_title, _clean_source_name, generate_publish_pack
    from citeline.produce.scriptwriter import ChapterSpec, ScriptLine, VideoScript
    from citeline.schema.models import ActorLevel, Channel, CitationSpan, FactClaim, InvestigationBrief, InvestigationDepth, UnifiedItem
    from citeline.storage.archive import ArchiveStore

    # Source & title cleaning
    assert _clean_source_name("新浪财经-全文") == "新浪财经"
    assert _clean_source_name("新京报-全文") == "新京报"
    assert "本文来自微信公众号" not in _clean_article_title("别让家庭的存款单替社会兜底 本文来自微信公众号：安可有话说")

    # 1) 《引线简报》 publish_ready.md
    arch = ArchiveStore(tmp_path / "arch")
    now = datetime(2026, 12, 21, 8, 0, tzinfo=timezone.utc)
    it = UnifiedItem.create(
        channel=Channel.NEWS_APP,
        actor_level=ActorLevel.COMMERCIAL_MEDIA,
        source_name="新浪财经-全文",
        published_at=now,
        collected_at=now,
        url="https://finance.sina.com.cn/demo",
        title="明年国家将适当提高养老金",
        raw_text="明年国家将适当提高城乡居民基础养老金和退休人员基本养老金。",
    )
    arch.save(it)
    brief = InvestigationBrief(
        topic_id="yinxian8_t4",
        title="明年国家将适当提高城乡居民基础养老金和退休人员基本养老金",
        claims=[
            FactClaim(
                claim_id="c1",
                statement="明年国家将适当提高养老金。",
                depth_level=InvestigationDepth.L1_TIMELINE,
                citations=[CitationSpan(item_id=it.item_id, char_start=0, char_end=9, quote="明年国家将适当提高")],
            )
        ],
    )
    script = VideoScript(
        topic_id="yinxian8",
        title="引线简报 2026年12月21日",
        chapters=[
            ChapterSpec(chapter_id="ep_t1", label="基层整治两百多万起", title="集中整治查处257万起"),
            ChapterSpec(chapter_id="ep_t3", label="世行上调今年增速", title="世界银行上调增速至4.5%"),
            ChapterSpec(chapter_id="ep_t4", label="明年拟提高养老金", title="两类养老金适当提高"),
        ],
        lines=[
            ScriptLine(
                line_id=1,
                chapter_id="ep_t4",
                tts_group=1,
                shot_type="editorial_clipping",
                evidence_item_id=it.item_id,
                source_name="新浪财经-全文",
                display_text="明年国家将适当提高养老金。",
                spoken_text="明年国家将适当提高养老金。",
            )
        ],
    )
    manifest = {
        "show_name": "引线简报",
        "title": "引线简报 2026年12月21日",
        "duration": 304.0,
        "chapters": [c.model_dump() for c in script.chapters],
        "sentences": [{"chapter_id": "ep_t1", "a": 0.0}, {"chapter_id": "ep_t3", "a": 133.0}, {"chapter_id": "ep_t4", "a": 195.0}],
    }
    res = generate_publish_pack(
        script=script,
        manifest=manifest,
        briefs_and_stores=[(brief, arch)],
        out_dir=tmp_path / "jb_out",
        mp4_path=tmp_path / "jb_out" / "yinxian8.mp4",
        cover_path=tmp_path / "jb_out" / "cover_yinxian8.png",
        cover_4x3_path=tmp_path / "jb_out" / "cover_yinxian8_4x3.png",
    )
    ready_txt = Path(res.publish_ready_path).read_text(encoding="utf-8")
    for heading in ("## 1. 备选标题", "## 2. 推荐分区", "## 3. 一键复制标签", "## 4. 视频简介", "## 5. 置顶评论草稿", "## 6. B 站动态文案", "## 7. 交付资产与发片后一键命令"):
        assert heading in ready_txt
    assert "引线简报 2026年12月21日`" not in ready_txt  # never bare date as title option
    assert "新浪财经-全文" not in ready_txt
    assert 8 <= len(res.recommended_tags) <= 10
    assert all(len(t) <= 8 for t in res.recommended_tags)
    assert "memory set-bvid --show jianbao --episode-num 8" in ready_txt

    # 2) 《引线观察》 publish_ready.md
    ep_dir = tmp_path / "ep02_demo"
    (ep_dir / "audio").mkdir(parents=True)
    (ep_dir / "storyboard.json").write_text(
        json.dumps({"episode_tag": "ep02", "chapters": [{"id": 1, "label": "病猪产业链", "turns": [1]}]}, ensure_ascii=False),
        encoding="utf-8",
    )
    (ep_dir / "audio" / "vo_manifest.json").write_text(
        json.dumps({"duration_sec": 780.0, "sentences": [{"turn_idx": 1, "a": 0.0, "b": 120.0}]}, ensure_ascii=False),
        encoding="utf-8",
    )
    (ep_dir / "verified_facts.json").write_text(
        json.dumps({"topic": "哈尔滨濒死病猪屠宰链条调查", "facts": [{"id": "F1", "source": "国务院食安办-全文", "url": "https://example.gov.cn/1"}]}, ensure_ascii=False),
        encoding="utf-8",
    )
    c_pack = build_commentary_publish_pack(ep_dir, out_dir=tmp_path / "comm_out", episode_num=2)
    c_ready = Path(c_pack["publish_ready_path"]).read_text(encoding="utf-8")
    for heading in ("## 1. 备选标题", "## 2. 推荐分区", "## 3. 一键复制标签", "## 4. 视频简介", "## 5. 置顶评论草稿", "## 6. B 站动态文案", "## 7. 交付资产与发片后一键命令"):
        assert heading in c_ready
    assert "知识 · 社科·法律·心理" in c_ready
    assert "国务院食安办-全文" not in c_ready
    assert all(len(t) <= 8 for t in c_pack["recommended_tags"])
    assert "memory set-bvid --show guancha --episode-num 2" in c_ready


def test_commentary_long_colon_title_no_double_punct_and_clean_tags(tmp_path: Path) -> None:
    import json

    from citeline.commentary.publish_pack import build_commentary_publish_pack

    ep_dir = tmp_path / "harbin_demo"
    (ep_dir / "audio").mkdir(parents=True)
    (ep_dir / "storyboard.json").write_text(
        json.dumps(
            {
                "episode_tag": "ep02",
                "chapters": [
                    {"id": 1, "label": "01 案情与反差", "turns": [1]},
                    {"id": 2, "label": "04 平台哑巴与基层困境", "turns": [2]},
                ],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    (ep_dir / "audio" / "vo_manifest.json").write_text(
        json.dumps({"duration_sec": 900.0, "sentences": [{"turn_idx": 1, "a": 0.0, "b": 400.0}]}, ensure_ascii=False),
        encoding="utf-8",
    )
    (ep_dir / "verified_facts.json").write_text(
        json.dumps(
            {
                "topic": "哈尔滨濒死病猪非法屠宰案：假耳标如何穿透六道关，把定点屠宰场变成洗白通道？",
                "facts": [
                    {"id": "F1", "source": "澎湃新闻", "claim": "黑龙江哈尔滨病死猪非法屠宰与假耳标检疫漏洞", "url": "https://www.thepaper.cn/1"},
                    {"id": "F2", "source": "农业农村部", "claim": "生猪屠宰无害化处理财政补贴与兽医防疫监管", "url": "https://www.moa.gov.cn/1"},
                ],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    pack = build_commentary_publish_pack(ep_dir, out_dir=tmp_path / "out", episode_num=2)
    titles = [o["title"] for o in pack["title_options"]]
    assert len(titles) == 3
    for t in titles:
        assert len(t) <= 45
        for bad_punct in ("？：", "：：", "？！", "！？"):
            assert bad_punct not in t
        assert not t.endswith("与制度")

    tags = pack["recommended_tags"]
    assert 8 <= len(tags) <= 10
    bad_tails = set("与和及的在被把从为")
    for tg in tags:
        assert 2 <= len(tg) <= 6
        assert tg[-1] not in bad_tails
        assert tg not in ("平台哑巴与", "案情与反差")


def test_docs_and_skills_no_stale_paths_or_outdated_counts() -> None:
    repo_root = Path(__file__).resolve().parents[1]
    agents_md = (repo_root / "AGENTS.md").read_text(encoding="utf-8")
    ref_skill = (repo_root / ".agents/skills/reference-video-production/SKILL.md").read_text(encoding="utf-8")
    comm_skill = (repo_root / ".agents/skills/commentary-deep-research/SKILL.md").read_text(encoding="utf-8")
    audit_tpl = (repo_root / "config/handoff_templates/04_code_audit.md").read_text(encoding="utf-8")

    # No outdated hardcoded counts or stale studio freeze claims
    combined = "\n".join([agents_md, ref_skill, comm_skill, audit_tpl])
    assert "28 条实测活跃" not in combined
    assert "src/citeline/studio/`（本地 Web 审片台）与" not in combined
    assert "（`src/citeline/studio/` / `data/studio_episodes/yinxian7/`）" not in combined

    # Verify v2.4 Qwen3-TTS-1.7B-Base & all-female (小夏 × 沈清) rules stay in sync
    ref_skill_all = "\n".join(
        [ref_skill]
        + [p.read_text(encoding="utf-8") for p in sorted((repo_root / ".agents/skills/reference-video-production/references").glob("*.md"))]
    )
    active_rules = "\n".join([agents_md, ref_skill_all, comm_skill])
    for stale_token in (
        "IndexTTS-2.5",
        "indextts25",
        "tts_duration_factor",
        "大维 × 小夏",
        "host_user_male.pt",
        "female_news_low.pt",
        "xiaoxia_default.png",
        "host_male_avatar.png",
    ):
        assert stale_token not in active_rules, f"Stale v2.3/legacy token '{stale_token}' found in active rules"
    assert "Qwen3-TTS-1.7B-Base" in ref_skill
    assert "沈清" in comm_skill and "qwen3_tts" in comm_skill

    # Core referenced repository paths must actually exist
    for rel_path in (
        ".agents/skills/reference-video-production/SKILL.md",
        ".agents/skills/reference-video-production/references/sourcing_and_compliance.md",
        ".agents/skills/reference-video-production/references/broadcast_craft_and_storyboard.md",
        ".agents/skills/reference-video-production/references/review_and_audit_protocols.md",
        ".agents/skills/commentary-deep-research/SKILL.md",
        "config/sources.editorial.example.yaml",
        "config/tts_pronunciation.yaml",
        "config/handoff_templates/04_code_audit.md",
        "docs/script_example.json",
        "docs/gzh_cloud_agent_prompt.md",
    ):
        assert (repo_root / rel_path).is_file(), f"Referenced doc path missing: {rel_path}"

    # Verify reference-video-production/references/*.md have no stale hardcoded params,
    # valid relative links, and valid JSON code blocks.
    import json as _json
    import re as _re

    ref_dir = repo_root / ".agents/skills/reference-video-production/references"
    for md_path in sorted(ref_dir.glob("*.md")):
        txt = md_path.read_text(encoding="utf-8")
        assert "speed=0.86" not in txt, f"Stale speed=0.86 in {md_path.name}"
        assert "pause_ms=200" not in txt, f"Stale pause_ms=200 in {md_path.name}"
        for block in _re.findall(r"```json\s*\n(.*?)```", txt, flags=_re.S):
            _json.loads(block)
        for link in _re.findall(r"\]\(([^)#]+)\)", txt):
            if link.startswith(("http://", "https://", "file://")):
                continue
            target = (md_path.parent / link).resolve()
            assert target.exists(), f"Broken relative link '{link}' in {md_path.name}"
