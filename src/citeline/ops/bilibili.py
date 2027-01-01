"""Bilibili Creator Center direct-connect automation: QR login, session health check, analytics pull & draft/publish."""

from __future__ import annotations

import base64
import io
import json
import logging
import re
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

from citeline.ops.env import DIRECT_BROWSER_ARGS, resolve_ops_state_dir
from citeline.ops.guard import PublishGuard, preflight_bilibili_publish

logger = logging.getLogger(__name__)


def _normalize_archive_title(title: str) -> str:
    return re.sub(r"\s+", "", str(title or "")).lower()


def _match_bvid_from_archives(api_res: dict[str, Any], target_title: str) -> str:
    """Resolve bvid from Bilibili creator archives response, preferring exact normalized title match."""
    rows = (api_res.get("data") or {}).get("arc_audits") or []
    norm_target = _normalize_archive_title(target_title)
    if norm_target:
        for row in rows:
            arc = row.get("Archive") or {}
            if _normalize_archive_title(arc.get("title") or "") == norm_target:
                bvid = str(arc.get("bvid") or "").strip()
                if bvid:
                    return bvid
    prefix = target_title[:14]
    if prefix:
        for row in rows:
            arc = row.get("Archive") or {}
            if prefix in (arc.get("title") or ""):
                bvid = str(arc.get("bvid") or "").strip()
                if bvid:
                    return bvid
    return ""

BILIBILI_CREATOR_HOME = "https://member.bilibili.com/platform/home"
BILIBILI_UPLOAD_URL = "https://member.bilibili.com/platform/upload/video/frame"
BILIBILI_MANAGE_URL = "https://member.bilibili.com/platform/upload-manager/article"
BILIBILI_NAV_API = "https://api.bilibili.com/x/web-interface/nav"
BILIBILI_ARCHIVES_API = "https://member.bilibili.com/x/web/archives?status=is_pubing,pubed,not_pubed&pn=1&ps=30"
BILIBILI_DIAGNOSE_COMPARE_API = "https://member.bilibili.com/x/web/data/archive_diagnose/compare?size=30"
BILIBILI_COVER_UP_API = "https://member.bilibili.com/x/vu/web/cover/up"
BILIBILI_INDEX_STAT_API = "https://member.bilibili.com/x/web/index/stat"
BILIBILI_PANDECT_VIEW_API = "https://member.bilibili.com/x/web/data/pandect?type=1"
BILIBILI_DATA_BASE_API = "https://member.bilibili.com/x/web/data/base"
BILIBILI_ARCHIVE_VIEW_V3_API = "https://member.bilibili.com/x/web/data/v3/archive/view"
BILIBILI_RETENTION_GRAPH_V2_API = "https://member.bilibili.com/x/web/data/v2/archive/analyze/graph"
BILIBILI_PLAY_ANALYZE_API = "https://member.bilibili.com/x/web/data/archive_diagnose/play_analyze"
BILIBILI_VIEW_API = "https://api.bilibili.com/x/web-interface/view"
BILIBILI_REPLY_API = "https://api.bilibili.com/x/v2/reply"


def _encode_cover_data_uri(image_path: Path, *, max_bytes: int = 4_500_000) -> str:
    """Encode a cover image as a Bilibili-compatible data URI, auto-compressing oversized images to JPEG."""
    path = Path(image_path)
    if not path.is_file():
        raise FileNotFoundError(f"封面文件不存在：{path}")
    raw = path.read_bytes()
    if not raw:
        raise ValueError(f"封面文件为空：{path}")
    suffix = path.suffix.lower()
    if suffix == ".png" and len(raw) <= max_bytes:
        return f"data:image/png;base64,{base64.b64encode(raw).decode('ascii')}"
    if suffix in (".jpg", ".jpeg") and len(raw) <= max_bytes:
        return f"data:image/jpeg;base64,{base64.b64encode(raw).decode('ascii')}"

    from PIL import Image

    with Image.open(io.BytesIO(raw)) as img:
        rgb = img.convert("RGB")
        for quality in (90, 82, 74):
            buf = io.BytesIO()
            rgb.save(buf, format="JPEG", quality=quality, optimize=True)
            encoded_bytes = buf.getvalue()
            if len(encoded_bytes) <= max_bytes or quality == 74:
                return f"data:image/jpeg;base64,{base64.b64encode(encoded_bytes).decode('ascii')}"
    raise RuntimeError(f"封面压缩失败：{path}")


def _extract_bili_jct(cookies: list[dict[str, Any]]) -> str:
    """Extract the `bili_jct` CSRF token from a Playwright cookie list."""
    for cookie in cookies or []:
        if not isinstance(cookie, dict):
            continue
        if str(cookie.get("name") or "").strip() == "bili_jct":
            val = str(cookie.get("value") or "").strip()
            if val:
                return val
    return ""


def _normalize_cover_url(raw_url: str) -> str:
    url = str(raw_url or "").strip()
    if not url:
        return ""
    if url.startswith("//"):
        return f"https:{url}"
    return url


def upload_bilibili_cover_api(
    request_ctx: Any,
    image_path: Path,
    *,
    csrf: str,
    timeout_ms: int = 20000,
) -> str:
    """Upload a cover image directly via Bilibili's `/x/vu/web/cover/up` API and return its CDN URL."""
    clean_csrf = str(csrf or "").strip()
    if not clean_csrf:
        raise RuntimeError("缺少 bili_jct (CSRF) Cookie，无法调用封面上传接口。")
    data_uri = _encode_cover_data_uri(image_path)
    ts_ms = int(time.time() * 1000)
    resp = request_ctx.post(
        f"{BILIBILI_COVER_UP_API}?t={ts_ms}",
        form={"cover": data_uri, "csrf": clean_csrf},
        headers={"Referer": BILIBILI_UPLOAD_URL},
        timeout=timeout_ms,
    )
    if not getattr(resp, "ok", False):
        status = getattr(resp, "status", "unknown")
        raise RuntimeError(f"封面上传 HTTP 失败（status={status}）：{image_path}")
    payload = resp.json()
    code = payload.get("code") if isinstance(payload, dict) else None
    if code != 0:
        msg = payload.get("message", "") if isinstance(payload, dict) else str(payload)
        raise RuntimeError(f"封面上传接口返回异常（code={code}, message={msg!r}）：{image_path}")
    url = _normalize_cover_url(((payload.get("data") or {}).get("url")) if isinstance(payload, dict) else "")
    if not url:
        raise RuntimeError(f"封面上传接口未返回有效 URL：{payload!r}")
    return url


def inject_covers_into_submit_payload(
    raw_post_data: str,
    *,
    cover_url: str = "",
    cover_4x3_url: str = "",
) -> tuple[str, bool]:
    """Inject uploaded `cover` (16:9) and `cover43` (4:3) URLs into a Bilibili submit/draft JSON payload."""
    if not raw_post_data or (not cover_url and not cover_4x3_url):
        return raw_post_data, False
    try:
        body = json.loads(raw_post_data)
    except (TypeError, ValueError):
        return raw_post_data, False
    if not isinstance(body, dict):
        return raw_post_data, False
    modified = False
    if cover_url:
        body["cover"] = cover_url
        modified = True
    if cover_4x3_url:
        body["cover43"] = cover_4x3_url
        modified = True
    if modified and "ai_cover" in body:
        body["ai_cover"] = 0
    if not modified:
        return raw_post_data, False
    return json.dumps(body, ensure_ascii=False), True


def _bp_to_ratio(raw: Any) -> Optional[float]:
    """Convert Bilibili basis-point integer (万分比, e.g. 483 -> 0.0483) to a [0, 1] ratio."""
    if raw is None or isinstance(raw, bool):
        return None
    try:
        val = float(raw)
    except (TypeError, ValueError):
        return None
    if val < 0:
        return None
    return round(val / 10000.0, 4)


def parse_archive_attribution_map(payload: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """Parse per-bvid attribution metrics (CTR, retention, avg_watch_sec, etc.) from Bilibili diagnose compare API."""
    items = ((payload.get("data") or {}).get("list") or []) if isinstance(payload, dict) else []
    out: dict[str, dict[str, Any]] = {}
    for row in items:
        if not isinstance(row, dict):
            continue
        bvid = str(row.get("bvid") or "").strip()
        if not bvid:
            continue
        stat = row.get("stat") if isinstance(row.get("stat"), dict) else {}
        not_ready = set(str(x) for x in (stat.get("not_ready_field") or []))

        ctr = None if "tm_rate" in not_ready else _bp_to_ratio(stat.get("tm_rate"))
        retention = None if "full_play_ratio" in not_ready else _bp_to_ratio(stat.get("full_play_ratio"))

        avg_watch_sec: Optional[float] = None
        if "avg_play_time" not in not_ready and "avg_play_time_int" not in not_ready:
            for key in ("avg_play_time", "avg_play_time_int"):
                raw_avg = stat.get(key)
                if raw_avg is not None and not isinstance(raw_avg, bool):
                    try:
                        fval = float(raw_avg)
                        if fval > 0:
                            avg_watch_sec = round(fval, 2)
                            break
                    except (TypeError, ValueError):
                        pass

        entry: dict[str, Any] = {
            "duration": _safe_int(row.get("duration")),
            "ctr": ctr,
            "ctr_med": None if "tm_rate_med" in not_ready else _bp_to_ratio(stat.get("tm_rate_med")),
            "ctr_fan": None if "tm_fan_rate" in not_ready else _bp_to_ratio(stat.get("tm_fan_rate")),
            "ctr_viewer": None if "tm_viewer_rate" in not_ready else _bp_to_ratio(stat.get("tm_viewer_rate")),
            "retention": retention,
            "avg_watch_sec": avg_watch_sec,
            "crash_rate": None if "crash_rate" in not_ready else _bp_to_ratio(stat.get("crash_rate")),
            "crash_rate_med": None if "crash_rate_med" in not_ready else _bp_to_ratio(stat.get("crash_rate_med")),
            "interact_rate": None if "interact_rate" in not_ready else _bp_to_ratio(stat.get("interact_rate")),
            "interact_rate_med": (
                None if "interact_rate_med" in not_ready else _bp_to_ratio(stat.get("interact_rate_med"))
            ),
            "play_trans_fan_rate": (
                None if "play_trans_fan_rate" in not_ready else _bp_to_ratio(stat.get("play_trans_fan_rate"))
            ),
            "play_trans_fan_rate_med": (
                None if "play_trans_fan_rate_med" in not_ready else _bp_to_ratio(stat.get("play_trans_fan_rate_med"))
            ),
            "new_fans": (
                None
                if "total_new_attention_cnt" in not_ready or stat.get("total_new_attention_cnt") is None
                else _safe_int(stat.get("total_new_attention_cnt"))
            ),
            "unfollow": (
                None
                if "unfollow" in not_ready or stat.get("unfollow") is None
                else _safe_int(stat.get("unfollow"))
            ),
            "tm_star": None if "tm_star" in not_ready else stat.get("tm_star"),
        }
        out[bvid] = entry
    return out


def _safe_int(raw: Any, default: int = 0) -> int:
    if raw is None or isinstance(raw, bool):
        return default
    try:
        return int(raw)
    except (TypeError, ValueError):
        return default


def parse_account_stat(payload: dict[str, Any]) -> dict[str, Any]:
    """Parse overall creator stats & daily deltas from `member.bilibili.com/x/web/index/stat`."""
    data = payload.get("data") if isinstance(payload, dict) and isinstance(payload.get("data"), dict) else {}
    if not data:
        return {}

    def _pick(*keys: str) -> int:
        for k in keys:
            if k in data and data[k] is not None:
                return _safe_int(data[k])
        return 0

    return {
        "total_click": _pick("total_click"),
        "total_fans": _pick("total_fans"),
        "total_like": _pick("total_like"),
        "total_coin": _pick("total_coin"),
        "total_fav": _pick("total_fav"),
        "total_share": _pick("total_share"),
        "total_reply": _pick("total_reply"),
        "total_dm": _pick("total_dm"),
        "total_elec": _pick("total_elec"),
        "inc_click": _pick("incr_click", "inc_click"),
        "inc_fans": _pick("incr_fans", "inc_fans"),
        "inc_like": _pick("inc_like", "incr_like"),
        "inc_coin": _pick("inc_coin", "incr_coin"),
        "inc_fav": _pick("inc_fav", "incr_fav"),
        "inc_share": _pick("inc_share", "incr_share"),
        "inc_reply": _pick("incr_reply", "incr_reply"),
        "inc_dm": _pick("incr_dm", "incr_dm"),
        "inc_elec": _pick("inc_elec", "incr_elec"),
    }


def parse_pandect_trend(payload: dict[str, Any]) -> list[dict[str, Any]]:
    """Parse 30-day view trend from `member.bilibili.com/x/web/data/pandect?type=1`."""
    rows = payload.get("data") if isinstance(payload, dict) and isinstance(payload.get("data"), list) else []
    out: list[dict[str, Any]] = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        date_key = row.get("date_key")
        if date_key is None or isinstance(date_key, bool):
            continue
        try:
            ts = int(date_key)
            date_str = datetime.fromtimestamp(ts, tz=timezone.utc).astimezone().strftime("%Y-%m-%d")
        except (TypeError, ValueError, OSError):
            continue
        out.append({"date": date_str, "date_key": ts, "total_inc": _safe_int(row.get("total_inc"))})
    out.sort(key=lambda item: item["date_key"])
    return out


def parse_audience_top_regions(payload: dict[str, Any], *, limit: int = 8) -> list[dict[str, Any]]:
    """Extract top viewer/fan regions from `member.bilibili.com/x/web/data/base`."""
    data = payload.get("data") if isinstance(payload, dict) and isinstance(payload.get("data"), dict) else {}
    viewer_area = data.get("viewer_area") if isinstance(data.get("viewer_area"), dict) else {}
    merged: dict[str, int] = {}
    for bucket_name in ("viewer", "fan"):
        bucket = viewer_area.get(bucket_name)
        if not isinstance(bucket, dict):
            continue
        for region, count in bucket.items():
            name = str(region or "").strip()
            if not name:
                continue
            val = _safe_int(count)
            if val > 0:
                merged[name] = max(merged.get(name, 0), val)
    ranked = sorted(merged.items(), key=lambda kv: kv[1], reverse=True)
    return [{"region": name, "count": cnt} for name, cnt in ranked[: max(1, int(limit))]]


def parse_retention_curve(payload: dict[str, Any]) -> dict[str, Any]:
    """Parse retention curve & peer benchmark from `/x/web/data/v2/archive/analyze/graph`."""
    data = payload.get("data") if isinstance(payload, dict) and isinstance(payload.get("data"), dict) else {}
    if not data:
        return {}

    peer_map: dict[int, Optional[float]] = {}
    for row in data.get("peer_viewer_quit") or []:
        if not isinstance(row, dict):
            continue
        sec = _safe_int(row.get("duration_key"), -1)
        if sec >= 0:
            peer_map[sec] = _bp_to_ratio(row.get("num"))

    points: list[dict[str, Any]] = []
    for row in data.get("viewer_quit") or []:
        if not isinstance(row, dict):
            continue
        sec = _safe_int(row.get("duration_key"), -1)
        ret = _bp_to_ratio(row.get("num"))
        if sec < 0 or ret is None:
            continue
        peer_ret = peer_map.get(sec)
        delta = round(ret - peer_ret, 4) if peer_ret is not None else None
        points.append({"sec": sec, "retention": ret, "peer_retention": peer_ret, "delta": delta})
    points.sort(key=lambda item: item["sec"])

    steepest_drop: dict[str, Any] = {}
    max_drop = 0.0
    for prev, curr in zip(points, points[1:]):
        drop = prev["retention"] - curr["retention"]
        if drop > max_drop:
            max_drop = drop
            steepest_drop = {
                "from_sec": prev["sec"],
                "to_sec": curr["sec"],
                "from_retention": prev["retention"],
                "to_retention": curr["retention"],
                "drop_pp": round(drop * 100.0, 2),
            }

    sec_map = {p["sec"]: p for p in points}
    quit_info = data.get("quit_info") if isinstance(data.get("quit_info"), dict) else {}
    return {
        "points": points,
        "ret_30s": sec_map[30]["retention"] if 30 in sec_map else None,
        "peer_ret_30s": sec_map[30]["peer_retention"] if 30 in sec_map else None,
        "ret_60s": sec_map[60]["retention"] if 60 in sec_map else None,
        "peer_ret_60s": sec_map[60]["peer_retention"] if 60 in sec_map else None,
        "steepest_drop": steepest_drop,
        "avg_play_progress_sec": (
            _safe_int(quit_info.get("avg_play_progress")) if quit_info.get("avg_play_progress") is not None else None
        ),
        "pass_peer": _bp_to_ratio(quit_info.get("pass_peer")),
        "full_play_ratio": _bp_to_ratio(quit_info.get("full_play_ratio")),
        "full_play_ratio_medium": _bp_to_ratio(quit_info.get("full_play_ratio_medium")),
        "duration": _safe_int(quit_info.get("duration")),
    }


def parse_play_analyze(view_payload: dict[str, Any], analyze_payload: dict[str, Any]) -> dict[str, Any]:
    """Extract cid, restriction state, fan/viewer reach, and official diagnosis tip for a single video."""
    vdata = (
        view_payload.get("data")
        if isinstance(view_payload, dict) and isinstance(view_payload.get("data"), dict)
        else {}
    )
    adata = (
        analyze_payload.get("data")
        if isinstance(analyze_payload, dict) and isinstance(analyze_payload.get("data"), dict)
        else {}
    )
    videos = vdata.get("videos") if isinstance(vdata.get("videos"), list) else []
    cid = _safe_int(videos[0].get("cid")) if videos and isinstance(videos[0], dict) else 0
    va = adata.get("viewer_assistant") if isinstance(adata.get("viewer_assistant"), dict) else {}
    aa = adata.get("arc_audience") if isinstance(adata.get("arc_audience"), dict) else {}
    return {
        "cid": cid,
        "limit_state": bool(vdata.get("limit_state")),
        "limit_reason": str(vdata.get("limit_reason") or "").strip(),
        "play_fan_rate": _bp_to_ratio(va.get("play_fan_rate")),
        "play_viewer_rate": _bp_to_ratio(va.get("play_viewer_rate")),
        "audience_tip": str(aa.get("tip") or "").strip(),
    }


def _fetch_video_deep_metrics(request_ctx: Any, bvid: str) -> dict[str, Any]:
    """Fetch v2/v3 retention curve and official play diagnosis for a single `bvid`."""
    clean_bvid = str(bvid or "").strip()
    if not clean_bvid:
        return {}
    view_payload: dict[str, Any] = {}
    analyze_payload: dict[str, Any] = {}
    retention: dict[str, Any] = {}
    try:
        r_view = request_ctx.get(BILIBILI_ARCHIVE_VIEW_V3_API, params={"bvid": clean_bvid}, timeout=15000)
        if getattr(r_view, "ok", False):
            view_payload = r_view.json()
    except Exception as exc:
        logger.warning("Bilibili v3/archive/view fetch failed (%s): %s", clean_bvid, exc)
    try:
        r_pa = request_ctx.get(BILIBILI_PLAY_ANALYZE_API, params={"bvid": clean_bvid}, timeout=15000)
        if getattr(r_pa, "ok", False):
            analyze_payload = r_pa.json()
    except Exception as exc:
        logger.warning("Bilibili archive_diagnose/play_analyze fetch failed (%s): %s", clean_bvid, exc)

    has_view = isinstance(view_payload, dict) and isinstance(view_payload.get("data"), dict) and bool(view_payload.get("data"))
    has_analyze = (
        isinstance(analyze_payload, dict)
        and isinstance(analyze_payload.get("data"), dict)
        and bool(analyze_payload.get("data"))
    )
    summary = parse_play_analyze(view_payload, analyze_payload)
    cid = _safe_int(summary.get("cid"))
    if cid > 0:
        try:
            r_graph = request_ctx.get(BILIBILI_RETENTION_GRAPH_V2_API, params={"cid": cid}, timeout=15000)
            if getattr(r_graph, "ok", False):
                retention = parse_retention_curve(r_graph.json())
        except Exception as exc:
            logger.warning("Bilibili v2/analyze/graph fetch failed (%s, cid=%s): %s", clean_bvid, cid, exc)
    if not has_view and not has_analyze and not retention:
        return {}
    return {**summary, "retention_curve": retention}


def bilibili_pull_video_detail(bvid: str, *, data_dir: Optional[Path] = None) -> dict[str, Any]:
    """Headless direct-connect pull of retention curve & official play diagnosis for one video."""
    clean_bvid = str(bvid or "").strip()
    if not clean_bvid:
        return {"platform": "bilibili", "ok": False, "status": "invalid_input", "error": "empty_bvid"}
    chk = bilibili_check_session(data_dir=data_dir)
    if not chk.get("ok"):
        return chk

    from playwright.sync_api import sync_playwright

    state_path = bilibili_state_path(data_dir)
    with sync_playwright() as pw:
        browser = pw.chromium.launch(
            channel="msedge",
            headless=True,
            args=list(DIRECT_BROWSER_ARGS),
        )
        try:
            context = browser.new_context(storage_state=str(state_path))
            deep = _fetch_video_deep_metrics(context.request, clean_bvid)
        finally:
            browser.close()
    return {
        "platform": "bilibili",
        "ok": bool(deep),
        "status": "ok" if deep else "empty",
        "bvid": clean_bvid,
        **deep,
    }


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


def _fmt_pct_with_med(val: Any, med: Any) -> str:
    if val is None:
        return "-"
    v_str = f"{float(val) * 100:.2f}%"
    if med is None:
        return v_str
    return f"{v_str}({float(med) * 100:.2f}%)"


def _fmt_signed(val: Any) -> str:
    n = _safe_int(val)
    return f"+{n}" if n > 0 else str(n)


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
    acc_stat = snap.get("account_stat") if isinstance(snap.get("account_stat"), dict) else {}
    trend_30d = snap.get("trend_30d") if isinstance(snap.get("trend_30d"), list) else []
    top_regions = snap.get("audience_top_regions") if isinstance(snap.get("audience_top_regions"), list) else []
    archives = snap.get("archives") or []
    lines = [
        f"# B站创作者后台数据简报（{latest_day}）",
        "",
        f"- **账号**：{acc.get('uname') or '未知'}（UID: `{acc.get('mid') or '-'}`）",
        f"- **状态**：`{snap.get('status', 'unknown')}` ｜ 采集时间：`{snap.get('pulled_at', '')}`",
        "",
    ]

    if acc_stat:
        lines.extend([
            "## 账号总盘与当日增量",
            "",
            "| 粉丝 | 总播放 | 点赞 | 投币 | 收藏 | 评论 | 弹幕 | 分享 |",
            "|---:|---:|---:|---:|---:|---:|---:|---:|",
            (
                f"| {acc_stat.get('total_fans', 0)} ({_fmt_signed(acc_stat.get('inc_fans', 0))}) "
                f"| {acc_stat.get('total_click', 0)} ({_fmt_signed(acc_stat.get('inc_click', 0))}) "
                f"| {acc_stat.get('total_like', 0)} ({_fmt_signed(acc_stat.get('inc_like', 0))}) "
                f"| {acc_stat.get('total_coin', 0)} ({_fmt_signed(acc_stat.get('inc_coin', 0))}) "
                f"| {acc_stat.get('total_fav', 0)} ({_fmt_signed(acc_stat.get('inc_fav', 0))}) "
                f"| {acc_stat.get('total_reply', 0)} ({_fmt_signed(acc_stat.get('inc_reply', 0))}) "
                f"| {acc_stat.get('total_dm', 0)} ({_fmt_signed(acc_stat.get('inc_dm', 0))}) "
                f"| {acc_stat.get('total_share', 0)} ({_fmt_signed(acc_stat.get('inc_share', 0))}) |"
            ),
            "",
        ])

    if trend_30d:
        total_30d = sum(_safe_int(item.get("total_inc")) for item in trend_30d if isinstance(item, dict))
        recent_7d = trend_30d[-7:]
        avg_7d = (
            sum(_safe_int(item.get("total_inc")) for item in recent_7d if isinstance(item, dict)) / len(recent_7d)
            if recent_7d
            else 0.0
        )
        peak = max(
            (item for item in trend_30d if isinstance(item, dict)),
            key=lambda item: _safe_int(item.get("total_inc")),
            default={"date": "-", "total_inc": 0},
        )
        lines.extend([
            "## 近 30 天播放趋势",
            "",
            f"- **30 天累计播放增量**：`{total_30d}`",
            f"- **近 7 天日均播放**：`{avg_7d:.1f}`",
            f"- **峰值日**：`{peak.get('date', '-')}`（`{_safe_int(peak.get('total_inc'))}` 播放）",
            "",
        ])

    lines.extend([
        "## 近期稿件表现",
        "",
        "| 标题 | 播放 | CTR | 完播率 | 均播时长 | 点赞 | 投币 | 收藏 | 弹幕 | 评论 | CTR基准 | 跳出率(基准) | 净增粉 |",
        "|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|",
    ])
    for a in archives[:15]:
        title = str(a.get("title") or "").replace("|", "｜")[:36]
        ctr_str = f"{float(a['ctr']) * 100:.2f}%" if a.get("ctr") is not None else "-"
        ctr_med_str = f"{float(a['ctr_med']) * 100:.2f}%" if a.get("ctr_med") is not None else "-"
        ret_str = f"{float(a['retention']) * 100:.2f}%" if a.get("retention") is not None else "-"
        crash_str = _fmt_pct_with_med(a.get("crash_rate"), a.get("crash_rate_med"))
        avg_str = f"{float(a['avg_watch_sec']):.0f}s" if a.get("avg_watch_sec") is not None else "-"
        if a.get("new_fans") is not None:
            if a.get("unfollow") is None:
                fans_str = f"{_fmt_signed(_safe_int(a.get('new_fans')))}(取关未出)"
            else:
                net_fans = _safe_int(a.get("new_fans")) - _safe_int(a.get("unfollow"))
                fans_str = _fmt_signed(net_fans)
        else:
            fans_str = "-"
        lines.append(
            f"| {title} | {a.get('view', 0)} | {ctr_str} | {ret_str} | {avg_str} | "
            f"{a.get('like', 0)} | {a.get('coin', 0)} | "
            f"{a.get('favorite', 0)} | {a.get('danmaku', 0)} | {a.get('reply', 0)} | "
            f"{ctr_med_str} | {crash_str} | {fans_str} |"
        )

    diag_bullets: list[str] = []
    ctr_beats: list[str] = []
    ctr_lags: list[str] = []
    crash_risks: list[str] = []
    for a in archives[:15]:
        short_t = str(a.get("title") or "")[:24]
        ctr = a.get("ctr")
        ctr_med = a.get("ctr_med")
        if ctr is not None and ctr_med is not None:
            if float(ctr) > float(ctr_med):
                ctr_beats.append(f"《{short_t}》（{float(ctr)*100:.2f}% vs 基准 {float(ctr_med)*100:.2f}%）")
            elif float(ctr) < float(ctr_med):
                ctr_lags.append(f"《{short_t}》（{float(ctr)*100:.2f}% vs 基准 {float(ctr_med)*100:.2f}%）")
        cr = a.get("crash_rate")
        cr_med = a.get("crash_rate_med")
        if cr is not None and cr_med is not None and float(cr) > float(cr_med):
            crash_risks.append(f"《{short_t}》（{float(cr)*100:.2f}% > 基准 {float(cr_med)*100:.2f}%）")
    if ctr_beats:
        diag_bullets.append(f"- **CTR 高于基准**：{'；'.join(ctr_beats[:4])}")
    if ctr_lags:
        diag_bullets.append(f"- **CTR 低于基准（优先复盘封面/标题）**：{'；'.join(ctr_lags[:4])}")
    if crash_risks:
        diag_bullets.append(f"- **跳出率高于基准（优先复盘前 10 秒开场）**：{'；'.join(crash_risks[:4])}")
    if top_regions:
        reg_str = "、".join(f"{r.get('region', '')}({r.get('count', 0)})" for r in top_regions[:8] if isinstance(r, dict))
        if reg_str:
            diag_bullets.append(f"- **核心受众地域 Top {min(8, len(top_regions))}**：{reg_str}")
    if diag_bullets:
        lines.extend(["", "## 自动运营诊断要点", "", *diag_bullets])

    deep_rows: list[str] = []
    for a in archives[:10]:
        dm = a.get("deep_metrics") if isinstance(a.get("deep_metrics"), dict) else None
        if not dm:
            continue
        rc = dm.get("retention_curve") if isinstance(dm.get("retention_curve"), dict) else {}
        short_t = str(a.get("title") or "")[:24]
        r30 = _fmt_pct_with_med(rc.get("ret_30s"), rc.get("peer_ret_30s"))
        r60 = _fmt_pct_with_med(rc.get("ret_60s"), rc.get("peer_ret_60s"))
        drop = rc.get("steepest_drop") if isinstance(rc.get("steepest_drop"), dict) else {}
        drop_str = f"{drop['from_sec']}s→{drop['to_sec']}s(-{drop['drop_pp']}pp)" if drop.get("from_sec") is not None else "-"
        viewer_str = f"{float(dm['play_viewer_rate']) * 100:.1f}%" if dm.get("play_viewer_rate") is not None else "-"
        limit_str = "受限" if dm.get("limit_state") else "正常"
        tip = str(dm.get("audience_tip") or "").replace("|", "｜").strip()
        deep_rows.append(
            f"- **《{short_t}》**（`{a.get('bvid', '')}`）："
            f"30s留存 {r30} ｜ 60s留存 {r60} ｜ 最大流失区间 `{drop_str}` ｜ 非粉占比 `{viewer_str}` ｜ 状态 `{limit_str}`"
            + (f"\n  - 官方诊断：{tip}" if tip else "")
        )
    if deep_rows:
        lines.extend(["", "## 单稿件留存曲线与官方诊断", "", *deep_rows])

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
        try:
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

            # Direct API fallback if page interception missed /x/web/archives
            if not archives:
                try:
                    resp_arc = context.request.get(BILIBILI_ARCHIVES_API, timeout=15000)
                    if resp_arc.ok:
                        arc_list = ((resp_arc.json().get("data") or {}).get("arc_audits") or [])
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

            # Enrich with per-video attribution metrics (CTR, completion rate, avg watch duration)
            attribution_map: dict[str, dict[str, Any]] = {}
            try:
                resp_diag = context.request.get(BILIBILI_DIAGNOSE_COMPARE_API, timeout=15000)
                if resp_diag.ok:
                    attribution_map = parse_archive_attribution_map(resp_diag.json())
            except Exception as exc:
                logger.warning("Bilibili diagnose_compare fetch failed: %s", exc)

            for arc in archives:
                bvid = str(arc.get("bvid") or "").strip()
                attr = attribution_map.get(bvid)
                if attr:
                    arc.update(attr)

            # Fetch account-level totals, 30-day trend, and audience regions (optional enrichments)
            account_stat: dict[str, Any] = {}
            try:
                resp_stat = context.request.get(BILIBILI_INDEX_STAT_API, timeout=15000)
                if resp_stat.ok:
                    account_stat = parse_account_stat(resp_stat.json())
            except Exception as exc:
                logger.warning("Bilibili index/stat fetch failed: %s", exc)

            trend_30d: list[dict[str, Any]] = []
            try:
                resp_trend = context.request.get(BILIBILI_PANDECT_VIEW_API, timeout=15000)
                if resp_trend.ok:
                    trend_30d = parse_pandect_trend(resp_trend.json())
            except Exception as exc:
                logger.warning("Bilibili data/pandect fetch failed: %s", exc)

            audience_top_regions: list[dict[str, Any]] = []
            try:
                resp_base = context.request.get(BILIBILI_DATA_BASE_API, timeout=15000)
                if resp_base.ok:
                    audience_top_regions = parse_audience_top_regions(resp_base.json())
            except Exception as exc:
                logger.warning("Bilibili data/base fetch failed: %s", exc)

            # Fetch deep retention curves & official diagnoses for up to 3 recent published archives with views > 0
            deep_fetched = 0
            for arc in archives:
                if deep_fetched >= 3:
                    break
                bvid = str(arc.get("bvid") or "").strip()
                if not bvid or _safe_int(arc.get("view")) <= 0:
                    continue
                deep = _fetch_video_deep_metrics(context.request, bvid)
                if deep:
                    arc["deep_metrics"] = deep
                    deep_fetched += 1

        finally:
            browser.close()

    snapshot = {
        "platform": "bilibili",
        "status": "ok",
        "account": {"uname": chk.get("uname", ""), "mid": chk.get("mid", "")},
        "account_stat": account_stat,
        "trend_30d": trend_30d,
        "audience_top_regions": audience_top_regions,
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


def parse_bilibili_comments(payload: dict[str, Any], *, limit: int = 20) -> list[dict[str, Any]]:
    """Parse Bilibili reply API payload into normalized high-like comment records (read-only)."""
    if not isinstance(payload, dict):
        return []
    data = payload.get("data") if isinstance(payload.get("data"), dict) else {}
    raw_replies = data.get("replies") or []
    upper_top = ((data.get("upper") or {}).get("top") or {}) if isinstance(data.get("upper"), dict) else {}
    top_rpid = str(upper_top.get("rpid") or "") if isinstance(upper_top, dict) else ""

    rows: list[dict[str, Any]] = []
    seen_rpid: set[str] = set()
    candidates = list(raw_replies)
    if isinstance(upper_top, dict) and upper_top.get("rpid"):
        candidates.insert(0, upper_top)

    for item in candidates:
        if not isinstance(item, dict):
            continue
        rpid = str(item.get("rpid") or "").strip()
        if rpid and rpid in seen_rpid:
            continue
        content = item.get("content") if isinstance(item.get("content"), dict) else {}
        message = str(content.get("message") or "").strip()
        if not message:
            continue
        member = item.get("member") if isinstance(item.get("member"), dict) else {}
        if rpid:
            seen_rpid.add(rpid)
        rows.append(
            {
                "rpid": rpid,
                "uname": str(member.get("uname") or "").strip(),
                "mid": str(member.get("mid") or "").strip(),
                "message": message,
                "like": int(item.get("like", 0) or 0),
                "rcount": int(item.get("rcount", 0) or 0),
                "ctime": int(item.get("ctime", 0) or 0),
                "is_top": bool(top_rpid and rpid == top_rpid),
            }
        )

    rows.sort(key=lambda r: (r["like"], r["rcount"]), reverse=True)
    return rows[: max(1, int(limit))]


def bilibili_fetch_top_comments(
    bvid: str,
    *,
    limit: int = 20,
    sort: str = "like",
    client: Any | None = None,
    timeout: float = 12.0,
) -> dict[str, Any]:
    """Read-only fetch of top-liked Bilibili comments for a video by `bvid`.

    Does NOT perform any write action and does NOT modify proxy settings.
    Accepts an optional `httpx.Client`-compatible `client` for unit-test mocking.
    """
    clean_bvid = (bvid or "").strip()
    if not clean_bvid:
        return {"ok": False, "bvid": "", "error": "empty_bvid", "comments": []}

    import httpx

    sort_code = 2 if sort in ("like", "hot") else 0
    owns_client = client is None
    http = client if client is not None else httpx.Client(timeout=timeout)
    try:
        view_resp = http.get(BILIBILI_VIEW_API, params={"bvid": clean_bvid})
        if getattr(view_resp, "status_code", 200) >= 400:
            return {
                "ok": False,
                "bvid": clean_bvid,
                "error": f"view_api_http_{view_resp.status_code}",
                "comments": [],
            }
        view_payload = view_resp.json()
        if int(view_payload.get("code", -1)) != 0:
            return {
                "ok": False,
                "bvid": clean_bvid,
                "error": f"view_api_code_{view_payload.get('code')}: {view_payload.get('message', '')}",
                "comments": [],
            }
        vdata = view_payload.get("data") or {}
        aid = vdata.get("aid")
        if not aid:
            return {"ok": False, "bvid": clean_bvid, "error": "missing_aid", "comments": []}

        reply_resp = http.get(
            BILIBILI_REPLY_API,
            params={"type": 1, "oid": aid, "sort": sort_code, "ps": max(1, min(50, int(limit))), "pn": 1},
        )
        if getattr(reply_resp, "status_code", 200) >= 400:
            return {
                "ok": False,
                "bvid": clean_bvid,
                "aid": aid,
                "error": f"reply_api_http_{reply_resp.status_code}",
                "comments": [],
            }
        reply_payload = reply_resp.json()
        if int(reply_payload.get("code", -1)) != 0:
            return {
                "ok": False,
                "bvid": clean_bvid,
                "aid": aid,
                "error": f"reply_api_code_{reply_payload.get('code')}: {reply_payload.get('message', '')}",
                "comments": [],
            }

        comments = parse_bilibili_comments(reply_payload, limit=limit)
        return {
            "ok": True,
            "bvid": clean_bvid,
            "aid": aid,
            "title": str(vdata.get("title") or "").strip(),
            "sort": sort,
            "count": len(comments),
            "comments": comments,
        }
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "bvid": clean_bvid, "error": str(exc), "comments": []}
    finally:
        if owns_client and hasattr(http, "close"):
            http.close()


def record_published_bvid_to_memory(
    episode_id: str,
    bvid: str,
    *,
    memory_db: Optional[Path] = None,
    data_dir: Optional[Path] = None,
) -> dict[str, Any]:
    """Fault-tolerant writeback of a real published `bvid` into `ChannelMemoryStore`."""
    clean_ep = (episode_id or "").strip()
    clean_bvid = (bvid or "").strip()
    if not clean_bvid:
        return {"ok": False, "skipped": True, "reason": "empty_bvid"}
    if not clean_ep:
        return {"ok": False, "skipped": True, "reason": "empty_episode_id"}

    base_dir = Path(data_dir) if data_dir is not None else Path("data")
    db_path = Path(memory_db) if memory_db is not None else (base_dir / "memory" / "channel_memory.db")
    if not db_path.is_file():
        return {"ok": False, "skipped": True, "reason": "memory_db_not_found", "db_path": str(db_path)}

    try:
        import re as _re
        from citeline.memory import ChannelMemoryStore

        store = ChannelMemoryStore(db_path)
        updated = store.set_episode_bvid_by_parent_key(clean_ep, clean_bvid, status="published")
        matched_by = "parent_key_or_episode_id" if updated > 0 else ""

        if updated == 0:
            m = _re.match(r"^(yinxian|jianbao|brief|guancha)[_\-]?ep?(\d+)$", clean_ep, _re.I)
            if m:
                show_raw = m.group(1).lower()
                show_norm = "guancha" if show_raw == "guancha" else "jianbao"
                ep_num = int(m.group(2))
                updated = store.set_episode_bvid_by_show_num(show_norm, ep_num, clean_bvid)
                if updated > 0:
                    store.set_episode_status_by_show_num(show_norm, ep_num, "published")
                    matched_by = f"show_num:{show_norm}#{ep_num}"

        return {
            "ok": updated > 0,
            "db_path": str(db_path),
            "episode_id": clean_ep,
            "bvid": clean_bvid,
            "updated_items": updated,
            "matched_by": matched_by or "none",
        }
    except Exception as exc:  # noqa: BLE001
        return {
            "ok": False,
            "db_path": str(db_path),
            "episode_id": clean_ep,
            "bvid": clean_bvid,
            "error": str(exc),
        }


def bilibili_publish_video(
    *,
    episode_id: str,
    video_path: Path,
    title: str,
    description: str = "",
    cover_path: Optional[Path] = None,
    cover_4x3_path: Optional[Path] = None,
    tags: Optional[list[str]] = None,
    category: str = "知识",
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

    warnings = list(pre.warnings)
    if cover_4x3_path is not None and not cover_4x3_path.is_file():
        warn_msg = f"4:3 封面文件不存在，将回落到默认封面同步上传：{cover_4x3_path}"
        logger.warning(warn_msg)
        warnings.append(warn_msg)

    payload_preview = {
        "episode_id": episode_id,
        "mode": mode,
        "category": category,
        "video_path": str(video_path),
        "cover_path": str(cover_path) if cover_path else None,
        "cover_4x3_path": str(cover_4x3_path) if cover_4x3_path else None,
        "title": title,
        "description_chars": len(description),
        "tags": (tags or [])[:10],
        "warnings": warnings,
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
            # 1. Attach video file to the uploader file input
            file_input = page.locator("input[type='file'][accept*='mp4'], input[type='file']").first
            file_input.set_input_files(str(video_path.resolve()))
            page.wait_for_timeout(4500)

            # 2. Upload custom cover(s) directly via Creator Center API (bypassing brittle DOM cropper modal)
            cover_uploaded = False
            cover_4x3_uploaded = False
            cover_url = ""
            cover_4x3_url = ""
            cover_injected = False
            cover_4x3_injected = False
            cover_4x3_warning = ""
            cover_error = ""
            csrf_token = _extract_bili_jct(context.cookies())
            if cover_path is not None and cover_path.is_file():
                try:
                    cover_url = upload_bilibili_cover_api(
                        context.request,
                        cover_path.resolve(),
                        csrf=csrf_token,
                    )
                    cover_uploaded = True
                except Exception as exc:
                    cover_error = str(exc)
                    logger.error("Bilibili 16:9 cover upload failed (Fail Loud): %s", cover_error)
                    return {
                        "platform": "bilibili",
                        "ok": False,
                        "status": "cover_upload_failed",
                        "cover_uploaded": False,
                        "cover_4x3_uploaded": False,
                        "cover_url": "",
                        "cover_4x3_url": "",
                        "cover_injected": False,
                        "cover_error": cover_error,
                        "error": f"16:9 封面接口上传失败，已中止投稿：{cover_error}",
                        **payload_preview,
                    }

            if cover_4x3_path is not None and cover_4x3_path.is_file():
                try:
                    cover_4x3_url = upload_bilibili_cover_api(
                        context.request,
                        cover_4x3_path.resolve(),
                        csrf=csrf_token,
                    )
                    cover_4x3_uploaded = True
                except Exception as exc:
                    cover_4x3_warning = (
                        f"4:3 封面接口上传失败，已跳过 4:3 封面注入：{exc}"
                    )
                    logger.warning(cover_4x3_warning)
                    warnings.append(cover_4x3_warning)
            elif cover_4x3_path is not None:
                cover_4x3_warning = f"4:3 封面文件无效，已跳过 4:3 封面注入：{cover_4x3_path}"

            # 3. Fill title
            title_input = page.locator("input[placeholder*='标题']").first
            if title_input.is_visible(timeout=8000):
                title_input.fill(title[:80])
                page.wait_for_timeout(300)

            # 4. Select category (flat 2025/2026 Bilibili category dropdown)
            selected_category = ""
            if category:
                try:
                    cat_ctrl = page.locator(".select-controller").first
                    if cat_ctrl.is_visible(timeout=5000):
                        cat_ctrl.click()
                        page.wait_for_timeout(700)
                        # Try requested category first, then fallback to "知识"
                        for cand in [category, "财经商业", "知识", "资讯"]:
                            opt = page.locator(f".drop-list-v2-item:has-text('{cand}')").first
                            if opt.count() > 0 and opt.is_visible():
                                opt.click()
                                selected_category = cand
                                page.wait_for_timeout(600)
                                break
                except Exception:
                    pass

            # 5. Clear auto-filled default tags and add real tags
            applied_tags: list[str] = []
            if tags:
                try:
                    close_btns = page.locator(".tag-pre-wrp .label-item-v2-container .close")
                    for _ in range(12):
                        if close_btns.count() == 0:
                            break
                        close_btns.first.click()
                        page.wait_for_timeout(150)
                    tag_input = page.locator("input[placeholder='按回车键Enter创建标签']").first
                    if tag_input.is_visible(timeout=4000):
                        for tg in tags[:10]:
                            clean_tg = tg.strip()[:20]
                            if not clean_tg:
                                continue
                            tag_input.fill(clean_tg)
                            tag_input.press("Enter")
                            applied_tags.append(clean_tg)
                            page.wait_for_timeout(200)
                except Exception:
                    pass

            # 6. Fill description
            if description:
                desc_box = page.locator("div.ql-editor[contenteditable='true'], textarea[placeholder*='简介']").first
                if desc_box.is_visible(timeout=5000):
                    desc_box.click()
                    desc_box.fill(description[:2000])
                    page.wait_for_timeout(400)

            # 7. Wait for video upload completion (up to 180s) before submitting
            upload_finished = False
            for _ in range(90):
                body_txt = page.locator("body").inner_text()
                if "上传完成" in body_txt or "100%" in body_txt:
                    upload_finished = True
                    break
                page.wait_for_timeout(2000)

            pre_submit_shot = shot_dir / f"bilibili_{episode_id}_{mode}_form_{int(time.time())}.png"
            page.screenshot(path=str(pre_submit_shot), full_page=True)

            # 8. Intercept submit/draft request to inject uploaded cover URLs, then click submit/draft
            # Real Bilibili Creator Center uses `/x/vupre/web/draft/add` for drafts and `/x/vu/web/add/v3` (or `/x/vupre/web/add`) for publishes.
            if cover_url or cover_4x3_url:
                def _intercept_submit(route: Any) -> None:
                    nonlocal cover_injected, cover_4x3_injected
                    req = route.request
                    url = str(getattr(req, "url", "") or "")
                    method = str(getattr(req, "method", "") or "").upper()
                    if method == "POST" and any(
                        token in url for token in ("/x/vu/web/add", "/x/vu/web/draft/add", "/x/vupre/web/draft/add", "/x/vupre/web/add")
                    ):
                        new_body, changed = inject_covers_into_submit_payload(
                            req.post_data or "",
                            cover_url=cover_url,
                            cover_4x3_url=cover_4x3_url,
                        )
                        if changed:
                            cover_injected = bool(cover_url)
                            cover_4x3_injected = bool(cover_4x3_url)
                            route.continue_(post_data=new_body)
                            return
                    route.continue_()

                page.route(re.compile(r"/x/(?:vu|vupre)/web/"), _intercept_submit)

            submitted = False
            if mode == "publish":
                submit_btn = page.locator("span.submit-add, button:has-text('立即投稿')").first
            else:
                submit_btn = page.locator("span.submit-draft, button:has-text('存草稿')").first
            if submit_btn.is_visible(timeout=5000):
                submit_btn.scroll_into_view_if_needed()
                page.wait_for_timeout(300)
                submit_btn.click(force=True)
                page.wait_for_timeout(6000)
                submitted = True

            # Fail Loud when an uploaded cover was never injected into the submit/draft payload
            if cover_uploaded and submitted and not cover_injected:
                warn_inj = "16:9 封面已上传至图床，但未拦截到投稿请求体注入，请立即人工核验封面！"
                logger.error(warn_inj)
                warnings.append(warn_inj)
            if cover_4x3_uploaded and submitted and not cover_4x3_injected:
                warn_inj_43 = "4:3 封面已上传至图床，但未拦截到投稿请求体注入，请人工核验 4:3 封面。"
                logger.warning(warn_inj_43)
                warnings.append(warn_inj_43)

            audit_shot = shot_dir / f"bilibili_{episode_id}_{mode}_{int(time.time())}.png"
            page.screenshot(path=str(audit_shot))

            # 9. Verify real archive entry via Bilibili creator API (get real bvid if published)
            bvid = ""
            try:
                api_res = page.evaluate(
                    """async () => {
                      const r = await fetch('https://member.bilibili.com/x/web/archives?status=is_pubing,pubed,not_pubed&pn=1&ps=20', {credentials: 'include'});
                      return await r.json();
                    }"""
                )
                bvid = _match_bvid_from_archives(api_res, title)
                if not bvid and submitted:
                    logger.warning("Bilibili bvid lookup returned empty for episode=%s title=%r", episode_id, title)
            except Exception as exc:
                logger.warning("Bilibili bvid lookup failed for episode=%s title=%r: %s", episode_id, title, exc)

            cover_injection_missing = bool(cover_uploaded and submitted and not cover_injected)
            if cover_injection_missing and mode == "publish":
                status_val = "cover_not_injected"
                ok_val = False
            else:
                status_val = (
                    "draft_saved"
                    if (mode == "draft" and submitted)
                    else ("published" if (mode == "publish" and submitted) else "form_filled")
                )
                ok_val = submitted
            if status_val != "cover_not_injected":
                guard.mark(
                    episode_id,
                    "bilibili",
                    status=status_val,
                    mode=mode,
                    title=title,
                    note=f"bvid={bvid} cat={selected_category} cover={cover_uploaded} cover_4x3={cover_4x3_uploaded} injected={cover_injected} shot={audit_shot}",
                )
            return {
                "platform": "bilibili",
                "ok": ok_val,
                "status": status_val,
                "bvid": bvid,
                "upload_finished": upload_finished,
                "cover_uploaded": cover_uploaded,
                "cover_4x3_uploaded": cover_4x3_uploaded,
                "cover_url": cover_url,
                "cover_4x3_url": cover_4x3_url,
                "cover_injected": cover_injected,
                "cover_4x3_injected": cover_4x3_injected,
                "cover_4x3_warning": cover_4x3_warning,
                "cover_error": cover_error,
                "selected_category": selected_category,
                "applied_tags": applied_tags,
                "pre_submit_screenshot": str(pre_submit_shot),
                "audit_screenshot": str(audit_shot),
                **{**payload_preview, "warnings": warnings},
            }
        except Exception as exc:
            err_shot = shot_dir / f"bilibili_{episode_id}_error_{int(time.time())}.png"
            try:
                page.screenshot(path=str(err_shot))
            except Exception:
                pass
            return {
                "platform": "bilibili",
                "ok": False,
                "status": "error",
                "error": str(exc),
                "error_screenshot": str(err_shot),
            }
        finally:
            browser.close()
