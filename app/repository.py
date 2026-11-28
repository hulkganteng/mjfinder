"""Repository layer: the only place that knows SQL for domain objects.

Keeping SQL here means the engine, CLI and web app share identical semantics
(especially the invariants: one canonical row per recorded form, provenance is
append-only, official status never derived from internal status).
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterable, Sequence
from typing import Any

from .constants import (
    CandidateStatus,
    Category,
    ClassificationLayer,
    OfficialStatus,
    POLICY_VERSION,
    ReviewDecision,
    REVIEW_STATUS_MAP,
)
from .database import Database
from .models import (
    CanonicalURL,
    ImportCommitResult,
    ReviewRequest,
    StatsBundle,
    VerificationObservation,
)
from .engine.validator import submit_value, validate_recorded_form
from .timeutil import now_iso


def candidate_id_for(normalized: str) -> str:
    digest = hashlib.sha256(normalized.encode("utf-8")).hexdigest()[:16]
    return f"c_{digest}"


def invalid_id_for(raw: str) -> str:
    digest = hashlib.sha256(raw.strip().encode("utf-8", "replace")).hexdigest()[:16]
    return f"x_{digest}"


class Repositories:
    def __init__(self, db: Database) -> None:
        self.db = db

    # ------------------------------------------------------------------
    # Candidates
    # ------------------------------------------------------------------
    def get(self, candidate_id: str) -> dict[str, Any] | None:
        return self.db.q1(
            "SELECT * FROM v_candidate_overview WHERE id = ?",
            (candidate_id,),
        )

    def get_by_normalized(self, normalized: str) -> dict[str, Any] | None:
        return self.db.q1("SELECT * FROM candidates WHERE normalized_url = ?", (normalized,))

    def ensure_candidate(
        self,
        original_url: str,
        canonical: CanonicalURL,
        *,
        status: CandidateStatus = CandidateStatus.DISCOVERED,
        source_name: str,
        source_ref: str = "",
        method: str = "import",
        topic: str = "",
        raw_text: str = "",
        policy_version: str = POLICY_VERSION,
    ) -> tuple[str, bool]:
        """Insert (or reuse) the canonical row and append provenance.

        Returns ``(candidate_id, created)``. Re-importing the same recorded form
        is idempotent: the row is reused and the new source is recorded.
        """
        cid = candidate_id_for(canonical.normalized)
        now = now_iso()
        created = False

        with self.db.tx() as conn:
            existing = conn.execute(
                "SELECT id FROM candidates WHERE normalized_url = ?", (canonical.normalized,)
            ).fetchone()
            if existing:
                cid = existing["id"]
            else:
                conn.execute(
                    """
                    INSERT INTO candidates (
                        id, original_url, normalized_url, fetch_url, host, path, status,
                        policy_version, first_seen_at, updated_at
                    ) VALUES (?,?,?,?,?,?,?,?,?,?)
                    """,
                    (
                        cid,
                        original_url,
                        canonical.normalized,
                        f"{canonical.scheme or 'http'}://{canonical.normalized}",
                        canonical.host,
                        canonical.path,
                        status.value,
                        policy_version,
                        now,
                        now,
                    ),
                )
                created = True

            conn.execute(
                """
                INSERT OR IGNORE INTO candidate_sources (
                    candidate_id, source_name, source_ref, method, topic, raw_text, discovered_at
                ) VALUES (?,?,?,?,?,?,?)
                """,
                (cid, source_name, source_ref, method, topic, raw_text[:2000], now),
            )
        return cid, created

    def add_invalid(
        self,
        original_url: str,
        code: str,
        message: str,
        *,
        source_name: str,
        source_ref: str = "",
        method: str = "import",
        topic: str = "",
        policy_version: str = POLICY_VERSION,
    ) -> tuple[str, bool]:
        """Record a rejected entry so error reports are complete and exportable."""
        cid = invalid_id_for(original_url + "|" + code)
        now = now_iso()
        reason = f"{code}: {message}" if code else message
        with self.db.tx() as conn:
            existing = conn.execute("SELECT id FROM candidates WHERE id = ?", (cid,)).fetchone()
            if existing:
                conn.execute(
                    "UPDATE candidates SET updated_at = ? WHERE id = ?",
                    (now, cid),
                )
                created = False
            else:
                conn.execute(
                    """
                    INSERT INTO candidates (
                        id, original_url, normalized_url, fetch_url, host, path, status,
                        invalid_reason, policy_version, first_seen_at, updated_at
                    ) VALUES (?,?,NULL,NULL,'','',?,?,?,?,?)
                    """,
                    (cid, original_url, CandidateStatus.INVALID.value, reason, policy_version, now, now),
                )
                created = True
            conn.execute(
                """
                INSERT OR IGNORE INTO candidate_sources (
                    candidate_id, source_name, source_ref, method, topic, raw_text, discovered_at
                ) VALUES (?,?,?,?,?,?,?)
                """,
                (cid, source_name, source_ref, method, topic, original_url[:2000], now),
            )
        return cid, created

    def set_status(
        self,
        candidate_id: str,
        status: CandidateStatus,
        *,
        reason: str | None = None,
        duplicate_of: str | None = None,
    ) -> None:
        now = now_iso()
        fields = ["status = ?", "updated_at = ?"]
        params: list[Any] = [status.value, now]
        if reason is not None:
            fields.append("invalid_reason = ?")
            params.append(reason)
        if duplicate_of is not None:
            fields.append("duplicate_of = ?")
            params.append(duplicate_of)
        params.append(candidate_id)
        self.db.x(f"UPDATE candidates SET {', '.join(fields)} WHERE id = ?", params)

    def mark_duplicate(self, candidate_id: str, duplicate_of: str, reason: str) -> None:
        self.db.x(
            "UPDATE candidates SET status = ?, duplicate_of = ?, duplicate_reason = ?, updated_at = ? WHERE id = ?",
            (CandidateStatus.DUPLICATE.value, duplicate_of, reason, now_iso(), candidate_id),
        )

    def update_candidate(self, candidate_id: str, **fields: Any) -> None:
        allowed = {"notes", "category", "confidence", "official_status", "official_reason", "fetch_url"}
        updates = {k: v for k, v in fields.items() if k in allowed}
        if not updates:
            return
        updates["updated_at"] = now_iso()
        assignments = ", ".join(f"{key} = ?" for key in updates)
        self.db.x(
            f"UPDATE candidates SET {assignments} WHERE id = ?",
            list(updates.values()) + [candidate_id],
        )

    def count(self, *, status: CandidateStatus | None = None) -> int:
        if status is None:
            return int(self.db.scalar("SELECT COUNT(*) FROM candidates", default=0))
        return int(
            self.db.scalar("SELECT COUNT(*) FROM candidates WHERE status = ?", (status.value,), default=0)
        )

    def list_candidates(
        self,
        *,
        status: str | None = None,
        category: str | None = None,
        official_status: str | None = None,
        source: str | None = None,
        query: str | None = None,
        host: str | None = None,
        limit: int = 50,
        offset: int = 0,
        order: str = "first_seen_at DESC",
    ) -> tuple[list[dict[str, Any]], int]:
        where: list[str] = []
        params: list[Any] = []
        if status:
            where.append("c.status = ?")
            params.append(status)
        if category:
            where.append("c.category = ?")
            params.append(category)
        if official_status:
            where.append("c.official_status = ?")
            params.append(official_status)
        if host:
            where.append("c.host = ?")
            params.append(host)
        if query:
            where.append("(c.original_url LIKE ? OR c.normalized_url LIKE ? OR c.notes LIKE ?)")
            like = f"%{query}%"
            params.extend([like, like, like])
        if source:
            where.append(
                "EXISTS (SELECT 1 FROM candidate_sources s WHERE s.candidate_id = c.id AND s.source_name = ?)"
            )
            params.append(source)

        clause = f"WHERE {' AND '.join(where)}" if where else ""
        safe_orders = {
            "first_seen_at DESC",
            "first_seen_at ASC",
            "updated_at DESC",
            "host ASC",
            "status ASC",
            "normalized_url ASC",
        }
        order_clause = order if order in safe_orders else "first_seen_at DESC"

        total = int(
            self.db.scalar(f"SELECT COUNT(*) FROM candidates c {clause}", params, default=0)
        )
        rows = self.db.q(
            f"SELECT c.* FROM candidates c {clause} ORDER BY {order_clause} LIMIT ? OFFSET ?",
            params + [limit, offset],
        )
        return rows, total

    def candidate_ids_by_status(self, status: CandidateStatus, limit: int = 500) -> list[str]:
        rows = self.db.q(
            "SELECT id FROM candidates WHERE status = ? ORDER BY first_seen_at ASC LIMIT ?",
            (status.value, limit),
        )
        return [r["id"] for r in rows]

    def candidate_ids_pending_verification(self, limit: int = 500) -> list[str]:
        rows = self.db.q(
            "SELECT id FROM candidates WHERE status IN (?,?) ORDER BY first_seen_at ASC LIMIT ?",
            (CandidateStatus.DISCOVERED.value, CandidateStatus.QUEUED.value, limit),
        )
        return [r["id"] for r in rows]

    def candidate_ids_pending_classification(self, limit: int = 500) -> list[str]:
        rows = self.db.q(
            """
            SELECT c.id FROM candidates c
            WHERE c.normalized_url IS NOT NULL
              AND c.status IN (?,?,?)
              AND NOT EXISTS (
                  SELECT 1 FROM classification_results cr
                  WHERE cr.candidate_id = c.id AND cr.layer = ?
              )
            ORDER BY c.first_seen_at ASC LIMIT ?
            """,
            (
                CandidateStatus.VERIFIED.value,
                CandidateStatus.PENDING_REVIEW.value,
                CandidateStatus.QUEUED.value,
                ClassificationLayer.RULE.value,
                limit,
            ),
        )
        return [r["id"] for r in rows]

    def approved_unbatched(self, limit: int | None = None) -> list[dict[str, Any]]:
        sql = """
            SELECT c.* FROM candidates c
            WHERE c.status = ?
              AND c.official_status = ?
              AND NOT EXISTS (
                  SELECT 1 FROM submission_batch_items bi WHERE bi.candidate_id = c.id
              )
            ORDER BY c.first_seen_at ASC
        """
        params: list[Any] = [CandidateStatus.APPROVED.value, OfficialStatus.NOT_SUBMITTED.value]
        if limit is not None:
            sql += " LIMIT ?"
            params.append(limit)
        return self.db.q(sql, params)

    def host_groups(self, min_size: int = 2, limit: int = 100) -> list[dict[str, Any]]:
        return self.db.q(
            """
            SELECT host, COUNT(*) AS n FROM candidates
            WHERE normalized_url IS NOT NULL
            GROUP BY host HAVING COUNT(*) >= ?
            ORDER BY n DESC LIMIT ?
            """,
            (min_size, limit),
        )

    # ------------------------------------------------------------------
    # Provenance
    # ------------------------------------------------------------------
    def list_sources(self, candidate_id: str) -> list[dict[str, Any]]:
        return self.db.q(
            "SELECT * FROM candidate_sources WHERE candidate_id = ? ORDER BY discovered_at ASC",
            (candidate_id,),
        )

    def count_sources_by_name(self) -> dict[str, int]:
        rows = self.db.q(
            "SELECT source_name AS k, COUNT(DISTINCT candidate_id) AS n FROM candidate_sources GROUP BY source_name"
        )
        return {r["k"]: int(r["n"]) for r in rows}

    # ------------------------------------------------------------------
    # Verification
    # ------------------------------------------------------------------
    def add_verification(self, observation: VerificationObservation) -> int:
        payload = {
            "redirect_chain": observation.redirect_chain,
            "headers": observation.headers,
            "visible_text_chars": len(observation.visible_text),
            "notes": observation.notes,
        }
        return int(
            self.db.x(
                """
                INSERT INTO verification_results (
                    candidate_id, stage, outcome, http_status, final_url, title, meta_description,
                    content_type, content_hash, response_bytes, elapsed_ms, peer_ip, error,
                    observation_json, checked_at
                ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                """,
                (
                    observation.candidate_id,
                    observation.stage,
                    observation.outcome,
                    observation.http_status,
                    observation.final_url,
                    observation.title,
                    observation.meta_description,
                    observation.content_type,
                    observation.content_hash,
                    observation.response_bytes,
                    observation.elapsed_ms,
                    observation.peer_ip,
                    observation.error,
                    json.dumps(payload, ensure_ascii=False),
                    observation.checked_at or now_iso(),
                ),
            )
        )

    def latest_verification(
        self, candidate_id: str, stage: str | None = None
    ) -> dict[str, Any] | None:
        if stage:
            return self.db.q1(
                "SELECT * FROM verification_results WHERE candidate_id = ? AND stage = ? "
                "ORDER BY checked_at DESC, id DESC LIMIT 1",
                (candidate_id, stage),
            )
        return self.db.q1(
            "SELECT * FROM verification_results WHERE candidate_id = ? ORDER BY checked_at DESC, id DESC LIMIT 1",
            (candidate_id,),
        )

    def verification_history(self, candidate_id: str) -> list[dict[str, Any]]:
        return self.db.q(
            "SELECT * FROM verification_results WHERE candidate_id = ? ORDER BY checked_at ASC, id ASC",
            (candidate_id,),
        )

    def candidates_sharing_content_hash(self, content_hash: str, exclude: str) -> list[dict[str, Any]]:
        return self.db.q(
            """
            SELECT DISTINCT c.id, c.normalized_url, c.host
            FROM verification_results vr JOIN candidates c ON c.id = vr.candidate_id
            WHERE vr.content_hash = ? AND c.id != ?
            """,
            (content_hash, exclude),
        )

    # ------------------------------------------------------------------
    # Classification
    # ------------------------------------------------------------------
    def add_classification(
        self,
        candidate_id: str,
        *,
        layer: ClassificationLayer,
        category: str,
        confidence: float,
        reason: str,
        positive: Sequence[Any] = (),
        negative: Sequence[Any] = (),
        evidence: Sequence[Any] = (),
        provider: str = "",
        model: str = "",
        prompt_version: str = "",
    ) -> int:
        return int(
            self.db.x(
                """
                INSERT INTO classification_results (
                    candidate_id, layer, category, confidence, reason, positive_json,
                    negative_json, evidence_json, provider, model, prompt_version, created_at
                ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)
                """,
                (
                    candidate_id,
                    layer.value,
                    category,
                    float(confidence),
                    reason,
                    json.dumps(list(positive), ensure_ascii=False),
                    json.dumps(list(negative), ensure_ascii=False),
                    json.dumps(list(evidence), ensure_ascii=False),
                    provider,
                    model,
                    prompt_version,
                    now_iso(),
                ),
            )
        )

    def latest_classification(
        self, candidate_id: str, layer: str | None = None
    ) -> dict[str, Any] | None:
        if layer:
            return self.db.q1(
                "SELECT * FROM classification_results WHERE candidate_id = ? AND layer = ? "
                "ORDER BY created_at DESC, id DESC LIMIT 1",
                (candidate_id, layer),
            )
        return self.db.q1(
            "SELECT * FROM classification_results WHERE candidate_id = ? ORDER BY created_at DESC, id DESC LIMIT 1",
            (candidate_id,),
        )

    def classification_history(self, candidate_id: str) -> list[dict[str, Any]]:
        return self.db.q(
            "SELECT * FROM classification_results WHERE candidate_id = ? ORDER BY created_at ASC, id ASC",
            (candidate_id,),
        )

    # ------------------------------------------------------------------
    # Evidence
    # ------------------------------------------------------------------
    def add_evidence(
        self,
        candidate_id: str,
        *,
        kind: str,
        path: str,
        sha256: str,
        size: int,
        provenance: str = "",
    ) -> None:
        self.db.x(
            "INSERT OR IGNORE INTO evidence(candidate_id, kind, path, sha256, bytes, provenance, created_at) "
            "VALUES (?,?,?,?,?,?,?)",
            (candidate_id, kind, path, sha256, size, provenance, now_iso()),
        )

    def list_evidence(self, candidate_id: str) -> list[dict[str, Any]]:
        return self.db.q(
            "SELECT * FROM evidence WHERE candidate_id = ? ORDER BY created_at ASC", (candidate_id,)
        )

    def all_evidence(self) -> list[dict[str, Any]]:
        return self.db.q("SELECT * FROM evidence ORDER BY candidate_id, created_at ASC")

    # ------------------------------------------------------------------
    # Review
    # ------------------------------------------------------------------
    def add_review(self, request: ReviewRequest) -> dict[str, Any]:
        now = now_iso()
        status = REVIEW_STATUS_MAP[request.decision]
        self.db.x(
            "INSERT INTO review_decisions(candidate_id, decision, reason, reviewer, evidence_refs, decided_at) "
            "VALUES (?,?,?,?,?,?)",
            (
                request.candidate_id,
                request.decision.value,
                request.reason,
                request.reviewer,
                json.dumps(request.evidence_refs, ensure_ascii=False),
                now,
            ),
        )
        self.db.x(
            "UPDATE candidates SET status = ?, updated_at = ?, invalid_reason = NULL WHERE id = ?",
            (status.value, now, request.candidate_id),
        )
        self.db.audit(
            actor=request.reviewer,
            action=f"review:{request.decision.value}",
            target=request.candidate_id,
            detail={"reason": request.reason},
        )
        return {
            "candidate_id": request.candidate_id,
            "decision": request.decision.value,
            "status": status.value,
            "decided_at": now,
        }

    def list_reviews(self, candidate_id: str) -> list[dict[str, Any]]:
        return self.db.q(
            "SELECT * FROM review_decisions WHERE candidate_id = ? ORDER BY decided_at ASC, id ASC",
            (candidate_id,),
        )

    def recent_reviews(self, limit: int = 20) -> list[dict[str, Any]]:
        return self.db.q(
            "SELECT r.*, c.normalized_url FROM review_decisions r "
            "JOIN candidates c ON c.id = r.candidate_id ORDER BY r.decided_at DESC, r.id DESC LIMIT ?",
            (limit,),
        )

    # ------------------------------------------------------------------
    # Official results
    # ------------------------------------------------------------------
    def record_official_status(
        self,
        candidate_id: str,
        status: OfficialStatus,
        *,
        reason: str = "",
        entry_id: str = "",
        batch_id: str | None = None,
        actor: str = "operator",
    ) -> None:
        now = now_iso()
        with self.db.tx() as conn:
            conn.execute(
                "UPDATE candidates SET official_status = ?, official_reason = ?, updated_at = ? WHERE id = ?",
                (status.value, reason, now, candidate_id),
            )
            conn.execute(
                "INSERT OR IGNORE INTO submission_records("
                "candidate_id, batch_id, official_status, official_reason, entry_id, recorded_at"
                ") VALUES (?,?,?,?,?,?)",
                (candidate_id, batch_id, status.value, reason, entry_id, now),
            )
        self.db.audit(
            actor=actor,
            action=f"official:{status.value}",
            target=candidate_id,
            detail={"reason": reason, "entry_id": entry_id, "batch_id": batch_id},
        )

    def official_score(self) -> int:
        """Points = unique candidates whose *recorded official* status is VALID."""
        return int(
            self.db.scalar(
                "SELECT COUNT(*) FROM candidates WHERE official_status = ?",
                (OfficialStatus.VALID.value,),
                default=0,
            )
        )

    def submission_records(self, candidate_id: str) -> list[dict[str, Any]]:
        return self.db.q(
            "SELECT * FROM submission_records WHERE candidate_id = ? ORDER BY recorded_at ASC",
            (candidate_id,),
        )

    # ------------------------------------------------------------------
    # Batches
    # ------------------------------------------------------------------
    def next_batch_sequence(self) -> int:
        return int(self.db.scalar("SELECT COALESCE(MAX(sequence), 0) FROM submission_batches", default=0)) + 1

    def create_batch(
        self,
        items: Sequence[tuple[str, str, int]],
        *,
        policy_version: str,
        submit_form_style: str,
        batch_size_limit: int,
    ) -> str:
        """Persist a batch snapshot. ``items`` is ``(candidate_id, submit_value, position)``."""
        if not items:
            raise ValueError("batch tidak boleh kosong")
        if len(items) > batch_size_limit:
            raise ValueError(f"batch melebihi batas {batch_size_limit} entri")
        sequence = self.next_batch_sequence()
        batch_id = f"b_{sequence:04d}"
        now = now_iso()
        with self.db.tx() as conn:
            conn.execute(
                "INSERT INTO submission_batches("
                "id, sequence, batch_size, policy_version, submit_form_style, item_count, state, created_at"
                ") VALUES (?,?,?,?,?,?,?,?)",
                (batch_id, sequence, len(items), policy_version, submit_form_style, len(items), "DRAFT", now),
            )
            conn.executemany(
                "INSERT INTO submission_batch_items(batch_id, candidate_id, position, submit_value) VALUES (?,?,?,?)",
                [(batch_id, cid, position, value) for cid, value, position in items],
            )
        self.db.audit(
            actor="operator",
            action="batch:create",
            target=batch_id,
            detail={"size": len(items), "policy_version": policy_version},
        )
        return batch_id

    def list_batches(self) -> list[dict[str, Any]]:
        return self.db.q("SELECT * FROM submission_batches ORDER BY sequence ASC")

    def batch_items(self, batch_id: str) -> list[dict[str, Any]]:
        return self.db.q(
            "SELECT bi.*, c.original_url, c.normalized_url, c.host, c.status, c.official_status "
            "FROM submission_batch_items bi JOIN candidates c ON c.id = bi.candidate_id "
            "WHERE bi.batch_id = ? ORDER BY bi.position ASC",
            (batch_id,),
        )

    def set_batch_state(self, batch_id: str, state: str) -> None:
        self.db.x("UPDATE submission_batches SET state = ? WHERE id = ?", (state, batch_id))

    # ------------------------------------------------------------------
    # Aggregates
    # ------------------------------------------------------------------
    def stats(self) -> StatsBundle:
        by_status = self.db.counts_by("status")
        by_official = self.db.counts_by("official_status")
        by_category = self.db.counts_by("category")

        total = sum(by_status.values())
        unique_urls = int(
            self.db.scalar("SELECT COUNT(*) FROM candidates WHERE normalized_url IS NOT NULL", default=0)
        )
        errors = int(
            self.db.scalar(
                "SELECT COUNT(DISTINCT candidate_id) FROM verification_results WHERE outcome = 'ERROR'",
                default=0,
            )
        )

        return StatsBundle(
            total_candidates=total,
            unique_urls=unique_urls,
            invalid=by_status.get(CandidateStatus.INVALID.value, 0),
            duplicates=by_status.get(CandidateStatus.DUPLICATE.value, 0),
            pending_verification=by_status.get(CandidateStatus.DISCOVERED.value, 0)
            + by_status.get(CandidateStatus.QUEUED.value, 0),
            verified=by_status.get(CandidateStatus.VERIFIED.value, 0),
            awaiting_review=by_status.get(CandidateStatus.PENDING_REVIEW.value, 0)
            + by_status.get(CandidateStatus.VERIFIED.value, 0),
            approved=by_status.get(CandidateStatus.APPROVED.value, 0),
            rejected=by_status.get(CandidateStatus.REJECTED.value, 0),
            unreachable=by_status.get(CandidateStatus.UNREACHABLE.value, 0),
            errors=errors,
            official_valid=by_official.get(OfficialStatus.VALID.value, 0),
            official_pending=by_official.get(OfficialStatus.PENDING.value, 0),
            official_duplicate=by_official.get(OfficialStatus.DUPLICATE.value, 0),
            official_rejected=by_official.get(OfficialStatus.REJECTED.value, 0),
            official_not_submitted=by_official.get(OfficialStatus.NOT_SUBMITTED.value, 0),
            batches=int(self.db.scalar("SELECT COUNT(*) FROM submission_batches", default=0)),
            by_category={k: v for k, v in by_category.items()},
            by_source=self.count_sources_by_name(),
            by_status=by_status,
        )

    # ------------------------------------------------------------------
    # Import commit helper
    # ------------------------------------------------------------------
    def commit_import_rows(
        self,
        rows: Iterable[Any],
        *,
        source_name: str,
        method: str,
        topic: str,
        import_id: str,
    ) -> ImportCommitResult:
        result = ImportCommitResult(import_id=import_id)
        for row in rows:
            if row.action == "skipped":
                result.skipped += 1
                continue
            if row.action == "invalid":
                self.add_invalid(
                    row.original_url,
                    code=row.reason.split(":", 1)[0].strip(),
                    message=row.reason,
                    source_name=source_name,
                    source_ref=row.source_ref or import_id,
                    method=method,
                    topic=topic,
                )
                result.invalid += 1
                continue
            canonical = row.canonical
            if canonical is None:
                result.skipped += 1
                continue
            _, created = self.ensure_candidate(
                row.original_url,
                canonical,
                source_name=source_name,
                source_ref=row.source_ref or import_id,
                method=method,
                topic=topic,
            )
            if created:
                result.inserted += 1
            else:
                result.duplicates += 1
            result.sources_recorded += 1
        self.db.audit(
            actor="operator",
            action="import:commit",
            target=import_id,
            detail=result.as_dict(),
        )
        return result

    def category_label(self) -> str:
        return Category.ONLINE_GAMBLING.value

    def build_batches(self, size: int | None = None, settings=None) -> list[dict[str, Any]]:
        """Buat batch submission dari kandidat APPROVED yang belum dibatch."""
        if settings is None:
            from app.config import get_settings

            settings = get_settings()
        batch_size = size or settings.competition_batch_size
        if not 1 <= batch_size <= 20:
            raise ValueError("ukuran batch harus 1..20 sesuai aturan resmi")

        approved = self.approved_unbatched()
        valid: list[dict[str, Any]] = []
        for row in approved:
            normalized = row.get("normalized_url") or ""
            result = validate_recorded_form(normalized)
            if not result.ok:
                self.set_status(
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
                    settings.submit_form_style,
                )
                items.append((row["id"], value, position))
            batch_id = self.create_batch(
                items,
                policy_version=POLICY_VERSION,
                submit_form_style=settings.submit_form_style,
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
        return batches


def decide_status(decision: ReviewDecision) -> CandidateStatus:
    return REVIEW_STATUS_MAP[decision]
