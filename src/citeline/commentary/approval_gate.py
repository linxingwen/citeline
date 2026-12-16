"""Hard human-approval state machine (`approval_gate`) for Citeline commentary episodes.

Enforces the red-line rule: full TTS synthesis and video rendering must not execute until a human
explicitly approves the exact script version (bound by SHA-256). Any edit to the script
automatically invalidates prior approvals while preserving an append-only audit trail.
"""
from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

APPROVAL_FILENAME = "approval.json"
VALID_STAGES = ("script", "review")


class ApprovalGateError(RuntimeError):
    """Raised when a gated commentary stage runs without valid human approval."""


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def resolve_episode_script_path(episode_dir: Path, script_path: Path | None = None) -> Path | None:
    """Locate the canonical script file for hashing (prefers de-AI script over raw final script)."""
    if script_path is not None and Path(script_path).is_file():
        return Path(script_path)
    for name in ("script_final_deai.md", "script_final.md", "script.md"):
        cand = episode_dir / name
        if cand.is_file():
            return cand
    return None


def compute_file_sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def record_approval(
    episode_dir: Path,
    *,
    stage: str = "script",
    script_path: Path | None = None,
    approver: str = "human",
    note: str = "",
) -> dict[str, Any]:
    """Record a human approval checkpoint bound to the current script's SHA-256."""
    if stage not in VALID_STAGES:
        raise ValueError(f"Unsupported approval stage '{stage}'. Choose from: {', '.join(VALID_STAGES)}")

    ep_dir = Path(episode_dir)
    ep_dir.mkdir(parents=True, exist_ok=True)
    target_script = resolve_episode_script_path(ep_dir, script_path)
    if target_script is None:
        raise FileNotFoundError(f"No commentary script found in {ep_dir} to bind approval.")

    sha = compute_file_sha256(target_script)
    approval_file = ep_dir / APPROVAL_FILENAME
    existing: dict[str, Any] = {}
    if approval_file.is_file():
        try:
            existing = json.loads(approval_file.read_text(encoding="utf-8"))
        except Exception:
            existing = {}

    history = list(existing.get("history") or [])
    entry = {
        "stage": stage,
        "approved": True,
        "script_file": target_script.name,
        "script_sha256": sha,
        "approver": approver.strip() or "human",
        "note": note.strip(),
        "approved_at": _utc_now_iso(),
    }
    history.append(entry)

    stages = dict(existing.get("stages") or {})
    stages[stage] = entry
    payload = {
        "episode_dir": str(ep_dir),
        "script_file": target_script.name,
        "script_sha256": sha,
        "stages": stages,
        "history": history,
        "updated_at": entry["approved_at"],
    }
    approval_file.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    return payload


def check_approval(
    episode_dir: Path,
    *,
    stage: str = "script",
    script_path: Path | None = None,
) -> dict[str, Any]:
    """Verify whether `stage` is currently approved for the exact on-disk script SHA-256."""
    ep_dir = Path(episode_dir)
    approval_file = ep_dir / APPROVAL_FILENAME
    target_script = resolve_episode_script_path(ep_dir, script_path)
    if not approval_file.is_file():
        return {
            "approved": False,
            "reason": f"Missing {APPROVAL_FILENAME}. Run `citeline commentary approve --episode-dir {ep_dir} --stage {stage}` after human review.",
        }
    try:
        data = json.loads(approval_file.read_text(encoding="utf-8"))
    except Exception as exc:
        return {"approved": False, "reason": f"Corrupted {APPROVAL_FILENAME}: {exc}"}

    stage_rec = (data.get("stages") or {}).get(stage)
    if not isinstance(stage_rec, dict) or not stage_rec.get("approved"):
        return {
            "approved": False,
            "reason": f"Stage '{stage}' is not approved in {APPROVAL_FILENAME}.",
        }

    if target_script is not None:
        current_sha = compute_file_sha256(target_script)
        approved_sha = str(stage_rec.get("script_sha256") or "")
        if approved_sha and current_sha != approved_sha:
            return {
                "approved": False,
                "reason": (
                    f"Script '{target_script.name}' changed after approval "
                    f"(approved={approved_sha[:10]}, current={current_sha[:10]}). Re-approval required."
                ),
            }

    return {
        "approved": True,
        "stage": stage,
        "script_file": stage_rec.get("script_file", ""),
        "script_sha256": stage_rec.get("script_sha256", ""),
        "approved_at": stage_rec.get("approved_at", ""),
    }


def require_approval(
    episode_dir: Path,
    *,
    stage: str = "script",
    script_path: Path | None = None,
    skip_check: bool = False,
) -> dict[str, Any]:
    """Raise `ApprovalGateError` unless `stage` has valid human approval (or `skip_check=True`)."""
    if skip_check:
        return {"approved": True, "skipped": True, "stage": stage}
    res = check_approval(episode_dir, stage=stage, script_path=script_path)
    if not res.get("approved"):
        raise ApprovalGateError(str(res.get("reason") or f"Approval required for stage '{stage}'."))
    return res
