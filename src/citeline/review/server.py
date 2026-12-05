"""Lightweight local HTTP review server for 15-minute human verification."""

from __future__ import annotations

import json
from functools import partial
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

from citeline.investigate.events import cluster_events
from citeline.investigate.factgate import FactGate, score_source_authority
from citeline.investigate.funnel import RuleBasedTopicScorer, detect_resonance, prefilter_items
from citeline.investigate.renderer import render_brief_markdown
from citeline.schema.models import FactClaim, InvestigationBrief, StanceShift
from citeline.storage.archive import ArchiveStore

_STATIC_HTML_PATH = Path(__file__).with_name("index.html")


def discover_briefs(*, brief_path: Path | None = None, briefs_dir: Path | None = None) -> list[Path]:
    """Discover reviewable brief JSON files (excluding *.approved.json)."""
    found: list[Path] = []
    if briefs_dir is not None and briefs_dir.is_dir():
        for p in sorted(briefs_dir.glob("*.json")):
            if p.name.endswith(".approved.json"):
                continue
            found.append(p)
    if brief_path is not None and brief_path.is_file():
        if brief_path not in found:
            found.insert(0, brief_path)
    return found


def build_review_state(
    store: ArchiveStore,
    brief_path: Path,
    *,
    available_paths: list[Path] | None = None,
    radar_store: ArchiveStore | None = None,
) -> dict[str, Any]:
    """Assemble brief review state and separate Zhiwei-style multi-channel radar clusters."""
    brief = InvestigationBrief.model_validate_json(brief_path.read_text(encoding="utf-8"))
    gate_result = FactGate(store).verify_brief(brief)

    radar = radar_store or store
    radar_all = radar.list_all()
    filtered = prefilter_items(radar_all, min_length=8)
    clusters = detect_resonance(filtered)
    scorer = RuleBasedTopicScorer()
    funnel_candidates = [
        {
            "keyword": c.keyword,
            "score": scorer.score(c),
            "item_count": len(c.items),
            "channels": sorted(ch.value for ch in c.distinct_channels),
            "actor_levels": sorted(lv.value for lv in c.distinct_actor_levels),
        }
        for c in clusters
    ]

    events = cluster_events(filtered)
    event_clusters = [
        {
            "event_id": ev.event_id,
            "title": ev.title,
            "anchor_tokens": ev.anchor_tokens,
            "item_count": len(ev.items),
            "earliest_at": ev.earliest_at.isoformat(),
            "latest_at": ev.latest_at.isoformat(),
            "conflict_score": ev.conflict_score,
            "governance_score": ev.governance_score,
            "total_score": ev.total_score,
            "silence_gaps": ev.silence_gaps,
            "matrix": ev.matrix,
            "items": [
                {
                    "item_id": it.item_id,
                    "source_name": it.source_name,
                    "channel": it.channel.value,
                    "actor_level": it.actor_level.value,
                    "published_at": it.published_at.isoformat(),
                    "url": it.url,
                    "raw_text": it.raw_text,
                }
                for it in ev.items
            ],
        }
        for ev in events[:25]
    ]

    available_briefs: list[dict[str, Any]] = []
    for p in available_paths or [brief_path]:
        try:
            meta = InvestigationBrief.model_validate_json(p.read_text(encoding="utf-8"))
            approved_file = p.with_name(f"{p.stem}.approved.json")
            available_briefs.append(
                {
                    "filename": p.name,
                    "topic_id": meta.topic_id,
                    "title": meta.title,
                    "claim_count": len(meta.claims),
                    "approved": approved_file.is_file(),
                }
            )
        except Exception:  # noqa: BLE001 - skip malformed non-brief JSON files in directory
            continue

    sources: dict[str, dict[str, Any]] = {}
    for claim in brief.claims:
        for cit in claim.citations:
            if cit.item_id in sources:
                continue
            item = store.get(cit.item_id)
            if item is not None:
                sources[cit.item_id] = {
                    "item_id": item.item_id,
                    "source_name": item.source_name,
                    "channel": item.channel.value,
                    "actor_level": item.actor_level.value,
                    "authority": score_source_authority(item.url, item.actor_level),
                    "published_at": item.published_at.isoformat(),
                    "url": item.url,
                    "location_hint": item.location_hint,
                    "raw_text": item.raw_text,
                }

    for item in filtered:
        if item.item_id in sources:
            continue
        sources[item.item_id] = {
            "item_id": item.item_id,
            "source_name": item.source_name,
            "channel": item.channel.value,
            "actor_level": item.actor_level.value,
            "authority": score_source_authority(item.url, item.actor_level),
            "published_at": item.published_at.isoformat(),
            "url": item.url,
            "location_hint": item.location_hint,
            "raw_text": item.raw_text,
        }

    return {
        "brief_filename": brief_path.name,
        "brief_path": str(brief_path),
        "available_briefs": available_briefs,
        "brief": json.loads(brief.model_dump_json()),
        "gate": {
            "passed": gate_result.passed,
            "verified_claims": gate_result.verified_claims,
            "average_authority": gate_result.average_authority,
            "violations": [{"claim_id": v.claim_id, "reason": v.reason} for v in gate_result.violations],
        },
        "funnel_candidates": funnel_candidates,
        "event_clusters": event_clusters,
        "archive_count": len(radar_all),
        "sources": sources,
    }


def save_approved_brief(
    *,
    store: ArchiveStore,
    brief_path: Path,
    payload: dict[str, Any],
) -> dict[str, Any]:
    """Validate edited/reordered/filtered claims via FactGate and save *.approved.json + *.approved.md."""
    original = InvestigationBrief.model_validate_json(brief_path.read_text(encoding="utf-8"))
    orig_map = {c.claim_id: c for c in original.claims}

    selected_entries = payload.get("claims") or []
    kept_claims: list[FactClaim] = []
    for entry in selected_entries:
        if not entry.get("kept", True):
            continue
        cid = str(entry.get("claim_id") or "")
        base_claim = orig_map.get(cid)
        if base_claim is None:
            raise ValueError(f"Unknown claim_id: {cid!r}")
        edited_stmt = str(entry.get("statement") or "").strip()
        if not edited_stmt:
            raise ValueError(f"Claim {cid} statement cannot be blank")
        kept_claims.append(base_claim.model_copy(update={"statement": edited_stmt}))

    if not kept_claims:
        raise ValueError("At least one claim must be kept to approve the brief")

    kept_ids = {c.claim_id for c in kept_claims}
    valid_shifts: list[StanceShift] = [
        s
        for s in original.stance_shifts
        if s.early_claim_id in kept_ids and s.later_claim_id in kept_ids and s.early_claim_id != s.later_claim_id
    ]

    approved_brief = original.model_copy(
        update={
            "claims": kept_claims,
            "stance_shifts": valid_shifts,
        }
    )
    gate_result = FactGate(store).verify_brief(approved_brief)
    if not gate_result.passed:
        reasons = "; ".join(f"{v.claim_id}: {v.reason}" for v in gate_result.violations)
        raise ValueError(f"FactGate rejected approved brief: {reasons}")

    approved_json_path = brief_path.with_name(f"{brief_path.stem}.approved.json")
    md_name = "review.approved.md" if brief_path.name == "brief.json" else f"{brief_path.stem}.approved.md"
    approved_md_path = brief_path.with_name(md_name)
    approved_json_path.write_text(approved_brief.model_dump_json(indent=2), encoding="utf-8")
    approved_md_path.write_text(
        render_brief_markdown(approved_brief, store, gate_result),
        encoding="utf-8",
    )

    return {
        "approved": True,
        "kept_claims": len(kept_claims),
        "kept_shifts": len(valid_shifts),
        "approved_json": str(approved_json_path),
        "approved_markdown": str(approved_md_path),
    }


class _ReviewHandler(BaseHTTPRequestHandler):
    def __init__(
        self,
        *args: Any,
        store: ArchiveStore,
        brief_path: Path | None,
        briefs_dir: Path | None,
        radar_store: ArchiveStore | None = None,
        **kwargs: Any,
    ) -> None:
        self.store = store
        self.brief_path = brief_path
        self.briefs_dir = briefs_dir
        self.radar_store = radar_store
        super().__init__(*args, **kwargs)

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        return

    def _resolve_target(self, requested_name: str | None = None) -> tuple[Path, list[Path]]:
        paths = discover_briefs(brief_path=self.brief_path, briefs_dir=self.briefs_dir)
        if not paths:
            raise ValueError("No brief JSON files found to review")
        if requested_name:
            for p in paths:
                if p.name == requested_name:
                    return p, paths
            raise ValueError(f"Brief not found: {requested_name!r}")
        return paths[0], paths

    def _send_json(self, status: int, body: dict[str, Any]) -> None:
        raw = json.dumps(body, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self) -> None:
        parsed = urlparse(self.path)
        if parsed.path in ("/", "/index.html"):
            html_bytes = _STATIC_HTML_PATH.read_bytes()
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(html_bytes)))
            self.end_headers()
            self.wfile.write(html_bytes)
            return

        if parsed.path == "/api/state":
            try:
                qs = parse_qs(parsed.query)
                req_brief = (qs.get("brief") or [None])[0]
                target, all_paths = self._resolve_target(req_brief)
                state = build_review_state(
                    self.store,
                    target,
                    available_paths=all_paths,
                    radar_store=self.radar_store,
                )
                self._send_json(HTTPStatus.OK, state)
            except ValueError as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
            except Exception as exc:  # noqa: BLE001
                self._send_json(HTTPStatus.INTERNAL_SERVER_ERROR, {"error": str(exc)})
            return

        self._send_json(HTTPStatus.NOT_FOUND, {"error": "Not found"})

    def do_POST(self) -> None:
        if self.path != "/api/approve":
            self._send_json(HTTPStatus.NOT_FOUND, {"error": "Not found"})
            return
        try:
            length = int(self.headers.get("Content-Length") or "0")
            body = json.loads(self.rfile.read(length).decode("utf-8"))
            target, _ = self._resolve_target(body.get("brief_filename"))
            result = save_approved_brief(
                store=self.store,
                brief_path=target,
                payload=body,
            )
            self._send_json(HTTPStatus.OK, result)
        except ValueError as exc:
            self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
        except Exception as exc:  # noqa: BLE001
            self._send_json(HTTPStatus.INTERNAL_SERVER_ERROR, {"error": str(exc)})


def create_review_server(
    *,
    store: ArchiveStore,
    brief_path: Path | None = None,
    briefs_dir: Path | None = None,
    radar_store: ArchiveStore | None = None,
    host: str = "127.0.0.1",
    port: int = 8765,
) -> ThreadingHTTPServer:
    """Create a local ThreadingHTTPServer for the review UI."""
    handler = partial(
        _ReviewHandler,
        store=store,
        brief_path=brief_path,
        briefs_dir=briefs_dir,
        radar_store=radar_store,
    )
    return ThreadingHTTPServer((host, port), handler)
