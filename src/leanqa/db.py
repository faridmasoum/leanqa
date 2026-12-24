"""SQLite persistence. Small, dependency-free repository layer over the stdlib driver."""

from __future__ import annotations

import json
import logging
import os
import sqlite3
import threading
import time
import uuid
from collections.abc import Iterable
from pathlib import Path
from typing import Any

from .config import PRIVATE_FILE_MODE, restrict_mode

logger = logging.getLogger("leanqa.db")

SCHEMA = """
CREATE TABLE IF NOT EXISTS projects (
    id TEXT PRIMARY KEY, name TEXT NOT NULL, path TEXT NOT NULL, base_url TEXT DEFAULT '',
    start_command TEXT DEFAULT '', settings TEXT DEFAULT '{}', analysis TEXT DEFAULT '{}',
    created_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS scenarios (
    id TEXT PRIMARY KEY, project_id TEXT NOT NULL, name TEXT NOT NULL, source TEXT NOT NULL,
    enabled INTEGER DEFAULT 1, yaml TEXT NOT NULL, origin TEXT DEFAULT '', created_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_scenarios_project ON scenarios(project_id);
CREATE TABLE IF NOT EXISTS runs (
    id TEXT PRIMARY KEY, project_id TEXT NOT NULL, status TEXT NOT NULL, options TEXT DEFAULT '{}',
    summary TEXT DEFAULT '{}', error TEXT DEFAULT '', created_at REAL NOT NULL,
    started_at REAL, finished_at REAL, owner TEXT DEFAULT '', reason TEXT DEFAULT '', plan TEXT DEFAULT '[]',
    build TEXT DEFAULT '{}'
);
CREATE INDEX IF NOT EXISTS ix_runs_project ON runs(project_id);
CREATE TABLE IF NOT EXISTS results (
    id TEXT PRIMARY KEY, run_id TEXT NOT NULL, scenario_id TEXT DEFAULT '', name TEXT NOT NULL,
    source TEXT DEFAULT '', status TEXT NOT NULL, duration_ms INTEGER DEFAULT 0,
    steps TEXT DEFAULT '[]', error TEXT DEFAULT '', host TEXT DEFAULT '', checks TEXT DEFAULT '[]'
);
CREATE INDEX IF NOT EXISTS ix_results_run ON results(run_id);
CREATE TABLE IF NOT EXISTS issues (
    id TEXT PRIMARY KEY, run_id TEXT NOT NULL, project_id TEXT NOT NULL, scenario TEXT DEFAULT '',
    severity TEXT NOT NULL, kind TEXT NOT NULL, title TEXT NOT NULL, description TEXT DEFAULT '',
    url TEXT DEFAULT '', screenshot TEXT DEFAULT '', details TEXT DEFAULT '{}',
    fingerprint TEXT NOT NULL, status TEXT DEFAULT 'open', created_at REAL NOT NULL,
    rule TEXT DEFAULT '', stable TEXT DEFAULT '', ref TEXT DEFAULT ''
);
CREATE INDEX IF NOT EXISTS ix_issues_run ON issues(run_id);
CREATE INDEX IF NOT EXISTS ix_issues_ref ON issues(project_id, ref);
CREATE TABLE IF NOT EXISTS baseline (
    project_id TEXT NOT NULL, stable TEXT NOT NULL, rule TEXT DEFAULT '', severity TEXT DEFAULT '',
    title TEXT DEFAULT '', url TEXT DEFAULT '', run_id TEXT DEFAULT '', accepted_at REAL NOT NULL,
    PRIMARY KEY (project_id, stable)
);
CREATE INDEX IF NOT EXISTS ix_issues_project ON issues(project_id);
CREATE TABLE IF NOT EXISTS events (
    seq INTEGER PRIMARY KEY AUTOINCREMENT, run_id TEXT NOT NULL, ts REAL NOT NULL, data TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_events_run ON events(run_id);
CREATE TABLE IF NOT EXISTS permissions (
    id TEXT PRIMARY KEY, project_id TEXT NOT NULL, run_id TEXT DEFAULT '', kind TEXT NOT NULL,
    detail TEXT DEFAULT '', status TEXT NOT NULL, remember INTEGER DEFAULT 0, created_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS heals (
    project_id TEXT NOT NULL, target_key TEXT NOT NULL, healed TEXT NOT NULL, created_at REAL NOT NULL,
    PRIMARY KEY (project_id, target_key)
);
CREATE TABLE IF NOT EXISTS models (
    id TEXT PRIMARY KEY, name TEXT NOT NULL, kind TEXT NOT NULL, base_url TEXT NOT NULL,
    api_key TEXT DEFAULT '', model TEXT NOT NULL, price_in REAL DEFAULT 0, price_out REAL DEFAULT 0,
    enabled INTEGER DEFAULT 1, created_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS questions (
    id TEXT PRIMARY KEY, run_id TEXT NOT NULL, project_id TEXT DEFAULT '', purpose TEXT DEFAULT '',
    question TEXT NOT NULL, status TEXT NOT NULL, answer TEXT DEFAULT '', created_at REAL NOT NULL,
    kind TEXT DEFAULT 'question', payload TEXT DEFAULT '{}', expects TEXT DEFAULT 'text'
);
CREATE TABLE IF NOT EXISTS knowledge (
    project_id TEXT NOT NULL, key TEXT NOT NULL, value TEXT NOT NULL, source TEXT DEFAULT 'agent',
    ts REAL NOT NULL, PRIMARY KEY (project_id, key)
);
CREATE TABLE IF NOT EXISTS ai_cache (
    key TEXT PRIMARY KEY, model TEXT NOT NULL, response TEXT NOT NULL, created_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS ai_usage (
    id INTEGER PRIMARY KEY AUTOINCREMENT, run_id TEXT DEFAULT '', project_id TEXT DEFAULT '',
    tier TEXT NOT NULL, purpose TEXT NOT NULL, model TEXT NOT NULL, tokens_in INTEGER DEFAULT 0,
    tokens_out INTEGER DEFAULT 0, cost_usd REAL DEFAULT 0, cached INTEGER DEFAULT 0, ts REAL NOT NULL
);
"""

JSON_COLUMNS = {"settings", "analysis", "options", "summary", "steps", "details", "payload", "plan", "build",
                "checks"}
BOOL_COLUMNS = {"enabled", "remember", "cached"}
# Columns added after the first release: databases created earlier get them on open (there are no migrations).
ADDED_COLUMNS = {
    "questions": {"kind": "TEXT DEFAULT 'question'", "payload": "TEXT DEFAULT '{}'", "expects": "TEXT DEFAULT 'text'"},
    "issues": {"rule": "TEXT DEFAULT ''", "stable": "TEXT DEFAULT ''", "ref": "TEXT DEFAULT ''"},
    "runs": {"owner": "TEXT DEFAULT ''", "reason": "TEXT DEFAULT ''", "plan": "TEXT DEFAULT '[]'",
             "build": "TEXT DEFAULT '{}'"},
    # the host the scenario's last page was on; the checks that ran and passed
    "results": {"host": "TEXT DEFAULT ''", "checks": "TEXT DEFAULT '[]'"},
}


def new_id() -> str:
    return uuid.uuid4().hex[:12]


class Database:
    """Thread-safe wrapper; every method opens a short transaction."""

    def __init__(self, path: Path | str):
        self.path = str(path)
        self._lock = threading.RLock()
        self._create_private()
        self._conn = sqlite3.connect(self.path, check_same_thread=False, isolation_level=None)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.execute("PRAGMA foreign_keys=ON")
        self._ensure_columns()
        self._conn.executescript(SCHEMA)
        self._restrict_files()

    def _create_private(self) -> None:
        """Create a new database file with mode 0600 from the start (SQLite gives its -wal and -shm files the
        same mode), so there is no moment it is readable by others."""
        if self.path in ("", ":memory:") or self.path.startswith("file:") or os.name != "posix":
            return
        if os.path.exists(self.path):
            return
        try:
            os.close(os.open(self.path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, PRIVATE_FILE_MODE))
            logger.info("%s: new database file created with mode %04o", self.path, PRIVATE_FILE_MODE)
        except FileExistsError:
            pass
        except OSError as exc:
            logger.warning("%s: could not create the database file with mode %04o (%s); SQLite creates it",
                           self.path, PRIVATE_FILE_MODE, exc)

    def _restrict_files(self) -> None:
        """Tighten the database and its side files; covers a database an earlier version created readable."""
        if self.path in ("", ":memory:") or self.path.startswith("file:"):
            return
        for suffix in ("", "-wal", "-shm"):
            restrict_mode(Path(self.path + suffix), PRIVATE_FILE_MODE)

    def _ensure_columns(self) -> None:
        for table, columns in ADDED_COLUMNS.items():
            existing = {row["name"] for row in self._conn.execute(f"PRAGMA table_info({table})").fetchall()}
            if not existing:
                continue  # a new database: SCHEMA creates the table with every column
            for name, definition in columns.items():
                if name not in existing:
                    self._conn.execute(f"ALTER TABLE {table} ADD COLUMN {name} {definition}")

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    # --- generic helpers --------------------------------------------------
    @staticmethod
    def _encode(values: dict[str, Any]) -> dict[str, Any]:
        out = {}
        for key, value in values.items():
            if key in JSON_COLUMNS and not isinstance(value, str):
                value = json.dumps(value, ensure_ascii=False)
            elif key in BOOL_COLUMNS:
                value = int(bool(value))
            out[key] = value
        return out

    @staticmethod
    def _decode(row: sqlite3.Row | None) -> dict[str, Any] | None:
        if row is None:
            return None
        out = dict(row)
        for key in out:
            if key in JSON_COLUMNS and isinstance(out[key], str):
                try:
                    out[key] = json.loads(out[key] or "null")
                except json.JSONDecodeError:
                    pass
            elif key in BOOL_COLUMNS:
                out[key] = bool(out[key])
        return out

    def execute(self, sql: str, params: Iterable[Any] = ()) -> sqlite3.Cursor:
        with self._lock:
            return self._conn.execute(sql, tuple(params))

    def query(self, sql: str, params: Iterable[Any] = ()) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(sql, tuple(params)).fetchall()
        return [self._decode(r) for r in rows]  # type: ignore[misc]

    def one(self, sql: str, params: Iterable[Any] = ()) -> dict[str, Any] | None:
        with self._lock:
            row = self._conn.execute(sql, tuple(params)).fetchone()
        return self._decode(row)

    def insert(self, table: str, values: dict[str, Any]) -> dict[str, Any]:
        values = dict(values)
        if table not in ("events", "ai_usage", "heals", "ai_cache", "baseline"):
            values.setdefault("id", new_id())
            if table != "results":
                values.setdefault("created_at", time.time())
        encoded = self._encode(values)
        cols = ", ".join(encoded)
        marks = ", ".join("?" for _ in encoded)
        self.execute(f"INSERT OR REPLACE INTO {table} ({cols}) VALUES ({marks})", encoded.values())
        return values

    def update(self, table: str, row_id: str, values: dict[str, Any]) -> None:
        if not values:
            return
        encoded = self._encode(values)
        sets = ", ".join(f"{k} = ?" for k in encoded)
        self.execute(f"UPDATE {table} SET {sets} WHERE id = ?", [*encoded.values(), row_id])

    def get(self, table: str, row_id: str) -> dict[str, Any] | None:
        return self.one(f"SELECT * FROM {table} WHERE id = ?", [row_id])

    def delete(self, table: str, row_id: str) -> None:
        self.execute(f"DELETE FROM {table} WHERE id = ?", [row_id])

    # --- domain helpers ---------------------------------------------------
    def delete_project(self, project_id: str) -> None:
        run_ids = [r["id"] for r in self.query("SELECT id FROM runs WHERE project_id = ?", [project_id])]
        for run_id in run_ids:
            self.delete_run(run_id)
        for table in ("scenarios", "permissions", "heals", "issues", "knowledge", "baseline", "ai_usage"):
            self.execute(f"DELETE FROM {table} WHERE project_id = ?", [project_id])
        # ai_usage rows are tied to a run too; one written without a project id still goes with its run
        for run_id in run_ids:
            self.execute("DELETE FROM ai_usage WHERE run_id = ?", [run_id])
        logger.info("project %s deleted with %d run(s) and its ai_usage rows", project_id, len(run_ids))
        self.delete("projects", project_id)

    def delete_run(self, run_id: str) -> None:
        for table in ("results", "issues", "events", "questions"):
            self.execute(f"DELETE FROM {table} WHERE run_id = ?", [run_id])
        # the run's AI spend goes with it, or the usage totals keep counting a run that no longer exists
        gone = self.execute("DELETE FROM ai_usage WHERE run_id = ?", [run_id])
        logger.info("run %s deleted with its %d ai_usage row(s)", run_id, gone.rowcount)
        self.delete("runs", run_id)

    def add_event(self, run_id: str, data: dict[str, Any]) -> None:
        self.execute(
            "INSERT INTO events (run_id, ts, data) VALUES (?, ?, ?)",
            [run_id, time.time(), json.dumps(data, ensure_ascii=False)],
        )

    def run_events(self, run_id: str, limit: int = 2000) -> list[dict[str, Any]]:
        rows = self.query(
            "SELECT data FROM (SELECT seq, data FROM events WHERE run_id = ? ORDER BY seq DESC LIMIT ?) "
            "ORDER BY seq",
            [run_id, limit],
        )
        return [json.loads(r["data"]) for r in rows]

    # --- what agents told LeanQA about a project, kept so it is never asked twice ----------
    def get_knowledge(self, project_id: str, key: str) -> str | None:
        row = self.one("SELECT value FROM knowledge WHERE project_id = ? AND key = ?", [project_id, key])
        return row["value"] if row else None

    def set_knowledge(self, project_id: str, key: str, value: str, source: str = "agent") -> None:
        self.execute("INSERT OR REPLACE INTO knowledge (project_id, key, value, source, ts) VALUES (?, ?, ?, ?, ?)",
                     [project_id, key, value, source, time.time()])

    def knowledge(self, project_id: str) -> list[dict[str, Any]]:
        return self.query("SELECT key, value, source, ts FROM knowledge WHERE project_id = ? ORDER BY ts",
                          [project_id])

    def ai_spend(self, run_id: str) -> float:
        row = self.one("SELECT COALESCE(SUM(cost_usd), 0) AS total FROM ai_usage WHERE run_id = ?", [run_id])
        return float(row["total"]) if row else 0.0


_db: Database | None = None
_db_lock = threading.Lock()


def get_db() -> Database:
    global _db
    with _db_lock:
        if _db is None:
            from .config import get_settings

            _db = Database(get_settings().db_path)
        return _db


def set_db(db: Database | None) -> None:
    """Swap the global database (used by tests)."""
    global _db
    with _db_lock:
        _db = db
