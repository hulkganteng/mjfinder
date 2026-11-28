"""Typed domain models.

Pydantic models are used at trust boundaries (AI responses, web/API input).
Plain dataclasses are used on hot internal paths where validation overhead has
no value.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from .constants import Category, OfficialStatus, ReviewDecision


# ---------------------------------------------------------------------------
# URL pipeline
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class CanonicalURL:
    """Result of canonicalisation, keeping both the original and recorded form."""

    original: str
    normalized: str
    host: str
    path: str
    scheme: str = ""
    had_www: bool = False
    had_query: bool = False
    had_fragment: bool = False
    had_trailing_slash: bool = False
    idna_applied: bool = False
    notes: tuple[str, ...] = ()

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class ValidationResult:
    ok: bool
    canonical: CanonicalURL | None = None
    code: str = ""
    message: str = ""


# ---------------------------------------------------------------------------
# Discovery / extraction
# ---------------------------------------------------------------------------
@dataclass
class DiscoveredURL:
    """One candidate as produced by a discovery adapter or importer."""

    original_url: str
    source_name: str
    source_ref: str = ""
    method: str = "import"
    topic: str = ""
    raw_text: str = ""
    discovered_at: str = ""


@dataclass
class ExtractionReport:
    urls: list[DiscoveredURL] = field(default_factory=list)
    skipped: list[tuple[str, str]] = field(default_factory=list)

    def extend(self, other: "ExtractionReport") -> None:
        self.urls.extend(other.urls)
        self.skipped.extend(other.skipped)


@dataclass
class ImportRowResult:
    line_no: int
    raw: str
    original_url: str
    normalized_url: str
    action: str  # new | duplicate | invalid | skipped
    reason: str = ""
    category: str = ""
    source_name: str = ""
    source_ref: str = ""
    topic: str = ""
    legacy: dict[str, str] = field(default_factory=dict)
    canonical: "CanonicalURL | None" = None


@dataclass
class ImportPreview:
    rows: list[ImportRowResult] = field(default_factory=list)
    source_name: str = ""
    path: str = ""
    detected_format: str = ""
    legacy_metadata: dict[str, str] = field(default_factory=dict)

    @property
    def summary(self) -> dict[str, int]:
        counts = {"total": len(self.rows), "new": 0, "duplicate": 0, "invalid": 0, "skipped": 0}
        for row in self.rows:
            counts[row.action] = counts.get(row.action, 0) + 1
        return counts


@dataclass
class ImportCommitResult:
    import_id: str
    inserted: int = 0
    duplicates: int = 0
    invalid: int = 0
    skipped: int = 0
    sources_recorded: int = 0

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


# ---------------------------------------------------------------------------
# Verification
# ---------------------------------------------------------------------------
@dataclass
class VerificationObservation:
    candidate_id: str
    stage: str
    outcome: str  # OK | UNREACHABLE | BLOCKED | ERROR | SKIPPED
    http_status: int | None = None
    final_url: str = ""
    title: str = ""
    meta_description: str = ""
    visible_text: str = ""
    content_type: str = ""
    content_hash: str = ""
    response_bytes: int = 0
    elapsed_ms: int = 0
    peer_ip: str = ""
    redirect_chain: list[str] = field(default_factory=list)
    error: str = ""
    headers: dict[str, str] = field(default_factory=dict)
    notes: list[str] = field(default_factory=list)
    checked_at: str = ""

    def to_row(self) -> dict[str, Any]:
        return asdict(self)


# ---------------------------------------------------------------------------
# AI classification contract
# ---------------------------------------------------------------------------
class AIClassification(BaseModel):
    """Strict schema for AI output. Anything else is rejected, never coerced."""

    model_config = ConfigDict(extra="forbid")

    category: str
    confidence: float = Field(ge=0.0, le=1.0)
    reason: str = Field(min_length=1, max_length=1000)
    positive_indicators: list[str] = Field(default_factory=list, max_length=20)
    negative_indicators: list[str] = Field(default_factory=list, max_length=20)
    evidence: list[str] = Field(default_factory=list, max_length=20)
    requires_human_review: bool = True
    evidence_sufficient: bool = True
    limitations: list[str] = Field(default_factory=list, max_length=10)

    @field_validator("category")
    @classmethod
    def _known_category(cls, value: str) -> str:
        if value not in {c.value for c in Category}:
            raise ValueError(f"unknown category: {value}")
        return value

    @field_validator("positive_indicators", "negative_indicators", "evidence", "limitations")
    @classmethod
    def _trim_items(cls, values: list[str]) -> list[str]:
        out: list[str] = []
        for item in values:
            if not isinstance(item, str):
                raise ValueError("indicator entries must be strings")
            text = item.strip()
            if not text:
                continue
            out.append(text[:300])
        return out

    @model_validator(mode="after")
    def _force_human_review(self) -> "AIClassification":
        # AI may never grant itself authority to bypass review.
        object.__setattr__(self, "requires_human_review", True)
        return self


class RuleClassification(BaseModel):
    model_config = ConfigDict(extra="forbid")

    category: Category
    confidence: float = Field(ge=0.0, le=1.0)
    reason: str
    positive: list[dict[str, Any]] = Field(default_factory=list)
    negative: list[dict[str, Any]] = Field(default_factory=list)
    scores: dict[str, float] = Field(default_factory=dict)


# ---------------------------------------------------------------------------
# Web / CLI input models
# ---------------------------------------------------------------------------
class ReviewRequest(BaseModel):
    candidate_id: str
    decision: ReviewDecision
    reason: str = ""
    reviewer: str = "operator"
    evidence_refs: list[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def _approval_needs_reason(self) -> "ReviewRequest":
        if self.decision in {ReviewDecision.REJECT, ReviewDecision.APPROVE} and len(self.reason.strip()) < 3:
            raise ValueError("keputusan ini membutuhkan alasan minimal 3 karakter")
        return self


class OfficialResultRequest(BaseModel):
    candidate_id: str
    official_status: OfficialStatus
    official_reason: str = ""
    entry_id: str = ""


@dataclass
class StatsBundle:
    total_candidates: int = 0
    unique_urls: int = 0
    invalid: int = 0
    duplicates: int = 0
    pending_verification: int = 0
    verified: int = 0
    awaiting_review: int = 0
    approved: int = 0
    rejected: int = 0
    unreachable: int = 0
    errors: int = 0
    official_valid: int = 0
    official_pending: int = 0
    official_duplicate: int = 0
    official_rejected: int = 0
    official_not_submitted: int = 0
    batches: int = 0
    by_category: dict[str, int] = field(default_factory=dict)
    by_source: dict[str, int] = field(default_factory=dict)
    by_status: dict[str, int] = field(default_factory=dict)

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


class ExportOptions(BaseModel):
    format: str = "csv"
    statuses: list[str] = Field(default_factory=list)
    category: str | None = None
    include_evidence_manifest: bool = True
