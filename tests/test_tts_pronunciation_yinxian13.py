"""Regression tests for yinxian13 TTS pronunciation dictionary additions."""

from __future__ import annotations

from pathlib import Path

import yaml

from citeline.shared.audio_utils import (
    compile_tts_spoken_text,
    load_tts_pinyin_overrides,
    load_tts_pronunciation_map,
    load_tts_watchwords,
)

PRON_YAML = Path(__file__).resolve().parents[1] / "config" / "tts_pronunciation.yaml"


def test_pronunciation_yaml_loads_cleanly() -> None:
    data = yaml.safe_load(PRON_YAML.read_text(encoding="utf-8"))
    assert isinstance(data, dict)
    assert isinstance(data.get("replacements"), dict)
    assert isinstance(data.get("pinyin_overrides"), dict)
    assert isinstance(data.get("watchwords"), list)


def test_yinxian13_context_specific_replacements() -> None:
    pron_map = load_tts_pronunciation_map(PRON_YAML)
    assert pron_map["应俄方要求"] == "映俄方要求"
    assert pron_map["应美方要求"] == "映美方要求"
    assert pron_map["应中方要求"] == "映中方要求"
    assert pron_map["应对方要求"] == "映对方要求"
    assert pron_map["和平地解决"] == "和平的解决"

    for engine in ("omnivoice", "qwen3_tts"):
        assert (
            compile_tts_spoken_text(
                "应俄方要求举行会谈",
                engine=engine,
                pronunciation_dict_path=PRON_YAML,
            )
            == "映俄方要求举行会谈"
        )
        assert (
            compile_tts_spoken_text(
                "双方主张和平地解决争端",
                engine=engine,
                pronunciation_dict_path=PRON_YAML,
            )
            == "双方主张和平的解决争端"
        )
        # Unrelated words must remain untouched
        assert (
            compile_tts_spoken_text(
                "应该保护这片土地",
                engine=engine,
                pronunciation_dict_path=PRON_YAML,
            )
            == "应该保护这片土地"
        )


def test_yinxian13_pinyin_overrides() -> None:
    overrides = load_tts_pinyin_overrides(PRON_YAML)
    for phrase in ("应俄方要求", "应美方要求", "应中方要求", "应对方要求"):
        assert overrides[phrase] == {"target": "应", "pinyin": "YING4"}
    assert overrides["和平地解决"] == {"target": "地", "pinyin": "DE5"}

    compiled = compile_tts_spoken_text(
        "应俄方要求举行会谈，双方主张和平地解决争端，应该保护这片土地。",
        engine="indextts25",
        pronunciation_dict_path=PRON_YAML,
    )
    assert "<应|YING4>俄方要求" in compiled
    assert "和平<地|DE5>解决" in compiled
    assert "应该保护这片土地" in compiled


def test_yinxian13_watchwords_audit_only() -> None:
    raw = yaml.safe_load(PRON_YAML.read_text(encoding="utf-8"))
    raw_replacements = raw["replacements"]
    raw_watchwords = raw["watchwords"]
    merged_watchwords = load_tts_watchwords(PRON_YAML)

    for term in ("应俄方要求", "应美方要求", "划出", "象拔蚌"):
        assert term in raw_watchwords
        assert term in merged_watchwords

    for audit_only in ("划出", "象拔蚌"):
        assert audit_only not in raw_replacements
