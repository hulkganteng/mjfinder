"""Discovery engine contracts and orchestration.

An adapter never writes to the database. It returns candidates plus a cursor and
the :class:`DiscoveryService` persists them with full provenance, deduplicates,
and records the run in ``discovery_jobs`` so a long collection can be resumed.
"""

from __future__ import annotations

import uuid
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any

from ..config import Settings
from ..constants import CandidateStatus, POLICY_VERSION
from ..engine.validator import validate_url
from ..jobs.queue import JobQueue
from ..logging_setup import get_logger
from ..models import DiscoveredURL
from ..repository import Repositories
from ..timeutil import now_iso

logger = get_logger(__name__)


@dataclass
class DiscoveryResult:
    source_id: str
    candidates: list[DiscoveredURL] = field(default_factory=list)
    stats: dict[str, int] = field(default_factory=dict)
    cursor: dict[str, Any] = field(default_factory=dict)
    errors: list[str] = field(default_factory=list)
    partial: bool = False


class SourceAdapter(ABC):
    """One documented, authorised source of public data."""

    id: str = "base"
    name: str = "base"
    kind: str = "dataset"
    requires_network: bool = False

    def __init__(self, settings: Settings, config: dict[str, Any] | None = None) -> None:
        self.settings = settings
        self.config = config or {}

    def ensure_available(self) -> None:
        """Raise when prerequisites (network/credentials) are missing."""
        if self.requires_network and not self.settings.live_discovery_enabled:
            raise PermissionError(
                "LIVE_DISCOVERY_ENABLED=false. Aktifkan hanya untuk sumber publik yang "
                "memang mengizinkan akses otomatis."
            )

    @abstractmethod
    async def discover(
        self, *, topic: str | None = None, limit: int = 100, cursor: dict[str, Any] | None = None
    ) -> DiscoveryResult:
        """Collect candidates. Must respect ``limit`` and documented quotas."""


class DiscoveryService:
    def __init__(self, repos: Repositories, settings: Settings) -> None:
        self.repos = repos
        self.settings = settings
        self.jobs = JobQueue(repos.db)

    # ------------------------------------------------------------------
    async def run(
        self,
        adapter: SourceAdapter,
        *,
        topic: str | None = None,
        limit: int | None = None,
        resume: bool = False,
    ) -> dict[str, Any]:
        adapter.ensure_available()
        max_items = limit or int(adapter.config.get("max_items", 100))

        job_row = self._open_job(adapter, topic, resume=resume)
        cursor = job_row.get("cursor") or {}
        summary = {
            "job_id": job_row["id"],
            "source": adapter.id,
            "topic": topic or "",
            "fetched": 0,
            "new": 0,
            "existing": 0,
            "invalid": 0,
            "errors": [],
            "state": "RUNNING",
        }

        try:
            result = await adapter.discover(topic=topic, limit=max_items, cursor=cursor)
        except PermissionError as exc:
            self._finish_job(job_row["id"], "FAILED", cursor, summary, str(exc))
            raise
        except Exception as exc:
            self._finish_job(job_row["id"], "FAILED", cursor, summary, f"{type(exc).__name__}: {exc}")
            raise

        summary["errors"].extend(result.errors)
        summary["fetched"] = len(result.candidates)

        seen: set[str] = set()
        for discovered in result.candidates:
            validation = validate_url(discovered.original_url)
            if not validation.ok or validation.canonical is None:
                self.repos.add_invalid(
                    discovered.original_url,
                    code=validation.code,
                    message=validation.message,
                    source_name=discovered.source_name or adapter.id,
                    source_ref=discovered.source_ref,
                    method=discovered.method,
                    topic=discovered.topic or (topic or ""),
                )
                summary["invalid"] += 1
                continue

            canonical = validation.canonical
            if canonical.normalized in seen:
                continue
            seen.add(canonical.normalized)

            _cid, created = self.repos.ensure_candidate(
                discovered.original_url,
                canonical,
                status=CandidateStatus.DISCOVERED,
                source_name=discovered.source_name or adapter.id,
                source_ref=discovered.source_ref,
                method=discovered.method,
                topic=discovered.topic or (topic or ""),
                raw_text=discovered.raw_text,
                policy_version=POLICY_VERSION,
            )
            if created:
                summary["new"] += 1
            else:
                summary["existing"] += 1

        # Queue new candidates for verification when live verification is on.
        if self.settings.live_verification_enabled:
            pending = self.repos.candidate_ids_pending_verification(limit=max_items)
            self.jobs.enqueue_many(_verify_kind(), pending)

        state = "PAUSED" if result.partial else "DONE"
        summary["state"] = state
        self._finish_job(job_row["id"], state, result.cursor, summary, None)
        summary["cursor"] = result.cursor
        return summary

    # ------------------------------------------------------------------
    def _open_job(self, adapter: SourceAdapter, topic: str | None, *, resume: bool) -> dict[str, Any]:
        topic_id = topic or ""
        if resume:
            existing = self.repos.db.q1(
                "SELECT * FROM discovery_jobs WHERE source_id = ? AND topic_id = ? "
                "AND state IN ('RUNNING','PAUSED') ORDER BY created_at DESC LIMIT 1",
                (adapter.id, topic_id),
            )
            if existing:
                import json

                try:
                    cursor = json.loads(existing.get("cursor_json") or "{}")
                except Exception:
                    cursor = {}
                return {"id": existing["id"], "cursor": cursor}

        job_id = f"dj_{uuid.uuid4().hex[:12]}"
        now = now_iso()
        self.repos.db.x(
            "INSERT INTO discovery_jobs(id, source_id, topic_id, state, cursor_json, stats_json, created_at, updated_at) "
            "VALUES (?,?,?,?,?,?,?,?)",
            (job_id, adapter.id, topic_id, "RUNNING", "{}", "{}", now, now),
        )
        return {"id": job_id, "cursor": {}}

    def _finish_job(
        self, job_id: str, state: str, cursor: dict[str, Any], stats: dict[str, Any], error: str | None
    ) -> None:
        import json

        self.repos.db.x(
            "UPDATE discovery_jobs SET state = ?, cursor_json = ?, stats_json = ?, error = ?, updated_at = ? WHERE id = ?",
            (
                state,
                json.dumps(cursor, ensure_ascii=False),
                json.dumps({k: v for k, v in stats.items() if k != "errors"}, ensure_ascii=False),
                error,
                now_iso(),
                job_id,
            ),
        )

    # ------------------------------------------------------------------
    def history(self, limit: int = 20) -> list[dict[str, Any]]:
        return self.repos.db.q(
            "SELECT * FROM discovery_jobs ORDER BY created_at DESC LIMIT ?", (limit,)
        )


def _verify_kind():
    from ..constants import JobKind

    return JobKind.VERIFY


def make_adapter(settings: Settings, source_id: str) -> SourceAdapter:
    """Build a configured adapter by id (used by the CLI and the web UI)."""
    from .public_dataset import LocalFileAdapter, RemoteDatasetAdapter
    from .search_provider import build_search_adapter

    if source_id == "manual-input":
        return LocalFileAdapter(settings, {"id": "manual-input", "paths": []}, source_id="manual-input")
    if source_id == "manual-file":
        return LocalFileAdapter(settings, {"id": "manual-file", "paths": []})
    if source_id in {"public-dataset", "gov-advisory"}:
        return RemoteDatasetAdapter(settings, {"id": source_id})
    return build_search_adapter(settings, source_id)
