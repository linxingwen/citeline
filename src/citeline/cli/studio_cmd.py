"""CLI handler for studio local web workbench."""

from __future__ import annotations

import argparse
from pathlib import Path

from citeline.config import CitelineConfig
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
