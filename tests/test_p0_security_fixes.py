"""Regression tests for P0/P1 security & resource-bound fixes."""

from __future__ import annotations

import socket
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import MagicMock, patch

import httpx
import pytest
from fastapi.testclient import TestClient

from citeline.commentary.evidence import (
    build_webpage_context_highlight_js,
    capture_official_redline_card,
)
from citeline.config import CitelineConfig
from citeline.schema.models import ActorLevel, Channel, UnifiedItem
from citeline.shared.url_safety import (
    UnsafeURLError,
    get_with_safe_redirects,
    validate_public_http_url,
    validate_redirect_target,
)
from citeline.storage.snapshots import SnapshotStore
from citeline.studio.server import (
    _PRODUCE_ALLOWED_BOOL_ARGS,
    _PRODUCE_ALLOWED_VALUE_ARGS,
    _SHORTLIST_ALLOWED_BOOL_ARGS,
    _SHORTLIST_ALLOWED_VALUE_ARGS,
    _parse_extra_args,
    create_studio_app,
)


def _make_studio_client(tmp_path: Path) -> tuple[TestClient, str]:
    data_root = tmp_path / "data"
    cfg = CitelineConfig.from_env()
    app = create_studio_app(cfg, repo_root=tmp_path, data_root=data_root)
    client = TestClient(app)
    resp = client.post(
        "/api/episodes",
        json={"episode_id": "sec_ep01", "title": "安全回归测试", "track": "reference"},
    )
    assert resp.status_code == 200, resp.text
    return client, "sec_ep01"


# --- P0 #4: Studio CLI extra_args allowlist ---


def test_parse_extra_args_allowlist_blocks_dangerous_flags() -> None:
    for bad in (
        "--tts-python C:/evil.exe",
        "--tts-script=evil.py",
        "--out-dir /tmp/pwn",
        "--python /usr/bin/python3",
        "--config evil.yaml",
        "--data-dir /etc",
        "positional_injection",
    ):
        with pytest.raises(ValueError):
            _parse_extra_args(
                bad,
                allowed_value_flags=_PRODUCE_ALLOWED_VALUE_ARGS,
                allowed_bool_flags=_PRODUCE_ALLOWED_BOOL_ARGS,
            )

    assert _parse_extra_args(
        "--fps 30 --skip-tts --prefer-snapshot",
        allowed_value_flags=_PRODUCE_ALLOWED_VALUE_ARGS,
        allowed_bool_flags=_PRODUCE_ALLOWED_BOOL_ARGS,
    ) == ["--fps", "30", "--skip-tts", "--prefer-snapshot"]

    assert _parse_extra_args(
        "--pack-size=6 --max-age-days 3",
        allowed_value_flags=_SHORTLIST_ALLOWED_VALUE_ARGS,
        allowed_bool_flags=_SHORTLIST_ALLOWED_BOOL_ARGS,
    ) == ["--pack-size=6", "--max-age-days", "3"]


def test_studio_endpoints_reject_dangerous_extra_args(tmp_path: Path) -> None:
    client, ep_id = _make_studio_client(tmp_path)

    # shortlist rejects --config / --out-dir / --tts-python
    r_short = client.post(
        f"/api/episodes/{ep_id}/shortlist",
        json={"extra_args": "--config evil.yaml"},
    )
    assert r_short.status_code == 400

    # produce requires a brief first; create a dummy brief file
    brief_path = tmp_path / "data" / "studio_episodes" / ep_id / "briefs" / "t01_brief.json"
    brief_path.parent.mkdir(parents=True, exist_ok=True)
    brief_path.write_text('{"topic_id":"t01","title":"demo","claims":[]}', encoding="utf-8")

    for payload in (
        "--tts-python C:/evil.exe",
        "--tts-script evil.py",
        "--out-dir /tmp/escape",
        "--python evil",
        "--config evil.yaml",
    ):
        r_prod = client.post(
            f"/api/episodes/{ep_id}/produce",
            json={"stage": "script", "extra_args": payload},
        )
        assert r_prod.status_code == 400, f"expected 400 for {payload!r}, got {r_prod.status_code}"


# --- P0 #5: SSRF & redirect validation ---


@pytest.mark.parametrize(
    "bad_url",
    [
        "file:///etc/passwd",
        "javascript:alert(1)",
        "ftp://example.com/a",
        "http://localhost/admin",
        "http://sub.localhost/admin",
        "http://127.0.0.1:8080/internal",
        "http://10.0.0.1/secret",
        "http://172.16.0.5/secret",
        "http://192.168.1.1/router",
        "http://169.254.169.254/latest/meta-data/",
        "http://0.0.0.0/",
        "http://[::1]/",
        "http://[fc00::1]/",
        "http://[fe80::1]/",
        "http://[::ffff:127.0.0.1]/",
        "http://metadata.google.internal/computeMetadata/v1/",
    ],
)
def test_validate_public_http_url_blocks_private_and_non_http(bad_url: str) -> None:
    with pytest.raises(UnsafeURLError):
        validate_public_http_url(bad_url)


def test_validate_public_http_url_checks_dns_results_and_allows_offline_mock() -> None:
    fake_private = [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("10.0.0.8", 0))]
    with patch("citeline.shared.url_safety.socket.getaddrinfo", return_value=fake_private):
        with pytest.raises(UnsafeURLError):
            validate_public_http_url("https://rebind.example.com/page")

    fake_public = [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 0))]
    with patch("citeline.shared.url_safety.socket.getaddrinfo", return_value=fake_public):
        assert validate_public_http_url("https://example.com/news") == "https://example.com/news"

    with patch("citeline.shared.url_safety.socket.getaddrinfo", side_effect=socket.gaierror("offline")):
        assert validate_public_http_url("https://example.com/offline") == "https://example.com/offline"


def test_redirect_ssrf_is_blocked() -> None:
    with pytest.raises(UnsafeURLError):
        validate_redirect_target("https://example.com/a", "http://169.254.169.254/latest/meta-data/")

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "example.com":
            return httpx.Response(302, headers={"Location": "http://127.0.0.1:9999/secret"})
        return httpx.Response(200, text="should not be reached")

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        with pytest.raises(UnsafeURLError):
            get_with_safe_redirects(client, "https://example.com/start")


def test_studio_reach_ingest_blocks_ssrf(tmp_path: Path) -> None:
    client, ep_id = _make_studio_client(tmp_path)
    for url in ("http://127.0.0.1:8000/", "http://169.254.169.254/latest/meta-data/", "file:///etc/passwd"):
        r = client.post(f"/api/episodes/{ep_id}/reach-ingest", json={"url": url})
        assert r.status_code == 400, f"expected 400 for {url!r}, got {r.status_code}"


def test_snapshot_store_skips_private_urls(tmp_path: Path) -> None:
    store = SnapshotStore(tmp_path)
    now = datetime(2026, 12, 30, 8, 0, tzinfo=timezone.utc)
    item = UnifiedItem.create(
        channel=Channel.NEWS_APP,
        actor_level=ActorLevel.COMMERCIAL_MEDIA,
        source_name="evil",
        published_at=now,
        collected_at=now,
        url="http://169.254.169.254/latest/meta-data/",
        raw_text="metadata probe",
    )
    assert store.save_snapshot_for_item(item, use_playwright=False) is None
    stats = store.capture_batch([item], use_playwright=False)
    assert stats["saved"] == 0
    assert stats["skipped"] == 1


# --- P0 #6: DOM innerHTML XSS & P1 Playwright browser/context cleanup ---


def test_highlight_js_uses_safe_text_node_instead_of_innerhtml() -> None:
    js = build_webpage_context_highlight_js()
    assert "innerHTML" not in js
    assert "createTreeWalker" in js
    assert "textContent" in js


def test_capture_webpage_evidence_card_closes_context_and_browser_on_error(tmp_path: Path) -> None:
    mock_page = MagicMock()
    mock_page.goto.side_effect = RuntimeError("network timeout")
    mock_context = MagicMock()
    mock_context.new_page.return_value = mock_page
    mock_browser = MagicMock()
    mock_browser.new_context.return_value = mock_context
    mock_pw = MagicMock()
    mock_pw.chromium.launch.return_value = mock_browser

    mock_cm = MagicMock()
    mock_cm.__enter__.return_value = mock_pw
    mock_cm.__exit__.return_value = False

    with patch("playwright.sync_api.sync_playwright", return_value=mock_cm):
        ok = capture_official_redline_card(
            "https://example.com/article",
            ["quote"],
            "source",
            tmp_path / "card.png",
        )
    assert ok is False
    mock_context.close.assert_called_once()
    mock_browser.close.assert_called_once()


# --- P2: Non-Windows open-folder feedback ---


def test_open_folder_non_windows_returns_opened_false(tmp_path: Path) -> None:
    client, ep_id = _make_studio_client(tmp_path)
    with patch("citeline.studio.server.os.name", "posix"):
        resp = client.post(f"/api/episodes/{ep_id}/open-folder")
    assert resp.status_code == 200
    data = resp.json()
    assert data["opened"] is False
    assert data.get("message")
