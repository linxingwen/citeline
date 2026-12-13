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
from citeline.collect.runner import CollectRunner, CollectStats
from citeline.collect.video_adapter import BiliNoteTranscriptAdapter

__all__ = [
    "BiliNoteTranscriptAdapter",
    "CollectRunner",
    "CollectStats",
    "CollectorAdapter",
    "DailyHotApiAdapter",
    "RssHubAdapter",
    "TranscriptAdapter",
    "TranscriptResult",
    "WeweRssAdapter",
    "normalize_bilinote_payload",
]
