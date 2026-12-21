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
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator

DEFAULT_MEMORY_DB = Path("data/memory/channel_memory.db")


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


class ChannelMemoryStore:
    """Bi-temporal episodic memory store backed by local SQLite + FTS5."""

    def __init__(self, db_path: Path | None = None) -> None:
        self.db_path = Path(db_path) if db_path is not None else DEFAULT_MEMORY_DB
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_schema()

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(str(self.db_path))
        conn.row_factory = sqlite3.Row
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
                    duration_sec REAL NOT NULL DEFAULT 0.0,
                    summary TEXT NOT NULL DEFAULT '',
                    chapters_json TEXT NOT NULL DEFAULT '[]',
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

    @staticmethod
    def normalize_show_type(show_type: str) -> str:
        raw = (show_type or "guancha").strip().lower()
        if raw in ("brief", "jianbao"):
            return "jianbao"
        return raw or "guancha"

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
        duration_sec: float = 0.0,
        summary: str = "",
        chapters: list[dict[str, Any]] | None = None,
        source_dir: str = "",
        clear_children: bool = True,
    ) -> dict[str, Any]:
        """Idempotently upsert an episode or single brief item. Preserves existing non-empty bvid."""
        now = _utc_now_iso()
        norm_show = self.normalize_show_type(show_type)
        clean_title = title.strip()
        clean_item_title = (item_title or clean_title).strip()
        clean_parent = (parent_episode_key or episode_id).strip()
        with self._connect() as conn:
            prev = conn.execute(
                "SELECT bvid, created_at FROM episodes WHERE episode_id = ?",
                (episode_id,),
            ).fetchone()
            final_bvid = bvid.strip() or (str(prev["bvid"]) if prev else "")
            created_at = str(prev["created_at"]) if prev else now
            conn.execute(
                """
                INSERT INTO episodes (
                    episode_id, show_type, episode_num, item_index, item_title, parent_episode_key,
                    title, published_at, bvid, duration_sec, summary, chapters_json, source_dir,
                    created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(episode_id) DO UPDATE SET
                    show_type = excluded.show_type,
                    episode_num = excluded.episode_num,
                    item_index = excluded.item_index,
                    item_title = excluded.item_title,
                    parent_episode_key = excluded.parent_episode_key,
                    title = excluded.title,
                    published_at = excluded.published_at,
                    bvid = excluded.bvid,
                    duration_sec = excluded.duration_sec,
                    summary = excluded.summary,
                    chapters_json = excluded.chapters_json,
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
                    float(duration_sec),
                    summary.strip(),
                    json.dumps(chapters or [], ensure_ascii=False),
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
            return ep

    def list_episodes(self, *, show_type: str | None = None) -> list[dict[str, Any]]:
        with self._connect() as conn:
            if show_type:
                rows = conn.execute(
                    "SELECT episode_id FROM episodes WHERE show_type = ? ORDER BY published_at DESC, episode_id DESC",
                    (show_type,),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT episode_id FROM episodes ORDER BY published_at DESC, episode_id DESC"
                ).fetchall()
        out: list[dict[str, Any]] = []
        for r in rows:
            ep = self.get_episode(str(r["episode_id"]))
            if ep:
                out.append(ep)
        return out

    def list_claims(self, *, status: str = "open") -> list[dict[str, Any]]:
        with self._connect() as conn:
            if status == "all":
                rows = conn.execute(
                    """
                    SELECT c.*, e.show_type, e.episode_num, e.title AS episode_title, e.bvid, e.published_at
                    FROM claims_predictions c
                    JOIN episodes e ON e.episode_id = c.episode_id
                    ORDER BY e.published_at DESC, c.claim_id ASC
                    """
                ).fetchall()
            else:
                rows = conn.execute(
                    """
                    SELECT c.*, e.show_type, e.episode_num, e.title AS episode_title, e.bvid, e.published_at
                    FROM claims_predictions c
                    JOIN episodes e ON e.episode_id = c.episode_id
                    WHERE c.status = ?
                    ORDER BY e.published_at DESC, c.claim_id ASC
                    """,
                    (status,),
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
                       COUNT(*) AS item_count,
                       MAX(published_at) AS published_at
                FROM episodes
                WHERE TRIM(COALESCE(bvid, '')) = ''
                GROUP BY show_type, episode_num, ep_key
                ORDER BY published_at DESC, ep_key ASC
                """
            ).fetchall()
            missing_bvid = [
                {
                    "show_type": str(r["show_type"]),
                    "episode_num": r["episode_num"],
                    "parent_episode_key": str(r["ep_key"]),
                    "item_count": int(r["item_count"]),
                    "published_at": str(r["published_at"] or ""),
                }
                for r in missing_rows
            ]
            return {
                "db_path": str(self.db_path),
                "episodes": int(conn.execute("SELECT COUNT(*) FROM episodes").fetchone()[0]),
                "episodes_by_show": episodes_by_show,
                "missing_bvid_episodes_count": len(missing_bvid),
                "missing_bvid_episodes": missing_bvid,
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
            }
