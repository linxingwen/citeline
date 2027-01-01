from __future__ import annotations

import base64
import json
import os
from pathlib import Path
from types import SimpleNamespace

import pytest
from PIL import Image

from citeline.cli.ops_cmd import _discover_episode_covers
from citeline.ops.bilibili import (
    _encode_cover_data_uri,
    _extract_bili_jct,
    inject_covers_into_submit_payload,
    merge_analytics_snapshot,
    parse_account_stat,
    parse_archive_attribution_map,
    parse_audience_top_regions,
    parse_pandect_trend,
    parse_play_analyze,
    parse_retention_curve,
    upload_bilibili_cover_api,
    write_daily_analytics_brief,
)
from citeline.ops.env import clean_direct_env
from citeline.ops.guard import PublishGuard, preflight_bilibili_publish


def test_clean_direct_env_strips_all_proxy_vars_without_mutating_input() -> None:
    orig = {
        "PATH": "/usr/bin",
        "HTTP_PROXY": "http://127.0.0.1:7897",
        "HTTPS_PROXY": "http://127.0.0.1:7897",
        "http_proxy": "http://127.0.0.1:7895",
        "ALL_PROXY": "socks5://127.0.0.1:7897",
    }
    cleaned = clean_direct_env(orig)
    assert "HTTP_PROXY" not in cleaned
    assert "HTTPS_PROXY" not in cleaned
    assert "http_proxy" not in cleaned
    assert "ALL_PROXY" not in cleaned
    assert cleaned["NO_PROXY"] == "*"
    # Original dict untouched
    assert orig["HTTP_PROXY"] == "http://127.0.0.1:7897"


def test_publish_guard_idempotency_and_preflight_rules(tmp_path: Path) -> None:
    guard = PublishGuard(tmp_path / "publish_state.json")
    assert not guard.is_published("yinxian4", "bilibili")
    guard.mark("yinxian4", "bilibili", status="done", mode="publish", title="测试标题")
    assert guard.is_published("yinxian4", "bilibili")
    with pytest.raises(RuntimeError, match="防重发拦截"):
        guard.assert_can_publish("yinxian4", "bilibili")
    # Force override allowed explicitly
    guard.assert_can_publish("yinxian4", "bilibili", force=True)

    mp4 = tmp_path / "demo.mp4"
    mp4.write_bytes(b"\x00" * 20_000)
    cover = tmp_path / "cover.png"
    cover.write_bytes(b"\x89PNG" + b"\x00" * 2_000)

    ok_res = preflight_bilibili_publish(
        video_path=mp4,
        cover_path=cover,
        title="引线简报：国网招考重考，民航拟禁机上使用充电宝",
        description="本期简介内容",
        tags=["引线简报", "资讯", "民航新规"],
    )
    assert ok_res.ok
    assert ok_res.errors == []

    too_long = preflight_bilibili_publish(
        video_path=mp4,
        title="超" * 85,
        tags=[f"tag{i}" for i in range(12)],
    )
    assert not too_long.ok
    assert any("80 字上限" in e for e in too_long.errors)
    assert any("最多 10 个" in e for e in too_long.errors)

    high_risk = preflight_bilibili_publish(
        video_path=mp4,
        title="某省原副省长涉嫌受贿被提起公诉",
    )
    assert not high_risk.ok
    assert any("B站高危" in e for e in high_risk.errors)


def test_analytics_snapshot_merges_and_prunes_to_90_days(tmp_path: Path) -> None:
    hist = tmp_path / "analytics_history.json"
    for i in range(95):
        day = f"2026-{(i // 28) + 1:02d}-{(i % 28) + 1:02d}"
        merge_analytics_snapshot(
            hist,
            {
                "platform": "bilibili",
                "status": "ok",
                "account": {"uname": "测试号", "mid": 12345},
                "archives": [{"title": f"第{i}期", "view": i * 10, "like": i}],
            },
            date_key=day,
            max_days=90,
        )
    brief = write_daily_analytics_brief(hist, tmp_path / "daily_brief.md")
    text = brief.read_text(encoding="utf-8")
    assert "测试号" in text
    assert "第94期" in text


def test_encode_cover_data_uri_png_jpeg_and_oversized_reencode(tmp_path: Path) -> None:
    png = tmp_path / "c.png"
    Image.new("RGB", (64, 36), (10, 20, 30)).save(png, format="PNG")
    uri_png = _encode_cover_data_uri(png, max_bytes=100_000)
    assert uri_png.startswith("data:image/png;base64,")
    assert base64.b64decode(uri_png.split(",", 1)[1]) == png.read_bytes()

    jpg = tmp_path / "c.jpg"
    Image.new("RGB", (64, 36), (40, 50, 60)).save(jpg, format="JPEG")
    uri_jpg = _encode_cover_data_uri(jpg, max_bytes=100_000)
    assert uri_jpg.startswith("data:image/jpeg;base64,")

    # Force oversized PNG path by setting max_bytes smaller than PNG byte length
    big_png = tmp_path / "big.png"
    Image.new("RGB", (240, 135), (120, 80, 200)).save(big_png, format="PNG")
    tiny_limit = max(1, big_png.stat().st_size - 1)
    uri_re = _encode_cover_data_uri(big_png, max_bytes=tiny_limit)
    assert uri_re.startswith("data:image/jpeg;base64,")


def test_extract_bili_jct_and_upload_cover_api(tmp_path: Path) -> None:
    assert _extract_bili_jct([{"name": "SESSDATA", "value": "x"}, {"name": "bili_jct", "value": "tok123"}]) == "tok123"
    assert _extract_bili_jct([{"name": "SESSDATA", "value": "x"}]) == ""

    cover = tmp_path / "cover.png"
    Image.new("RGB", (32, 18), (0, 128, 255)).save(cover, format="PNG")

    calls: list[dict[str, object]] = []

    class _FakeCtx:
        def __init__(self, payload: dict[str, object], *, ok: bool = True, status: int = 200) -> None:
            self._payload = payload
            self._ok = ok
            self._status = status

        def post(self, url: str, **kwargs: object) -> SimpleNamespace:
            calls.append({"url": url, **kwargs})
            return SimpleNamespace(ok=self._ok, status=self._status, json=lambda: self._payload)

    ok_ctx = _FakeCtx({"code": 0, "data": {"url": "//i0.hdslb.com/bfs/archive/abc.png"}})
    url = upload_bilibili_cover_api(ok_ctx, cover, csrf="tok123")
    assert url == "https://i0.hdslb.com/bfs/archive/abc.png"
    assert calls and "/x/vu/web/cover/up" in str(calls[0]["url"])
    assert calls[0]["form"]["csrf"] == "tok123"  # type: ignore[index]

    with pytest.raises(RuntimeError, match="bili_jct"):
        upload_bilibili_cover_api(ok_ctx, cover, csrf="")
    with pytest.raises(RuntimeError, match="code=-101"):
        upload_bilibili_cover_api(_FakeCtx({"code": -101, "message": "not login"}), cover, csrf="tok123")
    with pytest.raises(RuntimeError, match="有效 URL"):
        upload_bilibili_cover_api(_FakeCtx({"code": 0, "data": {}}), cover, csrf="tok123")


def test_inject_covers_into_submit_payload() -> None:
    raw = json.dumps({"title": "测试稿件", "cover": "", "tid": 201}, ensure_ascii=False)
    out, changed = inject_covers_into_submit_payload(
        raw,
        cover_url="https://i0.hdslb.com/16x9.png",
        cover_4x3_url="https://i0.hdslb.com/4x3.png",
    )
    assert changed is True
    parsed = json.loads(out)
    assert parsed["cover"] == "https://i0.hdslb.com/16x9.png"
    assert parsed["cover43"] == "https://i0.hdslb.com/4x3.png"
    assert parsed["title"] == "测试稿件"

    raw_bad = "not-json"
    out_bad, changed_bad = inject_covers_into_submit_payload(raw_bad, cover_url="https://i0.hdslb.com/16x9.png")
    assert changed_bad is False
    assert out_bad == raw_bad


def test_discover_episode_covers_separates_16x9_and_newer_4x3(tmp_path: Path) -> None:
    c16 = tmp_path / "cover_yinxian14.png"
    c43 = tmp_path / "cover_yinxian14_4x3.png"
    c16.write_bytes(b"16x9")
    c43.write_bytes(b"4x3")
    os.utime(c16, (1000, 1000))
    os.utime(c43, (2000, 2000))  # 4:3 newer than 16:9

    got_16, got_43 = _discover_episode_covers(tmp_path)
    assert got_16 == c16
    assert got_43 == c43

    explicit = tmp_path / "custom.png"
    explicit.write_bytes(b"custom")
    got_e16, got_e43 = _discover_episode_covers(tmp_path, explicit_16x9=explicit)
    assert got_e16 == explicit
    assert got_e43 is None  # must not pick unrelated cover_yinxian14_4x3.png


def test_parse_creator_analytics_and_enriched_brief(tmp_path: Path) -> None:
    attr_map = parse_archive_attribution_map({
        "data": {
            "list": [
                {
                    "bvid": "BV1TEST",
                    "duration": 360,
                    "stat": {
                        "not_ready_field": ["unfollow"],
                        "tm_rate": 650,
                        "tm_rate_med": 500,
                        "tm_fan_rate": 800,
                        "tm_viewer_rate": 600,
                        "full_play_ratio": 3200,
                        "crash_rate": 4100,
                        "crash_rate_med": 3500,
                        "interact_rate": 210,
                        "interact_rate_med": 180,
                        "play_trans_fan_rate": 45,
                        "play_trans_fan_rate_med": 30,
                        "avg_play_time": 123.4,
                        "total_new_attention_cnt": 5,
                        "unfollow": 2,
                        "tm_star": 4,
                    },
                }
            ]
        }
    })
    row = attr_map["BV1TEST"]
    assert row["ctr"] == pytest.approx(0.065)
    assert row["ctr_med"] == pytest.approx(0.05)
    assert row["crash_rate_med"] == pytest.approx(0.35)
    assert row["new_fans"] == 5
    assert row["unfollow"] is None  # respected not_ready_field
    assert row["tm_star"] == 4

    stat = parse_account_stat({
        "data": {
            "total_click": 35245,
            "total_fans": 48,
            "total_like": 781,
            "total_coin": 170,
            "total_fav": 317,
            "total_reply": 105,
            "total_dm": 9,
            "total_share": 122,
            "incr_click": 79,
            "incr_fans": 1,
            "inc_like": 3,
            "inc_coin": 1,
            "inc_fav": 2,
            "incr_reply": 0,
            "incr_dm": 0,
            "inc_share": 0,
        }
    })
    assert stat["total_click"] == 35245
    assert stat["inc_click"] == 79
    assert stat["inc_fans"] == 1
    assert stat["inc_like"] == 3

    trend = parse_pandect_trend({
        "data": [
            {"date_key": 1796140800, "total_inc": 12},
            {"date_key": 1796054400, "total_inc": 5},
        ]
    })
    assert len(trend) == 2
    assert trend[0]["total_inc"] == 5
    assert trend[1]["total_inc"] == 12

    regions = parse_audience_top_regions({"data": {"viewer_area": {"fan": {"广东": 12, "四川": 3}}}}, limit=2)
    assert regions[0]["region"] == "广东" and regions[0]["count"] == 12

    hist = tmp_path / "analytics_history.json"
    merge_analytics_snapshot(
        hist,
        {
            "platform": "bilibili",
            "status": "ok",
            "account": {"uname": "测试号", "mid": 12345},
            "account_stat": stat,
            "trend_30d": trend,
            "audience_top_regions": regions,
            "archives": [{"title": "高表现稿件", "view": 1000, **row}],
        },
        date_key="2027-01-01",
    )
    text = write_daily_analytics_brief(hist, tmp_path / "daily_brief.md").read_text(encoding="utf-8")
    assert "## 账号总盘与当日增量" in text
    assert "## 近 30 天播放趋势" in text
    assert "## 自动运营诊断要点" in text
    assert "CTR 高于基准" in text
    assert "跳出率高于基准" in text
    assert "广东(12)" in text
    assert "+5(取关未出)" in text

    # Malformed non-numeric fields must not crash attribution parsing
    bad_map = parse_archive_attribution_map({
        "data": {
            "list": [
                {"bvid": "BV1BAD", "duration": "--", "stat": {"total_new_attention_cnt": "--", "unfollow": "n/a"}}
            ]
        }
    })
    assert bad_map["BV1BAD"]["duration"] == 0
    assert bad_map["BV1BAD"]["new_fans"] == 0
    assert bad_map["BV1BAD"]["unfollow"] == 0


def test_bilibili_publish_cover_not_injected_fails_loud_in_publish_mode(tmp_path: Path) -> None:
    from unittest.mock import MagicMock, patch
    from citeline.ops.bilibili import bilibili_publish_video

    mp4 = tmp_path / "demo.mp4"
    mp4.write_bytes(b"\x00" * 20_000)
    cov16 = tmp_path / "cover.png"
    cov16.write_bytes(b"\x89PNG\r\n\x1a\n" + os.urandom(2048))
    state_dir = tmp_path / "ops_state"
    state_dir.mkdir(parents=True, exist_ok=True)
    (state_dir / "bilibili_storage_state.json").write_text("{}", encoding="utf-8")

    fake_loc = MagicMock()
    fake_loc.first = fake_loc
    fake_loc.last = fake_loc
    fake_loc.count.return_value = 0
    fake_loc.is_visible.return_value = True
    fake_loc.inner_text.return_value = "上传完成 100%"

    fake_page = MagicMock()
    fake_page.locator.return_value = fake_loc
    fake_page.evaluate.return_value = {"data": {"arc_audits": []}}

    fake_context = MagicMock()
    fake_context.new_page.return_value = fake_page
    fake_context.cookies.return_value = [{"name": "bili_jct", "value": "csrf_tok"}]
    fake_context.request.post.return_value = MagicMock(
        ok=True, status=200, json=lambda: {"code": 0, "data": {"url": "//i0.hdslb.com/cov16.png"}}
    )
    fake_browser = MagicMock()
    fake_browser.new_context.return_value = fake_context
    fake_pw = MagicMock()
    fake_pw.chromium.launch.return_value = fake_browser
    fake_cm = MagicMock()
    fake_cm.__enter__.return_value = fake_pw
    fake_cm.__exit__.return_value = False

    with (
        patch("citeline.ops.bilibili.bilibili_check_session", return_value={"ok": True, "uname": "tester"}),
        patch("playwright.sync_api.sync_playwright", return_value=fake_cm),
    ):
        res = bilibili_publish_video(
            episode_id="no_inject_ep",
            video_path=mp4,
            cover_path=cov16,
            title="测试封面未注入阻断",
            mode="publish",
            data_dir=tmp_path,
        )

    assert res["ok"] is False
    assert res["status"] == "cover_not_injected"
    assert res["cover_uploaded"] is True
    assert res["cover_injected"] is False
    assert any("未拦截到投稿请求体注入" in w for w in res["warnings"])
    fake_browser.close.assert_called_once()


def test_parse_retention_curve_and_play_analyze_brief(tmp_path: Path) -> None:
    rc = parse_retention_curve({
        "data": {
            "viewer_quit": [
                {"duration_key": 30, "num": 6611},
                {"duration_key": 60, "num": 6017},
                {"duration_key": 90, "num": 5000},
            ],
            "peer_viewer_quit": [
                {"duration_key": 30, "num": 5000},
                {"duration_key": 60, "num": 4190},
                {"duration_key": 90, "num": 3730},
            ],
            "quit_info": {
                "avg_play_progress": 420,
                "pass_peer": 7711,
                "full_play_ratio": 3114,
                "full_play_ratio_medium": 1424,
                "duration": 1350,
            },
        }
    })
    assert rc["ret_30s"] == pytest.approx(0.6611)
    assert rc["peer_ret_30s"] == pytest.approx(0.5)
    assert rc["ret_60s"] == pytest.approx(0.6017)
    assert rc["steepest_drop"]["from_sec"] == 60
    assert rc["steepest_drop"]["to_sec"] == 90
    assert rc["steepest_drop"]["drop_pp"] == pytest.approx(10.17)
    assert rc["pass_peer"] == pytest.approx(0.7711)

    pa = parse_play_analyze(
        {"data": {"limit_state": False, "limit_reason": "", "videos": [{"cid": 44473257729}]}},
        {
            "data": {
                "viewer_assistant": {"play_fan_rate": 45, "play_viewer_rate": 9955},
                "arc_audience": {"tip": "播放量在近五稿中排第1"},
            }
        },
    )
    assert pa["cid"] == 44473257729
    assert pa["limit_state"] is False
    assert pa["play_viewer_rate"] == pytest.approx(0.9955)
    assert "排第1" in pa["audience_tip"]

    hist = tmp_path / "analytics_history.json"
    merge_analytics_snapshot(
        hist,
        {
            "platform": "bilibili",
            "status": "ok",
            "account": {"uname": "测试号", "mid": 1},
            "archives": [
                {
                    "bvid": "BV1DEEP",
                    "title": "深度诊断稿件",
                    "view": 3146,
                    "deep_metrics": {**pa, "retention_curve": rc},
                }
            ],
        },
        date_key="2027-01-01",
    )
    md = write_daily_analytics_brief(hist, tmp_path / "daily_brief.md").read_text(encoding="utf-8")
    assert "## 单稿件留存曲线与官方诊断" in md
    assert "66.11%(50.00%)" in md
    assert "60s→90s(-10.17pp)" in md
    assert "播放量在近五稿中排第1" in md

    # Empty/null edge cases
    assert parse_retention_curve({}) == {}
    null_prog = parse_retention_curve({"data": {"quit_info": {"avg_play_progress": None}}})
    assert null_prog["avg_play_progress_sec"] is None
    assert null_prog["ret_30s"] is None

    # All endpoints failing/empty must return {} (no fake-green ok=True)
    from citeline.ops.bilibili import _fetch_video_deep_metrics

    class _EmptyCtx:
        def get(self, url: str, **kwargs: object) -> SimpleNamespace:  # noqa: ARG002
            return SimpleNamespace(ok=True, json=lambda: {"code": 0, "data": {}})

    assert _fetch_video_deep_metrics(_EmptyCtx(), "BV1FAIL") == {}
