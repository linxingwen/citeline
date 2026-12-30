"""Local SQLite + FTS5 bi-temporal episodic memory store for Citeline.

Tracks four first-class objects across 《引线观察》 and 《引线简报》 episodes:
1. `episodes`            — show_type, episode_num, title, published_at, bvid, duration_sec, summary
2. `entities`            — canonical entities (policy, region, org, sector, concept) + aliases
3. `claims_predictions`  — falsifiable predictions/judgments/warnings with bi-temporal status
4. `metrics`             — quantitative baseline figures with unit/period/source for delta tracking

Zero external database dependencies (pure Python sqlite3 + FTS5). Stored under `data/memory/`.
"""
from __future__ import annotations

from contextlib import contextmanager
import json
import os
import sqlite3
import subprocess
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator

DEFAULT_MEMORY_DB = Path("data/memory/channel_memory.db")
MEMORY_DB_ENV = "CITELINE_MEMORY_DB"
VALID_EPISODE_STATUSES = ("published", "abandoned", "draft", "planned")


def resolve_default_memory_db(cwd: Path | None = None) -> Path:
    """Resolve the default channel memory SQLite path.

    Priority:
    1. ``CITELINE_MEMORY_DB`` environment variable (when non-empty).
    2. ``<cwd>/data/memory/channel_memory.db`` if it already exists.
    3. Main git repository's ``data/memory/channel_memory.db`` when running inside a git worktree.
    4. Fallback to ``DEFAULT_MEMORY_DB`` (relative to cwd when ``cwd`` is None, else ``<cwd>/...``).
    """
    env_override = os.environ.get(MEMORY_DB_ENV, "").strip()
    if env_override:
        return Path(env_override)

    base = Path(cwd) if cwd is not None else Path.cwd()
    local_db = base / DEFAULT_MEMORY_DB
    if local_db.is_file():
        return local_db if cwd is not None else DEFAULT_MEMORY_DB

    try:
        proc = subprocess.run(
            ["git", "rev-parse", "--git-common-dir"],
            cwd=str(base),
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
        if proc.returncode == 0:
            raw_common = proc.stdout.strip()
            if raw_common:
                common_path = Path(raw_common)
                if not common_path.is_absolute():
                    common_path = (base / common_path).resolve()
                else:
                    common_path = common_path.resolve()
                main_root = common_path.parent
                main_db = main_root / DEFAULT_MEMORY_DB
                if main_db.is_file():
                    return main_db
    except Exception:
        pass

    return local_db if cwd is not None else DEFAULT_MEMORY_DB


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


class ChannelMemoryStore:
    """Bi-temporal episodic memory store backed by local SQLite + FTS5."""

    def __init__(self, db_path: Path | None = None) -> None:
        self.db_path = Path(db_path) if db_path is not None else resolve_default_memory_db()
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_schema()

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(str(self.db_path), timeout=10.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA busy_timeout=10000")
        conn.execute("PRAGMA foreign_keys = ON")
        try:
            with conn:
                yield conn
        finally:
            conn.close()

    def _init_schema(self) -> None:
        with self._connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS episodes (
                    episode_id TEXT PRIMARY KEY,
                    show_type TEXT NOT NULL DEFAULT 'guancha',
                    episode_num INTEGER,
                    item_index INTEGER NOT NULL DEFAULT 0,
                    item_title TEXT NOT NULL DEFAULT '',
                    parent_episode_key TEXT NOT NULL DEFAULT '',
                    title TEXT NOT NULL,
                    published_at TEXT NOT NULL,
                    bvid TEXT NOT NULL DEFAULT '',
                    status TEXT NOT NULL DEFAULT 'published',
                    duration_sec REAL NOT NULL DEFAULT 0.0,
                    summary TEXT NOT NULL DEFAULT '',
                    chapters_json TEXT NOT NULL DEFAULT '[]',
                    visual_profile_json TEXT NOT NULL DEFAULT '{}',
                    source_dir TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS entities (
                    entity_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    name TEXT NOT NULL UNIQUE,
                    category TEXT NOT NULL DEFAULT 'concept',
                    aliases_json TEXT NOT NULL DEFAULT '[]',
                    first_seen_at TEXT NOT NULL,
                    last_seen_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS episode_entities (
                    episode_id TEXT NOT NULL,
                    entity_id INTEGER NOT NULL,
                    weight REAL NOT NULL DEFAULT 1.0,
                    mention_count INTEGER NOT NULL DEFAULT 1,
                    PRIMARY KEY (episode_id, entity_id),
                    FOREIGN KEY (episode_id) REFERENCES episodes(episode_id) ON DELETE CASCADE,
                    FOREIGN KEY (entity_id) REFERENCES entities(entity_id) ON DELETE CASCADE
                );

                CREATE TABLE IF NOT EXISTS claims_predictions (
                    claim_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    episode_id TEXT NOT NULL,
                    kind TEXT NOT NULL DEFAULT 'judgment',
                    statement TEXT NOT NULL,
                    falsifiable_condition TEXT NOT NULL DEFAULT '',
                    chapter_ts TEXT NOT NULL DEFAULT '',
                    valid_at TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'open',
                    resolved_by_episode_id TEXT NOT NULL DEFAULT '',
                    resolution_note TEXT NOT NULL DEFAULT '',
                    invalidated_at TEXT NOT NULL DEFAULT '',
                    superseded_by_claim_id INTEGER,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    FOREIGN KEY (episode_id) REFERENCES episodes(episode_id) ON DELETE CASCADE
                );

                CREATE TABLE IF NOT EXISTS metrics (
                    metric_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    episode_id TEXT NOT NULL,
                    metric_key TEXT NOT NULL,
                    entity_name TEXT NOT NULL DEFAULT '',
                    value_num REAL,
                    raw_value TEXT NOT NULL,
                    unit TEXT NOT NULL DEFAULT '',
                    period_label TEXT NOT NULL DEFAULT '',
                    source_url TEXT NOT NULL DEFAULT '',
                    valid_at TEXT NOT NULL,
                    invalidated_at TEXT NOT NULL DEFAULT '',
                    superseded_by_metric_id INTEGER,
                    FOREIGN KEY (episode_id) REFERENCES episodes(episode_id) ON DELETE CASCADE
                );

                CREATE TABLE IF NOT EXISTS episode_performance (
                    perf_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    episode_key TEXT NOT NULL,
                    bvid TEXT NOT NULL DEFAULT '',
                    platform TEXT NOT NULL DEFAULT 'bilibili',
                    snapshot_date TEXT NOT NULL,
                    views INTEGER NOT NULL DEFAULT 0,
                    likes INTEGER NOT NULL DEFAULT 0,
                    coins INTEGER NOT NULL DEFAULT 0,
                    favorites INTEGER NOT NULL DEFAULT 0,
                    danmaku INTEGER NOT NULL DEFAULT 0,
                    replies INTEGER NOT NULL DEFAULT 0,
                    shares INTEGER NOT NULL DEFAULT 0,
                    ctr REAL,
                    retention REAL,
                    avg_watch_sec REAL,
                    extra_json TEXT NOT NULL DEFAULT '{}',
                    note TEXT NOT NULL DEFAULT '',
                    recorded_at TEXT NOT NULL,
                    UNIQUE(episode_key, platform, snapshot_date)
                );

                CREATE INDEX IF NOT EXISTS idx_episode_performance_bvid
                    ON episode_performance(bvid);
                CREATE INDEX IF NOT EXISTS idx_episode_performance_ep_date
                    ON episode_performance(episode_key, snapshot_date DESC);

                CREATE VIRTUAL TABLE IF NOT EXISTS memory_fts USING fts5(
                    episode_id UNINDEXED,
                    title,
                    summary,
                    entities_text,
                    claims_text,
                    tokenize = 'unicode61'
                );
                """
            )
            self._migrate_schema(conn)

    @staticmethod
    def _migrate_schema(conn: sqlite3.Connection) -> None:
        """Idempotently migrate legacy SQLite databases (item granularity + bi-temporal columns)."""
        ep_cols = {str(r["name"]) for r in conn.execute("PRAGMA table_info(episodes)").fetchall()}
        if "item_index" not in ep_cols:
            conn.execute("ALTER TABLE episodes ADD COLUMN item_index INTEGER NOT NULL DEFAULT 0")
        if "item_title" not in ep_cols:
            conn.execute("ALTER TABLE episodes ADD COLUMN item_title TEXT NOT NULL DEFAULT ''")
        if "parent_episode_key" not in ep_cols:
            conn.execute("ALTER TABLE episodes ADD COLUMN parent_episode_key TEXT NOT NULL DEFAULT ''")
        if "status" not in ep_cols:
            conn.execute("ALTER TABLE episodes ADD COLUMN status TEXT NOT NULL DEFAULT 'published'")
        if "visual_profile_json" not in ep_cols:
            conn.execute("ALTER TABLE episodes ADD COLUMN visual_profile_json TEXT NOT NULL DEFAULT '{}'")
        conn.execute(
            """
            CREATE UNIQUE INDEX IF NOT EXISTS idx_episodes_show_num_item
            ON episodes(show_type, episode_num, item_index)
            WHERE episode_num IS NOT NULL
            """
        )

        claim_cols = {str(r["name"]) for r in conn.execute("PRAGMA table_info(claims_predictions)").fetchall()}
        if "invalidated_at" not in claim_cols:
            conn.execute("ALTER TABLE claims_predictions ADD COLUMN invalidated_at TEXT NOT NULL DEFAULT ''")
        if "superseded_by_claim_id" not in claim_cols:
            conn.execute("ALTER TABLE claims_predictions ADD COLUMN superseded_by_claim_id INTEGER")

        metric_cols = {str(r["name"]) for r in conn.execute("PRAGMA table_info(metrics)").fetchall()}
        if "invalidated_at" not in metric_cols:
            conn.execute("ALTER TABLE metrics ADD COLUMN invalidated_at TEXT NOT NULL DEFAULT ''")
        if "superseded_by_metric_id" not in metric_cols:
            conn.execute("ALTER TABLE metrics ADD COLUMN superseded_by_metric_id INTEGER")

        perf_cols = {str(r["name"]) for r in conn.execute("PRAGMA table_info(episode_performance)").fetchall()}
        if perf_cols:
            if "ctr" not in perf_cols:
                conn.execute("ALTER TABLE episode_performance ADD COLUMN ctr REAL")
            if "retention" not in perf_cols:
                conn.execute("ALTER TABLE episode_performance ADD COLUMN retention REAL")
            if "avg_watch_sec" not in perf_cols:
                conn.execute("ALTER TABLE episode_performance ADD COLUMN avg_watch_sec REAL")
            if "extra_json" not in perf_cols:
                conn.execute("ALTER TABLE episode_performance ADD COLUMN extra_json TEXT NOT NULL DEFAULT '{}'")
            if "note" not in perf_cols:
                conn.execute("ALTER TABLE episode_performance ADD COLUMN note TEXT NOT NULL DEFAULT ''")

    @staticmethod
    def normalize_show_type(show_type: str) -> str:
        raw = (show_type or "guancha").strip().lower()
        if raw in ("brief", "jianbao"):
            return "jianbao"
        return raw or "guancha"

    @staticmethod
    def normalize_episode_status(status: str) -> str:
        norm = (status or "published").strip().lower()
        if norm not in VALID_EPISODE_STATUSES:
            raise ValueError(
                f"Unsupported episode status: {status!r} (expected one of {', '.join(VALID_EPISODE_STATUSES)})"
            )
        return norm

    def upsert_episode(
        self,
        *,
        episode_id: str,
        show_type: str,
        title: str,
        published_at: str,
        episode_num: int | None = None,
        item_index: int = 0,
        item_title: str = "",
        parent_episode_key: str = "",
        bvid: str = "",
        status: str | None = None,
        duration_sec: float = 0.0,
        summary: str = "",
        chapters: list[dict[str, Any]] | None = None,
        visual_profile: dict[str, Any] | None = None,
        source_dir: str = "",
        clear_children: bool = True,
    ) -> dict[str, Any]:
        """Idempotently upsert an episode or single brief item. Preserves existing non-empty bvid, status, and visual_profile."""
        now = _utc_now_iso()
        norm_show = self.normalize_show_type(show_type)
        clean_title = title.strip()
        clean_item_title = (item_title or clean_title).strip()
        clean_parent = (parent_episode_key or episode_id).strip()
        with self._connect() as conn:
            prev = conn.execute(
                "SELECT bvid, status, visual_profile_json, created_at FROM episodes WHERE episode_id = ?",
                (episode_id,),
            ).fetchone()
            final_bvid = bvid.strip() or (str(prev["bvid"]) if prev else "")
            if status is not None:
                final_status = self.normalize_episode_status(status)
            elif prev and str(prev["status"] or "").strip():
                final_status = str(prev["status"]).strip().lower()
            else:
                final_status = "published"
            if visual_profile is not None:
                final_visual_profile_json = json.dumps(visual_profile, ensure_ascii=False)
            elif prev and str(prev["visual_profile_json"] or "").strip():
                final_visual_profile_json = str(prev["visual_profile_json"]).strip()
            else:
                final_visual_profile_json = "{}"
            created_at = str(prev["created_at"]) if prev else now
            conn.execute(
                """
                INSERT INTO episodes (
                    episode_id, show_type, episode_num, item_index, item_title, parent_episode_key,
                    title, published_at, bvid, status, duration_sec, summary, chapters_json,
                    visual_profile_json, source_dir, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(episode_id) DO UPDATE SET
                    show_type = excluded.show_type,
                    episode_num = excluded.episode_num,
                    item_index = excluded.item_index,
                    item_title = excluded.item_title,
                    parent_episode_key = excluded.parent_episode_key,
                    title = excluded.title,
                    published_at = excluded.published_at,
                    bvid = excluded.bvid,
                    status = excluded.status,
                    duration_sec = excluded.duration_sec,
                    summary = excluded.summary,
                    chapters_json = excluded.chapters_json,
                    visual_profile_json = excluded.visual_profile_json,
                    source_dir = excluded.source_dir,
                    updated_at = excluded.updated_at
                """,
                (
                    episode_id,
                    norm_show,
                    episode_num,
                    int(item_index),
                    clean_item_title,
                    clean_parent,
                    clean_title,
                    published_at,
                    final_bvid,
                    final_status,
                    float(duration_sec),
                    summary.strip(),
                    json.dumps(chapters or [], ensure_ascii=False),
                    final_visual_profile_json,
                    source_dir,
                    created_at,
                    now,
                ),
            )
            if clear_children:
                conn.execute("DELETE FROM episode_entities WHERE episode_id = ?", (episode_id,))
                conn.execute("DELETE FROM claims_predictions WHERE episode_id = ?", (episode_id,))
                conn.execute("DELETE FROM metrics WHERE episode_id = ?", (episode_id,))
                conn.execute("DELETE FROM memory_fts WHERE episode_id = ?", (episode_id,))
        return self.get_episode(episode_id) or {"episode_id": episode_id}

    def set_episode_bvid(self, episode_id: str, bvid: str) -> bool:
        now = _utc_now_iso()
        with self._connect() as conn:
            cur = conn.execute(
                "UPDATE episodes SET bvid = ?, updated_at = ? WHERE episode_id = ?",
                (bvid.strip(), now, episode_id),
            )
            return cur.rowcount > 0

    def set_episode_bvid_by_show_num(self, show_type: str, episode_num: int, bvid: str) -> int:
        """Batch-update bvid for all items belonging to `(show_type, episode_num)`."""
        now = _utc_now_iso()
        norm_show = self.normalize_show_type(show_type)
        aliases = ("jianbao", "brief") if norm_show == "jianbao" else (norm_show,)
        placeholders = ",".join("?" for _ in aliases)
        with self._connect() as conn:
            cur = conn.execute(
                f"UPDATE episodes SET bvid = ?, updated_at = ? WHERE show_type IN ({placeholders}) AND episode_num = ?",
                (bvid.strip(), now, *aliases, int(episode_num)),
            )
            return int(cur.rowcount)

    def set_episode_bvid_by_parent_key(
        self,
        parent_episode_key: str,
        bvid: str,
        *,
        status: str | None = "published",
    ) -> int:
        """Batch-update bvid (and optionally status) for all rows matching `parent_episode_key` or `episode_id`."""
        clean_key = (parent_episode_key or "").strip()
        clean_bvid = (bvid or "").strip()
        if not clean_key or not clean_bvid:
            return 0
        now = _utc_now_iso()
        with self._connect() as conn:
            if status is not None:
                norm_status = self.normalize_episode_status(status)
                cur = conn.execute(
                    """
                    UPDATE episodes
                    SET bvid = ?, status = ?, updated_at = ?
                    WHERE parent_episode_key = ? OR episode_id = ?
                    """,
                    (clean_bvid, norm_status, now, clean_key, clean_key),
                )
            else:
                cur = conn.execute(
                    """
                    UPDATE episodes
                    SET bvid = ?, updated_at = ?
                    WHERE parent_episode_key = ? OR episode_id = ?
                    """,
                    (clean_bvid, now, clean_key, clean_key),
                )
            return int(cur.rowcount)

    def set_episode_status(self, episode_id: str, status: str) -> bool:
        """Update status (e.g. 'published' / 'abandoned') for a single episode row."""
        norm_status = self.normalize_episode_status(status)
        now = _utc_now_iso()
        with self._connect() as conn:
            cur = conn.execute(
                "UPDATE episodes SET status = ?, updated_at = ? WHERE episode_id = ?",
                (norm_status, now, episode_id.strip()),
            )
            return cur.rowcount > 0

    def set_episode_status_by_show_num(self, show_type: str, episode_num: int, status: str) -> int:
        """Batch-update status for all items belonging to `(show_type, episode_num)`."""
        norm_status = self.normalize_episode_status(status)
        now = _utc_now_iso()
        norm_show = self.normalize_show_type(show_type)
        aliases = ("jianbao", "brief") if norm_show == "jianbao" else (norm_show,)
        placeholders = ",".join("?" for _ in aliases)
        with self._connect() as conn:
            cur = conn.execute(
                f"UPDATE episodes SET status = ?, updated_at = ? WHERE show_type IN ({placeholders}) AND episode_num = ?",
                (norm_status, now, *aliases, int(episode_num)),
            )
            return int(cur.rowcount)

    def upsert_entity(
        self,
        *,
        name: str,
        category: str = "concept",
        aliases: list[str] | None = None,
        seen_at: str | None = None,
    ) -> int:
        clean = name.strip()
        ts = seen_at or _utc_now_iso()
        with self._connect() as conn:
            row = conn.execute("SELECT entity_id, aliases_json, first_seen_at FROM entities WHERE name = ?", (clean,)).fetchone()
            if row:
                old_aliases = json.loads(row["aliases_json"] or "[]")
                merged = sorted({a.strip() for a in (old_aliases + (aliases or [])) if a and a.strip() and a.strip() != clean})
                conn.execute(
                    "UPDATE entities SET category = ?, aliases_json = ?, last_seen_at = ? WHERE entity_id = ?",
                    (category, json.dumps(merged, ensure_ascii=False), ts, row["entity_id"]),
                )
                return int(row["entity_id"])
            cur = conn.execute(
                "INSERT INTO entities (name, category, aliases_json, first_seen_at, last_seen_at) VALUES (?, ?, ?, ?, ?)",
                (clean, category, json.dumps(sorted(set(aliases or [])), ensure_ascii=False), ts, ts),
            )
            return int(cur.lastrowid)

    def link_episode_entity(self, episode_id: str, entity_id: int, *, weight: float = 1.0, mention_count: int = 1) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO episode_entities (episode_id, entity_id, weight, mention_count)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(episode_id, entity_id) DO UPDATE SET
                    weight = MAX(weight, excluded.weight),
                    mention_count = excluded.mention_count
                """,
                (episode_id, entity_id, float(weight), int(mention_count)),
            )

    def add_claim_prediction(
        self,
        *,
        episode_id: str,
        statement: str,
        kind: str = "prediction",
        falsifiable_condition: str = "",
        chapter_ts: str = "",
        valid_at: str | None = None,
        status: str = "open",
    ) -> int:
        now = _utc_now_iso()
        with self._connect() as conn:
            cur = conn.execute(
                """
                INSERT INTO claims_predictions (
                    episode_id, kind, statement, falsifiable_condition, chapter_ts,
                    valid_at, status, resolved_by_episode_id, resolution_note, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, '', '', ?, ?)
                """,
                (
                    episode_id,
                    kind,
                    statement.strip(),
                    falsifiable_condition.strip(),
                    chapter_ts.strip(),
                    valid_at or now[:10],
                    status,
                    now,
                    now,
                ),
            )
            return int(cur.lastrowid)

    def resolve_claim(
        self,
        claim_id: int,
        *,
        status: str,
        resolved_by_episode_id: str = "",
        resolution_note: str = "",
    ) -> dict[str, Any] | None:
        if status not in ("open", "verified", "falsified", "superseded"):
            raise ValueError(f"Unsupported claim status: {status}")
        now = _utc_now_iso()
        with self._connect() as conn:
            cur = conn.execute(
                """
                UPDATE claims_predictions
                SET status = ?, resolved_by_episode_id = ?, resolution_note = ?, updated_at = ?
                WHERE claim_id = ?
                """,
                (status, resolved_by_episode_id.strip(), resolution_note.strip(), now, int(claim_id)),
            )
            if cur.rowcount == 0:
                return None
            row = conn.execute("SELECT * FROM claims_predictions WHERE claim_id = ?", (int(claim_id),)).fetchone()
            return dict(row) if row else None

    def supersede_claim(
        self,
        old_claim_id: int,
        new_claim_id: int,
        *,
        resolved_by_episode_id: str = "",
        resolution_note: str = "",
    ) -> dict[str, Any] | None:
        """Non-destructively invalidate an older claim/prediction and link it to its replacement."""
        now = _utc_now_iso()
        with self._connect() as conn:
            cur = conn.execute(
                """
                UPDATE claims_predictions
                SET status = 'superseded',
                    invalidated_at = ?,
                    superseded_by_claim_id = ?,
                    resolved_by_episode_id = CASE WHEN ? != '' THEN ? ELSE resolved_by_episode_id END,
                    resolution_note = CASE WHEN ? != '' THEN ? ELSE resolution_note END,
                    updated_at = ?
                WHERE claim_id = ?
                """,
                (
                    now,
                    int(new_claim_id),
                    resolved_by_episode_id.strip(),
                    resolved_by_episode_id.strip(),
                    resolution_note.strip(),
                    resolution_note.strip(),
                    now,
                    int(old_claim_id),
                ),
            )
            if cur.rowcount == 0:
                return None
            row = conn.execute("SELECT * FROM claims_predictions WHERE claim_id = ?", (int(old_claim_id),)).fetchone()
            return dict(row) if row else None

    def supersede_metric(self, old_metric_id: int, new_metric_id: int) -> dict[str, Any] | None:
        """Non-destructively mark a prior metric baseline as superseded by a newer figure."""
        now = _utc_now_iso()
        with self._connect() as conn:
            cur = conn.execute(
                """
                UPDATE metrics
                SET invalidated_at = ?, superseded_by_metric_id = ?
                WHERE metric_id = ?
                """,
                (now, int(new_metric_id), int(old_metric_id)),
            )
            if cur.rowcount == 0:
                return None
            row = conn.execute("SELECT * FROM metrics WHERE metric_id = ?", (int(old_metric_id),)).fetchone()
            return dict(row) if row else None

    def add_metric(
        self,
        *,
        episode_id: str,
        metric_key: str,
        raw_value: str,
        value_num: float | None = None,
        unit: str = "",
        entity_name: str = "",
        period_label: str = "",
        source_url: str = "",
        valid_at: str | None = None,
        supersede_previous: bool = True,
    ) -> int:
        ts = valid_at or _utc_now_iso()[:10]
        now = _utc_now_iso()
        clean_key = metric_key.strip()
        clean_ent = entity_name.strip()
        with self._connect() as conn:
            cur = conn.execute(
                """
                INSERT INTO metrics (
                    episode_id, metric_key, entity_name, value_num, raw_value,
                    unit, period_label, source_url, valid_at, invalidated_at, superseded_by_metric_id
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, '', NULL)
                """,
                (
                    episode_id,
                    clean_key,
                    clean_ent,
                    value_num,
                    raw_value.strip(),
                    unit.strip(),
                    period_label.strip(),
                    source_url.strip(),
                    ts,
                ),
            )
            new_id = int(cur.lastrowid)
            if supersede_previous:
                conn.execute(
                    """
                    UPDATE metrics
                    SET invalidated_at = ?, superseded_by_metric_id = ?
                    WHERE metric_id != ?
                      AND episode_id != ?
                      AND metric_key = ?
                      AND entity_name = ?
                      AND invalidated_at = ''
                    """,
                    (now, new_id, new_id, episode_id, clean_key, clean_ent),
                )
            return new_id

    def rebuild_fts_for_episode(self, episode_id: str) -> None:
        """Refresh the FTS5 index row for one episode from its live tables."""
        with self._connect() as conn:
            ep = conn.execute("SELECT title, item_title, summary FROM episodes WHERE episode_id = ?", (episode_id,)).fetchone()
            if not ep:
                return
            ent_rows = conn.execute(
                """
                SELECT e.name, e.aliases_json
                FROM entities e
                JOIN episode_entities ee ON ee.entity_id = e.entity_id
                WHERE ee.episode_id = ?
                """,
                (episode_id,),
            ).fetchall()
            ent_tokens: list[str] = []
            for r in ent_rows:
                ent_tokens.append(str(r["name"]))
                ent_tokens.extend(json.loads(r["aliases_json"] or "[]"))

            claim_rows = conn.execute(
                "SELECT statement, falsifiable_condition FROM claims_predictions WHERE episode_id = ?",
                (episode_id,),
            ).fetchall()
            claims_text = " ".join(f"{r['statement']} {r['falsifiable_condition']}" for r in claim_rows)
            fts_title = str(ep["item_title"] or ep["title"] or "")

            conn.execute("DELETE FROM memory_fts WHERE episode_id = ?", (episode_id,))
            conn.execute(
                "INSERT INTO memory_fts (episode_id, title, summary, entities_text, claims_text) VALUES (?, ?, ?, ?, ?)",
                (episode_id, fts_title, str(ep["summary"]), " ".join(ent_tokens), claims_text),
            )

    def get_episode(self, episode_id: str) -> dict[str, Any] | None:
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM episodes WHERE episode_id = ?", (episode_id,)).fetchone()
            if not row:
                return None
            ep = dict(row)
            ep["chapters"] = json.loads(ep.pop("chapters_json", "[]") or "[]")
            raw_vp = ep.pop("visual_profile_json", "{}") or "{}"
            try:
                parsed_vp = json.loads(raw_vp)
                ep["visual_profile"] = parsed_vp if isinstance(parsed_vp, dict) else {}
            except Exception:
                ep["visual_profile"] = {}
            ep["entities"] = [
                dict(r)
                for r in conn.execute(
                    """
                    SELECT e.entity_id, e.name, e.category, ee.weight, ee.mention_count
                    FROM entities e
                    JOIN episode_entities ee ON ee.entity_id = e.entity_id
                    WHERE ee.episode_id = ?
                    ORDER BY ee.weight DESC, ee.mention_count DESC
                    """,
                    (episode_id,),
                ).fetchall()
            ]
            ep["claims"] = [
                dict(r)
                for r in conn.execute(
                    "SELECT * FROM claims_predictions WHERE episode_id = ? ORDER BY claim_id ASC",
                    (episode_id,),
                ).fetchall()
            ]
            ep["metrics"] = [
                dict(r)
                for r in conn.execute(
                    "SELECT * FROM metrics WHERE episode_id = ? ORDER BY metric_id ASC",
                    (episode_id,),
                ).fetchall()
            ]
            perf_key = str(ep.get("parent_episode_key") or ep["episode_id"])
            perf_row = conn.execute(
                """
                SELECT * FROM episode_performance
                WHERE episode_key = ? OR (bvid != '' AND bvid = ?)
                ORDER BY snapshot_date DESC, recorded_at DESC
                LIMIT 1
                """,
                (perf_key, str(ep.get("bvid") or "")),
            ).fetchone()
            ep["performance"] = self._hydrate_perf_row(perf_row) if perf_row else None
            return ep

    @staticmethod
    def _hydrate_perf_row(row: sqlite3.Row) -> dict[str, Any]:
        item = dict(row)
        try:
            item["extra"] = json.loads(item.pop("extra_json", "{}") or "{}")
        except Exception:
            item["extra"] = {}
        return item

    def record_episode_performance(
        self,
        *,
        episode_key: str = "",
        bvid: str = "",
        platform: str = "bilibili",
        snapshot_date: str | None = None,
        views: int = 0,
        play: int | None = None,
        likes: int = 0,
        coins: int = 0,
        favorites: int = 0,
        danmaku: int = 0,
        replies: int = 0,
        shares: int = 0,
        ctr: float | None = None,
        retention: float | None = None,
        avg_watch_sec: float | None = None,
        extra: dict[str, Any] | None = None,
        note: str = "",
    ) -> dict[str, Any]:
        """Idempotently record/update an episode's real platform performance snapshot."""
        clean_key = (episode_key or "").strip()
        clean_bvid = (bvid or "").strip()
        clean_platform = (platform or "bilibili").strip().lower() or "bilibili"
        day = (snapshot_date or _utc_now_iso()[:10]).strip()[:10]
        now = _utc_now_iso()
        final_views = int(play) if (play is not None and views == 0) else int(views or 0)

        with self._connect() as conn:
            if clean_key:
                ep_row = conn.execute(
                    """
                    SELECT episode_id, parent_episode_key, bvid
                    FROM episodes
                    WHERE episode_id = ? OR parent_episode_key = ?
                    LIMIT 1
                    """,
                    (clean_key, clean_key),
                ).fetchone()
                if ep_row:
                    parent = str(ep_row["parent_episode_key"] or "").strip()
                    clean_key = parent or str(ep_row["episode_id"])
                    if not clean_bvid and str(ep_row["bvid"] or "").strip():
                        clean_bvid = str(ep_row["bvid"]).strip()
            elif clean_bvid:
                ep_row = conn.execute(
                    """
                    SELECT episode_id, parent_episode_key
                    FROM episodes
                    WHERE bvid = ?
                    LIMIT 1
                    """,
                    (clean_bvid,),
                ).fetchone()
                if ep_row:
                    clean_key = str(ep_row["parent_episode_key"] or ep_row["episode_id"]).strip()
                else:
                    clean_key = clean_bvid
            else:
                raise ValueError("record_episode_performance requires episode_key or bvid")

            extra_json = json.dumps(extra or {}, ensure_ascii=False)
            conn.execute(
                """
                INSERT INTO episode_performance (
                    episode_key, bvid, platform, snapshot_date,
                    views, likes, coins, favorites, danmaku, replies, shares,
                    ctr, retention, avg_watch_sec, extra_json, note, recorded_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(episode_key, platform, snapshot_date) DO UPDATE SET
                    bvid = CASE WHEN excluded.bvid != '' THEN excluded.bvid ELSE episode_performance.bvid END,
                    views = excluded.views,
                    likes = excluded.likes,
                    coins = excluded.coins,
                    favorites = excluded.favorites,
                    danmaku = excluded.danmaku,
                    replies = excluded.replies,
                    shares = excluded.shares,
                    ctr = COALESCE(excluded.ctr, episode_performance.ctr),
                    retention = COALESCE(excluded.retention, episode_performance.retention),
                    avg_watch_sec = COALESCE(excluded.avg_watch_sec, episode_performance.avg_watch_sec),
                    extra_json = CASE WHEN excluded.extra_json != '{}' THEN excluded.extra_json ELSE episode_performance.extra_json END,
                    note = CASE WHEN excluded.note != '' THEN excluded.note ELSE episode_performance.note END,
                    recorded_at = excluded.recorded_at
                """,
                (
                    clean_key,
                    clean_bvid,
                    clean_platform,
                    day,
                    final_views,
                    int(likes or 0),
                    int(coins or 0),
                    int(favorites or 0),
                    int(danmaku or 0),
                    int(replies or 0),
                    int(shares or 0),
                    float(ctr) if ctr is not None else None,
                    float(retention) if retention is not None else None,
                    float(avg_watch_sec) if avg_watch_sec is not None else None,
                    extra_json,
                    note.strip(),
                    now,
                ),
            )
            row = conn.execute(
                """
                SELECT * FROM episode_performance
                WHERE episode_key = ? AND platform = ? AND snapshot_date = ?
                """,
                (clean_key, clean_platform, day),
            ).fetchone()
            return self._hydrate_perf_row(row) if row else {"episode_key": clean_key, "snapshot_date": day}

    def get_episode_performance(
        self,
        episode_key: str = "",
        *,
        bvid: str = "",
        platform: str = "bilibili",
        latest_only: bool = True,
    ) -> dict[str, Any] | list[dict[str, Any]] | None:
        clean_key = (episode_key or "").strip()
        clean_bvid = (bvid or "").strip()
        clean_platform = (platform or "bilibili").strip().lower() or "bilibili"
        with self._connect() as conn:
            if clean_key:
                ep_row = conn.execute(
                    "SELECT parent_episode_key, bvid FROM episodes WHERE episode_id = ? OR parent_episode_key = ? LIMIT 1",
                    (clean_key, clean_key),
                ).fetchone()
                if ep_row:
                    if str(ep_row["parent_episode_key"] or "").strip():
                        clean_key = str(ep_row["parent_episode_key"]).strip()
                    if not clean_bvid and str(ep_row["bvid"] or "").strip():
                        clean_bvid = str(ep_row["bvid"]).strip()

            if clean_key and clean_bvid:
                rows = conn.execute(
                    """
                    SELECT * FROM episode_performance
                    WHERE platform = ? AND (episode_key = ? OR bvid = ?)
                    ORDER BY snapshot_date DESC, recorded_at DESC
                    """,
                    (clean_platform, clean_key, clean_bvid),
                ).fetchall()
            elif clean_key:
                rows = conn.execute(
                    """
                    SELECT * FROM episode_performance
                    WHERE platform = ? AND episode_key = ?
                    ORDER BY snapshot_date DESC, recorded_at DESC
                    """,
                    (clean_platform, clean_key),
                ).fetchall()
            elif clean_bvid:
                rows = conn.execute(
                    """
                    SELECT * FROM episode_performance
                    WHERE platform = ? AND bvid = ?
                    ORDER BY snapshot_date DESC, recorded_at DESC
                    """,
                    (clean_platform, clean_bvid),
                ).fetchall()
            else:
                return None if latest_only else []

        hydrated = [self._hydrate_perf_row(r) for r in rows]
        if latest_only:
            return hydrated[0] if hydrated else None
        return hydrated

    def list_episode_performance(
        self,
        *,
        platform: str | None = None,
        latest_per_episode: bool = True,
    ) -> list[dict[str, Any]]:
        """List recorded episode performance snapshots enriched with episode metadata."""
        with self._connect() as conn:
            params: list[Any] = []
            where_clause = ""
            if platform:
                where_clause = "WHERE p.platform = ?"
                params.append(platform.strip().lower())
            rows = conn.execute(
                f"""
                SELECT p.*,
                       (
                           SELECT e.show_type FROM episodes e
                           WHERE e.parent_episode_key = p.episode_key
                              OR e.episode_id = p.episode_key
                              OR (p.bvid != '' AND e.bvid = p.bvid)
                           LIMIT 1
                       ) AS show_type,
                       (
                           SELECT e.episode_num FROM episodes e
                           WHERE e.parent_episode_key = p.episode_key
                              OR e.episode_id = p.episode_key
                              OR (p.bvid != '' AND e.bvid = p.bvid)
                           LIMIT 1
                       ) AS episode_num,
                       (
                           SELECT e.title FROM episodes e
                           WHERE e.parent_episode_key = p.episode_key
                              OR e.episode_id = p.episode_key
                              OR (p.bvid != '' AND e.bvid = p.bvid)
                           LIMIT 1
                       ) AS episode_title
                FROM episode_performance p
                {where_clause}
                ORDER BY p.snapshot_date DESC, p.recorded_at DESC
                """,
                params,
            ).fetchall()

        items = [self._hydrate_perf_row(r) for r in rows]
        if not latest_per_episode:
            return items
        seen: set[tuple[str, str]] = set()
        latest: list[dict[str, Any]] = []
        for it in items:
            k = (str(it["episode_key"]), str(it["platform"]))
            if k in seen:
                continue
            seen.add(k)
            latest.append(it)
        return latest

    def sync_bilibili_analytics(
        self,
        analytics_source: dict[str, Any] | Path,
        *,
        snapshot_date: str | None = None,
        include_unmatched: bool = False,
    ) -> dict[str, Any]:
        """Sync a Bilibili analytics snapshot (dict or analytics_history.json path) into episode_performance."""
        if isinstance(analytics_source, Path):
            payload = json.loads(analytics_source.read_text(encoding="utf-8"))
        else:
            payload = analytics_source

        day = snapshot_date
        archives: list[dict[str, Any]] = []
        if isinstance(payload, dict) and isinstance(payload.get("days"), dict):
            days_map = payload["days"]
            if day and day in days_map:
                snap = days_map[day]
            elif days_map:
                day = sorted(days_map.keys())[-1]
                snap = days_map[day]
            else:
                snap = {}
            archives = list(snap.get("archives") or [])
        elif isinstance(payload, dict):
            archives = list(payload.get("archives") or [])
            if not day:
                pulled = str(payload.get("pulled_at") or "").strip()
                day = pulled[:10] if len(pulled) >= 10 else _utc_now_iso()[:10]
        day = (day or _utc_now_iso()[:10])[:10]

        with self._connect() as conn:
            ep_rows = conn.execute(
                """
                SELECT episode_id, parent_episode_key, bvid, show_type, episode_num, title
                FROM episodes
                WHERE TRIM(COALESCE(bvid, '')) != ''
                """
            ).fetchall()
        bvid_to_ep: dict[str, dict[str, Any]] = {}
        for r in ep_rows:
            bv = str(r["bvid"]).strip()
            if bv and bv not in bvid_to_ep:
                bvid_to_ep[bv] = dict(r)

        synced: list[dict[str, Any]] = []
        unmatched: list[dict[str, Any]] = []
        for arc in archives:
            if not isinstance(arc, dict):
                continue
            bv = str(arc.get("bvid") or "").strip()
            ep_meta = bvid_to_ep.get(bv) if bv else None
            if ep_meta is None and not (include_unmatched and bv):
                unmatched.append({"bvid": bv, "title": str(arc.get("title") or "")})
                continue
            ep_key = (
                str(ep_meta["parent_episode_key"] or ep_meta["episode_id"])
                if ep_meta is not None
                else bv
            )
            views_val = arc.get("views", arc.get("view", arc.get("play", 0)))
            extra_data: dict[str, Any] = {}
            for k in ("title", "state_desc", "ptime"):
                if arc.get(k) not in (None, ""):
                    extra_data[k] = arc[k]
            rec = self.record_episode_performance(
                episode_key=ep_key,
                bvid=bv,
                platform="bilibili",
                snapshot_date=day,
                views=int(views_val or 0),
                likes=int(arc.get("likes", arc.get("like", 0)) or 0),
                coins=int(arc.get("coins", arc.get("coin", 0)) or 0),
                favorites=int(arc.get("favorites", arc.get("favorite", 0)) or 0),
                danmaku=int(arc.get("danmaku", 0) or 0),
                replies=int(arc.get("replies", arc.get("reply", 0)) or 0),
                shares=int(arc.get("shares", arc.get("share", 0)) or 0),
                ctr=float(arc["ctr"]) if arc.get("ctr") is not None else None,
                retention=float(arc["retention"]) if arc.get("retention") is not None else None,
                avg_watch_sec=float(arc["avg_watch_sec"]) if arc.get("avg_watch_sec") is not None else None,
                extra=extra_data,
            )
            synced.append(rec)

        return {
            "ok": True,
            "snapshot_date": day,
            "total_archives": len(archives),
            "synced_count": len(synced),
            "unmatched_count": len(unmatched),
            "synced": synced,
            "unmatched_archives": unmatched,
        }

    def get_recent_visual_profiles(
        self,
        show_type: str = "guancha",
        limit: int = 3,
    ) -> list[dict[str, Any]]:
        """Return recent episodes with non-empty visual profiles ordered newest-first."""
        max_items = max(0, int(limit))
        if max_items == 0:
            return []
        norm_show = self.normalize_show_type(show_type)
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT episode_id, episode_num, title, published_at, status, visual_profile_json
                FROM episodes
                WHERE show_type = ?
                  AND COALESCE(status, 'published') != 'abandoned'
                  AND TRIM(COALESCE(visual_profile_json, '')) NOT IN ('', '{}', 'null')
                ORDER BY published_at DESC, COALESCE(episode_num, -1) DESC, episode_id DESC
                """,
                (norm_show,),
            ).fetchall()

        results: list[dict[str, Any]] = []
        for r in rows:
            try:
                vp = json.loads(str(r["visual_profile_json"] or "{}"))
            except Exception:
                continue
            if not isinstance(vp, dict) or not vp:
                continue
            has_signal = any(
                bool(vp.get(k))
                for k in (
                    "opening_style",
                    "hero_motif",
                    "remotion_mix",
                    "card_type_mix",
                    "custom_svg_count",
                    "real_media_count",
                )
            )
            if not has_signal:
                continue
            results.append(
                {
                    "episode_id": str(r["episode_id"]),
                    "episode_num": r["episode_num"],
                    "title": str(r["title"] or ""),
                    "published_at": str(r["published_at"] or ""),
                    "visual_profile": vp,
                }
            )
            if len(results) >= max_items:
                break
        return results

    def list_episodes(
        self,
        *,
        show_type: str | None = None,
        status: str | None = None,
        include_abandoned: bool = True,
    ) -> list[dict[str, Any]]:
        clauses: list[str] = []
        params: list[Any] = []
        if show_type:
            clauses.append("show_type = ?")
            params.append(show_type)
        if status is not None:
            clauses.append("COALESCE(status, 'published') = ?")
            params.append(self.normalize_episode_status(status))
        elif not include_abandoned:
            clauses.append("COALESCE(status, 'published') != 'abandoned'")
        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        with self._connect() as conn:
            rows = conn.execute(
                f"SELECT episode_id FROM episodes {where_sql} ORDER BY published_at DESC, episode_id DESC",
                params,
            ).fetchall()
        out: list[dict[str, Any]] = []
        for r in rows:
            ep = self.get_episode(str(r["episode_id"]))
            if ep:
                out.append(ep)
        return out

    def list_claims(self, *, status: str = "open", include_abandoned: bool = False) -> list[dict[str, Any]]:
        clauses: list[str] = []
        params: list[Any] = []
        if status != "all":
            clauses.append("c.status = ?")
            params.append(status)
        if not include_abandoned:
            clauses.append("COALESCE(e.status, 'published') != 'abandoned'")
        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        with self._connect() as conn:
            rows = conn.execute(
                f"""
                SELECT c.*, e.show_type, e.episode_num, e.title AS episode_title, e.bvid, e.published_at, e.status AS episode_status
                FROM claims_predictions c
                JOIN episodes e ON e.episode_id = c.episode_id
                {where_sql}
                ORDER BY e.published_at DESC, c.claim_id ASC
                """,
                params,
            ).fetchall()
        return [dict(r) for r in rows]

    def fts_search_episode_ids(self, terms: list[str], *, limit: int = 20) -> dict[str, float]:
        """Run FTS5 OR search across cleaned tokens; returns {episode_id: normalized_score}."""
        clean_terms = [t.replace('"', "").strip() for t in terms if len(t.strip()) >= 2]
        if not clean_terms:
            return {}
        fts_query = " OR ".join(f'"{t}"' for t in clean_terms[:18])
        scores: dict[str, float] = {}
        try:
            with self._connect() as conn:
                rows = conn.execute(
                    "SELECT episode_id, bm25(memory_fts) AS rank FROM memory_fts WHERE memory_fts MATCH ? ORDER BY rank LIMIT ?",
                    (fts_query, int(limit)),
                ).fetchall()
            for r in rows:
                # bm25 in SQLite is negative (more negative = better match)
                raw = float(r["rank"])
                scores[str(r["episode_id"])] = round(1.0 / (1.0 + max(0.0, raw + 10.0)), 4)
        except sqlite3.OperationalError:
            return {}
        return scores

    @staticmethod
    def build_set_bvid_command(
        *,
        show_type: str,
        episode_num: int | None,
        episode_id: str,
        bvid_placeholder: str = "<BV号>",
    ) -> str:
        """Build an exact copy-pasteable `citeline memory set-bvid` command for a missing-bvid episode."""
        if episode_num is not None:
            norm_show = ChannelMemoryStore.normalize_show_type(show_type)
            return f"citeline memory set-bvid --show {norm_show} --episode-num {int(episode_num)} --bvid {bvid_placeholder}"
        return f"citeline memory set-bvid --episode-id {episode_id} --bvid {bvid_placeholder}"

    @staticmethod
    def format_missing_bvid_reminder(missing_bvid: list[dict[str, Any]]) -> str:
        """Render a concise, copy-pasteable reminder block for episodes missing Bilibili BV IDs."""
        if not missing_bvid:
            return ""
        lines = [
            f"⚠️ 检测到 {len(missing_bvid)} 期尚未补录 B 站 BV 号，请复制执行以下命令补录：",
        ]
        for item in missing_bvid:
            show_cn = "引线观察" if item.get("show_type") == "guancha" else "引线简报"
            ep_num = item.get("episode_num")
            label = f"{show_cn} 第{ep_num}期" if ep_num is not None else str(item.get("parent_episode_key") or item.get("episode_id"))
            pub = item.get("published_at") or "-"
            cnt = int(item.get("item_count", 1))
            lines.append(f"  - [{label}] ({pub}, {cnt}条) -> {item['fix_command']}")
        return "\n".join(lines)

    def stats(self) -> dict[str, Any]:
        with self._connect() as conn:
            by_show_rows = conn.execute(
                "SELECT show_type, COUNT(*) AS cnt FROM episodes GROUP BY show_type"
            ).fetchall()
            episodes_by_show = {str(r["show_type"]): int(r["cnt"]) for r in by_show_rows}
            missing_rows = conn.execute(
                """
                SELECT show_type, episode_num,
                       CASE WHEN parent_episode_key != '' THEN parent_episode_key ELSE episode_id END AS ep_key,
                       MIN(episode_id) AS sample_episode_id,
                       MIN(title) AS sample_title,
                       COUNT(*) AS item_count,
                       MAX(published_at) AS published_at
                FROM episodes
                WHERE TRIM(COALESCE(bvid, '')) = ''
                  AND COALESCE(status, 'published') != 'abandoned'
                GROUP BY show_type, episode_num, ep_key
                ORDER BY published_at DESC, ep_key ASC
                """
            ).fetchall()
            abandoned_count = int(
                conn.execute(
                    "SELECT COUNT(*) FROM episodes WHERE COALESCE(status, 'published') = 'abandoned'"
                ).fetchone()[0]
            )
            missing_bvid: list[dict[str, Any]] = []
            for r in missing_rows:
                show_type = str(r["show_type"])
                ep_num = r["episode_num"]
                ep_key = str(r["ep_key"])
                sample_eid = str(r["sample_episode_id"])
                fix_cmd = self.build_set_bvid_command(
                    show_type=show_type,
                    episode_num=ep_num,
                    episode_id=sample_eid,
                )
                missing_bvid.append(
                    {
                        "show_type": show_type,
                        "episode_num": ep_num,
                        "parent_episode_key": ep_key,
                        "episode_id": sample_eid,
                        "title": str(r["sample_title"] or ""),
                        "item_count": int(r["item_count"]),
                        "published_at": str(r["published_at"] or ""),
                        "fix_command": fix_cmd,
                    }
                )
            fix_commands = [item["fix_command"] for item in missing_bvid]
            reminder_text = self.format_missing_bvid_reminder(missing_bvid)
            return {
                "db_path": str(self.db_path),
                "episodes": int(conn.execute("SELECT COUNT(*) FROM episodes").fetchone()[0]),
                "episodes_by_show": episodes_by_show,
                "abandoned_episodes": abandoned_count,
                "missing_bvid_episodes_count": len(missing_bvid),
                "missing_bvid_episodes": missing_bvid,
                "missing_bvid_fix_commands": fix_commands,
                "missing_bvid_reminder": reminder_text,
                "entities": int(conn.execute("SELECT COUNT(*) FROM entities").fetchone()[0]),
                "claims_total": int(conn.execute("SELECT COUNT(*) FROM claims_predictions").fetchone()[0]),
                "claims_open": int(
                    conn.execute("SELECT COUNT(*) FROM claims_predictions WHERE status = 'open'").fetchone()[0]
                ),
                "claims_superseded": int(
                    conn.execute("SELECT COUNT(*) FROM claims_predictions WHERE status = 'superseded'").fetchone()[0]
                ),
                "metrics": int(conn.execute("SELECT COUNT(*) FROM metrics").fetchone()[0]),
                "metrics_active": int(
                    conn.execute("SELECT COUNT(*) FROM metrics WHERE invalidated_at = ''").fetchone()[0]
                ),
                "performance_records": int(conn.execute("SELECT COUNT(*) FROM episode_performance").fetchone()[0]),
                "performance_episodes": int(
                    conn.execute("SELECT COUNT(DISTINCT episode_key) FROM episode_performance").fetchone()[0]
                ),
            }
