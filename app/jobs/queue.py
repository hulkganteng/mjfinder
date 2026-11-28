"""Persistent processing queue with atomic claim, lease and recovery.

Why this exists: a verification run over hundreds of candidates can be
interrupted (Ctrl+C, crash, laptop sleep). Work must not be lost and must not be
processed twice. The queue stores one row per ``(kind, target_id)``, claims with
an atomic ``UPDATE ... WHERE state='QUEUED'`` inside an immediate transaction,
and holds a lease so a crashed worker's jobs become reclaimable.
"""

from __future__ import annotations

import uuid
from datetime import timedelta
from typing import Any

from ..constants import JobKind, JobState
from ..database import Database
from ..logging_setup import get_logger
from ..timeutil import now_iso, parse_iso, to_iso, utcnow

logger = get_logger(__name__)

DEFAULT_LEASE_SECONDS = 300


class JobQueue:
    def __init__(self, db: Database) -> None:
        self.db = db

    # ------------------------------------------------------------------
    def enqueue(self, kind: JobKind, target_id: str, *, max_attempts: int = 3) -> str:
        job_id = f"job_{uuid.uuid4().hex[:12]}"
        now = now_iso()
        with self.db.tx() as conn:
            existing = conn.execute(
                "SELECT id, state FROM processing_jobs WHERE kind = ? AND target_id = ?",
                (kind.value, target_id),
            ).fetchone()
            if existing:
                if existing["state"] in {JobState.QUEUED.value, JobState.RUNNING.value}:
                    return existing["id"]
                conn.execute(
                    "UPDATE processing_jobs SET state = ?, lease_until = NULL, attempts = 0, "
                    "last_error = NULL, updated_at = ? WHERE id = ?",
                    (JobState.QUEUED.value, now, existing["id"]),
                )
                return existing["id"]
            conn.execute(
                "INSERT INTO processing_jobs(id, kind, target_id, state, attempts, max_attempts, created_at, updated_at) "
                "VALUES (?,?,?,?,0,?,?,?)",
                (job_id, kind.value, target_id, JobState.QUEUED.value, max_attempts, now, now),
            )
        return job_id

    def enqueue_many(self, kind: JobKind, target_ids: list[str], *, max_attempts: int = 3) -> int:
        count = 0
        for target_id in target_ids:
            self.enqueue(kind, target_id, max_attempts=max_attempts)
            count += 1
        return count

    # ------------------------------------------------------------------
    def claim(self, kind: JobKind, *, lease_seconds: int = DEFAULT_LEASE_SECONDS) -> dict[str, Any] | None:
        """Atomically claim one queued job. Returns the row or ``None``."""
        lease_until = to_iso(utcnow() + timedelta(seconds=lease_seconds))
        now = now_iso()
        with self.db.tx() as conn:
            row = conn.execute(
                "SELECT * FROM processing_jobs WHERE kind = ? AND state = ? "
                "ORDER BY created_at ASC, id ASC LIMIT 1",
                (kind.value, JobState.QUEUED.value),
            ).fetchone()
            if not row:
                return None
            conn.execute(
                "UPDATE processing_jobs SET state = ?, lease_until = ?, attempts = attempts + 1, updated_at = ? "
                "WHERE id = ? AND state = ?",
                (JobState.RUNNING.value, lease_until, now, row["id"], JobState.QUEUED.value),
            )
            claimed = dict(row)
            claimed["state"] = JobState.RUNNING.value
            claimed["lease_until"] = lease_until
            claimed["attempts"] = int(claimed.get("attempts", 0)) + 1
            return claimed

    def complete(self, job_id: str) -> None:
        self.db.x(
            "UPDATE processing_jobs SET state = ?, lease_until = NULL, last_error = NULL, updated_at = ? WHERE id = ?",
            (JobState.DONE.value, now_iso(), job_id),
        )

    def fail(self, job_id: str, error: str, *, retry: bool = True) -> str:
        row = self.db.q1("SELECT attempts, max_attempts FROM processing_jobs WHERE id = ?", (job_id,))
        if row is None:
            return JobState.FAILED.value
        attempts = int(row["attempts"])
        max_attempts = int(row["max_attempts"])
        if retry and attempts < max_attempts:
            state = JobState.QUEUED.value
        else:
            state = JobState.FAILED.value
        self.db.x(
            "UPDATE processing_jobs SET state = ?, lease_until = NULL, last_error = ?, updated_at = ? WHERE id = ?",
            (state, (error or "")[:500], now_iso(), job_id),
        )
        return state

    def cancel(self, job_id: str) -> bool:
        changed = self.db.x(
            "UPDATE processing_jobs SET state = ?, lease_until = NULL, updated_at = ? "
            "WHERE id = ? AND state IN (?,?)",
            (JobState.CANCELLED.value, now_iso(), job_id, JobState.QUEUED.value, JobState.RUNNING.value),
        )
        return bool(changed)

    # ------------------------------------------------------------------
    def recover_stale(self, *, kind: JobKind | None = None) -> int:
        """Return expired leases to QUEUED so a restart resumes the work."""
        now = utcnow()
        params: list[Any] = [JobState.RUNNING.value]
        sql = "SELECT id, kind, lease_until, attempts, max_attempts FROM processing_jobs WHERE state = ?"
        if kind is not None:
            sql += " AND kind = ?"
            params.append(kind.value)
        rows = self.db.q(sql, params)
        recovered = 0
        for row in rows:
            lease = parse_iso(row["lease_until"])
            if lease is not None and lease > now:
                continue
            if int(row["attempts"]) >= int(row["max_attempts"]):
                self.db.x(
                    "UPDATE processing_jobs SET state = ?, lease_until = NULL, updated_at = ? WHERE id = ?",
                    (JobState.FAILED.value, now_iso(), row["id"]),
                )
                continue
            self.db.x(
                "UPDATE processing_jobs SET state = ?, lease_until = NULL, updated_at = ? WHERE id = ?",
                (JobState.QUEUED.value, now_iso(), row["id"]),
            )
            recovered += 1
        return recovered

    # ------------------------------------------------------------------
    def stats(self) -> dict[str, int]:
        rows = self.db.q("SELECT state, COUNT(*) AS n FROM processing_jobs GROUP BY state")
        by_state = {row["state"]: int(row["n"]) for row in rows}
        by_kind = {
            row["kind"]: int(row["n"])
            for row in self.db.q("SELECT kind, COUNT(*) AS n FROM processing_jobs GROUP BY kind")
        }
        result = {"total": sum(by_state.values())}
        for state in JobState:
            result[state.value.lower()] = by_state.get(state.value, 0)
        result["kinds"] = by_kind  # type: ignore[assignment]
        return result

    def list_jobs(self, *, state: str | None = None, limit: int = 100) -> list[dict[str, Any]]:
        if state:
            return self.db.q(
                "SELECT * FROM processing_jobs WHERE state = ? ORDER BY created_at DESC LIMIT ?",
                (state, limit),
            )
        return self.db.q("SELECT * FROM processing_jobs ORDER BY created_at DESC LIMIT ?", (limit,))

    def drain(self, kind: JobKind, *, lease_seconds: int = DEFAULT_LEASE_SECONDS):
        """Yield claimed jobs until the queue is empty (generator, caller-driven)."""
        while True:
            job = self.claim(kind, lease_seconds=lease_seconds)
            if job is None:
                return
            yield job
