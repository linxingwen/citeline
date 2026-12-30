"""Anti-double-publish idempotency lock and Bilibili preflight compliance checks."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

from citeline.investigate.funnel import detect_platform_compliance_warnings

BILIBILI_MAX_TITLE_CHARS = 80
BILIBILI_MAX_DESC_CHARS = 2000
BILIBILI_MAX_TAGS = 10


@dataclass
class PreflightResult:
    ok: bool
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)


def preflight_bilibili_publish(
    *,
    video_path: Path,
    title: str,
    description: str = "",
    cover_path: Optional[Path] = None,
    tags: Optional[list[str]] = None,
    allow_high_risk: bool = False,
) -> PreflightResult:
    """Validate video assets, Bilibili character limits, and personal-account compliance before launching browser."""
    errors: list[str] = []
    warnings: list[str] = []

    if not video_path.is_file():
        errors.append(f"成片文件不存在: {video_path}")
    elif video_path.stat().st_size < 10_000:
        errors.append(f"成片文件异常过小 ({video_path.stat().st_size} bytes): {video_path}")

    if cover_path is not None:
        if not cover_path.is_file():
            errors.append(f"封面文件不存在: {cover_path}")
        elif cover_path.stat().st_size < 1_000:
            errors.append(f"封面文件异常过小: {cover_path}")

    clean_title = (title or "").strip()
    if not clean_title:
        errors.append("标题不能为空")
    elif len(clean_title) > BILIBILI_MAX_TITLE_CHARS:
        errors.append(f"B站标题超过 {BILIBILI_MAX_TITLE_CHARS} 字上限（当前 {len(clean_title)} 字）")

    if len(description or "") > BILIBILI_MAX_DESC_CHARS:
        errors.append(f"B站简介超过 {BILIBILI_MAX_DESC_CHARS} 字上限（当前 {len(description)} 字）")

    tag_list = [t.strip() for t in (tags or []) if t.strip()]
    if len(tag_list) > BILIBILI_MAX_TAGS:
        errors.append(f"B站标签最多 {BILIBILI_MAX_TAGS} 个（当前 {len(tag_list)} 个）")

    comp_warns = detect_platform_compliance_warnings(clean_title, description or "")
    for w in comp_warns:
        if "B站高危" in w and not allow_high_risk:
            errors.append(f"合规前置拦截：{w}（如需强行继续请显式传 --allow-high-risk）")
        else:
            warnings.append(w)

    return PreflightResult(ok=len(errors) == 0, errors=errors, warnings=warnings)


class PublishGuard:
    """File-backed idempotency lock preventing accidental duplicate uploads of the same episode."""

    def __init__(self, state_path: Path) -> None:
        self.state_path = Path(state_path)
        self.state_path.parent.mkdir(parents=True, exist_ok=True)

    def _load(self) -> dict[str, Any]:
        if not self.state_path.is_file():
            return {"records": {}}
        try:
            data = json.loads(self.state_path.read_text(encoding="utf-8"))
            if isinstance(data, dict) and isinstance(data.get("records"), dict):
                return data
        except Exception:
            pass
        return {"records": {}}

    def _save(self, data: dict[str, Any]) -> None:
        self.state_path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")

    @staticmethod
    def _key(episode_id: str, platform: str) -> str:
        return f"{episode_id.strip()}::{platform.strip().lower()}"

    def is_published(self, episode_id: str, platform: str = "bilibili") -> bool:
        rec = self._load()["records"].get(self._key(episode_id, platform))
        return bool(isinstance(rec, dict) and rec.get("status") in {"done", "published"})

    def assert_can_publish(self, episode_id: str, platform: str = "bilibili", *, force: bool = False) -> None:
        if not force and self.is_published(episode_id, platform):
            raise RuntimeError(
                f"防重发拦截：作品 {episode_id} 已在 {platform} 标记为已发布（如需覆盖重投请显式传 --force）。"
            )

    def mark(
        self,
        episode_id: str,
        platform: str = "bilibili",
        *,
        status: str,
        mode: str = "draft",
        title: str = "",
        note: str = "",
    ) -> dict[str, Any]:
        data = self._load()
        entry = {
            "episode_id": episode_id,
            "platform": platform,
            "status": status,
            "mode": mode,
            "title": title,
            "note": note,
            "updated_at": datetime.now(timezone.utc).isoformat(),
        }
        data["records"][self._key(episode_id, platform)] = entry
        self._save(data)
        return entry
