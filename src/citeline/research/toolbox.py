"""Generic multi-dimensional research toolbox for Citeline commentary episodes.

Provides:
1. 6-layer query matrix generation (official policy/procurement/budget, Chinese social science,
   serious long-form journalism, international benchmarks, and devil's-advocate checks).
2. Direct primary macro data retrieval via AKShare (China) and World Bank Open API (global).
3. Broadcast-grade Chinese Matplotlib chart rendering with mandatory source attribution.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

from citeline.research.evidence_gap import audit_episode_evidence_gaps

OFFICIAL_DATA_DOMAINS: tuple[str, ...] = (
    "gov.cn",
    "mof.gov.cn",
    "stats.gov.cn",
    "pbc.gov.cn",
    "csrc.gov.cn",
    "ndrc.gov.cn",
    "samr.gov.cn",
    "nfra.gov.cn",
    "ccgp.gov.cn",
    "moe.gov.cn",
    "nhc.gov.cn",
    "nmpa.gov.cn",
    "chinatax.gov.cn",
    "customs.gov.cn",
    "court.gov.cn",
)

CHINESE_ACADEMIC_DOMAINS: tuple[str, ...] = (
    "ncpssd.cn",
    "cnki.net",
    "cssn.cn",
    "nsd.pku.edu.cn",
    "accept.tsinghua.edu.cn",
    "drc.gov.cn",
)

SERIOUS_MEDIA_DOMAINS: tuple[str, ...] = (
    "caixin.com",
    "thepaper.cn",
    "jiemian.com",
    "lifeweek.com.cn",
    "infzm.com",
    "eeo.com.cn",
    "yicai.com",
    "bjnews.com.cn",
)


def build_research_query_matrix(topic: str, keywords: list[str] | None = None) -> dict[str, Any]:
    """Build structured multi-track search queries for a commentary topic."""
    kw = " ".join(keywords).strip() if keywords else topic.strip()
    core = topic.strip()
    return {
        "topic": core,
        "tracks": {
            "track1_official_policy_and_budget": {
                "goal": "法规原文、历次修订对比、财政预决算、政府采购中标价与行政处罚决定书",
                "queries": [
                    f"{core} site:gov.cn OR site:mof.gov.cn",
                    f"{kw} 招标 中标 采购 site:ccgp.gov.cn",
                    f"{kw} 通知 办法 条例 修订 对比 site:gov.cn",
                    f"{kw} 统计公报 决算 site:stats.gov.cn OR site:mof.gov.cn",
                ],
            },
            "track2_chinese_social_science_and_fieldwork": {
                "goal": "中文社科免费全文、高校田野调查、县域治理实证论文",
                "queries": [
                    f"{kw} site:ncpssd.cn",
                    f"{kw} 调研 实证 机理 site:cnki.net",
                    f"{kw} 田野调查 OR 基层治理 site:cssn.cn OR site:nsd.pku.edu.cn",
                ],
            },
            "track3_global_academic_and_benchmarks": {
                "goal": "用 Scientific Literature 插件(OpenAlex/PubMed/arXiv)及国际组织报告做防灌水综述与跨国对照",
                "queries": [
                    f"{core} systematic review meta-analysis",
                    f"{core} OECD OR World Bank OR IMF policy evaluation",
                ],
            },
            "track4_serious_journalism_and_field_voices": {
                "goal": "职业记者一线非虚构深度报道 + agent-reach 线上活田野(一线从业者复盘)",
                "queries": [
                    f"{core} site:thepaper.cn OR site:jiemian.com OR site:caixin.com",
                    f"{core} site:infzm.com OR site:lifeweek.com.cn OR site:eeo.com.cn",
                    f"{kw} 一线 实操 成本 考核 (配合 agent-reach 抓小红书/B站/V2EX/小宇宙)",
                ],
            },
            "track5_devils_advocate_and_red_team": {
                "goal": "主动寻找最强反方论点、统计口径陷阱、执行难处与反例",
                "queries": [
                    f"{core} 争议 反对 弊端 成本 难处",
                    f"{kw} 为什么 难以落地 失败 案例",
                ],
            },
        },
    }


def fetch_worldbank_indicator(
    indicator: str,
    countries: list[str] | None = None,
    start_year: int = 2015,
    end_year: int = 2025,
) -> list[dict[str, Any]]:
    """Fetch primary indicator data from World Bank Open API v2 (no API key required)."""
    country_codes = ";".join(countries or ["CHN", "USA", "JPN", "DEU", "KOR"])
    url = (
        f"https://api.worldbank.org/v2/country/{urllib.parse.quote(country_codes)}"
        f"/indicator/{urllib.parse.quote(indicator)}"
        f"?format=json&date={start_year}:{end_year}&per_page=500"
    )
    req = urllib.request.Request(url, headers={"User-Agent": "CitelineResearch/1.0"})
    with urllib.request.urlopen(req, timeout=20) as resp:
        payload = json.loads(resp.read().decode("utf-8"))
    if not isinstance(payload, list) or len(payload) < 2 or not payload[1]:
        return []
    rows = []
    for item in payload[1]:
        if item.get("value") is None:
            continue
        rows.append(
            {
                "country_iso3": item.get("countryiso3code"),
                "country": item.get("country", {}).get("value"),
                "indicator": item.get("indicator", {}).get("id"),
                "indicator_name": item.get("indicator", {}).get("value"),
                "year": int(item["date"]),
                "value": float(item["value"]),
            }
        )
    rows.sort(key=lambda r: (r["country_iso3"], r["year"]))
    return rows


AKSHARE_PRESETS: dict[str, tuple[str, str]] = {
    "china_cpi": ("macro_china_cpi", "中国CPI同比与环比"),
    "china_gdp": ("macro_china_gdp", "中国GDP季度与年度数据"),
    "china_fiscal_revenue": ("macro_china_fiscal_revenue", "中国财政收入"),
    "china_tax_receipts": ("macro_china_national_tax_receipts", "中国全国税收收入"),
    "china_retail": ("macro_china_consumer_goods_retail", "社会消费品零售总额"),
    "china_fai": ("macro_china_fixed_asset_investment", "固定资产投资"),
    "china_trade": ("macro_china_customs_trade", "海关进出口贸易"),
    "china_m2": ("macro_china_money_supply_em", "中国M0/M1/M2货币供应量"),
    "china_leverage": ("macro_china_leverage_nifd", "中国宏观杠杆率(NIFD)"),
}


def fetch_akshare_macro(preset: str, tail: int = 12) -> dict[str, Any]:
    """Fetch primary China macro dataset via AKShare."""
    import akshare as ak  # lazy import so toolbox stays light when unused

    if preset not in AKSHARE_PRESETS:
        raise ValueError(f"Unknown preset '{preset}'. Available: {', '.join(sorted(AKSHARE_PRESETS))}")
    func_name, label = AKSHARE_PRESETS[preset]
    fn = getattr(ak, func_name, None)
    if fn is None:
        raise RuntimeError(f"AKShare function '{func_name}' not available in installed version {ak.__version__}")
    df = fn()
    if df is None or df.empty:
        return {"preset": preset, "label": label, "source": f"akshare.{func_name}", "rows": []}
    sub = df.tail(tail).copy()
    for col in sub.columns:
        sub[col] = sub[col].apply(lambda v: str(v) if hasattr(v, "isoformat") else v)
    return {
        "preset": preset,
        "label": label,
        "source": f"akshare.{func_name}",
        "total_rows": int(len(df)),
        "rows": sub.to_dict(orient="records"),
    }


def render_broadcast_chart(
    spec: dict[str, Any],
    output_path: str | Path,
) -> Path:
    """Render a clean 1920x1080 broadcast-grade chart with Chinese typography and source line.

    Expected spec keys:
      - title: str
      - subtitle: str (optional)
      - source: str (mandatory for editorial compliance)
      - chart_type: "bar" | "line" (default "bar")
      - x: list[str]
      - series: list[{"name": str, "values": list[float], "color": str (optional)}]
      - ylabel: str (optional)
      - theme: "dark" | "light" (default "light")
    """
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    import numpy as np

    plt.rcParams["font.sans-serif"] = ["Microsoft YaHei", "SimHei", "Noto Sans CJK SC", "DejaVu Sans"]
    plt.rcParams["axes.unicode_minus"] = False

    theme = spec.get("theme", "light")
    dark = theme == "dark"
    bg = "#12131A" if dark else "#FAF9F6"
    fg = "#F3F4F6" if dark else "#18181B"
    muted = "#9CA3AF" if dark else "#52525B"
    grid_c = "#2A2D3E" if dark else "#E4E4E7"
    palette = ["#C92A2A", "#1E40AF", "#0F766E", "#D97706", "#6D28D9"]

    fig, ax = plt.subplots(figsize=(16, 9), dpi=120)
    fig.patch.set_facecolor(bg)
    ax.set_facecolor(bg)

    x_labels = [str(v) for v in spec["x"]]
    x_idx = np.arange(len(x_labels))
    series = spec["series"]
    chart_type = spec.get("chart_type", "bar")

    if chart_type == "line":
        for i, s in enumerate(series):
            c = s.get("color") or palette[i % len(palette)]
            vals = [float(v) for v in s["values"]]
            ax.plot(x_idx, vals, marker="o", linewidth=3.2, markersize=8, label=s.get("name", f"系列{i+1}"), color=c)
            for xi, yi in zip(x_idx, vals):
                ax.annotate(
                    f"{yi:g}",
                    (xi, yi),
                    textcoords="offset points",
                    xytext=(0, 10),
                    ha="center",
                    fontsize=12,
                    fontweight="bold",
                    color=c,
                )
    else:
        n_s = max(1, len(series))
        width = 0.72 / n_s
        for i, s in enumerate(series):
            c = s.get("color") or palette[i % len(palette)]
            vals = [float(v) for v in s["values"]]
            offset = (i - (n_s - 1) / 2.0) * width
            bars = ax.bar(x_idx + offset, vals, width=width * 0.9, label=s.get("name", f"系列{i+1}"), color=c, zorder=3)
            for bar, yi in zip(bars, vals):
                ax.annotate(
                    f"{yi:g}",
                    (bar.get_x() + bar.get_width() / 2.0, bar.get_height()),
                    textcoords="offset points",
                    xytext=(0, 6),
                    ha="center",
                    va="bottom",
                    fontsize=12,
                    fontweight="bold",
                    color=fg,
                )

    ax.set_xticks(x_idx)
    ax.set_xticklabels(x_labels, fontsize=13, color=fg)
    ax.tick_params(axis="y", labelsize=12, colors=muted)
    if spec.get("ylabel"):
        ax.set_ylabel(spec["ylabel"], fontsize=13, color=muted, labelpad=10)

    ax.grid(axis="y", linestyle="--", linewidth=0.9, color=grid_c, zorder=0)
    for spine in ("top", "right"):
        ax.spines[spine].set_visible(False)
    for spine in ("left", "bottom"):
        ax.spines[spine].set_color(grid_c)

    if len(series) > 1:
        leg = ax.legend(frameon=False, fontsize=13, loc="upper left")
        for text in leg.get_texts():
            text.set_color(fg)

    fig.text(0.06, 0.92, spec["title"], fontsize=24, fontweight="bold", color=fg)
    if spec.get("subtitle"):
        fig.text(0.06, 0.875, spec["subtitle"], fontsize=14, color=muted)

    source_text = spec.get("source") or "数据来源：待核验"
    fig.text(0.94, 0.03, f"数据来源：{source_text}", fontsize=11, color=muted, ha="right")

    plt.subplots_adjust(left=0.08, right=0.94, top=0.82, bottom=0.12)
    out = Path(output_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(out, dpi=120, facecolor=bg)
    plt.close(fig)
    return out


def _cli(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Citeline full-stack research & verification toolbox")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_q = sub.add_parser("queries", help="Generate 6-layer research query matrix for a topic")
    p_q.add_argument("topic", help="Main topic title")
    p_q.add_argument("--keywords", nargs="*", default=None, help="Optional extra keywords")

    p_m = sub.add_parser("macro", help="Fetch China primary macro data via AKShare")
    p_m.add_argument("preset", choices=sorted(AKSHARE_PRESETS.keys()))
    p_m.add_argument("--tail", type=int, default=12)

    p_wb = sub.add_parser("worldbank", help="Fetch World Bank open indicator for cross-country comparison")
    p_wb.add_argument("indicator", help="World Bank indicator code, e.g. SE.XPD.TOTL.GD.ZS")
    p_wb.add_argument("--countries", nargs="*", default=["CHN", "USA", "JPN", "DEU", "KOR"])
    p_wb.add_argument("--start-year", type=int, default=2015)
    p_wb.add_argument("--end-year", type=int, default=2025)

    p_c = sub.add_parser("chart", help="Render broadcast-grade chart PNG from JSON spec")
    p_c.add_argument("--spec", required=True, help="Path to JSON spec file")
    p_c.add_argument("--out", required=True, help="Output PNG path")

    p_eg = sub.add_parser(
        "evidence-gap",
        help="Scan research_brief.md + verified_facts.json and output a compact 《证据缺口清单》",
    )
    p_eg.add_argument("--episode-dir", default=None, help="Episode directory containing research_brief.md & verified_facts.json")
    p_eg.add_argument("--brief", default=None, help="Explicit path to research_brief.md")
    p_eg.add_argument("--facts", default=None, help="Explicit path to verified_facts.json")
    p_eg.add_argument("--format", choices=["markdown", "json"], default="markdown", help="Output format")
    p_eg.add_argument("--out", default=None, help="Optional output file path")
    p_eg.add_argument("--strict", action="store_true", help="Exit with code 2 when any FAIL gap is found")

    args = parser.parse_args(argv)
    if args.cmd == "queries":
        print(json.dumps(build_research_query_matrix(args.topic, args.keywords), ensure_ascii=False, indent=2))
        return 0
    if args.cmd == "macro":
        # Clear proxies inside process if needed for domestic endpoints only when caller requests
        print(json.dumps(fetch_akshare_macro(args.preset, tail=args.tail), ensure_ascii=False, indent=2))
        return 0
    if args.cmd == "worldbank":
        rows = fetch_worldbank_indicator(
            args.indicator, countries=args.countries, start_year=args.start_year, end_year=args.end_year
        )
        print(json.dumps(rows, ensure_ascii=False, indent=2))
        return 0
    if args.cmd == "chart":
        spec = json.loads(Path(args.spec).read_text(encoding="utf-8"))
        out = render_broadcast_chart(spec, args.out)
        print(json.dumps({"chart_path": str(out)}, ensure_ascii=False))
        return 0
    if args.cmd == "evidence-gap":
        if not args.episode_dir and not args.brief:
            parser.error("evidence-gap requires --episode-dir or --brief")
        report = audit_episode_evidence_gaps(
            episode_dir=args.episode_dir,
            brief_path=args.brief,
            facts_path=args.facts,
        )
        rendered = (
            json.dumps(report.to_dict(), ensure_ascii=False, indent=2)
            if args.format == "json"
            else report.to_markdown()
        )
        if args.out:
            out_path = Path(args.out)
            out_path.parent.mkdir(parents=True, exist_ok=True)
            out_path.write_text(rendered, encoding="utf-8")
        print(rendered)
        return 2 if (args.strict and not report.passed) else 0
    return 1


if __name__ == "__main__":
    raise SystemExit(_cli())
