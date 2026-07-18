"""SQLite helpers (stdlib only, no SQLAlchemy dependency)."""

from __future__ import annotations

import json
import sqlite3
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

from .config import get_settings

_lock = threading.RLock()
_SCHEMA = """
CREATE TABLE IF NOT EXISTS accounts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    email TEXT NOT NULL UNIQUE,
    password TEXT NOT NULL DEFAULT '',
    proxy TEXT NOT NULL DEFAULT '',
    label TEXT NOT NULL DEFAULT '',
    enabled INTEGER NOT NULL DEFAULT 1,
    status TEXT NOT NULL DEFAULT 'unknown',
    cpa_name TEXT NOT NULL DEFAULT '',
    has_refresh INTEGER NOT NULL DEFAULT 0,
    access_exp INTEGER NOT NULL DEFAULT 0,
    last_refresh_at TEXT NOT NULL DEFAULT '',
    last_health_at TEXT NOT NULL DEFAULT '',
    last_mint_at TEXT NOT NULL DEFAULT '',
    last_error TEXT NOT NULL DEFAULT '',
    cpa_status TEXT NOT NULL DEFAULT '',
    cpa_success INTEGER NOT NULL DEFAULT 0,
    cpa_failed INTEGER NOT NULL DEFAULT 0,
    cpa_unavailable INTEGER NOT NULL DEFAULT 0,
    usage_success_1h INTEGER NOT NULL DEFAULT 0,
    usage_failed_1h INTEGER NOT NULL DEFAULT 0,
    usage_success_window INTEGER NOT NULL DEFAULT 0,
    usage_failed_window INTEGER NOT NULL DEFAULT 0,
    usage_recent_json TEXT NOT NULL DEFAULT '[]',
    usage_updated_at TEXT NOT NULL DEFAULT '',
    weekly_usage_pct REAL NOT NULL DEFAULT -1,
    weekly_remaining_pct REAL NOT NULL DEFAULT -1,
    weekly_period_start TEXT NOT NULL DEFAULT '',
    weekly_period_end TEXT NOT NULL DEFAULT '',
    weekly_breakdown_json TEXT NOT NULL DEFAULT '[]',
    weekly_synced_at TEXT NOT NULL DEFAULT '',
    weekly_error TEXT NOT NULL DEFAULT '',
    notes TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL DEFAULT '',
    updated_at TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS jobs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    kind TEXT NOT NULL,
    email TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'pending',
    message TEXT NOT NULL DEFAULT '',
    payload TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL DEFAULT '',
    finished_at TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    level TEXT NOT NULL DEFAULT 'info',
    source TEXT NOT NULL DEFAULT '',
    email TEXT NOT NULL DEFAULT '',
    message TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS settings_kv (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS sites (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL DEFAULT '',
    adapter TEXT NOT NULL DEFAULT 'cliproxy_management',
    config_json TEXT NOT NULL DEFAULT '{}',
    enabled INTEGER NOT NULL DEFAULT 1,
    is_default INTEGER NOT NULL DEFAULT 0,
    notes TEXT NOT NULL DEFAULT '',
    last_test_at TEXT NOT NULL DEFAULT '',
    last_test_ok INTEGER NOT NULL DEFAULT 0,
    last_test_message TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL DEFAULT '',
    updated_at TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS site_bindings (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    email TEXT NOT NULL,
    site_id INTEGER NOT NULL,
    remote_name TEXT NOT NULL DEFAULT '',
    last_sync_at TEXT NOT NULL DEFAULT '',
    last_sync_status TEXT NOT NULL DEFAULT '',
    last_sync_error TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL DEFAULT '',
    updated_at TEXT NOT NULL DEFAULT '',
    UNIQUE(email, site_id)
);
"""


def _now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def db_path() -> Path:
    settings = get_settings()
    settings.data_dir.mkdir(parents=True, exist_ok=True)
    return settings.data_dir / "cpa_manager.db"


@contextmanager
def connect() -> Iterator[sqlite3.Connection]:
    path = db_path()
    with _lock:
        conn = sqlite3.connect(str(path), timeout=30, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA foreign_keys=ON")
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()


def _ensure_columns(conn: sqlite3.Connection) -> None:
    """Lightweight migrations for existing DBs."""
    rows = conn.execute("PRAGMA table_info(accounts)").fetchall()
    existing = {r["name"] if isinstance(r, sqlite3.Row) else r[1] for r in rows}
    additions = {
        "usage_success_1h": "INTEGER NOT NULL DEFAULT 0",
        "usage_failed_1h": "INTEGER NOT NULL DEFAULT 0",
        "usage_success_window": "INTEGER NOT NULL DEFAULT 0",
        "usage_failed_window": "INTEGER NOT NULL DEFAULT 0",
        "usage_recent_json": "TEXT NOT NULL DEFAULT '[]'",
        "usage_updated_at": "TEXT NOT NULL DEFAULT ''",
        "weekly_usage_pct": "REAL NOT NULL DEFAULT -1",
        "weekly_remaining_pct": "REAL NOT NULL DEFAULT -1",
        "weekly_period_start": "TEXT NOT NULL DEFAULT ''",
        "weekly_period_end": "TEXT NOT NULL DEFAULT ''",
        "weekly_breakdown_json": "TEXT NOT NULL DEFAULT '[]'",
        "weekly_synced_at": "TEXT NOT NULL DEFAULT ''",
        "weekly_error": "TEXT NOT NULL DEFAULT ''",
        # Account plan / capability classification (from JWT + scopes)
        "account_type": "TEXT NOT NULL DEFAULT ''",
        "account_tier": "TEXT NOT NULL DEFAULT ''",
        "account_scopes": "TEXT NOT NULL DEFAULT ''",
        "account_type_detail": "TEXT NOT NULL DEFAULT ''",
        "account_type_synced_at": "TEXT NOT NULL DEFAULT ''",
    }
    for col, decl in additions.items():
        if col not in existing:
            conn.execute(f"ALTER TABLE accounts ADD COLUMN {col} {decl}")


def init_db() -> None:
    with connect() as conn:
        conn.executescript(_SCHEMA)
        _ensure_columns(conn)
        # ensure sites table columns for older partial schemas
        try:
            rows = conn.execute("PRAGMA table_info(sites)").fetchall()
            existing = {r["name"] if isinstance(r, sqlite3.Row) else r[1] for r in rows}
            for col, decl in {
                "last_test_at": "TEXT NOT NULL DEFAULT ''",
                "last_test_ok": "INTEGER NOT NULL DEFAULT 0",
                "last_test_message": "TEXT NOT NULL DEFAULT ''",
            }.items():
                if existing and col not in existing:
                    conn.execute(f"ALTER TABLE sites ADD COLUMN {col} {decl}")
        except Exception:
            pass


def row_to_dict(row):
    if row is None:
        return None
    return {k: row[k] for k in row.keys()}


def log_event(
    message: str,
    *,
    level: str = "info",
    source: str = "system",
    email: str = "",
) -> None:
    with connect() as conn:
        conn.execute(
            "INSERT INTO events(level, source, email, message, created_at) VALUES (?,?,?,?,?)",
            (level, source, email, message, _now()),
        )


def create_job(kind: str, email: str = "", payload=None) -> int:
    with connect() as conn:
        cur = conn.execute(
            "INSERT INTO jobs(kind, email, status, message, payload, created_at) VALUES (?,?,?,?,?,?)",
            (
                kind,
                email,
                "pending",
                "",
                json.dumps(payload or {}, ensure_ascii=False),
                _now(),
            ),
        )
        return int(cur.lastrowid)


def finish_job(job_id: int, status: str, message: str = "") -> None:
    with connect() as conn:
        conn.execute(
            "UPDATE jobs SET status=?, message=?, finished_at=? WHERE id=?",
            (status, message, _now(), job_id),
        )


def list_events(limit: int = 100) -> list[dict[str, Any]]:
    with connect() as conn:
        rows = conn.execute(
            "SELECT * FROM events ORDER BY id DESC LIMIT ?",
            (limit,),
        ).fetchall()
    return [row_to_dict(r) for r in rows]  # type: ignore[misc]


def list_jobs(limit: int = 50) -> list[dict[str, Any]]:
    with connect() as conn:
        rows = conn.execute(
            "SELECT * FROM jobs ORDER BY id DESC LIMIT ?",
            (limit,),
        ).fetchall()
    return [row_to_dict(r) for r in rows]  # type: ignore[misc]


def get_kv(key: str, default: str = "") -> str:
    with connect() as conn:
        row = conn.execute(
            "SELECT value FROM settings_kv WHERE key=?",
            (key,),
        ).fetchone()
    if row is None:
        return default
    return str(row["value"] if isinstance(row, sqlite3.Row) else row[0] or default)


def set_kv(key: str, value: str) -> None:
    with connect() as conn:
        conn.execute(
            """
            INSERT INTO settings_kv(key, value) VALUES (?,?)
            ON CONFLICT(key) DO UPDATE SET value=excluded.value
            """,
            (key, value if value is not None else ""),
        )
