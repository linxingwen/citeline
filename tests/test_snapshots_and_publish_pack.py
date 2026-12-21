"""Unit and integration tests for anti-deletion SnapshotStore, offline snapshot fallback cropping, publish_pack, and rerender."""

from __future__ import annotations

import base64
import json
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

from PIL import Image

from citeline.cli import main as cli_main
from citeline.investigate.investigator import prefer_non_paywalled_items
from citeline.produce.evidence_shot import capture_evidence_cards, make_asset_key
from citeline.produce.publish_pack import generate_publish_pack
from citeline.produce.scriptwriter import ScriptLine, VideoScript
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
from citeline.storage.snapshots import SnapshotStore, detect_paywall_text


def _make_item(
    *,
    url: str,
    source_name: str,
    raw_text: str,
    title: str | None = None,
    actor_level: ActorLevel = ActorLevel.CENTRAL_MEDIA,
) -> UnifiedItem:
    now = datetime(2026, 12, 5, 8, 0, tzinfo=timezone.utc)
    return UnifiedItem.create(
        channel=Channel.NEWS_APP,
        actor_level=actor_level,
        source_name=source_name,
        published_at=now,
        collected_at=now,
        url=url,
        title=title,
        raw_text=raw_text,
    )


def test_snapshot_store_sidecar_and_paywall_ranking(tmp_path: Path) -> None:
    store = ArchiveStore(tmp_path)
    snap_store = SnapshotStore(tmp_path)

    free_item = _make_item(
        url="https://news.example.gov.cn/free-1",
        source_name="新华网",
        raw_text="官方通报显示，专项调查已全面启动。",
        actor_level=ActorLevel.CENTRAL_MEDIA,
    )
    pw_item = _make_item(
        url="https://paywall.example.com/pw-1",
        source_name="财新网",
        raw_text="本文共计2291字 订阅后继续阅读。相关收购计划正在推进。",
        actor_level=ActorLevel.COMMERCIAL_MEDIA,
    )
    store.save(free_item)
    store.save(pw_item)

    assert detect_paywall_text(pw_item.raw_text) is True
    assert detect_paywall_text(free_item.raw_text) is False

    html_bytes = "<html><head><title>官方专项通报 - 新华网</title></head><body><h1>官方专项通报</h1><p>官方通报显示，专项调查已全面启动。</p></body></html>".encode("utf-8")
    rec = snap_store.save_bytes(
        item_id=free_item.item_id,
        url=free_item.url,
        payload=html_bytes,
        fmt="html",
        page_title="官方专项通报 - 新华网",
        http_status=200,
        paywalled=False,
    )
    assert rec.sha256
    assert snap_store.get_snapshot(free_item.item_id) is not None
    uri = snap_store.resolve_snapshot_uri(free_item.item_id)
    assert uri is not None and uri.startswith("file:///")

    # ArchiveStore item remains intact and immutable
    assert store.get(free_item.item_id) == free_item

    # Non-paywalled items rank ahead of paywalled items
    ranked = prefer_non_paywalled_items([pw_item, free_item], store)
    assert ranked[0].item_id == free_item.item_id


def test_offline_snapshot_fallback_cropping_on_deleted_url(tmp_path: Path) -> None:
    store = ArchiveStore(tmp_path)
    snap_store = SnapshotStore(tmp_path)
    quote = "官方通报明确要求彻查事故原因并依法追责。"
    item = _make_item(
        url="https://deleted-source.invalid/article-404",
        source_name="澎湃新闻",
        raw_text=f"12月5日，{quote}目前各项善后工作有序推进。",
    )
    store.save(item)

    html_doc = f"""<!DOCTYPE html><html lang="zh-CN"><head><meta charset="utf-8"/><title>测试删稿存档</title></head>
    <body style="font-family: Microsoft YaHei, sans-serif; padding: 32px; width: 760px;">
      <h1>测试新闻大标题：原网页已删除但本地已存档</h1>
      <div class="meta">澎湃新闻 2026-12-05 10:00</div>
      <p>12月5日，{quote}目前各项善后工作有序推进。</p>
      <p>订阅后继续阅读 本文共计2000字</p>
    </body></html>"""
    snap_store.save_bytes(
        item_id=item.item_id,
        url=item.url,
        payload=html_doc.encode("utf-8"),
        fmt="html",
        page_title="测试新闻大标题",
        http_status=200,
    )

    start = item.raw_text.index(quote)
    brief = InvestigationBrief(
        topic_id="t_snap",
        title="删稿快照兜底测试",
        claims=[
            FactClaim(
                claim_id="C1",
                statement=quote,
                depth_level=InvestigationDepth.L1_TIMELINE,
                citations=[
                    CitationSpan(
                        item_id=item.item_id,
                        char_start=start,
                        char_end=start + len(quote),
                        quote=quote,
                    )
                ],
            )
        ],
    )
    out_dir = tmp_path / "cards"
    assets = capture_evidence_cards(
        brief,
        store,
        out_dir,
        prefer_live_webpage=True,
        prefer_snapshot=True,
        use_playwright=True,
        force_recapture=True,
    )
    key = make_asset_key(item.item_id, quote)
    assert key in assets
    assert assets[key].capture_mode == "rendered_card"
    img = Image.open(assets[key].image_path)
    assert img.size[0] >= 1320 and img.size[1] >= 660


def test_publish_pack_description_and_audit(tmp_path: Path) -> None:
    store = ArchiveStore(tmp_path)
    snap_store = SnapshotStore(tmp_path)

    it1 = _make_item(
        url="https://news.example.com/story1",
        source_name="RSSHub-澎湃新闻",
        title="紫云县公费师范生引才争议最新通报",
        raw_text="11月30日，安顺市教育局成立联合调查组开展调查。",
    )
    it2 = _make_item(
        url="https://news.example.com/story2",
        source_name="联合早报",
        raw_text="国务院安委会决定对福建隧道火灾事故查处挂牌督办。",
    )
    store.save(it1)
    store.save(it2)
    snap_store.save_bytes(
        item_id=it1.item_id,
        url=it1.url,
        payload=b"<html><title>story1</title></html>",
        fmt="mhtml",
        page_title="紫云县公费师范生引才争议最新通报 - 澎湃新闻",
    )

    brief1 = InvestigationBrief(
        topic_id="t1",
        title="紫云公费师范生",
        claims=[
            FactClaim(
                claim_id="C1",
                statement="安顺市教育局成立联合调查组",
                depth_level=InvestigationDepth.L1_TIMELINE,
                citations=[CitationSpan(item_id=it1.item_id, char_start=0, char_end=10, quote=it1.raw_text[:10])],
            )
        ],
    )
    script = VideoScript(
        topic_id="ep_test",
        title="引线简报 测试期",
        chapters=[
            {"chapter_id": "ep_t1", "label": "一·紫云师范生", "title": "紫云公费师范生"},
            {"chapter_id": "ep_t2", "label": "二·隧道火灾", "title": "福建隧道火灾"},
        ],
        lines=[
            ScriptLine(
                line_id=0,
                chapter_id="ep_t1",
                display_text="欢迎收看本期引线简报",
                spoken_text="欢迎收看本期引线简报",
                shot_type="host_center",
            ),
            ScriptLine(
                line_id=1,
                chapter_id="ep_t1",
                claim_id="C1",
                display_text="安顺市教育局成立联合调查组",
                spoken_text="安顺市教育局成立联合调查组",
                evidence_item_id=it1.item_id,
                highlight_quote=it1.raw_text[:10],
                source_name=it1.source_name,
            ),
            ScriptLine(
                line_id=2,
                chapter_id="ep_t2",
                claim_id="C2",
                display_text="国务院安委会挂牌督办",
                spoken_text="国务院安委会挂牌督办",
                evidence_item_id=it2.item_id,
                highlight_quote=it2.raw_text[:10],
                source_name=it2.source_name,
            ),
        ],
    )
    manifest = {
        "show_name": "引线简报",
        "title": "引线简报 测试期",
        "duration": 140.5,
        "chapters": [
            {"chapter_id": "ep_t1", "label": "一·紫云师范生", "title": "紫云公费师范生"},
            {"chapter_id": "ep_t2", "label": "二·隧道火灾", "title": "福建隧道火灾"},
        ],
        "sentences": [
            {"i": 0, "chapter_id": "ep_t1", "a": 0.0, "b": 2.1},
            {"i": 1, "chapter_id": "ep_t1", "a": 2.1, "b": 65.0},
            {"i": 2, "chapter_id": "ep_t2", "a": 65.0, "b": 140.5},
        ],
    }

    pack = generate_publish_pack(
        script=script,
        manifest=manifest,
        briefs_and_stores=[(brief1, store)],
        out_dir=tmp_path / "out",
    )
    desc = Path(pack.description_path).read_text(encoding="utf-8")
    audit = Path(pack.sources_audit_path).read_text(encoding="utf-8")
    assert len(desc) <= 1950
    assert "00:00 一·紫云师范生" in desc
    assert "01:05 二·隧道火灾" in desc
    assert "https://news.example.com/story1" in desc
    assert "https://news.example.com/story2" in desc
    assert "RSSHub-" not in desc
    assert f"{it1.item_id}.mhtml" in audit
    assert pack.source_count == 2


def test_cli_rerender_refreshes_manifest_base64(tmp_path: Path) -> None:
    out_dir = tmp_path / "ep"
    cards_dir = out_dir / "evidence_cards"
    cards_dir.mkdir(parents=True)
    new_png_bytes = b"\x89PNG\r\n\x1a\nNEW_CARD_CONTENT"
    (cards_dir / "card_1.png").write_bytes(new_png_bytes)
    (out_dir / "vo_mixed.wav").write_bytes(b"RIFFdemo")

    manifest = {
        "topic_id": "ep_demo",
        "images": {"card_1": "data:image/png;base64,OLD_STALE_DATA"},
        "sentences": [],
        "chapters": [],
        "duration": 1.0,
    }
    (out_dir / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")

    with patch("citeline.produce.renderer.render_video") as mock_render:
        rc = cli_main(["rerender", "--out-dir", str(out_dir)])
        assert rc == 0
        mock_render.assert_called_once()

    updated = json.loads((out_dir / "manifest.json").read_text(encoding="utf-8"))
    expected_uri = "data:image/png;base64," + base64.b64encode(new_png_bytes).decode("ascii")
    assert updated["images"]["card_1"] == expected_uri


def test_clean_media_source_name_general_rules() -> None:
    from datetime import datetime, timezone
    from citeline.produce.evidence_shot import _format_source_footer, clean_media_source_name
    from citeline.schema.models import UnifiedItem

    cases = [
        ("财政部财政新闻直连", "财政部"),
        ("财政部政策发布直连", "财政部"),
        ("中国政府网最新政策直连", "中国政府网"),
        ("最高法新闻直连", "最高法"),
        ("最高检权威发布直连", "最高检"),
        ("新京报国内直连", "新京报"),
        ("中新网社会RSS", "中新网"),
        ("中新网财经RSS", "中新网"),
        ("中新网法治RSS", "中新网"),
        ("BBC中文RSS", "BBC中文"),
        ("FT中文网RSS", "FT中文网"),
        ("RSSHub-界面新闻中国", "界面新闻"),
        ("RSSHub-第一财经新闻", "第一财经"),
        ("RSSHub-第一财经快讯", "第一财经"),
        ("RSSHub-第一财经头条", "第一财经"),
        ("DailyHot-澎湃新闻", "澎湃新闻"),
        ("RSSHub-澎湃新闻精选", "澎湃新闻"),
        ("DailyHot-今日头条热榜", "今日头条"),
        ("今日头条", "今日头条"),
        ("中国新闻周刊直连", "中国新闻周刊"),
        ("Bloomberg-Markets", "Bloomberg"),
        ("SCMP-China", "SCMP"),
    ]
    for raw, expected in cases:
        assert clean_media_source_name(raw) == expected, f"failed on {raw!r}"

    item = UnifiedItem(
        item_id="mof_demo_item_0001",
        title="Demo",
        url="https://www.mof.gov.cn/demo.htm",
        source_name="财政部财政新闻直连",
        channel="gov",
        actor_level="central_gov",
        published_at=datetime(2026, 12, 14, 8, 0, tzinfo=timezone.utc),
        collected_at=datetime(2026, 12, 16, 8, 0, tzinfo=timezone.utc),
        raw_text="财政部、应急管理部当天拨付1.4亿元。",
    )
    footer = _format_source_footer(item)
    assert footer == "信源：财政部 · 2026-12-14"
    assert "直连" not in footer
    assert "RSS" not in footer

