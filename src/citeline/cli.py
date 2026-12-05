"""Lightweight CLI entrypoint for Citeline."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from citeline.collect.http_adapters import DailyHotApiAdapter, RssHubAdapter, WeweRssAdapter
from citeline.collect.runner import CollectRunner
from citeline.config import CitelineConfig, load_keyword_pools, load_sources_config
from citeline.investigate.factgate import FactGate
from citeline.investigate.funnel import RuleBasedTopicScorer, detect_resonance, prefilter_items
from citeline.investigate.renderer import render_brief_markdown
from citeline.schema.models import InvestigationBrief
from citeline.storage.archive import ArchiveStore


def _build_adapters(config_path: Path, cfg: CitelineConfig) -> list:
    sources = load_sources_config(config_path)
    adapters = []
    for src in sources:
        if not src.enabled:
            continue
        if src.adapter == "dailyhot":
            adapters.append(
                DailyHotApiAdapter(
                    name=src.name,
                    base_url=cfg.dailyhot_url,
                    endpoint=src.endpoint,
                    channel=src.channel,
                    actor_level=src.actor_level,
                    location_hint=src.location_hint,
                )
            )
        elif src.adapter == "wewe_rss":
            adapters.append(
                WeweRssAdapter(
                    name=src.name,
                    base_url=cfg.wewerss_url,
                    endpoint=src.endpoint,
                    actor_level=src.actor_level,
                    location_hint=src.location_hint,
                )
            )
        elif src.adapter == "rsshub":
            adapters.append(
                RssHubAdapter(
                    name=src.name,
                    base_url=cfg.rsshub_url,
                    endpoint=src.endpoint,
                    channel=src.channel,
                    actor_level=src.actor_level,
                    location_hint=src.location_hint,
                )
            )
    return adapters


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="citeline", description="Citeline evidence-first workflow CLI")
    sub = parser.add_subparsers(dest="command", required=True)

    p_collect = sub.add_parser("collect", help="Run enabled 01_collect adapters")
    p_collect.add_argument("--sources", type=Path, required=True, help="Path to sources YAML")
    p_collect.add_argument("--data-dir", type=Path, default=None, help="Override data directory")

    p_funnel = sub.add_parser("funnel", help="Run 02_investigate topic selection funnel")
    p_funnel.add_argument("--data-dir", type=Path, default=None, help="Archive data directory")
    p_funnel.add_argument("--keywords", type=Path, default=None, help="Optional keywords YAML")

    p_verify = sub.add_parser("verify", help="Verify an InvestigationBrief JSON via FactGate")
    p_verify.add_argument("--brief", type=Path, required=True, help="Path to InvestigationBrief JSON")
    p_verify.add_argument("--data-dir", type=Path, default=None, help="Archive data directory")
    p_verify.add_argument("--markdown-out", type=Path, default=None, help="Optional output Markdown path")

    args = parser.parse_args(argv)
    cfg = CitelineConfig.from_env()
    data_dir = args.data_dir or cfg.data_dir
    store = ArchiveStore(data_dir)

    if args.command == "collect":
        adapters = _build_adapters(args.sources, cfg)
        stats = CollectRunner(store).run(adapters)
        print(json.dumps({"fetched": stats.fetched, "saved": stats.saved, "skipped": stats.skipped_duplicates, "errors": stats.errors}, ensure_ascii=False))
        return 0 if not stats.errors else 1

    if args.command == "funnel":
        items = prefilter_items(store.list_all())
        kw_tuple: tuple[str, ...] | None = None
        if args.keywords is not None:
            pools = load_keyword_pools(args.keywords)
            flat = [kw for words in pools.values() for kw in words]
            if flat:
                kw_tuple = tuple(dict.fromkeys(flat))
        clusters = detect_resonance(items, keywords=kw_tuple) if kw_tuple else detect_resonance(items)
        scorer = RuleBasedTopicScorer()
        summary = [
            {
                "keyword": c.keyword,
                "score": scorer.score(c),
                "items": len(c.items),
                "channels": sorted(ch.value for ch in c.distinct_channels),
            }
            for c in clusters
        ]
        print(json.dumps(summary, ensure_ascii=False))
        return 0

    if args.command == "verify":
        brief = InvestigationBrief.model_validate_json(args.brief.read_text(encoding="utf-8"))
        gate_result = FactGate(store).verify_brief(brief)
        if args.markdown_out is not None and gate_result.passed:
            md = render_brief_markdown(brief, store, gate_result)
            args.markdown_out.write_text(md, encoding="utf-8")
        print(
            json.dumps(
                {
                    "passed": gate_result.passed,
                    "verified_claims": gate_result.verified_claims,
                    "violations": [{"claim_id": v.claim_id, "reason": v.reason} for v in gate_result.violations],
                },
                ensure_ascii=False,
            )
        )
        return 0 if gate_result.passed else 2

    return 1


if __name__ == "__main__":
    sys.exit(main())
