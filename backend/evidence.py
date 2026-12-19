"""
Short-Lived Evidence Store for Civic Report Photographs.

The civic reporting pipeline keeps the sanitized (PII-blurred) photograph only in
memory for a bounded time so that it can be:

1. Linked from the complaint letter as an unguessable, read-only evidence URL.
2. Attached to a server-side email dispatch when SMTP delivery is configured.

This intentionally replaces a database for the current prototype: evidence links are
bearer capabilities, valid for ``EVIDENCE_TTL_SECONDS`` (default 24 hours), capped by
``EVIDENCE_MAX_ENTRIES`` to bound memory use, and purged lazily on access.

Environment variables:
    EVIDENCE_TTL_SECONDS   Link lifetime in seconds (default 86400, minimum 60).
    EVIDENCE_MAX_ENTRIES   Maximum retained photographs (default 100, minimum 1).
"""

from __future__ import annotations

import json
import os
import re
import secrets
import threading
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Optional

from backend.storage import (
    SQLiteConnectionManager,
    resolve_evidence_dir,
    resolve_state_db_path,
)

DEFAULT_TTL_SECONDS = 24 * 60 * 60
DEFAULT_MAX_ENTRIES = 500
MIN_TTL_SECONDS = 60
_SAFE_TOKEN_RE = re.compile(r"^[A-Za-z0-9_-]{8,128}$")


def _env_int(name: str, default: int, minimum: int) -> int:
    """Read a positive integer environment variable, falling back safely."""
    raw = os.getenv(name, "").strip()
    if not raw:
        return default
    try:
        value = int(raw)
    except ValueError:
        return default
    return max(minimum, value)


def utc_iso(timestamp: float) -> str:
    """Format a POSIX timestamp as an RFC 3339 UTC string."""
    return (
        datetime.fromtimestamp(timestamp, tz=timezone.utc)
        .isoformat(timespec="seconds")
        .replace("+00:00", "Z")
    )


@dataclass
class EvidenceRecord:
    """A single retained report photograph plus its compiled dispatch draft."""

    token: str
    image_bytes: bytes
    created_at: float
    expires_at: float
    draft: Optional[dict[str, Any]] = None
    authority: Optional[dict[str, Any]] = None
    owner_token: Optional[str] = None
    lat: Optional[float] = None
    lon: Optional[float] = None
    sent_count: int = 0
    last_sent_at: Optional[float] = None

    @property
    def expires_at_iso(self) -> str:
        """RFC 3339 expiry timestamp for API responses and the UI."""
        return utc_iso(self.expires_at)

    @property
    def expired(self) -> bool:
        """Whether the record's retention window has elapsed."""
        return time.time() >= self.expires_at


class EvidenceStore:
    """
    Thread-safe, SQLite + bounded disk backed, TTL-bounded store for sanitized
    report photographs and draft metadata.
    """

    def __init__(
        self,
        ttl_seconds: int = DEFAULT_TTL_SECONDS,
        max_entries: int = DEFAULT_MAX_ENTRIES,
        clock: Callable[[], float] = time.time,
        db_path: Optional[Path | str] = ":memory:",
        blob_dir: Optional[Path | str] = None,
    ) -> None:
        self._ttl_seconds = max(MIN_TTL_SECONDS, int(ttl_seconds))
        self._max_entries = max(1, int(max_entries))
        self._clock = clock
        self._lock = threading.Lock()
        self._records: dict[str, EvidenceRecord] = {}

        resolved_db = resolve_state_db_path(db_path)
        self._db = SQLiteConnectionManager(resolved_db)
        self._blob_dir: Optional[Path] = (
            None
            if resolved_db == ":memory:" and blob_dir is None
            else resolve_evidence_dir(blob_dir)
        )
        self._hydrate_from_db()

    def _safe_blob_path(self, token: str) -> Optional[Path]:
        if self._blob_dir is None or not _SAFE_TOKEN_RE.match(token):
            return None
        return self._blob_dir / f"{token}.jpg"

    def _delete_blob(self, token: str, image_relpath: Optional[str] = None) -> None:
        if self._blob_dir is None:
            return
        candidates = []
        if image_relpath:
            candidates.append(self._blob_dir / Path(image_relpath).name)
        safe = self._safe_blob_path(token)
        if safe is not None:
            candidates.append(safe)
        for path in candidates:
            try:
                path.unlink(missing_ok=True)
            except OSError:
                pass

    def _row_to_record(self, row: Any) -> Optional[EvidenceRecord]:
        token = row["token"]
        image_bytes: Optional[bytes] = None
        relpath = row["image_relpath"]
        if relpath and self._blob_dir is not None:
            blob_path = self._blob_dir / Path(relpath).name
            if blob_path.is_file():
                try:
                    image_bytes = blob_path.read_bytes()
                except OSError:
                    image_bytes = None
        if image_bytes is None and row["image_blob"] is not None:
            image_bytes = bytes(row["image_blob"])
        if not image_bytes:
            return None

        draft = json.loads(row["draft_json"]) if row["draft_json"] else None
        authority = json.loads(row["authority_json"]) if row["authority_json"] else None
        return EvidenceRecord(
            token=token,
            image_bytes=image_bytes,
            created_at=float(row["created_at"]),
            expires_at=float(row["expires_at"]),
            draft=draft,
            authority=authority,
            owner_token=row["owner_token"],
            lat=row["lat"],
            lon=row["lon"],
            sent_count=int(row["sent_count"] or 0),
            last_sent_at=row["last_sent_at"],
        )

    def _hydrate_from_db(self) -> None:
        now = self._clock()
        conn = self._db.connect()
        try:
            rows = conn.execute("SELECT * FROM evidence_records").fetchall()
            expired_tokens: list[tuple[str, Optional[str]]] = []
            for row in rows:
                if float(row["expires_at"]) <= now:
                    expired_tokens.append((row["token"], row["image_relpath"]))
                    continue
                rec = self._row_to_record(row)
                if rec is not None:
                    self._records[rec.token] = rec
            if expired_tokens:
                conn.executemany(
                    "DELETE FROM evidence_records WHERE token = ?",
                    [(t,) for t, _ in expired_tokens],
                )
                conn.commit()
                for t, rel in expired_tokens:
                    self._delete_blob(t, rel)
        finally:
            self._db.close_if_owned(conn)

    def _fetch_one_db_locked(self, token: str) -> Optional[EvidenceRecord]:
        conn = self._db.connect()
        try:
            row = conn.execute(
                "SELECT * FROM evidence_records WHERE token = ?",
                (token,),
            ).fetchone()
            if row is None:
                return None
            rec = self._row_to_record(row)
            if rec is not None:
                self._records[token] = rec
            return rec
        finally:
            self._db.close_if_owned(conn)

    def _sync_all_from_db_locked(self, now: float) -> None:
        conn = self._db.connect()
        try:
            rows = conn.execute(
                "SELECT * FROM evidence_records WHERE expires_at > ?",
                (now,),
            ).fetchall()
            for row in rows:
                token = row["token"]
                if token not in self._records:
                    rec = self._row_to_record(row)
                    if rec is not None:
                        self._records[token] = rec
        finally:
            self._db.close_if_owned(conn)

    def create(
        self,
        image_bytes: bytes,
        draft: Optional[dict[str, Any]] = None,
        authority: Optional[dict[str, Any]] = None,
        ttl_seconds: Optional[int] = None,
        owner_token: Optional[str] = None,
        lat: Optional[float] = None,
        lon: Optional[float] = None,
    ) -> EvidenceRecord:
        """
        Retain a sanitized photograph and return its bearer-token record.
        """
        if not image_bytes:
            raise ValueError("Evidence image_bytes must be non-empty.")

        now = self._clock()
        ttl = self._ttl_seconds if ttl_seconds is None else max(MIN_TTL_SECONDS, int(ttl_seconds))
        record = EvidenceRecord(
            token=secrets.token_urlsafe(32),
            image_bytes=image_bytes,
            created_at=now,
            expires_at=now + ttl,
            draft=draft,
            authority=authority,
            owner_token=owner_token,
            lat=lat,
            lon=lon,
        )

        with self._lock:
            self._purge_locked(now)
            self._evict_oldest_locked(limit=self._max_entries - 1)

            relpath: Optional[str] = None
            blob_val: Optional[bytes] = None
            blob_path = self._safe_blob_path(record.token)
            if blob_path is not None:
                blob_path.write_bytes(image_bytes)
                relpath = blob_path.name
            else:
                blob_val = image_bytes

            conn = self._db.connect()
            try:
                conn.execute(
                    """
                    INSERT INTO evidence_records (
                        token, image_relpath, image_blob, created_at, expires_at,
                        draft_json, authority_json, owner_token, lat, lon,
                        sent_count, last_sent_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        record.token,
                        relpath,
                        blob_val,
                        record.created_at,
                        record.expires_at,
                        json.dumps(draft) if draft is not None else None,
                        json.dumps(authority) if authority is not None else None,
                        owner_token,
                        lat,
                        lon,
                        0,
                        None,
                    ),
                )
                conn.commit()
            finally:
                self._db.close_if_owned(conn)

            self._records[record.token] = record

        return record

    def find_nearby(
        self,
        lat: float,
        lon: float,
        threshold_meters: float = 30.0,
    ) -> Optional[tuple[EvidenceRecord, float]]:
        """
        Find the closest non-expired incident within ``threshold_meters`` using Haversine.
        """
        from backend.authority_router import haversine_distance_meters, is_duplicate_incident

        now = self._clock()
        closest: Optional[tuple[EvidenceRecord, float]] = None
        with self._lock:
            self._purge_locked(now)
            self._sync_all_from_db_locked(now)
            for record in self._records.values():
                if record.lat is None or record.lon is None:
                    continue
                if is_duplicate_incident(lat, lon, record.lat, record.lon, threshold_meters=threshold_meters):
                    dist = haversine_distance_meters(lat, lon, record.lat, record.lon)
                    if closest is None or dist < closest[1]:
                        closest = (record, dist)
        return closest

    def get(self, token: str) -> Optional[EvidenceRecord]:
        """Return a live record, or None when the token is unknown or expired."""
        if not token:
            return None

        now = self._clock()
        with self._lock:
            record = self._records.get(token) or self._fetch_one_db_locked(token)
            if record is None:
                return None
            if record.expires_at <= now:
                self._delete_record_locked(token)
                return None
            return record

    def set_draft(
        self,
        token: str,
        draft: dict[str, Any],
        authority: Optional[dict[str, Any]] = None,
    ) -> bool:
        """Attach or update the compiled complaint draft on an existing record."""
        now = self._clock()
        with self._lock:
            record = self._records.get(token) or self._fetch_one_db_locked(token)
            if record is None or record.expires_at <= now:
                return False
            record.draft = draft
            if authority is not None:
                record.authority = authority
            conn = self._db.connect()
            try:
                conn.execute(
                    "UPDATE evidence_records SET draft_json = ?, authority_json = ? WHERE token = ?",
                    (
                        json.dumps(record.draft) if record.draft is not None else None,
                        json.dumps(record.authority) if record.authority is not None else None,
                        token,
                    ),
                )
                conn.commit()
            finally:
                self._db.close_if_owned(conn)
            return True

    def record_delivery(self, token: str) -> Optional[int]:
        """Record a successful server-side send and return the new send count."""
        now = self._clock()
        with self._lock:
            record = self._records.get(token) or self._fetch_one_db_locked(token)
            if record is None or record.expires_at <= now:
                return None
            record.sent_count += 1
            record.last_sent_at = now
            conn = self._db.connect()
            try:
                conn.execute(
                    "UPDATE evidence_records SET sent_count = ?, last_sent_at = ? WHERE token = ?",
                    (record.sent_count, record.last_sent_at, token),
                )
                conn.commit()
            finally:
                self._db.close_if_owned(conn)
            return record.sent_count

    def purge_expired(self) -> int:
        """Remove expired records and return how many were dropped."""
        with self._lock:
            return self._purge_locked(self._clock())

    def clear(self) -> None:
        """Drop every record from memory, SQLite, and disk. Intended for tests and resets."""
        with self._lock:
            tokens = list(self._records.keys())
            self._records.clear()
            conn = self._db.connect()
            try:
                rows = conn.execute("SELECT token, image_relpath FROM evidence_records").fetchall()
                conn.execute("DELETE FROM evidence_records")
                conn.commit()
            finally:
                self._db.close_if_owned(conn)
            for row in rows:
                self._delete_blob(row["token"], row["image_relpath"])
            for t in tokens:
                self._delete_blob(t)

    def __len__(self) -> int:
        with self._lock:
            return len(self._records)

    def _delete_record_locked(self, token: str) -> None:
        self._records.pop(token, None)
        conn = self._db.connect()
        try:
            row = conn.execute(
                "SELECT image_relpath FROM evidence_records WHERE token = ?",
                (token,),
            ).fetchone()
            conn.execute("DELETE FROM evidence_records WHERE token = ?", (token,))
            conn.commit()
        finally:
            self._db.close_if_owned(conn)
        self._delete_blob(token, row["image_relpath"] if row else None)

    def _purge_locked(self, now: float) -> int:
        expired = [token for token, rec in self._records.items() if rec.expires_at <= now]
        for token in expired:
            self._delete_record_locked(token)
        return len(expired)

    def _evict_oldest_locked(self, limit: int) -> None:
        while len(self._records) > max(0, limit):
            oldest = min(self._records, key=lambda token: self._records[token].created_at)
            self._delete_record_locked(oldest)


# Process-wide store used by the API. TTL and capacity are configurable via env.
EVIDENCE_STORE = EvidenceStore(
    ttl_seconds=_env_int("EVIDENCE_TTL_SECONDS", DEFAULT_TTL_SECONDS, MIN_TTL_SECONDS),
    max_entries=_env_int("EVIDENCE_MAX_ENTRIES", DEFAULT_MAX_ENTRIES, 1),
    db_path=resolve_state_db_path(),
    blob_dir=resolve_evidence_dir(),
)
