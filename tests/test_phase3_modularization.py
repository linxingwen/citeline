"""Offline regression tests for Phase 3 modularization (cli/ subpackage, tts_pipeline, studio selection contract)."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import citeline.cli as cli_pkg
from citeline.produce import scriptwriter as sw_mod
from citeline.produce import tts_pipeline
from citeline.studio.selection_contract import (
    SELECTION_CONTRACT_VERSION,
    read_selection_contract,
    write_selection_contract,
)


def test_cli_subpackage_exports_and_help_exit_zero() -> None:
    """Verify `citeline.cli` is a modular subpackage with 100% compatible entrypoints & --help."""
    cli_init = Path(cli_pkg.__file__ or "")
    assert cli_init.name == "__init__.py"
    for mod_name in ("common.py", "collect_cmd.py", "produce_cmd.py", "commentary_cmd.py", "memory_cmd.py", "ops_cmd.py", "studio_cmd.py"):
        assert (cli_init.parent / mod_name).is_file(), f"missing cli submodule {mod_name}"

    for sym in ("main", "run_doctor", "run_episode_command", "run_investigate_command", "run_pipeline_command", "_build_adapters"):
        assert callable(getattr(cli_pkg, sym, None)), f"missing exported symbol {sym}"

    for argv in (["--help"], ["produce", "--help"], ["commentary", "--help"], ["memory", "--help"], ["studio", "--help"]):
        res = subprocess.run(
            [sys.executable, "-m", "citeline", *argv],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=20,
        )
        assert res.returncode == 0, f"citeline {' '.join(argv)} failed: {res.stderr}"


def test_tts_pipeline_extracted_and_reexported_compatibly() -> None:
    """Verify TTS synthesis/cache/WPM functions live in `tts_pipeline.py` and stay re-exported by `scriptwriter.py`."""
    assert sw_mod.synthesize_voiceover is tts_pipeline.synthesize_voiceover
    assert sw_mod.audit_audio_wpm is tts_pipeline.audit_audio_wpm
    assert sw_mod._parse_vo_lines is tts_pipeline._parse_vo_lines
    assert sw_mod._tts_utterance_key is tts_pipeline._tts_utterance_key
    assert sw_mod._read_pcm_wav is tts_pipeline._read_pcm_wav
    assert sw_mod._write_pcm_wav is tts_pipeline._write_pcm_wav


def test_studio_selection_contract_roundtrip_and_legacy_read(tmp_path: Path) -> None:
    """Verify Studio selection export JSON contract write/read and backward compatibility with legacy files."""
    ep_dir = tmp_path / "yinxian9"
    out_path, contract = write_selection_contract(
        ep_dir,
        episode_id="yinxian9",
        title="引线简报 第9期",
        track="reference",
        archive_dir=str(tmp_path / "archive"),
        raw_items=[
            {
                "title": "世行上调中国今年经济增速至4.5%",
                "keyword": "世行增速",
                "urls": ["https://example.com/wb", ""],
                "sources": ["新华社", "世界银行"],
                "summary": "上调至4.5%",
            },
            {"title": "   "},  # empty title must be skipped
        ],
        note="总编确认",
    )
    assert out_path.is_file()
    assert contract.schema_version == SELECTION_CONTRACT_VERSION
    assert contract.episode_id == "yinxian9"
    assert contract.track == "reference"
    assert contract.exported_at and contract.confirmed_at == contract.exported_at
    assert contract.count == 1
    assert len(contract.selected_items) == 1
    assert contract.selected_items[0].order == 1
    assert contract.selected_items[0].urls == ["https://example.com/wb"]
    assert contract.topics[0]["title"] == "世行上调中国今年经济增速至4.5%"

    loaded = read_selection_contract(ep_dir)
    assert loaded is not None
    assert loaded.episode_id == "yinxian9"
    assert loaded.selected_items[0].keyword == "世行增速"
    assert loaded.handoff_command == "yinxian9 选好了，共 1 条"

    # Legacy file (only `topics`, no `selected_items` or `exported_at`) must still load cleanly
    legacy_dir = tmp_path / "yinxian_legacy"
    legacy_dir.mkdir(parents=True)
    (legacy_dir / "selected_topics.json").write_text(
        json.dumps(
            {
                "episode_id": "yinxian_legacy",
                "confirmed_at": "2026-12-20T00:00:00Z",
                "topics": [{"title": "旧格式选题", "urls": ["https://example.com/old"]}],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    legacy_loaded = read_selection_contract(legacy_dir)
    assert legacy_loaded is not None
    assert legacy_loaded.count == 1
    assert legacy_loaded.exported_at == "2026-12-20T00:00:00Z"
    assert legacy_loaded.selected_items[0].title == "旧格式选题"
