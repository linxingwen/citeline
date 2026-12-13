from __future__ import annotations

from pathlib import Path

import pytest

from citeline.ops.bilibili import merge_analytics_snapshot, write_daily_analytics_brief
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
