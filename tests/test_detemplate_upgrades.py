"""Unit tests for de-templating, avatar x_offset_ratio, atempo speed, webpage_evidence, and sync gates."""

from __future__ import annotations

import subprocess
from pathlib import Path

from PIL import Image

from citeline.audio.qwen3_tts_cli import build_effective_af
from citeline.audio.tts_backend import build_tts_cli_command, resolve_tts_backend_config
from citeline.commentary.renderer import _build_round_avatar_sprite, DEFAULT_PALETTE
from citeline.commentary.spec_builder import render_html_svg_to_png
from citeline.commentary.visual_gate import audit_storyboard_rhythm, audit_storyboard_transitions


def test_qwen3_speed_atempo_and_cli_arg(tmp_path: Path) -> None:
    assert build_effective_af("highpass=f=80", speed=1.0, use_studio_eq=True) == "highpass=f=80"
    assert build_effective_af("highpass=f=80", speed=1.08, use_studio_eq=True) == "atempo=1.080,highpass=f=80"
    assert build_effective_af("highpass=f=80", speed=1.12, use_studio_eq=False) == "atempo=1.120"

    cfg = resolve_tts_backend_config(
        engine="qwen3_tts",
        tts_python="python",
        tts_ref_wav=str(tmp_path / "ref.wav"),
        tts_ref_text="你好",
        speed=1.08,
    )
    argv = build_tts_cli_command(
        cfg,
        text_file=tmp_path / "in.txt",
        out_wav=tmp_path / "out.wav",
        out_tl=tmp_path / "tl.json",
    )
    assert "--speed" in argv
    assert "1.080" in argv

    # Ensure indextts25 does NOT receive unsupported --speed flag
    cfg_idx = resolve_tts_backend_config(
        engine="indextts25",
        tts_python="python",
        tts_ref_wav=str(tmp_path / "ref.wav"),
        speed=1.08,
    )
    argv_idx = build_tts_cli_command(
        cfg_idx,
        text_file=tmp_path / "in.txt",
        out_wav=tmp_path / "out.wav",
        out_tl=tmp_path / "tl.json",
    )
    assert "--speed" not in argv_idx


def test_avatar_x_offset_ratio_shifts_horizontally(tmp_path: Path) -> None:
    av = tmp_path / "av.png"
    im = Image.new("RGBA", (200, 200), (0, 0, 0, 0))
    for y in range(40, 160):
        for x in range(70, 130):
            im.putpixel((x, y), (220, 180, 160, 255))
    im.save(av)

    sp0, _, _ = _build_round_avatar_sprite(
        av, r=100, name="沈清", active=True, h_ratio=1.0, top_pad_ratio=0.0, pal=DEFAULT_PALETTE, x_offset_ratio=0.0
    )
    sp1, _, _ = _build_round_avatar_sprite(
        av, r=100, name="沈清", active=True, h_ratio=1.0, top_pad_ratio=0.0, pal=DEFAULT_PALETTE, x_offset_ratio=0.08
    )
    assert sp0.tobytes() != sp1.tobytes()


def test_visual_gate_detects_truncation_and_cohost_misbinding(tmp_path: Path) -> None:
    ep = tmp_path / "ep"
    (ep / "motion").mkdir(parents=True)
    clip = ep / "motion" / "long_clip.mp4"
    proc = subprocess.run(
        [
            "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
            "-f", "lavfi", "-i", "color=c=#2D2938:s=1920x1080:d=9.0:r=30",
            "-c:v", "libx264", "-pix_fmt", "yuv420p", str(clip),
        ],
        check=False,
    )
    if proc.returncode != 0 or not clip.is_file():
        return

    sb = {
        "shots": [
            {"from_s": 1, "to_s": 1, "motion_clip": "motion/long_clip.mp4", "stage_mode": "fullbleed"},
        ]
    }
    manifest = {
        "sentences": [
            {"tts_group": "S001", "speaker": "xiaoxia", "a": 0.0, "b": 3.0},
        ]
    }
    res = audit_storyboard_transitions(sb, ep, manifest=manifest)
    assert res["passed"] is False
    assert any("motion_clip_truncated" in f for f in res["fails"])
    assert any("cohost_short_turn_misbinding" in f for f in res["fails"])

    # Motion clips must NOT be miscounted as pure text cards
    rhythm = audit_storyboard_rhythm([
        {"motion_clip": "motion/long_clip.mp4", "a": 0.0, "b": 10.0, "chapter_id": 1},
        {"asset": "cards/web_moe.png", "a": 10.0, "b": 20.0, "chapter_id": 1},
    ])
    assert not any("text_card_overreliance" in f for f in rhythm["findings"])


def test_doc_scroll_highlight_supports_generic_props() -> None:
    repo_root = Path(__file__).resolve().parents[1]
    tsx = (repo_root / "motion_studio" / "src" / "scenes" / "DocScrollHighlight.tsx").read_text(encoding="utf-8")
    for prop_name in ("headerOrg", "docTitle", "docUrl", "paragraphs", "highlightText", "scrollEndY"):
        assert prop_name in tsx


def test_html_svg_renderer_produces_exact_dimensions(tmp_path: Path) -> None:
    out_png = tmp_path / "card.png"
    html = (
        "<html><body style='margin:0;width:1920px;height:1080px;background:#2D2938;"
        "display:flex;align-items:center;justify-content:center;color:#fff;font-size:64px;'>"
        "测试自由图解</body></html>"
    )
    render_html_svg_to_png(html, out_png, width=1920, height=1080)
    assert out_png.is_file()
    with Image.open(out_png) as im:
        assert im.size == (1920, 1080)
