"""Regression tests for maint/full-foundation-upgrade (all 8 engineering upgrades)."""

from __future__ import annotations

import ast
import base64
import json
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, patch

import httpx
import pytest
from PIL import Image

from citeline.audio.tts_backend import resolve_tts_backend_config
from citeline.cli import main as cli_main, run_doctor
from citeline.commentary import audio as c_audio
from citeline.config import CitelineConfig
from citeline.ops.bilibili import (
    merge_analytics_snapshot,
    parse_archive_attribution_map,
    write_daily_analytics_brief,
)
from citeline.produce.evidence_shot import EvidenceCardAsset
from citeline.produce.publish_pack import (
    _build_title_options,
    _format_issue_prefix,
    _smart_truncate_body,
)
from citeline.produce.renderer import build_player_html, build_render_manifest
from citeline.produce.scriptwriter import ChapterSpec, ScriptLine, VideoScript


# ---------------------------------------------------------------------------
# 1. Publish title smart clause-boundary truncation & unified issue prefix
# ---------------------------------------------------------------------------


def test_publish_title_smart_truncation_and_unified_prefix() -> None:
    assert _format_issue_prefix("引线简报", topic_id="yinxian9") == "【引线简报第9期】"
    assert _format_issue_prefix("引线简报", base_title="引线简报 第12期") == "【引线简报第12期】"
    assert _format_issue_prefix("引线简报", base_title="引线简报 测试") == "【引线简报】"

    chapters = [
        {"label": "四部门会商完善资本市场稳市机制"},
        {"label": "央行点名债市非理性交易"},
        {"label": "中缅泰联合清剿妙瓦底电诈园区抓获478人"},
        {"label": "山西新绛化工厂爆炸排查消防隐患"},
    ]
    opts = _build_title_options(
        show_name="引线简报",
        base_title="引线简报 第9期",
        chapters=chapters,
        topic_id="yinxian9",
    )
    assert len(opts) == 3
    for opt in opts:
        assert opt["title"].startswith("【引线简报第9期】")
        assert len(opt["title"]) <= 48
        assert opt["chars"] == len(opt["title"])
        # Must not end with dangling separator
        assert not opt["title"].endswith(("；", "，", "：", "、"))

    # Clause-boundary smart truncation on a long single string
    long_body = "第一条核心新闻进展说明，第二条补充说明内容；第三条超长尾巴继续延伸不停歇"
    cut = _smart_truncate_body(long_body, 28)
    assert len(cut) <= 28
    assert cut == "第一条核心新闻进展说明，第二条补充说明内容"

    # Single unpunctuated long string falls back cleanly with ellipsis
    no_punct = "这是一个完全没有标点符号的超长连续标题文本用来测试回退省略号逻辑"
    cut2 = _smart_truncate_body(no_punct, 16)
    assert len(cut2) <= 16
    assert cut2.endswith("…")


# ---------------------------------------------------------------------------
# 2. Commentary align_backend YAML precedence & DEFAULT_PROFILE cleanup
# ---------------------------------------------------------------------------


def test_commentary_default_profile_and_speaker_parsing(tmp_path: Path) -> None:
    assert c_audio.DEFAULT_PROFILE["hosts"]["right"]["id"] == "shenqing"
    assert c_audio.DEFAULT_PROFILE["hosts"]["right"]["name"] == "沈清"
    assert c_audio.DEFAULT_PROFILE["audio"]["align_backend"] == "qwen3"

    # New all-female format works by default
    md_new = tmp_path / "new.md"
    md_new.write_text("**小夏**：开场提问。\n\n**沈清**：直给回答。\n", encoding="utf-8")
    items_new = c_audio.parse_dual_host_script(md_new)
    assert [it["speaker"] for it in items_new] == ["xiaoxia", "shenqing"]

    # Legacy archive format (**大维**) remains backward-compatible
    md_old = tmp_path / "old.md"
    md_old.write_text("**小夏**：开场提问。\n\n**大维**：历史回答。\n", encoding="utf-8")
    items_old = c_audio.parse_dual_host_script(md_old)
    assert [it["speaker"] for it in items_old] == ["xiaoxia", "dawei"]


def test_commentary_align_backend_respects_yaml_unless_overridden(tmp_path: Path) -> None:
    import numpy as np

    script_md = tmp_path / "script.md"
    script_md.write_text("**小夏**：你好，欢迎收看。\n\n**沈清**：我们直接看数据。\n", encoding="utf-8")
    prof_yaml = tmp_path / "prof.yaml"
    prof_yaml.write_text(
        "hosts:\n"
        "  left:\n    id: xiaoxia\n    name: 小夏\n    voice: v1\n"
        "  right:\n    id: shenqing\n    name: 沈清\n    voice: v2\n"
        "audio:\n"
        "  align_backend: qwen3\n",
        encoding="utf-8",
    )
    ext_wav = tmp_path / "human.wav"
    c_audio.write_wav_mono(ext_wav, 16000, np.zeros(32000, dtype=np.float32))

    seen_backends: list[str] = []

    def _fake_align(manifest: dict[str, Any], _wav: Path, *, backend: str = "auto", **_kw: Any):
        seen_backends.append(backend)
        return manifest, {"aligned": True, "backend": backend}

    with patch("citeline.produce.subtitle_align.align_manifest_subtitles", side_effect=_fake_align):
        c_audio.produce_commentary_audio(
            script_md,
            tmp_path / "out1",
            profile_path=prof_yaml,
            external_audio_path=ext_wav,
            skip_approval_check=True,
        )
        c_audio.produce_commentary_audio(
            script_md,
            tmp_path / "out2",
            profile_path=prof_yaml,
            align_backend="whisper",
            external_audio_path=ext_wav,
            skip_approval_check=True,
        )

    assert seen_backends == ["qwen3", "whisper"]


# ---------------------------------------------------------------------------
# 3. Path decoupling in src/citeline/audio/ & .env.example
# ---------------------------------------------------------------------------


def test_audio_package_has_no_hardcoded_local_paths_and_reads_env(monkeypatch: pytest.MonkeyPatch) -> None:
    audio_dir = Path("src/citeline/audio")
    for py_file in sorted(audio_dir.glob("*.py")):
        content = py_file.read_text(encoding="utf-8")
        assert "D:\\ai_models" not in content, f"Hardcoded local path found in {py_file}"
        assert "D:/ai_models" not in content, f"Hardcoded local path found in {py_file}"

    monkeypatch.delenv("CITELINE_GPU_PYTHON", raising=False)
    monkeypatch.delenv("CITELINE_MODEL_CACHE", raising=False)
    cfg_empty = resolve_tts_backend_config(engine="qwen3_tts")
    assert cfg_empty.python_exe == ""
    assert cfg_empty.cache_root == ""

    monkeypatch.setenv("CITELINE_GPU_PYTHON", "/opt/gpu/python")
    monkeypatch.setenv("CITELINE_MODEL_CACHE", "/opt/models/cache")
    cfg_env = resolve_tts_backend_config(engine="qwen3_tts")
    assert cfg_env.python_exe == "/opt/gpu/python"
    assert cfg_env.cache_root == "/opt/models/cache"

    env_example = Path(".env.example").read_text(encoding="utf-8")
    for key in ("CITELINE_GPU_PYTHON", "CITELINE_MODEL_CACHE", "CITELINE_QWEN_TTS_PKG"):
        assert key in env_example


# ---------------------------------------------------------------------------
# 4. pyproject.toml core runtime dependencies
# ---------------------------------------------------------------------------


def test_pyproject_declares_core_runtime_dependencies() -> None:
    import tomllib

    data = tomllib.loads(Path("pyproject.toml").read_text(encoding="utf-8"))
    deps = {d.split(">=")[0].split("==")[0].strip().lower() for d in data["project"]["dependencies"]}
    for required in ("pillow", "numpy", "matplotlib", "beautifulsoup4", "pydantic", "httpx", "pyyaml"):
        assert required in deps, f"Missing core dependency in pyproject.toml: {required}"


# ---------------------------------------------------------------------------
# 5. citeline doctor probes CITELINE_GPU_PYTHON, CUDA, qwen_tts/qwen_asr & weights
# ---------------------------------------------------------------------------


def test_doctor_probes_gpu_audio_stack(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def _refused(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused", request=request)

    cfg = CitelineConfig()
    client = httpx.Client(transport=httpx.MockTransport(_refused))

    # Case 1: unconfigured -> graceful ready=False
    monkeypatch.delenv("CITELINE_GPU_PYTHON", raising=False)
    monkeypatch.delenv("CITELINE_MODEL_CACHE", raising=False)
    monkeypatch.delenv("CITELINE_QWEN_TTS_PKG", raising=False)
    with patch("citeline.audio.qwen3_worker.resolve_local_hf_snapshot", return_value=None):
        rep = run_doctor(cfg, env_file=tmp_path / "missing.env", client=client)
    ga = rep["toolchain"]["gpu_audio"]
    assert ga["gpu_python_configured"] is False
    assert ga["ready"] is False
    assert set(ga["weights"]) == {"qwen3_tts_1_7b", "qwen3_asr_0_6b", "qwen3_forced_aligner_0_6b"}

    # Case 2: configured & mocked CUDA + packages + weights -> ready=True
    fake_py = tmp_path / "gpu_python.exe"
    fake_py.write_text("", encoding="utf-8")
    monkeypatch.setenv("CITELINE_GPU_PYTHON", str(fake_py))
    fake_proc = MagicMock(
        returncode=0,
        stdout=json.dumps({"cuda_available": True, "cuda_device": "Mock RTX", "qwen_tts": True, "qwen_asr": True}),
        stderr="",
    )
    with (
        patch("subprocess.run", return_value=fake_proc),
        patch("citeline.audio.qwen3_worker.resolve_local_hf_snapshot", return_value="/mock/snap"),
    ):
        rep2 = run_doctor(cfg, env_file=tmp_path / "missing.env", client=client)
    ga2 = rep2["toolchain"]["gpu_audio"]
    assert ga2["ready"] is True
    assert ga2["cuda_available"] is True
    assert ga2["qwen_tts"] is True
    assert ga2["qwen_asr"] is True
    assert rep2["toolchain"]["tts"]["weights_ready"] is True


# ---------------------------------------------------------------------------
# 6. manifest.json relative paths & on-demand Base64 inlining for player.html
# ---------------------------------------------------------------------------


def test_manifest_relative_paths_and_on_demand_html_inlining(tmp_path: Path) -> None:
    out_dir = tmp_path / "video"
    cards_dir = out_dir / "evidence_cards"
    cards_dir.mkdir(parents=True)
    png_path = cards_dir / "card_1.png"
    Image.new("RGB", (64, 32), color=(240, 235, 225)).save(png_path)

    script = VideoScript(
        topic_id="ep_slim",
        title="测试瘦身",
        chapters=[ChapterSpec(chapter_id="c1", label="测试章", title="测试章")],
        lines=[
            ScriptLine(
                line_id=1,
                chapter_id="c1",
                display_text="测试字幕",
                spoken_text="测试字幕",
                evidence_item_id="item_1",
                highlight_quote="测试引文",
            )
        ],
    )
    timeline = {"duration": 2.0, "sentences": [{"i": 0, "a": 0.0, "b": 2.0, "text": "测试字幕"}]}
    assets = {
        "card_1": EvidenceCardAsset(
            asset_key="card_1",
            item_id="item_1",
            quote="测试引文",
            source_name="测试源",
            source_url="https://example.com/1",
            depth_level="L1",
            image_path=str(png_path),
            capture_mode="rendered_card",
        )
    }

    slim_manifest = build_render_manifest(
        script,
        timeline,
        assets,
        embed_base64=False,
        base_dir=out_dir,
    )
    assert slim_manifest["images"]["card_1"] == "evidence_cards/card_1.png"
    assert not slim_manifest["images"]["card_1"].startswith("data:image/")

    html_out = build_player_html(slim_manifest, base_dir=out_dir, inline_images=True)
    expected_b64 = base64.b64encode(png_path.read_bytes()).decode("ascii")
    assert f"data:image/png;base64,{expected_b64}" in html_out
    # Original manifest remains lightweight (unmutated)
    assert slim_manifest["images"]["card_1"] == "evidence_cards/card_1.png"


# ---------------------------------------------------------------------------
# 7. CLI cleanup & README v2.4 alignment
# ---------------------------------------------------------------------------


def test_cli_cmd_modules_have_no_unused_top_level_imports_and_readme_v24() -> None:
    cli_dir = Path("src/citeline/cli")
    for py_file in sorted(cli_dir.glob("*_cmd.py")):
        tree = ast.parse(py_file.read_text(encoding="utf-8"))
        used = {n.id for n in ast.walk(tree) if isinstance(n, ast.Name)}
        unused: list[str] = []
        for node in tree.body:
            if isinstance(node, (ast.Import, ast.ImportFrom)):
                if isinstance(node, ast.ImportFrom) and node.module == "__future__":
                    continue
                for alias in node.names:
                    name = alias.asname or alias.name.split(".")[0]
                    if name not in used:
                        unused.append(name)
        assert not unused, f"Unused top-level imports in {py_file.name}: {unused}"

    # Deprecated --import-proposals removed from shortlist CLI
    with pytest.raises(SystemExit):
        cli_main(["shortlist", "--import-proposals", "foo.json"])

    readme = Path("README.md").read_text(encoding="utf-8")
    for token in ("editorial_html", "Qwen3-TTS", "Qwen3-ASR", "ChannelMemoryStore"):
        assert token in readme
    assert "export-jianying" not in readme
    assert "pyJianYingDraft" not in readme


# ---------------------------------------------------------------------------
# 8. Bilibili attribution metrics parsing & brief rendering
# ---------------------------------------------------------------------------


def test_bilibili_attribution_parser_and_brief_rendering(tmp_path: Path) -> None:
    payload = {
        "code": 0,
        "data": {
            "list": [
                {
                    "bvid": "BV1TEST0001",
                    "duration": 360,
                    "stat": {
                        "not_ready_field": [],
                        "tm_rate": 483,
                        "full_play_ratio": 3137,
                        "avg_play_time": 124.5,
                        "crash_rate": 1530,
                        "interact_rate": 204,
                        "play_trans_fan_rate": 12,
                    },
                },
                {
                    "bvid": "BV1TEST0002",
                    "duration": 300,
                    "stat": {
                        "not_ready_field": ["tm_rate"],
                        "tm_rate": 500,
                        "full_play_ratio": 4200,
                        "avg_play_time": 0,
                    },
                },
            ]
        },
    }
    attr_map = parse_archive_attribution_map(payload)
    assert attr_map["BV1TEST0001"]["ctr"] == 0.0483
    assert attr_map["BV1TEST0001"]["retention"] == 0.3137
    assert attr_map["BV1TEST0001"]["avg_watch_sec"] == 124.5
    assert attr_map["BV1TEST0001"]["crash_rate"] == 0.153
    # Respects not_ready_field and never fabricates avg_watch_sec when 0
    assert attr_map["BV1TEST0002"]["ctr"] is None
    assert attr_map["BV1TEST0002"]["retention"] == 0.42
    assert attr_map["BV1TEST0002"]["avg_watch_sec"] is None

    hist = tmp_path / "analytics_history.json"
    merge_analytics_snapshot(
        hist,
        {
            "status": "ok",
            "account": {"uname": "测试号", "mid": 1},
            "archives": [
                {
                    "bvid": "BV1TEST0001",
                    "title": "测试稿件一",
                    "view": 1000,
                    "ctr": 0.0483,
                    "retention": 0.3137,
                    "avg_watch_sec": 124.5,
                    "like": 50,
                    "coin": 10,
                    "favorite": 20,
                    "danmaku": 5,
                    "reply": 8,
                },
                {
                    "bvid": "BV1TEST0002",
                    "title": "测试稿件二",
                    "view": 50,
                    "ctr": None,
                    "retention": 0.42,
                    "avg_watch_sec": None,
                },
            ],
        },
        date_key="2026-12-28",
    )
    brief = write_daily_analytics_brief(hist, tmp_path / "daily_brief.md")
    md = brief.read_text(encoding="utf-8")
    assert "| 标题 | 播放 | CTR | 完播率 | 均播时长 |" in md
    assert "4.83%" in md
    assert "31.37%" in md
    assert "124s" in md or "125s" in md
    assert "42.00%" in md


def test_publish_title_no_double_prefix_or_duplicate_issue_number() -> None:
    """Regression: already-prefixed base_title or show_name with 第N期 must not double-prefix."""
    from citeline.produce.publish_pack import _build_title_options, _format_issue_prefix

    assert _format_issue_prefix("引线简报第9期", base_title="", topic_id="yinxian9") == "【引线简报第9期】"
    assert _format_issue_prefix("引线简报第9期", base_title="", topic_id="") == "【引线简报第9期】"

    opts_empty = _build_title_options(
        show_name="引线简报",
        base_title="【引线简报第9期】美联储暂停降息",
        chapters=[],
        topic_id="yinxian9",
    )
    for opt in opts_empty:
        assert opt["title"].startswith("【引线简报第9期】")
        assert opt["title"].count("【引线简报第9期】") == 1

    opts_comm = _build_title_options(
        show_name="引线观察",
        base_title="【引线观察第1期】消费税后移改革",
        chapters=[],
        is_commentary=True,
        topic_id="ep01_consumption_tax",
    )
    for opt in opts_comm:
        assert opt["title"].startswith("【引线观察第1期】")
        assert opt["title"].count("【引线观察第1期】") == 1


def test_manifest_image_ref_relative_path_without_base_dir_and_spaces(tmp_path: Path, monkeypatch) -> None:
    """Regression: relative path with base_dir=None must resolve to file:// URI without ValueError."""
    from citeline.produce.renderer import _format_manifest_image_ref, _inline_manifest_images

    card_dir = tmp_path / "evidence cards"
    card_dir.mkdir()
    img = card_dir / "card 01.png"
    img.write_bytes(b"\x89PNG\r\n\x1a\n" + b"\x00" * 32)

    monkeypatch.chdir(tmp_path)
    rel_path = Path("evidence cards") / "card 01.png"
    ref = _format_manifest_image_ref(rel_path, embed_base64=False, base_dir=None)
    assert ref.startswith("file://")

    inlined = _inline_manifest_images({"images": {"c1": ref}}, base_dir=None)
    assert inlined["images"]["c1"].startswith("data:image/png;base64,")
