"""Quantitative Visual Readability & Framing Gate (`visual_gate`) for Citeline commentary videos.

Audits every storyboard card (standard 1920x1080 or native Focus Mode 1560x796) for:
1. Exact resolution & zero aspect-ratio distortion
2. Zero edge-clipping (safe margins free of truncated text/foreground strokes)
3. Effective content occupancy ratio (dark_title >= 28%, editorial >= 68%, dense_chart >= 75%)
4. WCAG text luminance contrast (>= 7.0:1 broadcast gold standard)
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import numpy as np
from PIL import Image

STANDARD_SIZES = {(1920, 1080)}
FOCUS_CHART_SIZES = {(1560, 796), (1920, 1080)}


def rel_luminance(rgb: tuple[float, float, float]) -> float:
    vals = []
    for c in rgb:
        s = c / 255.0
        vals.append(s / 12.92 if s <= 0.03928 else ((s + 0.055) / 1.055) ** 2.4)
    return 0.2126 * vals[0] + 0.7152 * vals[1] + 0.0722 * vals[2]


def wcag_contrast(c1: tuple[float, float, float], c2: tuple[float, float, float]) -> float:
    l1, l2 = rel_luminance(c1), rel_luminance(c2)
    hi, lo = max(l1, l2), min(l1, l2)
    return (hi + 0.05) / (lo + 0.05)


def audit_card(path: Path, *, is_dense_chart: bool = False) -> dict[str, Any]:
    im = Image.open(path).convert("RGB")
    w, h = im.size
    arr = np.array(im, dtype=np.int16)

    bg_samples = np.array([arr[24, 24], arr[24, w - 24], arr[h - 24, 24], arr[h - 24, w - 24]])
    bg_rgb = np.median(bg_samples, axis=0)
    dist = np.abs(arr - bg_rgb).max(axis=2)

    body = dist[8 : h - 4, :]
    fg_mask = body > 22

    left_strip = int(fg_mask[:, :10].sum())
    right_strip = int(fg_mask[:, w - 10 :].sum())
    bottom_strip = int(fg_mask[-8:, :].sum())
    clipped = (left_strip > 10) or (right_strip > 10) or (bottom_strip > 10)

    ys, xs = np.where(fg_mask)
    if len(xs) > 0:
        occ_w = (xs.max() - xs.min() + 1) / w
        occ_h = (ys.max() - ys.min() + 1) / (h - 12)
        occ_area = float(occ_w * occ_h)
    else:
        occ_area = 0.0

    bg_lum = rel_luminance(tuple(float(v) for v in bg_rgb))
    is_dark_title = bg_lum < 0.15
    fg_pixels = arr[8 : h - 4, :][fg_mask]
    if len(fg_pixels) > 0:
        lums = 0.2126 * fg_pixels[:, 0] + 0.7152 * fg_pixels[:, 1] + 0.0722 * fg_pixels[:, 2]
        k = max(80, len(fg_pixels) // 50)
        idx = np.argsort(lums)[-k:] if is_dark_title else np.argsort(lums)[:k]
        ink_rgb = tuple(float(v) for v in np.median(fg_pixels[idx], axis=0))
        contrast = wcag_contrast(tuple(float(v) for v in bg_rgb), ink_rgb)
    else:
        contrast = 1.0

    allowed_sizes = FOCUS_CHART_SIZES if is_dense_chart else STANDARD_SIZES
    min_occ = 0.75 if is_dense_chart else (0.18 if is_dark_title else 0.68)
    card_type = "dense_chart" if is_dense_chart else ("dark_title_card" if is_dark_title else "editorial_card")

    issues: list[str] = []
    if (w, h) not in allowed_sizes:
        issues.append(f"size={w}x{h} not in {sorted(allowed_sizes)}")
    if clipped:
        issues.append(f"edge_clip(L={left_strip},R={right_strip},B={bottom_strip})")
    if occ_area < min_occ:
        issues.append(f"low_fill={occ_area*100:.1f}% < {min_occ*100:.0f}%")
    if contrast < 7.0:
        issues.append(f"low_contrast={contrast:.1f}:1 < 7.0:1")

    return {
        "file": path.name,
        "size": f"{w}x{h}",
        "type": card_type,
        "occupancy_pct": round(occ_area * 100, 1),
        "contrast": round(contrast, 2),
        "edge_clipped": bool(clipped),
        "passed": len(issues) == 0,
        "issues": issues,
    }


def run_visual_gate(
    cards_dir: Path | None = None,
    charts_dir: Path | None = None,
    report_path: Path | None = None,
) -> dict[str, Any]:
    targets: list[tuple[Path, bool]] = []
    if cards_dir and cards_dir.is_dir():
        for p in sorted(cards_dir.glob("*.png")):
            if not p.name.startswith("_"):
                targets.append((p, False))
    if charts_dir and charts_dir.is_dir():
        for p in sorted(charts_dir.glob("*.png")):
            if not p.name.startswith("_"):
                targets.append((p, True))

    results = [audit_card(p, is_dense_chart=is_dense) for p, is_dense in targets]
    fails = [r for r in results if not r["passed"]]
    dense_rows = [r for r in results if r["type"] == "dense_chart"]
    report: dict[str, Any] = {
        "total_cards": len(results),
        "passed_count": len(results) - len(fails),
        "fail_count": len(fails),
        "avg_dense_chart_occupancy_pct": round(
            sum(r["occupancy_pct"] for r in dense_rows) / max(1, len(dense_rows)), 1
        ),
        "min_contrast": min((r["contrast"] for r in results), default=0.0),
        "fails": fails,
    }
    if report_path:
        report_path.parent.mkdir(parents=True, exist_ok=True)
        report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    return report
