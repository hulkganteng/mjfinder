"""SQLite persistence layer.

Design notes
------------
* WAL journal, short transactions and a busy timeout keep the single-operator
  workflow responsive and crash-safe.
* A fresh connection is opened per unit of work. SQLite connections are cheap
  and this avoids cross-thread sharing bugs entirely.
* Schema evolution is tracked with ``PRAGMA user_version`` so the tool can be
  upgraded in place without losing collected data.
* Import is idempotent: ``candidates.normalized_url`` is unique and source
  provenance is unique per (candidate, source, reference).
"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from .constants import OfficialStatus
from .timeutil import now_iso

PRAGMAS = (
    "PRAGMA journal_mode=WAL",
    "PRAGMA synchronous=NORMAL",
    "PRAGMA foreign_keys=ON",
    "PRAGMA busy_timeout=8000",
    "PRAGMA temp_store=MEMORY",
)

SCHEMA_STATEMENTS: tuple[str, ...] = (
    """
    CREATE TABLE IF NOT EXISTS settings (
        key         TEXT PRIMARY KEY,
        value       TEXT NOT NULL,
        updated_at  TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS candidates (
        id                TEXT PRIMARY KEY,
        original_url      TEXT NOT NULL,
        normalized_url    TEXT,
        fetch_url         TEXT,
        host              TEXT NOT NULL DEFAULT '',
        path              TEXT NOT NULL DEFAULT '',
        status            TEXT NOT NULL,
        category          TEXT,
        confidence        REAL,
        official_status   TEXT NOT NULL DEFAULT 'NOT_SUBMITTED',
        official_reason   TEXT,
        duplicate_of      TEXT REFERENCES candidates(id) ON DELETE SET NULL,
        duplicate_reason  TEXT,
        invalid_reason    TEXT,
        policy_version    TEXT NOT NULL,
        notes             TEXT NOT NULL DEFAULT '',
        first_seen_at     TEXT NOT NULL,
        updated_at        TEXT NOT NULL
    )
    """,
    # Invalid imports keep a NULL recorded form so they never collide with
    # canonical keys, while still being visible in the registry and exports.
    "CREATE UNIQUE INDEX IF NOT EXISTS ux_candidates_normalized ON candidates(normalized_url) "
    "WHERE normalized_url IS NOT NULL",
    "CREATE INDEX IF NOT EXISTS ix_candidates_original ON candidates(original_url)",
    "CREATE INDEX IF NOT EXISTS ix_candidates_status ON candidates(status)",
    "CREATE INDEX IF NOT EXISTS ix_candidates_official ON candidates(official_status)",
    "CREATE INDEX IF NOT EXISTS ix_candidates_host ON candidates(host)",
    "CREATE INDEX IF NOT EXISTS ix_candidates_category ON candidates(category)",
    "CREATE INDEX IF NOT EXISTS ix_candidates_seen ON candidates(first_seen_at)",
    """
    CREATE TABLE IF NOT EXISTS candidate_sources (
        id            INTEGER PRIMARY KEY AUTOINCREMENT,
        candidate_id  TEXT NOT NULL REFERENCES candidates(id) ON DELETE CASCADE,
        source_name   TEXT NOT NULL,
        source_ref    TEXT NOT NULL DEFAULT '',
        method        TEXT NOT NULL DEFAULT 'import',
        topic         TEXT NOT NULL DEFAULT '',
        raw_text      TEXT NOT NULL DEFAULT '',
        discovered_at TEXT NOT NULL,
        UNIQUE(candidate_id, source_name, source_ref)
    )
    """,
    "CREATE INDEX IF NOT EXISTS ix_sources_candidate ON candidate_sources(candidate_id)",
    "CREATE INDEX IF NOT EXISTS ix_sources_name ON candidate_sources(source_name)",
    """
    CREATE TABLE IF NOT EXISTS verification_results (
        id               INTEGER PRIMARY KEY AUTOINCREMENT,
        candidate_id     TEXT NOT NULL REFERENCES candidates(id) ON DELETE CASCADE,
        stage            TEXT NOT NULL,
        outcome          TEXT NOT NULL,
        http_status      INTEGER,
        final_url        TEXT,
        title            TEXT,
        meta_description TEXT,
        content_type     TEXT,
        content_hash     TEXT,
        response_bytes   INTEGER,
        elapsed_ms       INTEGER,
        peer_ip          TEXT,
        error            TEXT,
        observation_json TEXT NOT NULL DEFAULT '{}',
        checked_at       TEXT NOT NULL
    )
    """,
    "CREATE INDEX IF NOT EXISTS ix_verif_candidate ON verification_results(candidate_id, checked_at)",
    "CREATE INDEX IF NOT EXISTS ix_verif_hash ON verification_results(content_hash)",
    """
    CREATE TABLE IF NOT EXISTS classification_results (
        id             INTEGER PRIMARY KEY AUTOINCREMENT,
        candidate_id   TEXT NOT NULL REFERENCES candidates(id) ON DELETE CASCADE,
        layer          TEXT NOT NULL,
        category       TEXT NOT NULL,
        confidence     REAL NOT NULL,
        reason         TEXT NOT NULL DEFAULT '',
        positive_json  TEXT NOT NULL DEFAULT '[]',
        negative_json  TEXT NOT NULL DEFAULT '[]',
        evidence_json  TEXT NOT NULL DEFAULT '[]',
        provider       TEXT NOT NULL DEFAULT '',
        model          TEXT NOT NULL DEFAULT '',
        prompt_version TEXT NOT NULL DEFAULT '',
        created_at     TEXT NOT NULL
    )
    """,
    "CREATE INDEX IF NOT EXISTS ix_class_candidate ON classification_results(candidate_id, created_at)",
    """
    CREATE TABLE IF NOT EXISTS evidence (
        id          INTEGER PRIMARY KEY AUTOINCREMENT,
        candidate_id TEXT NOT NULL REFERENCES candidates(id) ON DELETE CASCADE,
        kind        TEXT NOT NULL,
        path        TEXT NOT NULL,
        sha256      TEXT NOT NULL,
        bytes       INTEGER NOT NULL,
        provenance  TEXT NOT NULL DEFAULT '',
        created_at  TEXT NOT NULL,
        UNIQUE(candidate_id, kind, sha256)
    )
    """,
    "CREATE INDEX IF NOT EXISTS ix_evidence_candidate ON evidence(candidate_id)",
    """
    CREATE TABLE IF NOT EXISTS review_decisions (
        id            INTEGER PRIMARY KEY AUTOINCREMENT,
        candidate_id  TEXT NOT NULL REFERENCES candidates(id) ON DELETE CASCADE,
        decision      TEXT NOT NULL,
        reason        TEXT NOT NULL DEFAULT '',
        reviewer      TEXT NOT NULL,
        evidence_refs TEXT NOT NULL DEFAULT '[]',
        decided_at    TEXT NOT NULL
    )
    """,
    "CREATE INDEX IF NOT EXISTS ix_review_candidate ON review_decisions(candidate_id, decided_at)",
    """
    CREATE TABLE IF NOT EXISTS discovery_jobs (
        id           TEXT PRIMARY KEY,
        source_id    TEXT NOT NULL,
        topic_id     TEXT NOT NULL DEFAULT '',
        state        TEXT NOT NULL,
        cursor_json  TEXT NOT NULL DEFAULT '{}',
        stats_json   TEXT NOT NULL DEFAULT '{}',
        error        TEXT,
        created_at   TEXT NOT NULL,
        updated_at   TEXT NOT NULL
    )
    """,
    "CREATE INDEX IF NOT EXISTS ix_discovery_state ON discovery_jobs(state)",
    """
    CREATE TABLE IF NOT EXISTS processing_jobs (
        id          TEXT PRIMARY KEY,
        kind        TEXT NOT NULL,
        target_id   TEXT NOT NULL,
        state       TEXT NOT NULL,
        lease_until TEXT,
        attempts    INTEGER NOT NULL DEFAULT 0,
        max_attempts INTEGER NOT NULL DEFAULT 3,
        last_error  TEXT,
        created_at  TEXT NOT NULL,
        updated_at  TEXT NOT NULL,
        UNIQUE(kind, target_id)
    )
    """,
    "CREATE INDEX IF NOT EXISTS ix_pjobs_state ON processing_jobs(state, kind)",
    """
    CREATE TABLE IF NOT EXISTS submission_batches (
        id               TEXT PRIMARY KEY,
        sequence         INTEGER NOT NULL,
        batch_size       INTEGER NOT NULL,
        policy_version   TEXT NOT NULL,
        submit_form_style TEXT NOT NULL,
        item_count       INTEGER NOT NULL DEFAULT 0,
        state            TEXT NOT NULL DEFAULT 'DRAFT',
        created_at       TEXT NOT NULL,
        UNIQUE(sequence)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS submission_batch_items (
        id           INTEGER PRIMARY KEY AUTOINCREMENT,
        batch_id     TEXT NOT NULL REFERENCES submission_batches(id) ON DELETE CASCADE,
        candidate_id TEXT NOT NULL REFERENCES candidates(id) ON DELETE CASCADE,
        position     INTEGER NOT NULL,
        submit_value TEXT NOT NULL,
        UNIQUE(batch_id, candidate_id)
    )
    """,
    "CREATE INDEX IF NOT EXISTS ix_batch_items ON submission_batch_items(batch_id, position)",
    """
    CREATE TABLE IF NOT EXISTS submission_records (
        id              INTEGER PRIMARY KEY AUTOINCREMENT,
        candidate_id    TEXT NOT NULL REFERENCES candidates(id) ON DELETE CASCADE,
        batch_id        TEXT,
        official_status TEXT NOT NULL,
        official_reason TEXT NOT NULL DEFAULT '',
        entry_id        TEXT NOT NULL DEFAULT '',
        recorded_at     TEXT NOT NULL,
        UNIQUE(candidate_id, official_status, entry_id)
    )
    """,
    "CREATE INDEX IF NOT EXISTS ix_submission_candidate ON submission_records(candidate_id)",
    """
    CREATE TABLE IF NOT EXISTS ai_cache (
        content_hash   TEXT NOT NULL,
        provider       TEXT NOT NULL,
        model          TEXT NOT NULL,
        prompt_version TEXT NOT NULL,
        response_json  TEXT NOT NULL,
        created_at     TEXT NOT NULL,
        PRIMARY KEY (content_hash, provider, model, prompt_version)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS audit_logs (
        id           INTEGER PRIMARY KEY AUTOINCREMENT,
        actor        TEXT NOT NULL,
        action       TEXT NOT NULL,
        target       TEXT NOT NULL DEFAULT '',
        detail_json  TEXT NOT NULL DEFAULT '{}',
        created_at   TEXT NOT NULL
    )
    """,
    "CREATE INDEX IF NOT EXISTS ix_audit_created ON audit_logs(created_at)",
    """
    CREATE VIEW IF NOT EXISTS v_candidate_overview AS
    SELECT c.*,
           (SELECT vr.http_status FROM verification_results vr
             WHERE vr.candidate_id = c.id ORDER BY vr.checked_at DESC, vr.id DESC LIMIT 1) AS last_http_status,
           (SELECT vr.title FROM verification_results vr
             WHERE vr.candidate_id = c.id ORDER BY vr.checked_at DESC, vr.id DESC LIMIT 1) AS last_title,
           (SELECT cr.category FROM classification_results cr
             WHERE cr.candidate_id = c.id ORDER BY cr.created_at DESC, cr.id DESC LIMIT 1) AS last_category,
           (SELECT COUNT(1) FROM candidate_sources cs WHERE cs.candidate_id = c.id) AS source_count
    FROM candidates c
    """,
)

SCHEMA_VERSION = 1


def _dict_factory(cursor: sqlite3.Cursor, row: Sequence[Any]) -> dict[str, Any]:
    return {col[0]: row[idx] for idx, col in enumerate(cursor.description)}


class Database:
    """Thin, explicit data-access layer over a single SQLite file."""

    def __init__(self, path: Path | str) -> None:
        self.path = Path(path)

    # -- connection handling -------------------------------------------------
    def connect(self) -> sqlite3.Connection:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(self.path), timeout=8.0, isolation_level=None)
        conn.row_factory = _dict_factory
        for pragma in PRAGMAS:
            try:
                conn.execute(pragma)
            except sqlite3.DatabaseError:
                pass
        return conn

    @contextmanager
    def connection(self) -> Iterator[sqlite3.Connection]:
        conn = self.connect()
        try:
            yield conn
        finally:
            conn.close()

    @contextmanager
    def tx(self, immediate: bool = True) -> Iterator[sqlite3.Connection]:
        """Short transaction; rolls back on any exception."""
        conn = self.connect()
        try:
            conn.execute("BEGIN IMMEDIATE" if immediate else "BEGIN")
            try:
                yield conn
            except BaseException:
                conn.execute("ROLLBACK")
                raise
            else:
                conn.execute("COMMIT")
        finally:
            conn.close()

    # -- convenience queries -------------------------------------------------
    def q(self, sql: str, params: Sequence[Any] | dict[str, Any] = ()) -> list[dict[str, Any]]:
        with self.connection() as conn:
            cur = conn.execute(sql, params)
            return [dict(r) for r in cur.fetchall()]

    def q1(self, sql: str, params: Sequence[Any] | dict[str, Any] = ()) -> dict[str, Any] | None:
        with self.connection() as conn:
            cur = conn.execute(sql, params)
            row = cur.fetchone()
            return dict(row) if row else None

    def scalar(self, sql: str, params: Sequence[Any] | dict[str, Any] = (), default: Any = 0) -> Any:
        row = self.q1(sql, params)
        if not row:
            return default
        value = next(iter(row.values()))
        return default if value is None else value

    def x(self, sql: str, params: Sequence[Any] | dict[str, Any] = ()) -> int:
        with self.connection() as conn:
            cur = conn.execute(sql, params)
            return cur.lastrowid or cur.rowcount

    def xmany(self, sql: str, rows: Sequence[Sequence[Any]]) -> int:
        if not rows:
            return 0
        with self.tx() as conn:
            conn.executemany(sql, rows)
        return len(rows)

    # -- lifecycle -----------------------------------------------------------
    def initialize(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.connection() as conn:
            for statement in SCHEMA_STATEMENTS:
                conn.execute(statement)
            conn.execute(f"PRAGMA user_version={SCHEMA_VERSION}")
        self.set_setting_default("schema_version", str(SCHEMA_VERSION))

    def schema_version(self) -> int:
        return int(self.scalar("PRAGMA user_version", default=0))

    def healthy(self) -> bool:
        if not self.path.is_file():
            return False
        try:
            with self.connection() as conn:
                conn.execute("SELECT 1 FROM candidates LIMIT 1")
            return True
        except (OSError, sqlite3.DatabaseError):
            return False

    # -- settings ------------------------------------------------------------
    def set_setting_default(self, key: str, value: str) -> None:
        with self.tx() as conn:
            conn.execute(
                "INSERT INTO settings(key, value, updated_at) VALUES(?,?,?) "
                "ON CONFLICT(key) DO UPDATE SET updated_at=excluded.updated_at",
                (key, value, now_iso()),
            )

    def set_setting(self, key: str, value: str) -> None:
        with self.tx() as conn:
            conn.execute(
                "INSERT INTO settings(key, value, updated_at) VALUES(?,?,?) "
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at",
                (key, value, now_iso()),
            )

    def get_setting(self, key: str, default: str | None = None) -> str | None:
        row = self.q1("SELECT value FROM settings WHERE key = ?", (key,))
        return row["value"] if row else default

    # -- audit ---------------------------------------------------------------
    def audit(self, actor: str, action: str, target: str = "", detail: dict[str, Any] | None = None) -> None:
        import json

        self.x(
            "INSERT INTO audit_logs(actor, action, target, detail_json, created_at) VALUES(?,?,?,?,?)",
            (actor, action, target, json.dumps(detail or {}, ensure_ascii=False), now_iso()),
        )

    # -- statistics ----------------------------------------------------------
    def counts_by(self, column: str) -> dict[str, int]:
        if column not in {"status", "official_status", "category", "host"}:
            raise ValueError(f"unsupported column: {column}")
        rows = self.q(f"SELECT {column} AS k, COUNT(*) AS n FROM candidates GROUP BY {column}")
        return {(r["k"] or "UNKNOWN"): int(r["n"]) for r in rows}

    def total_candidates(self) -> int:
        return int(self.scalar("SELECT COUNT(*) FROM candidates", default=0))

    def official_score(self) -> int:
        """Points = unique candidates whose *recorded official* status is VALID."""
        return int(
            self.scalar(
                "SELECT COUNT(*) FROM candidates WHERE official_status = ?",
                (OfficialStatus.VALID.value,),
                default=0,
            )
        )
