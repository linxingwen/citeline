"""Regression tests for Citeline 2.0 Phase D cleanup and module extraction."""

from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from citeline.config import CitelineConfig
from citeline.produce.text_norm import int_to_cn_spoken, normalize_for_audit
from citeline.studio.server import create_studio_app


def test_retired_modules_removed() -> None:
    for rel in (
        "src/citeline/produce/jianying_export.py",
        "src/citeline/produce/wechat_gzh.py",
        "src/citeline/ops/wechat_mp.py",
        "src/citeline/collect/video_adapter.py",
        "src/citeline/collect/ytdlp_adapter.py",
        "src/citeline/investigate/editorial_judge.py",
        "src/citeline/investigate/deep_inquiry.py",
    ):
        assert not Path(rel).exists(), f"Retired file still exists: {rel}"


def test_studio_retired_routes_return_404_and_status_stays_healthy(tmp_path: Path) -> None:
    app = create_studio_app(
        cfg=CitelineConfig(data_dir=tmp_path / "data"),
        repo_root=tmp_path,
    )
    client = TestClient(app)
    r_status = client.get("/api/status")
    assert r_status.status_code == 200
    assert r_status.json()["llm"]["ready"] is False

    for path in (
        "/api/episodes/ep1/export-jianying",
        "/api/episodes/ep1/synth-export",
        "/api/episodes/ep1/investigate",
    ):
        assert client.post(path, json={}).status_code == 404
    assert client.get("/api/episodes/ep1/polish-bundle").status_code == 404


def test_text_norm_helpers() -> None:
    assert int_to_cn_spoken(15) == "十五"
    assert int_to_cn_spoken(105) == "一百零五"
    assert "十二月二十六日" in normalize_for_audit("12月26日")
    assert "证监会" in normalize_for_audit("證監會")
