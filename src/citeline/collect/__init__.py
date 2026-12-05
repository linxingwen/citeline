"""Collection layer exports."""

from citeline.collect.adapters import (
    CollectorAdapter,
    TranscriptAdapter,
    TranscriptResult,
    normalize_bilinote_payload,
)
from citeline.collect.http_adapters import (
    DailyHotApiAdapter,
    RssHubAdapter,
    WeweRssAdapter,
)
from citeline.collect.playwright_inspector import (
    InspectionConfig,
    InspectionOutcome,
    PlaywrightInspector,
    parse_xhr_records,
)
from citeline.collect.runner import CollectRunner, CollectStats
from citeline.collect.video_adapter import BiliNoteTranscriptAdapter

__all__ = [
    "BiliNoteTranscriptAdapter",
    "CollectRunner",
    "CollectStats",
    "CollectorAdapter",
    "DailyHotApiAdapter",
    "InspectionConfig",
    "InspectionOutcome",
    "PlaywrightInspector",
    "RssHubAdapter",
    "TranscriptAdapter",
    "TranscriptResult",
    "WeweRssAdapter",
    "normalize_bilinote_payload",
    "parse_xhr_records",
]
