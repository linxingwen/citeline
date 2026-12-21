"""CLI handler for studio local web workbench."""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path
from typing import Any

import httpx

from citeline.collect.http_adapters import (
    DailyHotApiAdapter,
    DirectListAdapter,
    RssHubAdapter,
    WeweRssAdapter,
)
from citeline.collect.runner import CollectRunner
from citeline.config import CitelineConfig, load_keyword_pools, load_sources_config
from citeline.investigate.factgate import FactGate
from citeline.investigate.funnel import RuleBasedTopicScorer, detect_resonance, prefilter_items
from citeline.investigate.investigator import ArchiveRuleRetriever, Investigator
from citeline.investigate.llm import LLMClient, OpenAICompatibleClient, build_llm_client, build_synth_llm_client
from citeline.investigate.renderer import render_brief_markdown
from citeline.investigate.web_retriever import CompositeRetriever, GovWebRetriever
from citeline.schema.models import InvestigationBrief
from citeline.storage.archive import ArchiveStore


def _cli_pkg():
    import citeline.cli as _pkg
    return _pkg


def dispatch(args: argparse.Namespace, cfg: CitelineConfig, env_file: Path) -> int | None:
    if args.command == "studio":
        from citeline.studio.server import run_studio_server

        return run_studio_server(
            cfg,
            host=args.host,
            port=args.port,
            open_browser=not args.no_open,
        )

    data_dir = getattr(args, "data_dir", None) or cfg.data_dir
    store = ArchiveStore(data_dir)


    return None
