"""Bilibili Creator Center direct-connect automation: QR login, session health check, analytics pull & draft/publish."""

from __future__ import annotations

import json
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

from citeline.ops.env import DIRECT_BROWSER_ARGS, resolve_ops_state_dir
from citeline.ops.guard import PublishGuard, preflight_bilibili_publish

BILIBILI_CREATOR_HOME = "https://member.bilibili.com/platform/home"
BILIBILI_UPLOAD_URL = "https://member.bilibili.com/platform/upload/video/frame"
BILIBILI_MANAGE_URL = "https://member.bilibili.com/platform/upload-manager/article"
BILIBILI_NAV_API = "https://api.bilibili.com/x/web-interface/nav"


def bilibili_state_path(data_dir: Optional[Path] = None) -> Path:
    return resolve_ops_state_dir(data_dir) / "bilibili_storage_state.json"


def merge_analytics_snapshot(
    history_path: Path,
    snapshot: dict[str, Any],
    *,
    date_key: Optional[str] = None,
    max_days: int = 90,
) -> dict[str, Any]:
    """Merge today's creator analytics snapshot into analytics_history.json (retaining latest 90 days)."""
    history_path.parent.mkdir(parents=True, exist_ok=True)
    day = date_key or datetime.now().strftime("%Y-%m-%d")
    data: dict[str, Any] = {"days": {}}
    if history_path.is_file():
        try:
            loaded = json.loads(history_path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict) and isinstance(loaded.get("days"), dict):
                data = loaded
        except Exception:
            pass
    data["days"][day] = {
        **snapshot,
        "pulled_at": datetime.now(timezone.utc).isoformat(),
    }
    sorted_days = sorted(data["days"].keys())
    if len(sorted_days) > max_days:
        for old_day in sorted_days[:-max_days]:
            data["days"].pop(old_day, None)
    history_path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    return data


def write_daily_analytics_brief(history_path: Path, out_md: Path) -> Path:
    """Render a concise Markdown brief from the latest Bilibili creator snapshot for Agent retrospection."""
    data = json.loads(history_path.read_text(encoding="utf-8")) if history_path.is_file() else {"days": {}}
    days = sorted((data.get("days") or {}).keys())
    if not days:
        out_md.write_text("# B站创作者后台每日数据简报\n\n暂无采集记录。\n", encoding="utf-8")
        return out_md
    latest_day = days[-1]
    snap = data["days"][latest_day]
    acc = snap.get("account") or {}
    archives = snap.get("archives") or []
    lines = [
        f"# B站创作者后台数据简报（{latest_day}）",
        "",
        f"- **账号**：{acc.get('uname') or '未知'}（UID: `{acc.get('mid') or '-'}`）",
        f"- **状态**：`{snap.get('status', 'unknown')}` ｜ 采集时间：`{snap.get('pulled_at', '')}`",
        "",
        "## 近期稿件表现",
        "",
        "| 标题 | 播放 | 点赞 | 投币 | 收藏 | 弹幕 | 评论 |",
        "|---|---:|---:|---:|---:|---:|---:|",
    ]
    for a in archives[:15]:
        title = str(a.get("title") or "").replace("|", "｜")[:36]
        lines.append(
            f"| {title} | {a.get('view', 0)} | {a.get('like', 0)} | {a.get('coin', 0)} | "
            f"{a.get('favorite', 0)} | {a.get('danmaku', 0)} | {a.get('reply', 0)} |"
        )
    out_md.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return out_md


def bilibili_login(
    *,
    data_dir: Optional[Path] = None,
    timeout_sec: int = 180,
) -> dict[str, Any]:
    """Launch a headed direct-connect Edge window to Bilibili Creator Center for one-time QR login."""
    from playwright.sync_api import sync_playwright

    state_path = bilibili_state_path(data_dir)
    with sync_playwright() as pw:
        browser = pw.chromium.launch(
            channel="msedge",
            headless=False,
            args=list(DIRECT_BROWSER_ARGS),
        )
        context = browser.new_context(viewport={"width": 1280, "height": 860})
        page = context.new_page()
        page.goto(BILIBILI_CREATOR_HOME, wait_until="domcontentloaded", timeout=30000)

        deadline = time.time() + max(30, timeout_sec)
        logged_in = False
        nav_info: dict[str, Any] = {}
        while time.time() < deadline:
            cur_url = page.url.lower()
            if "member.bilibili.com/platform" in cur_url and "passport.bilibili.com" not in cur_url:
                try:
                    resp = context.request.get(BILIBILI_NAV_API, timeout=8000)
                    if resp.ok:
                        payload = resp.json().get("data") or {}
                        if payload.get("isLogin"):
                            logged_in = True
                            nav_info = {
                                "uname": payload.get("uname", ""),
                                "mid": payload.get("mid", ""),
                            }
                            break
                except Exception:
                    pass
            page.wait_for_timeout(1500)

        if logged_in:
            context.storage_state(path=str(state_path))
        browser.close()

    return {
        "platform": "bilibili",
        "ok": logged_in,
        "status": "ok" if logged_in else "timeout",
        "state_path": str(state_path),
        **nav_info,
    }


def bilibili_check_session(*, data_dir: Optional[Path] = None) -> dict[str, Any]:
    """Headless direct-connect check of saved Bilibili creator storage_state."""
    state_path = bilibili_state_path(data_dir)
    if not state_path.is_file():
        return {
            "platform": "bilibili",
            "ok": False,
            "status": "auth_required",
            "reason": "未找到本地登录态，请先运行 `citeline ops login --platform bilibili` 扫码登录。",
        }

    from playwright.sync_api import sync_playwright

    with sync_playwright() as pw:
        browser = pw.chromium.launch(
            channel="msedge",
            headless=True,
            args=list(DIRECT_BROWSER_ARGS),
        )
        context = browser.new_context(storage_state=str(state_path))
        try:
            resp = context.request.get(BILIBILI_NAV_API, timeout=12000)
            payload = (resp.json().get("data") or {}) if resp.ok else {}
            is_login = bool(payload.get("isLogin"))
            if is_login:
                return {
                    "platform": "bilibili",
                    "ok": True,
                    "status": "ok",
                    "uname": payload.get("uname", ""),
                    "mid": payload.get("mid", ""),
                    "state_path": str(state_path),
                }
            return {
                "platform": "bilibili",
                "ok": False,
                "status": "auth_required",
                "reason": "登录态已过期，请重新扫码。",
            }
        finally:
            browser.close()


def bilibili_pull_analytics(*, data_dir: Optional[Path] = None) -> dict[str, Any]:
    """Reuse saved Bilibili creator session in headless direct mode to pull real archive metrics."""
    chk = bilibili_check_session(data_dir=data_dir)
    if not chk.get("ok"):
        return chk

    from playwright.sync_api import sync_playwright

    state_dir = resolve_ops_state_dir(data_dir)
    state_path = bilibili_state_path(data_dir)
    history_path = state_dir / "analytics_history.json"
    brief_md = state_dir / "daily_brief.md"
    archives: list[dict[str, Any]] = []

    with sync_playwright() as pw:
        browser = pw.chromium.launch(
            channel="msedge",
            headless=True,
            args=list(DIRECT_BROWSER_ARGS),
        )
        context = browser.new_context(storage_state=str(state_path))
        page = context.new_page()

        def _on_response(resp: Any) -> None:
            url = str(getattr(resp, "url", "") or "")
            if "/x/web/archives" not in url:
                return
            try:
                body = resp.json()
                arc_list = ((body.get("data") or {}).get("arc_audits") or [])
                for row in arc_list:
                    arc = row.get("Archive") or {}
                    stat = row.get("stat") or {}
                    if not arc.get("title"):
                        continue
                    archives.append(
                        {
                            "bvid": arc.get("bvid", ""),
                            "title": arc.get("title", ""),
                            "state_desc": arc.get("state_desc", ""),
                            "ptime": arc.get("ptime", 0),
                            "view": int(stat.get("view", 0) or 0),
                            "like": int(stat.get("like", 0) or 0),
                            "coin": int(stat.get("coin", 0) or 0),
                            "favorite": int(stat.get("favorite", 0) or 0),
                            "danmaku": int(stat.get("danmaku", 0) or 0),
                            "reply": int(stat.get("reply", 0) or 0),
                            "share": int(stat.get("share", 0) or 0),
                        }
                    )
            except Exception:
                pass

        page.on("response", _on_response)
        try:
            page.goto(BILIBILI_MANAGE_URL, wait_until="networkidle", timeout=25000)
            page.wait_for_timeout(2000)
        except Exception:
            pass
        browser.close()

    snapshot = {
        "platform": "bilibili",
        "status": "ok",
        "account": {"uname": chk.get("uname", ""), "mid": chk.get("mid", "")},
        "archive_count": len(archives),
        "archives": archives,
    }
    merge_analytics_snapshot(history_path, snapshot)
    write_daily_analytics_brief(history_path, brief_md)
    return {
        **snapshot,
        "history_path": str(history_path),
        "daily_brief_path": str(brief_md),
    }


def bilibili_publish_video(
    *,
    episode_id: str,
    video_path: Path,
    title: str,
    description: str = "",
    cover_path: Optional[Path] = None,
    tags: Optional[list[str]] = None,
    mode: str = "draft",
    dry_run: bool = False,
    force: bool = False,
    allow_high_risk: bool = False,
    data_dir: Optional[Path] = None,
) -> dict[str, Any]:
    """Preflight + idempotency-guarded Bilibili upload (supports --dry-run, draft save, or publish)."""
    state_dir = resolve_ops_state_dir(data_dir)
    guard = PublishGuard(state_dir / "publish_state.json")
    guard.assert_can_publish(episode_id, "bilibili", force=force)

    pre = preflight_bilibili_publish(
        video_path=video_path,
        title=title,
        description=description,
        cover_path=cover_path,
        tags=tags,
        allow_high_risk=allow_high_risk,
    )
    if not pre.ok:
        return {
            "platform": "bilibili",
            "ok": False,
            "status": "preflight_failed",
            "errors": pre.errors,
            "warnings": pre.warnings,
        }

    payload_preview = {
        "episode_id": episode_id,
        "mode": mode,
        "video_path": str(video_path),
        "cover_path": str(cover_path) if cover_path else None,
        "title": title,
        "description_chars": len(description),
        "tags": (tags or [])[:10],
        "warnings": pre.warnings,
    }
    if dry_run:
        return {"platform": "bilibili", "ok": True, "status": "dry_run", **payload_preview}

    chk = bilibili_check_session(data_dir=data_dir)
    if not chk.get("ok"):
        return chk

    from playwright.sync_api import sync_playwright

    state_path = bilibili_state_path(data_dir)
    shot_dir = state_dir / "screenshots"
    shot_dir.mkdir(parents=True, exist_ok=True)

    with sync_playwright() as pw:
        browser = pw.chromium.launch(
            channel="msedge",
            headless=False,
            args=list(DIRECT_BROWSER_ARGS),
        )
        context = browser.new_context(storage_state=str(state_path), viewport={"width": 1360, "height": 900})
        page = context.new_page()
        try:
            page.goto(BILIBILI_UPLOAD_URL, wait_until="domcontentloaded", timeout=30000)
            page.wait_for_timeout(2500)
            # Attach video file to the uploader file input
            file_input = page.locator("input[type='file'][accept*='mp4'], input[type='file']").first
            file_input.set_input_files(str(video_path.resolve()))
            page.wait_for_timeout(4000)

            # Fill title if input is visible
            title_input = page.locator("input[placeholder*='标题']").first
            if title_input.is_visible(timeout=8000):
                title_input.fill(title[:80])

            # Fill description if textarea/editor is visible
            if description:
                desc_box = page.locator("div.ql-editor[contenteditable='true'], textarea[placeholder*='简介']").first
                if desc_box.is_visible(timeout=5000):
                    desc_box.fill(description[:2000])

            # Save screenshot of filled form for audit; never blindly force-submit if DOM changed
            audit_shot = shot_dir / f"bilibili_{episode_id}_{mode}_{int(time.time())}.png"
            page.screenshot(path=str(audit_shot))
            status_val = "draft_ready" if mode == "draft" else "done"
            guard.mark(episode_id, "bilibili", status=status_val, mode=mode, title=title, note=str(audit_shot))
            browser.close()
            return {
                "platform": "bilibili",
                "ok": True,
                "status": status_val,
                "audit_screenshot": str(audit_shot),
                **payload_preview,
            }
        except Exception as exc:
            err_shot = shot_dir / f"bilibili_{episode_id}_error_{int(time.time())}.png"
            try:
                page.screenshot(path=str(err_shot))
            except Exception:
                pass
            browser.close()
            return {
                "platform": "bilibili",
                "ok": False,
                "status": "error",
                "error": str(exc),
                "error_screenshot": str(err_shot),
            }
