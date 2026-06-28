"""
SQLite-backed persistent memory for Titan.

Stores action history, UI element metadata, and reusable task patterns.
All I/O uses the stdlib — no ORM.
"""

import json
import logging
import sqlite3
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# SQL schema
# ---------------------------------------------------------------------------

_DDL = """
CREATE TABLE IF NOT EXISTS actions (
    id              TEXT PRIMARY KEY,
    timestamp       TEXT DEFAULT CURRENT_TIMESTAMP,
    user_input      TEXT,
    plan            TEXT,
    steps_executed  INTEGER,
    success         INTEGER,
    duration_ms     INTEGER,
    errors          TEXT,
    cache_hit       INTEGER DEFAULT 0
);

CREATE TABLE IF NOT EXISTS elements (
    id              TEXT PRIMARY KEY,
    timestamp       TEXT DEFAULT CURRENT_TIMESTAMP,
    app             TEXT,
    element_type    TEXT,
    title           TEXT,
    selector        TEXT,
    ax_role         TEXT,
    last_used       TEXT,
    use_count       INTEGER DEFAULT 0
);

CREATE TABLE IF NOT EXISTS patterns (
    id              TEXT PRIMARY KEY,
    goal            TEXT,
    pattern_steps   TEXT,
    success_rate    REAL DEFAULT 0.0,
    last_used       TEXT,
    user_rating     INTEGER DEFAULT 0,
    cache_hits      INTEGER DEFAULT 0
);
"""


# ---------------------------------------------------------------------------
# Helper
# ---------------------------------------------------------------------------

def _now_iso() -> str:
    return datetime.now(tz=timezone.utc).isoformat()


def _row_to_dict(cursor: sqlite3.Cursor, row: sqlite3.Row) -> Dict[str, Any]:
    """Convert a sqlite3.Row to a plain dict."""
    return {desc[0]: row[idx] for idx, desc in enumerate(cursor.description)}


# ---------------------------------------------------------------------------
# TitanMemory
# ---------------------------------------------------------------------------

class TitanMemory:
    """
    Persistent store for Titan agent state.

    The database file is created (including parent directories) automatically
    on first use.  All methods open a fresh connection per call so the object
    is safe to share across threads.
    """

    def __init__(self, db_path: str = "~/.titan/memory.db") -> None:
        self._db_path = Path(db_path).expanduser().resolve()
        self._db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_schema()
        logger.info("TitanMemory initialised at %s", self._db_path)

    @property
    def db_path(self) -> str:
        return str(self._db_path)

    # ------------------------------------------------------------------
    # Schema bootstrap
    # ------------------------------------------------------------------

    def _init_schema(self) -> None:
        with self._connect() as conn:
            conn.executescript(_DDL)
            conn.commit()

    # ------------------------------------------------------------------
    # Actions
    # ------------------------------------------------------------------

    def log_action(
        self,
        action_id: str,
        user_input: str,
        plan_json: str,
        steps: int,
        success: bool,
        duration_ms: int,
        errors=None,
        cache_hit: bool = False,
    ) -> None:
        """Persist a completed (or failed) action execution record."""
        sql = """
        INSERT INTO actions
            (id, timestamp, user_input, plan, steps_executed, success,
             duration_ms, errors, cache_hit)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        """
        if isinstance(errors, list):
            errors_str = json.dumps(errors)
        elif errors is None:
            errors_str = ""
        else:
            errors_str = str(errors)

        params = (
            action_id,
            _now_iso(),
            user_input,
            plan_json,
            steps,
            int(success),
            duration_ms,
            errors_str,
            int(cache_hit),
        )
        try:
            with self._connect() as conn:
                conn.execute(sql, params)
                conn.commit()
            logger.debug("TitanMemory: logged action %s", action_id)
        except sqlite3.Error as exc:
            logger.error("TitanMemory.log_action failed: %s", exc)

    def get_recent_actions(self, limit: int = 10) -> List[Dict[str, Any]]:
        """Return the most recent *limit* action records, newest first."""
        sql = "SELECT * FROM actions ORDER BY timestamp DESC LIMIT ?"
        try:
            with self._connect() as conn:
                cur = conn.execute(sql, (limit,))
                rows = cur.fetchall()
                return [_row_to_dict(cur, r) for r in rows]
        except sqlite3.Error as exc:
            logger.error("TitanMemory.get_recent_actions failed: %s", exc)
            return []

    # ------------------------------------------------------------------
    # Patterns
    # ------------------------------------------------------------------

    def find_similar_patterns(self, goal: str) -> List[Dict[str, Any]]:
        """
        Return patterns whose goal contains any word from *goal*.

        Uses a simple LIKE search — sufficient for local heuristic matching.
        """
        words = [w for w in goal.split() if len(w) > 3]
        if not words:
            words = [goal]

        results: List[Dict[str, Any]] = []
        seen_ids: set = set()

        sql = "SELECT * FROM patterns WHERE goal LIKE ? ORDER BY success_rate DESC LIMIT 5"
        try:
            with self._connect() as conn:
                for word in words:
                    cur = conn.execute(sql, (f"%{word}%",))
                    for row in cur.fetchall():
                        row_dict = _row_to_dict(cur, row)
                        if row_dict["id"] not in seen_ids:
                            seen_ids.add(row_dict["id"])
                            results.append(row_dict)
        except sqlite3.Error as exc:
            logger.error("TitanMemory.find_similar_patterns failed: %s", exc)

        return results

    def upsert_pattern(self, goal: str, steps_json: str, success_rate: float) -> None:
        """Insert or replace a task pattern record."""
        # Use a stable ID derived from the goal text so re-runs update in place.
        pattern_id = str(uuid.uuid5(uuid.NAMESPACE_URL, goal))

        sql = """
        INSERT OR REPLACE INTO patterns
            (id, goal, pattern_steps, success_rate, last_used)
        VALUES (?, ?, ?, ?, ?)
        """
        params = (pattern_id, goal, steps_json, success_rate, _now_iso())
        try:
            with self._connect() as conn:
                conn.execute(sql, params)
                conn.commit()
            logger.debug("TitanMemory: upserted pattern for goal '%s'", goal)
        except sqlite3.Error as exc:
            logger.error("TitanMemory.upsert_pattern failed: %s", exc)

    # ------------------------------------------------------------------
    # Elements
    # ------------------------------------------------------------------

    def log_element(
        self,
        app: str,
        element_type: str,
        title: str,
        selector: str,
        ax_role: str,
    ) -> None:
        """
        Upsert a UI element into the elements table.

        If a record with the same (app, selector) exists, increment use_count
        and update last_used; otherwise insert a new row.
        """
        element_id = str(uuid.uuid5(uuid.NAMESPACE_URL, f"{app}:{selector}"))
        now = _now_iso()

        # Try update first; if no row was modified, insert.
        update_sql = """
        UPDATE elements
        SET last_used = ?, use_count = use_count + 1,
            title = ?, ax_role = ?, element_type = ?
        WHERE id = ?
        """
        insert_sql = """
        INSERT INTO elements
            (id, timestamp, app, element_type, title, selector, ax_role, last_used, use_count)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, 1)
        """
        try:
            with self._connect() as conn:
                cur = conn.execute(
                    update_sql, (now, title, ax_role, element_type, element_id)
                )
                if cur.rowcount == 0:
                    conn.execute(
                        insert_sql,
                        (element_id, now, app, element_type, title, selector, ax_role, now),
                    )
                conn.commit()
            logger.debug("TitanMemory: logged element '%s' in '%s'", selector, app)
        except sqlite3.Error as exc:
            logger.error("TitanMemory.log_element failed: %s", exc)

    # ------------------------------------------------------------------
    # Internal
    # ------------------------------------------------------------------

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self._db_path), timeout=10)
        conn.row_factory = sqlite3.Row
        return conn
