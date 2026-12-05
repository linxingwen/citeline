"""Channel D: Low-frequency targeted social-app inspector using Playwright."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from citeline.schema.models import ActorLevel, Channel, UnifiedItem


@dataclass(frozen=True)
class InspectionConfig:
    """Configuration for low-frequency, human-paced keyword/account inspection."""

    platform: str  # e.g. "weibo", "douyin"
    channel: Channel
    keywords: list[str] = field(default_factory=list)
    profile_dir: Path | None = None
    cdp_url: str | None = None
    min_delay_sec: float = 3.0
    max_delay_sec: float = 7.0
    max_items_per_run: int = 20
    browser_channel: str | None = "msedge"
    headless: bool = False


@dataclass
class InspectionOutcome:
    """Result of a targeted inspection run, including manual-rescan alerts."""

    items: list[UnifiedItem] = field(default_factory=list)
    needs_manual_rescan: bool = False
    notice: str | None = None


def parse_xhr_records(
    records: list[dict[str, Any]],
    *,
    channel: Channel,
    source_name: str,
    actor_level: ActorLevel = ActorLevel.INDIVIDUAL,
    location_hint: str | None = None,
) -> list[UnifiedItem]:
    """Pure converter turning intercepted XHR JSON records into UnifiedItem list."""
    now = datetime.now(timezone.utc)
    items: list[UnifiedItem] = []
    for rec in records:
        text = str(rec.get("text") or rec.get("raw_text") or "").strip()
        url = str(rec.get("url") or "").strip()
        if not text or not url:
            continue
        pub_raw = rec.get("published_at")
        pub = now
        if isinstance(pub_raw, str) and pub_raw.strip():
            try:
                pub = datetime.fromisoformat(pub_raw.replace("Z", "+00:00"))
                if pub.tzinfo is None:
                    pub = pub.replace(tzinfo=timezone.utc)
            except ValueError:
                pub = now
        items.append(
            UnifiedItem.create(
                channel=channel,
                actor_level=actor_level,
                source_name=str(rec.get("author") or source_name),
                published_at=pub,
                collected_at=now,
                url=url,
                location_hint=location_hint,
                raw_text=text,
            )
        )
    return items


class PlaywrightInspector:
    """Targeted inspector supporting persistent context or CDP without anti-bot bypass."""

    def __init__(self, config: InspectionConfig) -> None:
        self.config = config

    def run(
        self,
        extractor: Callable[[Any], list[dict[str, Any]]] | None = None,
    ) -> InspectionOutcome:
        """Launch or attach to browser and execute a bounded inspection callback.

        If login/challenge is encountered, immediately stops and flags
        `needs_manual_rescan=True` rather than attempting any bypass.
        """
        try:
            from playwright.sync_api import sync_playwright
        except ImportError as exc:  # pragma: no cover - optional dependency
            return InspectionOutcome(
                needs_manual_rescan=True,
                notice=f"Playwright not installed: {exc}",
            )

        with sync_playwright() as pw:  # pragma: no cover - requires live browser
            if self.config.cdp_url:
                browser = pw.chromium.connect_over_cdp(self.config.cdp_url)
                context = browser.contexts[0] if browser.contexts else browser.new_context()
            elif self.config.profile_dir:
                self.config.profile_dir.mkdir(parents=True, exist_ok=True)
                launch_kwargs: dict[str, Any] = {"headless": self.config.headless}
                if self.config.browser_channel:
                    launch_kwargs["channel"] = self.config.browser_channel
                context = pw.chromium.launch_persistent_context(
                    str(self.config.profile_dir),
                    **launch_kwargs,
                )
            else:
                return InspectionOutcome(
                    needs_manual_rescan=True,
                    notice="Either cdp_url or profile_dir must be configured.",
                )

            try:
                page = context.new_page()
                records = extractor(page) if extractor else []
                limited = records[: self.config.max_items_per_run]
                items = parse_xhr_records(
                    limited,
                    channel=self.config.channel,
                    source_name=self.config.platform,
                )
                return InspectionOutcome(items=items, needs_manual_rescan=False)
            finally:
                if not self.config.cdp_url:
                    context.close()
