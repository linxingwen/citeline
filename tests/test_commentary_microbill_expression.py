"""Tests for MicroBillLedger Remotion composition registration, theme/safe-zone compliance, and spec_builder sync."""

from __future__ import annotations

from pathlib import Path

from citeline.commentary.spec_builder import sync_motion_props_with_vo

REPO_ROOT = Path(__file__).resolve().parents[1]
MICROBILL_TSX = REPO_ROOT / "motion_studio" / "src" / "compositions" / "MicroBillLedger.tsx"
ROOT_TSX = REPO_ROOT / "motion_studio" / "src" / "Root.tsx"
VISUAL_DIR_MD = REPO_ROOT / "docs" / "commentary_visual_direction.md"
MOTION_SPEC_MD = REPO_ROOT / "docs" / "commentary_motion_spec.md"


def test_microbill_composition_exists_and_follows_theme_and_safe_zones() -> None:
    assert MICROBILL_TSX.is_file(), f"Missing {MICROBILL_TSX}"
    src = MICROBILL_TSX.read_text(encoding="utf-8")

    # Midnight Indigo desk + 48px grid + cold-white editorial sheet
    assert "#16182C" in src
    assert "#1E213B" in src
    assert "48px 48px" in src
    assert "#F6F7F9" in src

    # Strict bottom 168px subtitle safe zone & top-right watermark clearance
    assert "168px" in src
    assert "paddingRight: 220" in src

    # No radial spotlight / neon glow
    assert "radial-gradient" not in src
    assert "textShadow" not in src

    # Declarative items, running total, delta highlight, source footer, fps-driven timing
    for token in (
        "export interface MicroBillItem",
        "useVideoConfig",
        "enterSec",
        "runningTotal",
        "deltaLabel",
        "sourceNote",
        "tabular-nums",
    ):
        assert token in src, f"Missing expected token '{token}' in MicroBillLedger.tsx"


def test_root_registers_microbill_ledger() -> None:
    root_src = ROOT_TSX.read_text(encoding="utf-8")
    assert 'import { MicroBillLedger } from "./compositions/MicroBillLedger";' in root_src
    assert 'id="MicroBillLedger"' in root_src
    assert "calculateMetadata={makeDynamicMeta(" in root_src


def test_spec_builder_syncs_microbill_items_in_seconds_for_30_and_60_fps() -> None:
    vo_manifest = {
        "sentences": [
            {
                "tts_group": "S001",
                "a": 10.0,
                "b": 14.0,
                "text": "先看基础固定支出三千二百元。",
                "words": [
                    {"word": "基础固定支出", "start": 10.6},
                ],
            },
            {
                "tts_group": "S002",
                "a": 14.0,
                "b": 18.0,
                "text": "再看隐性附加成本一千四百五十元。",
                "words": [
                    {"word": "隐性附加成本", "start": 15.2},
                ],
            },
            {
                "tts_group": "S003",
                "a": 18.0,
                "b": 22.0,
                "text": "最后是弹性浮动开销六百八十元。",
                "words": [
                    {"word": "弹性浮动开销", "start": 19.5},
                ],
            },
        ]
    }
    card_entry = {
        "id": "bill_01",
        "type": "motion_clip",
        "remotion_composition": "MicroBillLedger",
        "props": {
            "heading": "单户月度隐性账单",
            "totalLabel": "累计总额",
            "deltaLabel": "超出预算",
            "deltaValue": 830,
            "sourceNote": "来源：引线观察测算",
            "items": [
                {"name": "基础固定支出", "amount": 3200, "unit": "元/月", "trigger": "基础固定支出"},
                {"name": "隐性附加成本", "amount": 1450, "unit": "元/月", "highlight": True, "trigger_keyword": "隐性附加成本"},
                {"name": "弹性浮动开销", "amount": 680, "unit": "元/月", "trigger": "弹性浮动开销"},
            ],
        },
    }

    synced_30 = sync_motion_props_with_vo(card_entry, vo_manifest, 1, 3, fps=30)
    assert synced_30["fps"] == 30
    assert synced_30["durationInFrames"] == 360
    assert synced_30["heading"] == "单户月度隐性账单"
    assert synced_30["deltaValue"] == 830
    assert synced_30["sourceNote"] == "来源：引线观察测算"

    enters_30 = [it["enterSec"] for it in synced_30["items"]]
    assert enters_30 == [0.6, 5.2, 9.5]
    assert synced_30["items"][0]["blurSec"] is not None
    assert synced_30["items"][1]["blurSec"] is not None
    assert synced_30["items"][2]["blurSec"] is None

    synced_60 = sync_motion_props_with_vo(card_entry, vo_manifest, 1, 3, fps=60)
    assert synced_60["fps"] == 60
    assert synced_60["durationInFrames"] == 720
    assert [it["enterSec"] for it in synced_60["items"]] == [0.6, 5.2, 9.5]


def test_docs_register_new_capabilities_and_deferred_list() -> None:
    vd = VISUAL_DIR_MD.read_text(encoding="utf-8")
    ms = MOTION_SPEC_MD.read_text(encoding="utf-8")
    for doc_name, text in (("commentary_visual_direction.md", vd), ("commentary_motion_spec.md", ms)):
        assert "MicroBillLedger" in text, f"Missing MicroBillLedger in {doc_name}"
        assert "0.72" in text, f"Missing 0.72 non-speaker dim in {doc_name}"
        assert "留待首期真片实战后按需迭代的表现手法清单" in text, f"Missing deferred list in {doc_name}"
        for kw in ("地理与空间地图叙事", "焦点漫游", "微 SFX", "自然眨眼"):
            assert kw in text, f"Missing '{kw}' in {doc_name}"
