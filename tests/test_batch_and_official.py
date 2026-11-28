"""Tes regresi untuk batch submission dan official result tracker (Fase 3)."""

from __future__ import annotations

from app.constants import CandidateStatus, OfficialStatus, ReviewDecision
from app.engine.normalizer import canonicalize
from app.models import ReviewRequest


def _approved(repositories, count: int) -> None:
    for i in range(count):
        repositories.ensure_candidate(
            original_url=f"https://approved{i}.example.com/",
            canonical=canonicalize(f"https://approved{i}.example.com/"),
            status=CandidateStatus.APPROVED,
            source_name="manual",
        )


def test_build_batches_max_20(repositories: Repositories) -> None:
    """Batch maksimal 20 entri per aturan resmi."""
    _approved(repositories, 25)
    batches = repositories.build_batches(size=20)
    assert len(batches) == 2  # 20 + 5
    assert batches[0]["count"] == 20
    assert batches[1]["count"] == 5


def test_batch_rejects_over_20(repositories: Repositories) -> None:
    """Batch lebih dari 20 harus ditolak."""
    try:
        repositories.build_batches(size=21)
        assert False, "harus melempar ValueError"
    except ValueError:
        pass


def test_official_valid_counts_once(repositories: Repositories) -> None:
    """Poin hanya dihitung sekali per entri resmi VALID."""
    cid = repositories.ensure_candidate(
        original_url="https://score.example.com/",
        canonical=canonicalize("https://score.example.com/"),
        source_name="manual",
    )[0]
    repositories.record_official_status(cid, OfficialStatus.VALID, reason="", entry_id="e1")
    repositories.record_official_status(cid, OfficialStatus.VALID, reason="", entry_id="e1")
    assert repositories.official_score() == 1


def test_duplicate_official_does_not_score(repositories: Repositories) -> None:
    """Entri resmi DUPLICATE tidak menghasilkan poin."""
    cid = repositories.ensure_candidate(
        original_url="https://dup.example.com/",
        canonical=canonicalize("https://dup.example.com/"),
        source_name="manual",
    )[0]
    repositories.record_official_status(
        cid, OfficialStatus.DUPLICATE, reason="sudah ada"
    )
    assert repositories.official_score() == 0


def test_export_csv_safe_cell() -> None:
    """Sel CSV diawali apostrof jika dimulai dengan karakter formula."""
    from app.engine.exporter import safe_cell

    assert safe_cell("=1+1") == "'=1+1"
    assert safe_cell("+1") == "'+1"
    assert safe_cell("normal") == "normal"


def test_review_approval_changes_status(repositories: Repositories) -> None:
    """Review APPROVE mengubah status kandidat menjadi APPROVED."""
    cid = repositories.ensure_candidate(
        original_url="https://review.example.com/",
        canonical=canonicalize("https://review.example.com/"),
        source_name="manual",
    )[0]
    repositories.add_review(
        ReviewRequest(
            candidate_id=cid,
            decision=ReviewDecision.APPROVE,
            reason="bukti cukup",
            reviewer="operator",
        )
    )
    c = repositories.get(cid)
    assert c["status"] == "APPROVED"

