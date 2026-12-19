"""WeChat Official Account Draft Box API client (draft-only; never auto-publishes).

Requires official WeChat MP credentials via environment variables:
  WECHAT_APPID
  WECHAT_APPSECRET
"""

from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Any, Optional

import httpx

_WECHAT_API_BASE = "https://api.weixin.qq.com"
_IMG_SRC_RE = re.compile(r'(<img\b[^>]*\bsrc=")([^"]+)(")')


def _fetch_access_token(client: httpx.Client, app_id: str, app_secret: str) -> str:
    resp = client.get(
        f"{_WECHAT_API_BASE}/cgi-bin/token",
        params={"grant_type": "client_credential", "appid": app_id, "secret": app_secret},
        timeout=20.0,
    )
    resp.raise_for_status()
    data = resp.json()
    if "access_token" not in data:
        raise RuntimeError(f"获取微信 access_token 失败: {data}")
    return str(data["access_token"])


def _upload_content_image(client: httpx.Client, token: str, img_path: Path) -> str:
    with img_path.open("rb") as f:
        resp = client.post(
            f"{_WECHAT_API_BASE}/cgi-bin/media/uploadimg",
            params={"access_token": token},
            files={"media": (img_path.name, f, "image/png")},
            timeout=30.0,
        )
    resp.raise_for_status()
    data = resp.json()
    if "url" not in data:
        raise RuntimeError(f"上传正文配图失败 ({img_path.name}): {data}")
    return str(data["url"])


def _upload_thumb_material(client: httpx.Client, token: str, thumb_path: Path) -> str:
    mime = "image/jpeg" if thumb_path.suffix.lower() in (".jpg", ".jpeg") else "image/png"
    with thumb_path.open("rb") as f:
        resp = client.post(
            f"{_WECHAT_API_BASE}/cgi-bin/material/add_material",
            params={"access_token": token, "type": "image"},
            files={"media": (thumb_path.name, f, mime)},
            timeout=30.0,
        )
    resp.raise_for_status()
    data = resp.json()
    if "media_id" not in data:
        raise RuntimeError(f"上传封面永久素材失败 ({thumb_path.name}): {data}")
    return str(data["media_id"])


def push_wechat_draft(
    *,
    out_dir: Path,
    thumb_path: Optional[Path] = None,
    app_id: Optional[str] = None,
    app_secret: Optional[str] = None,
    dry_run: bool = False,
    http_client: Optional[httpx.Client] = None,
) -> dict[str, Any]:
    """Push a rendered `wechat_body.html` article into WeChat Official Account Draft Box.

    Safety boundary: only calls `cgi-bin/draft/add` (never calls freepublish).
    """
    meta_path = out_dir / "meta.json"
    body_path = out_dir / "wechat_body.html"
    if not meta_path.exists() or not body_path.exists():
        raise FileNotFoundError(f"缺少 meta.json 或 wechat_body.html，请先执行 citeline gzh render: {out_dir}")

    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    title = str(meta.get("title") or "").strip()[:64]
    digest = str(meta.get("digest") or "").strip()[:120]
    author = str(meta.get("author") or "引线编辑部").strip()[:16]
    body_html = body_path.read_text(encoding="utf-8")

    local_imgs: list[Path] = []
    for m in _IMG_SRC_RE.finditer(body_html):
        src = m.group(2)
        if not src.startswith(("http://", "https://", "data:")):
            candidate = (out_dir / src).resolve()
            if candidate.exists():
                local_imgs.append(candidate)

    if dry_run:
        return {
            "ok": True,
            "dry_run": True,
            "title": title,
            "digest": digest,
            "author": author,
            "local_images_to_upload": [str(p) for p in local_imgs],
            "thumb_path": str(thumb_path) if thumb_path else None,
            "content_length": len(body_html),
        }

    aid = app_id or os.environ.get("WECHAT_APPID", "").strip()
    asec = app_secret or os.environ.get("WECHAT_APPSECRET", "").strip()
    if not aid or not asec:
        raise RuntimeError("未配置 WECHAT_APPID / WECHAT_APPSECRET 环境变量，可使用 wechat_preview.html 一键复制排版，或配置后推送草稿箱。")

    if thumb_path is None or not thumb_path.exists():
        raise FileNotFoundError("推送微信官方草稿箱需要通过 --thumb 提供封面图路径（PNG/JPG）。")

    own_client = http_client is None
    client = http_client or httpx.Client(trust_env=False)
    try:
        token = _fetch_access_token(client, aid, asec)
        uploaded_urls: dict[str, str] = {}

        def _swap_img(m: re.Match[str]) -> str:
            src = m.group(2)
            if src.startswith(("http://", "https://", "data:")):
                return m.group(0)
            p = (out_dir / src).resolve()
            if not p.exists():
                return m.group(0)
            if str(p) not in uploaded_urls:
                uploaded_urls[str(p)] = _upload_content_image(client, token, p)
            return f"{m.group(1)}{uploaded_urls[str(p)]}{m.group(3)}"

        final_html = _IMG_SRC_RE.sub(_swap_img, body_html)
        thumb_media_id = _upload_thumb_material(client, token, thumb_path)

        payload = {
            "articles": [
                {
                    "title": title,
                    "author": author,
                    "digest": digest,
                    "content": final_html,
                    "thumb_media_id": thumb_media_id,
                    "need_open_comment": 1,
                    "only_fans_can_comment": 0,
                }
            ]
        }
        resp = client.post(
            f"{_WECHAT_API_BASE}/cgi-bin/draft/add",
            params={"access_token": token},
            content=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
            headers={"Content-Type": "application/json; charset=utf-8"},
            timeout=30.0,
        )
        resp.raise_for_status()
        data = resp.json()
        if "media_id" not in data:
            raise RuntimeError(f"创建公众号草稿失败: {data}")
        return {
            "ok": True,
            "dry_run": False,
            "draft_media_id": data["media_id"],
            "title": title,
            "uploaded_images": len(uploaded_urls),
        }
    finally:
        if own_client:
            client.close()
