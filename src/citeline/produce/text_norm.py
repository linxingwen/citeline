"""Pure spoken-text & numeric normalization helpers extracted from scriptwriter.py.

Re-exported by ``citeline.produce.scriptwriter`` for 100% backward compatibility.
"""

from __future__ import annotations

import re
from typing import Optional

from citeline.shared.audio_utils import apply_tts_pronunciation_map

_DIGIT_CH = ("零", "一", "二", "三", "四", "五", "六", "七", "八", "九")


def int_to_cn_spoken(n: int) -> str:
    """Convert non-negative integer into concise spoken Chinese."""
    if n < 0:
        return "负" + int_to_cn_spoken(-n)
    if n < 10:
        return _DIGIT_CH[n]
    if n < 20:
        return "十" if n == 10 else f"十{_DIGIT_CH[n % 10]}"
    if n < 100:
        tens, rem = divmod(n, 10)
        return f"{_DIGIT_CH[tens]}十" + ("" if rem == 0 else _DIGIT_CH[rem])
    if n < 1000:
        h, rem = divmod(n, 100)
        if rem == 0:
            return f"{_DIGIT_CH[h]}百"
        if rem < 10:
            return f"{_DIGIT_CH[h]}百零{_DIGIT_CH[rem]}"
        return f"{_DIGIT_CH[h]}百{int_to_cn_spoken(rem)}"
    if n < 10000:
        th, rem = divmod(n, 1000)
        if rem == 0:
            return f"{_DIGIT_CH[th]}千"
        if rem < 100:
            return f"{_DIGIT_CH[th]}千零{int_to_cn_spoken(rem)}"
        return f"{_DIGIT_CH[th]}千{int_to_cn_spoken(rem)}"
    if n < 100_000_000:
        wan, rem = divmod(n, 10000)
        if rem == 0:
            return f"{int_to_cn_spoken(wan)}万"
        if rem < 1000:
            return f"{int_to_cn_spoken(wan)}万零{int_to_cn_spoken(rem)}"
        return f"{int_to_cn_spoken(wan)}万{int_to_cn_spoken(rem)}"
    yi, rem = divmod(n, 100_000_000)
    if rem == 0:
        return f"{int_to_cn_spoken(yi)}亿"
    if rem < 10_000_000:
        return f"{int_to_cn_spoken(yi)}亿零{int_to_cn_spoken(rem)}"
    return f"{int_to_cn_spoken(yi)}亿{int_to_cn_spoken(rem)}"


def normalize_for_audit(
    text: str,
    *,
    pronunciation_map: Optional[dict[str, str]] = None,
) -> str:
    """Apply Traditional->Simplified + full Arabic number normalization + pronunciation dict."""
    src = (text or "").strip()
    if not src:
        return ""
    try:
        import zhconv  # type: ignore[import-not-found]

        src = zhconv.convert(src, "zh-cn")
    except Exception:
        pass
    src = re.sub(
        r"(\d+(?:\.\d+)?)%",
        lambda m: (
            f"百分之{int_to_cn_spoken(int(m.group(1).split('.')[0]))}点"
            + "".join(_DIGIT_CH[int(c)] for c in m.group(1).split(".")[1])
            if "." in m.group(1)
            else f"百分之{int_to_cn_spoken(int(m.group(1)))}"
        ),
        src,
    )
    src = re.sub(
        r"(\d+)\.(\d+)",
        lambda m: f"{int_to_cn_spoken(int(m.group(1)))}点" + "".join(_DIGIT_CH[int(c)] for c in m.group(2)),
        src,
    )
    src = re.sub(
        r"\d+",
        lambda m: (
            "".join(_DIGIT_CH[int(c)] for c in m.group(0))
            if len(m.group(0)) == 4 and m.group(0).startswith(("19", "20"))
            else int_to_cn_spoken(int(m.group(0)))
        ),
        src,
    )
    if pronunciation_map is not None:
        src = apply_tts_pronunciation_map(src, pronunciation_map=pronunciation_map)
    return src


__all__ = ["int_to_cn_spoken", "normalize_for_audit"]
