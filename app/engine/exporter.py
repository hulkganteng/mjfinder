"""Export engine: CSV / TXT / JSON, evidence manifest and submission batches.

Two safety details that matter for a competition tool:

* **CSV formula injection** — any cell starting with ``= + - @`` (or a tab/CR) is
  prefixed with ``'`` so opening the file in a spreadsheet cannot execute it.
* **Approved-only batches** — batch files contain nothing but human-approved,
  still-recorded-form-valid entries, one per line, capped at the official size.
"""

from __future__ import annotations

import csv
import json
from pathlib import Path
from typing import Any, Iterable, Sequence

from ..config import Settings
from ..constants import (
    CandidateStatus,
    OFFICIAL_MAX_BATCH_SIZE,
    OfficialStatus,
    POLICY_SOURCE,
    POLICY_VERSION,
)
from ..engine.evidence import evidence_manifest
from ..logging_setup import get_logger
from ..repository import Repositories
from ..timeutil import in_submit_window, now_iso, to_wib, window_state

logger = get_logger(__name__)

FORMULA_PREFIXES = ("=", "+", "-", "@", "\t", "\r")

CANDIDATE_COLUMNS: tuple[str, ...] = (
    "candidate_id",
    "original_url",
    "normalized_url",
    "final_url",
    "source",
    "page_title",
    "http_status",
    "category",
    "confidence",
    "evidence_excerpt",
    "screenshot_path",
    "content_hash",
    "verified_at",
    "review_status",
    "official_status",
    "official_reason",
    "first_seen_at",
    "notes",
)

LEGACY_EXPORT_COLUMNS: tuple[str, ...] = (
    "no",
    "url_asli",
    "url_ternormalisasi",
    "sumber",
    "tanggal_ditemukan",
    "terverifikasi",
    "catatan",
    "sudah_disubmit",
    "status",
)


def safe_cell(value: Any) -> str:
    """Neutralise spreadsheet formula injection and normalise to text."""
    if value is None:
        return ""
    if isinstance(value, float):
        text = f"{value:.4f}".rstrip("0").rstrip(".")
    else:
        text = str(value)
    text = text.replace("\x00", "")
    if text.startswith(FORMULA_PREFIXES):
        return "'" + text
    return text


class Exporter:
    def __init__(self, repos: Repositories, settings: Settings) -> None:
        self.repos = repos
        self.settings = settings
        self.out = settings.output_root

    # ------------------------------------------------------------------
    def _row_payload(self, row: dict[str, Any]) -> dict[str, Any]:
        observation = self.repos.latest_verification(row["id"])
        classification = self.repos.latest_classification(row["id"])
        sources = ", ".join(sorted({s["source_name"] for s in self.repos.list_sources(row["id"])}))
        evidence_items = self.repos.list_evidence(row["id"])
        screenshot = next(
            (item["path"] for item in evidence_items if item["kind"] == "SCREENSHOT"), ""
        )
        excerpt = self._excerpt_from_evidence(evidence_items)
        return {
            "candidate_id": row["id"],
            "original_url": row.get("original_url") or "",
            "normalized_url": row.get("normalized_url") or "",
            "final_url": (observation or {}).get("final_url") or "",
            "source": sources,
            "page_title": (observation or {}).get("title") or "",
            "http_status": (observation or {}).get("http_status") or "",
            "category": row.get("category") or (classification or {}).get("category") or "",
            "confidence": row.get("confidence") or (classification or {}).get("confidence") or "",
            "evidence_excerpt": excerpt,
            "screenshot_path": screenshot,
            "content_hash": (observation or {}).get("content_hash") or "",
            "verified_at": (observation or {}).get("checked_at") or "",
            "review_status": row.get("status") or "",
            "official_status": row.get("official_status") or "",
            "official_reason": row.get("official_reason") or "",
            "first_seen_at": row.get("first_seen_at") or "",
            "notes": row.get("notes") or "",
        }

    # ------------------------------------------------------------------
    @staticmethod
    def _excerpt_from_evidence(evidence_items: Sequence[dict[str, Any]], limit: int = 300) -> str:
        """Read a short, sanitised excerpt from the stored text evidence."""
        for item in evidence_items:
            if item["kind"] != "TEXT":
                continue
            try:
                text = Path(item["path"]).read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            collapsed = " ".join(text.split())
            return collapsed[:limit]
        return ""

    def _write_csv(self, path: Path, columns: Sequence[str], rows: Iterable[dict[str, Any]]) -> Path:
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("w", encoding="utf-8", newline="") as handle:
            writer = csv.writer(handle)
            writer.writerow(columns)
            for row in rows:
                writer.writerow([safe_cell(row.get(column, "")) for column in columns])
        return path

    def export_candidates(self, rows: list[dict[str, Any]], path: Path) -> Path:
        payload = [self._row_payload(row) for row in rows]
        return self._write_csv(path, CANDIDATE_COLUMNS, payload)

    # ------------------------------------------------------------------
    def export_all(self, *, include_evidence_manifest: bool = True) -> dict[str, str]:
        self.out.mkdir(parents=True, exist_ok=True)
        written: dict[str, str] = {}

        groups = {
            "all_candidates.csv": None,
            "approved_candidates.csv": CandidateStatus.APPROVED.value,
            "pending_review.csv": CandidateStatus.PENDING_REVIEW.value,
            "rejected_candidates.csv": CandidateStatus.REJECTED.value,
            "duplicate_urls.csv": CandidateStatus.DUPLICATE.value,
            "invalid_urls.csv": CandidateStatus.INVALID.value,
            "unreachable_urls.csv": CandidateStatus.UNREACHABLE.value,
        }
        for filename, status in groups.items():
            rows, _total = self.repos.list_candidates(status=status, limit=100_000)
            path = self.export_candidates(rows, self.out / filename)
            written[filename] = str(path)

        approved, _ = self.repos.list_candidates(status=CandidateStatus.APPROVED.value, limit=100_000)
        txt_path = self.out / "approved_candidates.txt"
        txt_path.write_text(
            "\n".join(row["normalized_url"] for row in approved if row.get("normalized_url")) + ("\n" if approved else ""),
            encoding="utf-8",
        )
        written["approved_candidates.txt"] = str(txt_path)

        json_path = self.out / "candidates.json"
        items = [self._row_payload(row) for row in self.repos.list_candidates(limit=100_000)[0]]
        json_payload = {
            "generated_at": now_iso(),
            "policy_version": POLICY_VERSION,
            "count": len(items),
            "items": items,
        }
        json_path.write_text(json.dumps(json_payload, ensure_ascii=False, indent=2), encoding="utf-8")
        written["candidates.json"] = str(json_path)

        written["legacy_tracker.csv"] = str(self.export_legacy_tracker())

        if include_evidence_manifest:
            manifest = evidence_manifest(self.repos)
            manifest_path = self.out / "evidence_manifest.json"
            manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
            written["evidence_manifest.json"] = str(manifest_path)

        for path in self.write_batch_files():
            written[path.relative_to(self.out).as_posix()] = str(path)
        written["submission_manifest.json"] = str(self.write_submission_manifest())
        return written

    # ------------------------------------------------------------------
    def export_legacy_tracker(self) -> Path:
        """Tracker-compatible CSV (same 9 columns as the original reference file)."""
        rows, _total = self.repos.list_candidates(limit=100_000)
        path = self.out / "legacy_tracker.csv"
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("w", encoding="utf-8", newline="") as handle:
            writer = csv.writer(handle)
            writer.writerow(LEGACY_EXPORT_COLUMNS)
            for index, row in enumerate(rows, start=1):
                sources = ", ".join(
                    sorted({s["source_name"] for s in self.repos.list_sources(row["id"])})
                )
                legacy_status = (row.get("official_status") or "").lower().replace("not_submitted", "menunggu")
                writer.writerow(
                    [
                        index,
                        safe_cell(row.get("original_url")),
                        safe_cell(row.get("normalized_url")),
                        safe_cell(sources),
                        safe_cell((row.get("first_seen_at") or "")[:10]),
                        safe_cell("ya" if row.get("status") == CandidateStatus.APPROVED.value else "tidak"),
                        safe_cell(row.get("notes") or ""),
                        safe_cell("ya" if row.get("official_status") not in (None, "NOT_SUBMITTED") else "tidak"),
                        safe_cell(legacy_status),
                    ]
                )
        return path

    # ------------------------------------------------------------------
    def write_batch_files(self) -> list[Path]:
        """Materialise every stored batch as ``submission/batch_NNN.txt``."""
        submission_dir = self.out / "submission"
        submission_dir.mkdir(parents=True, exist_ok=True)
        written: list[Path] = []
        for batch in self.repos.list_batches():
            items = self.repos.batch_items(batch["id"])
            path = submission_dir / f"batch_{int(batch['sequence']):03d}.txt"
            path.write_text(
                "\n".join(item["submit_value"] for item in items) + ("\n" if items else ""),
                encoding="utf-8",
            )
            written.append(path)
        return written

    def write_submission_manifest(self) -> Path:
        batches = []
        for batch in self.repos.list_batches():
            items = self.repos.batch_items(batch["id"])
            batches.append(
                {
                    "batch_id": batch["id"],
                    "sequence": batch["sequence"],
                    "state": batch["state"],
                    "created_at": batch["created_at"],
                    "policy_version": batch["policy_version"],
                    "submit_form_style": batch["submit_form_style"],
                    "count": len(items),
                    "items": [
                        {
                            "position": item["position"],
                            "submit_value": item["submit_value"],
                            "candidate_id": item["candidate_id"],
                            "original_url": item["original_url"],
                            "normalized_url": item["normalized_url"],
                            "sources": [
                                s["source_name"] for s in self.repos.list_sources(item["candidate_id"])
                            ],
                            "official_status": item["official_status"],
                        }
                        for item in items
                    ],
                }
            )
        payload = {
            "generated_at": now_iso(),
            "policy_version": POLICY_VERSION,
            "policy_source": POLICY_SOURCE,
            "submit_window": {
                "state": window_state(),
                "inside_window": in_submit_window(),
                "labels_wib": "5 Des 2026 00.00 – 6 Des 2026 00.00 WIB",
            },
            "rules": {
                "max_batch_size": OFFICIAL_MAX_BATCH_SIZE,
                "bulk_interval_seconds": self.settings.competition_bulk_interval_seconds,
                "submit_form_style": self.settings.submit_form_style,
                "note": "Verifikasi angka batch dan jeda pada formulir resmi sebelum mengirim.",
            },
            "score": {
                "official_valid": self.repos.official_score(),
                "definition": "hanya entri dengan status resmi VALID yang dihitung",
            },
            "batches": batches,
            "confirmed_at_wib": to_wib(now_iso()),
        }
        path = self.out / "submission_manifest.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        return path

    # ------------------------------------------------------------------
    def export_json(self, path: Path, rows: list[dict[str, Any]]) -> Path:
        payload = {
            "generated_at": now_iso(),
            "items": [self._row_payload(row) for row in rows],
        }
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        return path

    def export_txt(self, path: Path, values: Sequence[str]) -> Path:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("\n".join(values) + ("\n" if values else ""), encoding="utf-8")
        return path

    # ------------------------------------------------------------------
    def official_score_rows(self) -> list[dict[str, Any]]:
        return self.repos.db.q(
            "SELECT * FROM candidates WHERE official_status = ? ORDER BY updated_at ASC",
            (OfficialStatus.VALID.value,),
        )
