"""
SQLite-backed state persistence for evidence metadata, OAuth sessions, OAuth CSRF states,
and Nominatim reverse-geocoding cache.

Allows multi-worker deployments and restarts to retain active reports, drafts, and
Google OAuth sessions without external database dependencies.
"""

from __future__ import annotations

import os
import sqlite3
import threading
from pathlib import Path
from typing import Optional

DEFAULT_DATA_DIR = Path(__file__).resolve().parent.parent / ".data"


def resolve_state_db_path(explicit_path: Optional[Path | str] = None) -> str:
    """Resolve the SQLite database path from argument, env, or default .data dir."""
    if explicit_path is not None:
        raw = str(explicit_path).strip()
        if raw == ":memory:":
            return ":memory:"
        path = Path(raw)
        path.parent.mkdir(parents=True, exist_ok=True)
        return str(path)

    env_path = os.getenv("STATE_DB_PATH", "").strip()
    if env_path == ":memory:":
        return ":memory:"
    if env_path:
        path = Path(env_path)
        path.parent.mkdir(parents=True, exist_ok=True)
        return str(path)

    DEFAULT_DATA_DIR.mkdir(parents=True, exist_ok=True)
    return str(DEFAULT_DATA_DIR / "civic_state.db")


def resolve_evidence_dir(explicit_dir: Optional[Path | str] = None) -> Path:
    """Resolve directory used to store sanitized evidence JPEGs on disk."""
    if explicit_dir is not None:
        path = Path(explicit_dir)
    else:
        env_dir = os.getenv("EVIDENCE_DATA_DIR", "").strip()
        path = Path(env_dir) if env_dir else (DEFAULT_DATA_DIR / "evidence")
    path.mkdir(parents=True, exist_ok=True)
    return path


class SQLiteConnectionManager:
    """Thread-safe SQLite helper with WAL mode and schema initialization."""

    def __init__(self, db_path: str) -> None:
        self.db_path = db_path
        self._lock = threading.Lock()
        self._memory_conn: Optional[sqlite3.Connection] = None
        if db_path == ":memory:":
            self._memory_conn = sqlite3.connect(":memory:", check_same_thread=False)
            self._memory_conn.row_factory = sqlite3.Row
        self._init_schema()

    def connect(self) -> sqlite3.Connection:
        if self._memory_conn is not None:
            return self._memory_conn
        conn = sqlite3.connect(self.db_path, timeout=15.0, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA synchronous=NORMAL")
        return conn

    def close_if_owned(self, conn: sqlite3.Connection) -> None:
        if self._memory_conn is None:
            conn.close()

    def _init_schema(self) -> None:
        with self._lock:
            conn = self.connect()
            try:
                conn.executescript(
                    """
                    CREATE TABLE IF NOT EXISTS evidence_records (
                        token TEXT PRIMARY KEY,
                        image_relpath TEXT,
                        image_blob BLOB,
                        created_at REAL NOT NULL,
                        expires_at REAL NOT NULL,
                        draft_json TEXT,
                        authority_json TEXT,
                        owner_token TEXT,
                        lat REAL,
                        lon REAL,
                        sent_count INTEGER NOT NULL DEFAULT 0,
                        last_sent_at REAL
                    );
                    CREATE INDEX IF NOT EXISTS idx_evidence_expires
                        ON evidence_records (expires_at);

                    CREATE TABLE IF NOT EXISTS gmail_sessions (
                        session_id TEXT PRIMARY KEY,
                        access_token TEXT NOT NULL,
                        refresh_token TEXT NOT NULL DEFAULT '',
                        expires_at REAL NOT NULL,
                        email TEXT NOT NULL,
                        scope TEXT NOT NULL DEFAULT '',
                        updated_at REAL NOT NULL
                    );
                    CREATE INDEX IF NOT EXISTS idx_sessions_updated
                        ON gmail_sessions (updated_at);

                    CREATE TABLE IF NOT EXISTS oauth_states (
                        state TEXT PRIMARY KEY,
                        report_id TEXT NOT NULL DEFAULT '',
                        redirect_uri TEXT NOT NULL DEFAULT '',
                        created_at REAL NOT NULL,
                        popup INTEGER NOT NULL DEFAULT 0
                    );
                    CREATE INDEX IF NOT EXISTS idx_oauth_states_created
                        ON oauth_states (created_at);

                    CREATE TABLE IF NOT EXISTS nominatim_cache (
                        cache_key TEXT PRIMARY KEY,
                        display_name TEXT NOT NULL,
                        address_json TEXT NOT NULL,
                        expires_at REAL NOT NULL
                    );
                    """
                )
                conn.commit()
            finally:
                self.close_if_owned(conn)
