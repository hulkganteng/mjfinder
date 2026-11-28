"""High-level orchestration shared by the CLI and the web UI.

The pipeline is deliberately thin: it *sequences* the specialised engines and
persists their results. Business rules stay in the engines.
"""

from __future__ import annotations

import asyncio
import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Sequence

from ..ai import AIUnavailable, build_provider
from ..ai.base import AIClassifier
from ..config import Settings
from ..constants import (
    CandidateStatus,
    Category,
    ClassificationLayer,
    JobKind,
    POLICY_VERSION,
    ReviewDecision,
)
from ..engine.classifier import RuleClassifier
from ..engine.deduplicator import Deduplicator
from ..engine.evidence import EvidenceStore
from ..engine.exporter import Exporter
from ..engine.validator import submit_value, validate_recorded_form
from ..jobs.queue import JobQueue
from ..logging_setup import get_logger
from ..models import ReviewRequest, VerificationObservation
from ..repository import Repositories
from ..timeutil import now_iso
from ..engine.verifier import VerificationEngine, VerificationDisabled

logger = get_logger(__name__)


@dataclass
class ClassifyOutcome:
    candidate_id: str
    category: str
    confidence: float
    layer: str
    used_ai: bool = False
    error: str = ""


@dataclass
class VerifySummary:
    requested: int = 0
    ok: int = 0
    unreachable: int = 0
    blocked: int = 0
    error: int = 0
    skipped: int = 0
    observations: list[VerificationObservation] = field(default_factory=list)

    def as_dict(self) -> dict[str, Any]:
        return {
            "requested": self.requested,
            "ok": self.ok,
            "unreachable": self.unreachable,
            "blocked": self.blocked,
            "error": self.error,
            "skipped": self.skipped,
        }


@dataclass
class ClassifySummary:
    processed: int = 0
    ai_used: int = 0
    ai_failed: int = 0
    by_category: dict[str, int] = field(default_factory=dict)

    def as_dict(self) -> dict[str, Any]:
        return {
            "processed": self.processed,
            "ai_used": self.ai_used,
            "ai_failed": self.ai_failed,
            "by_category": self.by_category,
        }


class Pipeline:
    def __init__(self, repos: Repositories, settings: Settings) -> None:
        self.repos = repos
        self.settings = settings
        self.evidence = EvidenceStore(settings, repos)
        self.rule = RuleClassifier()
        self.jobs = JobQueue(repos.db)
        self.dedup = Deduplicator(repos)

    # ------------------------------------------------------------------
    # Verification
    # ------------------------------------------------------------------
    def verifier(self) -> VerificationEngine:
        return VerificationEngine(self.repos, self.settings, evidence=self.evidence)

    async def verify_candidates(
        self,
        candidate_ids: Sequence[str],
        *,
        concurrency: int | None = None,
        progress: Callable[[str, VerificationObservation], None] | None = None,
        on_error: Callable[[str, str], None] | None = None,
    ) -> VerifySummary:
        summary = VerifySummary(requested=len(candidate_ids))
        engine = self.verifier()
        engine.ensure_enabled()

        observations = await engine.verify_many(
            candidate_ids, concurrency=concurrency, progress=progress
        )
        for observation in observations:
            summary.observations.append(observation)
            key = observation.outcome.lower()
            if key == "ok":
                summary.ok += 1
            elif key == "unreachable":
                summary.unreachable += 1
            elif key == "blocked":
                summary.blocked += 1
            elif key == "skipped":
                summary.skipped += 1
            else:
                summary.error += 1
        missing = len(candidate_ids) - len(observations)
        if missing > 0:
            summary.error += missing
            if on_error:
                on_error("-", f"{missing} kandidat tidak menghasilkan observasi")
        return summary

    async def verify_with_queue(
        self,
        candidate_ids: Sequence[str],
        *,
        progress: Callable[[str, VerificationObservation], None] | None = None,
    ) -> VerifySummary:
        """Enqueue then drain, so an interrupted run is recoverable."""
        self.jobs.enqueue_many(JobKind.VERIFY, list(candidate_ids))
        self.jobs.recover_stale()
        summary = VerifySummary(requested=len(candidate_ids))
        engine = self.verifier()
        engine.ensure_enabled()

        while True:
            job = self.jobs.claim(JobKind.VERIFY)
            if job is None:
                break
            try:
                observation = await engine.verify_candidate(job["target_id"])
            except VerificationDisabled:
                self.jobs.fail(job["id"], "verification disabled", retry=False)
                raise
            except Exception as exc:  # pragma: no cover - defensive
                self.jobs.fail(job["id"], f"{type(exc).__name__}: {exc}")
                summary.error += 1
                continue
            self.jobs.complete(job["id"])
            summary.observations.append(observation)
            key = observation.outcome.lower()
            if key == "ok":
                summary.ok += 1
            elif key == "unreachable":
                summary.unreachable += 1
            elif key == "blocked":
                summary.blocked += 1
            elif key == "skipped":
                summary.skipped += 1
            else:
                summary.error += 1
            if progress:
                progress(job["target_id"], observation)
        return summary

    # ------------------------------------------------------------------
    # Classification
    # ------------------------------------------------------------------
    def _load_text(self, candidate_id: str, observation: dict[str, Any] | None) -> tuple[str, str, str]:
        """Return ``(text, title, meta)`` from stored evidence, else observation."""
        path = self.evidence.candidate_dir(candidate_id) / "extracted-text.txt"
        text = ""
        if path.exists():
            try:
                text = path.read_text(encoding="utf-8", errors="replace")
            except OSError:
                text = ""
        title = ""
        meta = ""
        if observation:
            title = observation.get("title") or ""
            meta = observation.get("meta_description") or ""
        return text, title, meta

    async def classify_candidates(
        self,
        candidate_ids: Sequence[str],
        *,
        use_ai: bool = False,
        provider_name: str | None = None,
        progress: Callable[[ClassifyOutcome], None] | None = None,
    ) -> ClassifySummary:
        summary = ClassifySummary()
        ai: AIClassifier | None = None
        ai_error = ""
        if use_ai:
            try:
                provider = build_provider(self.settings, provider_name)
                ai = AIClassifier(self.repos, self.settings, provider) if provider else None
                if ai is None:
                    ai_error = "AI tidak aktif (AI_ENABLED=false)"
            except AIUnavailable as exc:
                ai_error = str(exc)

        for candidate_id in candidate_ids:
            outcome = await self._classify_one(candidate_id, ai, ai_error)
            summary.processed += 1
            summary.by_category[outcome.category] = summary.by_category.get(outcome.category, 0) + 1
            if outcome.used_ai:
                summary.ai_used += 1
            if outcome.error and use_ai:
                summary.ai_failed += 1
            if progress:
                progress(outcome)
        return summary

    async def _classify_one(
        self, candidate_id: str, ai: AIClassifier | None, ai_error: str
    ) -> ClassifyOutcome:
        candidate = self.repos.get(candidate_id)
        if candidate is None:
            return ClassifyOutcome(candidate_id, Category.UNKNOWN.value, 0.0, "RULE", error="kandidat tidak ditemukan")

        observation = self.repos.latest_verification(candidate_id)
        outcome_name = (observation or {}).get("outcome") or ""
        http_status = (observation or {}).get("http_status")
        text, title, meta = self._load_text(candidate_id, observation)

        rule = self.rule.classify_text(
            text,
            title=title,
            meta_description=meta,
            http_status=http_status,
            outcome=outcome_name,
            host=candidate.get("host") or "",
            url=candidate.get("original_url") or "",
        )
        self.repos.add_classification(
            candidate_id,
            layer=ClassificationLayer.RULE,
            category=rule.category.value,
            confidence=rule.confidence,
            reason=rule.reason,
            positive=rule.positive,
            negative=rule.negative,
            evidence=[hit.get("excerpts", []) for hit in rule.positive][:10],
            provider="rules",
            model=self.rule.version,
            prompt_version="",
        )

        final_category = rule.category.value
        final_confidence = rule.confidence
        layer = "RULE"
        used_ai = False
        error = ai_error

        if ai is not None and rule.category not in {Category.UNREACHABLE, Category.PARKED_DOMAIN}:
            content_hash = (observation or {}).get("content_hash") or ""
            try:
                result = await ai.classify(
                    normalized_url=candidate.get("normalized_url") or "",
                    title=title,
                    http_status=http_status,
                    text=text or title,
                    content_hash=content_hash,
                )
                ai.store(candidate_id, result, content_hash=content_hash)
                final_category = result.classification.category
                final_confidence = result.classification.confidence
                layer = "AI"
                used_ai = True
                error = ""
            except AIUnavailable as exc:
                error = str(exc)
            except Exception as exc:  # pragma: no cover - provider dependent
                error = f"{type(exc).__name__}: {exc}"

        self.repos.db.x(
            "UPDATE candidates SET category = ?, confidence = ?, updated_at = ? WHERE id = ?",
            (final_category, final_confidence, now_iso(), candidate_id),
        )

        if outcome_name.upper() in {"OK"}:
            self.repos.set_status(candidate_id, CandidateStatus.PENDING_REVIEW)
        elif outcome_name.upper() in {"UNREACHABLE", "BLOCKED", "ERROR"}:
            self.repos.set_status(candidate_id, CandidateStatus.UNREACHABLE)

        return ClassifyOutcome(
            candidate_id=candidate_id,
            category=final_category,
            confidence=final_confidence,
            layer=layer,
            used_ai=used_ai,
            error=error,
        )

    # ------------------------------------------------------------------
    # Review
    # ------------------------------------------------------------------
    def review(self, request: ReviewRequest) -> dict[str, Any]:
        return self.repos.add_review(request)

    def pending_review_ids(self, limit: int = 200) -> list[str]:
        rows = self.repos.db.q(
            "SELECT id FROM candidates WHERE status = ? ORDER BY first_seen_at ASC LIMIT ?",
            (CandidateStatus.PENDING_REVIEW.value, limit),
        )
        return [row["id"] for row in rows]

    # ------------------------------------------------------------------
    # Batches
    # ------------------------------------------------------------------
    def build_batches(self, size: int | None = None) -> list[dict[str, Any]]:
        batch_size = size or self.settings.competition_batch_size
        if not 1 <= batch_size <= 20:
            raise ValueError("ukuran batch harus 1..20 sesuai aturan resmi")

        approved = self.repos.approved_unbatched()
        valid: list[dict[str, Any]] = []
        skipped: list[dict[str, str]] = []
        for row in approved:
            normalized = row.get("normalized_url") or ""
            result = validate_recorded_form(normalized)
            if not result.ok:
                skipped.append({"candidate_id": row["id"], "reason": f"{result.code}: {result.message}"})
                self.repos.set_status(
                    row["id"],
                    CandidateStatus.INVALID,
                    reason=f"gagal validasi saat batching: {result.code}",
                )
                continue
            valid.append(row)

        batches: list[dict[str, Any]] = []
        for index in range(0, len(valid), batch_size):
            chunk = valid[index : index + batch_size]
            items = []
            for position, row in enumerate(chunk, start=1):
                value = submit_value(
                    row["normalized_url"],
                    row.get("original_url") or "",
                    self.settings.submit_form_style,
                )
                items.append((row["id"], value, position))
            batch_id = self.repos.create_batch(
                items,
                policy_version=POLICY_VERSION,
                submit_form_style=self.settings.submit_form_style,
                batch_size_limit=batch_size,
            )
            batches.append(
                {
                    "batch_id": batch_id,
                    "count": len(items),
                    "values": [value for _cid, value, _pos in items],
                    "copy_text": "\n".join(value for _cid, value, _pos in items),
                }
            )
        if skipped:
            logger.warning("kandidat dilewati saat batching: %s", json.dumps(skipped, ensure_ascii=False))
        return batches

    # ------------------------------------------------------------------
    # Export
    # ------------------------------------------------------------------
    def exporter(self) -> Exporter:
        return Exporter(self.repos, self.settings)
