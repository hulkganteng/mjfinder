"""Duplicate detection and related-content analysis.

Two different questions, deliberately kept apart:

1. **Exact duplicate** — same recorded form. The database enforces this with a
   unique index, so it is impossible by construction; this module verifies that
   invariant and reports any drift (e.g. a policy change that alters the
   canonical algorithm).
2. **Related content** — same content hash, same redirect destination or a very
   similar page title. This is *informational only*. Related content never
   becomes an official duplicate and never merges two distinct recorded forms.

The tool can never know which URLs other teams have already claimed.
"""

from __future__ import annotations

import difflib
from collections import defaultdict
from dataclasses import dataclass, field
from typing import Any

from ..engine.normalizer import safe_normalize
from ..engine.validator import validate_recorded_form
from ..logging_setup import get_logger
from ..repository import Repositories

logger = get_logger(__name__)


@dataclass
class RelatedPair:
    left_id: str
    right_id: str
    left_url: str
    right_url: str
    basis: str  # content_hash | redirect_target | title_similarity
    score: float
    note: str = "terkait, bukan duplikat resmi"


@dataclass
class DedupeReport:
    checked: int = 0
    exact_duplicates: list[tuple[str, str]] = field(default_factory=list)
    drifted: list[dict[str, str]] = field(default_factory=list)
    host_groups: list[dict[str, Any]] = field(default_factory=list)
    related: list[RelatedPair] = field(default_factory=list)

    def as_dict(self) -> dict[str, Any]:
        return {
            "checked": self.checked,
            "exact_duplicates": len(self.exact_duplicates),
            "drifted": len(self.drifted),
            "host_groups": len(self.host_groups),
            "related": len(self.related),
        }


class Deduplicator:
    def __init__(self, repos: Repositories) -> None:
        self.repos = repos

    # ------------------------------------------------------------------
    # Integrity / exact duplicates
    # ------------------------------------------------------------------
    def scan_integrity(self) -> tuple[list[tuple[str, str]], list[dict[str, str]]]:
        """Detect duplicate canonical keys and canonical-form drift."""
        duplicates: list[tuple[str, str]] = []
        drifted: list[dict[str, str]] = []
        rows = self.repos.db.q(
            "SELECT id, original_url, normalized_url FROM candidates WHERE normalized_url IS NOT NULL"
        )
        seen: dict[str, str] = {}
        for row in rows:
            normalized = row["normalized_url"]
            if normalized in seen:
                duplicates.append((seen[normalized], row["id"]))
            else:
                seen[normalized] = row["id"]

            recomputed = safe_normalize(row["original_url"])
            if recomputed and recomputed != normalized:
                drifted.append(
                    {
                        "candidate_id": row["id"],
                        "stored": normalized,
                        "recomputed": recomputed,
                    }
                )
            result = validate_recorded_form(normalized)
            if not result.ok and not any(d["candidate_id"] == row["id"] for d in drifted):
                drifted.append(
                    {
                        "candidate_id": row["id"],
                        "stored": normalized,
                        "recomputed": f"{result.code}: {result.message}",
                    }
                )
        return duplicates, drifted

    # ------------------------------------------------------------------
    # Related content (never merged)
    # ------------------------------------------------------------------
    def find_related(self, *, title_threshold: float = 0.92, limit: int = 500) -> list[RelatedPair]:
        pairs: list[RelatedPair] = []
        rows = self.repos.db.q(
            """
            SELECT c.id, c.normalized_url,
                   (SELECT vr.content_hash FROM verification_results vr
                     WHERE vr.candidate_id = c.id AND vr.content_hash != ''
                     ORDER BY vr.checked_at DESC LIMIT 1) AS content_hash,
                   (SELECT vr.final_url FROM verification_results vr
                     WHERE vr.candidate_id = c.id AND vr.final_url != ''
                     ORDER BY vr.checked_at DESC LIMIT 1) AS final_url,
                   (SELECT vr.title FROM verification_results vr
                     WHERE vr.candidate_id = c.id AND vr.title != ''
                     ORDER BY vr.checked_at DESC LIMIT 1) AS title
            FROM candidates c WHERE c.normalized_url IS NOT NULL LIMIT ?
            """,
            (limit,),
        )

        by_hash: dict[str, list[dict[str, Any]]] = defaultdict(list)
        by_final: dict[str, list[dict[str, Any]]] = defaultdict(list)
        by_title: dict[str, list[dict[str, Any]]] = defaultdict(list)

        for row in rows:
            if row["content_hash"]:
                by_hash[row["content_hash"]].append(row)
            if row["final_url"]:
                key = safe_normalize(row["final_url"]) or row["final_url"]
                by_final[key].append(row)
            if row["title"]:
                key = " ".join(row["title"].lower().split())
                if len(key) >= 8:
                    by_title[key].append(row)

        for content_hash, group in by_hash.items():
            for i in range(len(group)):
                for j in range(i + 1, len(group)):
                    pairs.append(
                        RelatedPair(
                            left_id=group[i]["id"],
                            right_id=group[j]["id"],
                            left_url=group[i]["normalized_url"],
                            right_url=group[j]["normalized_url"],
                            basis="content_hash",
                            score=1.0,
                        )
                    )

        for final_url, group in by_final.items():
            for i in range(len(group)):
                for j in range(i + 1, len(group)):
                    if group[i]["normalized_url"] == group[j]["normalized_url"]:
                        continue
                    pairs.append(
                        RelatedPair(
                            left_id=group[i]["id"],
                            right_id=group[j]["id"],
                            left_url=group[i]["normalized_url"],
                            right_url=group[j]["normalized_url"],
                            basis="redirect_target",
                            score=1.0,
                            note=f"redirect sama ke {final_url}; tetap entri berbeda",
                        )
                    )

        titles = list(by_title.keys())
        for i in range(len(titles)):
            for j in range(i + 1, len(titles)):
                if titles[i] == titles[j]:
                    continue
                ratio = difflib.SequenceMatcher(None, titles[i], titles[j]).ratio()
                if ratio >= title_threshold:
                    left = by_title[titles[i]][0]
                    right = by_title[titles[j]][0]
                    if left["normalized_url"] == right["normalized_url"]:
                        continue
                    pairs.append(
                        RelatedPair(
                            left_id=left["id"],
                            right_id=right["id"],
                            left_url=left["normalized_url"],
                            right_url=right["normalized_url"],
                            basis="title_similarity",
                            score=round(ratio, 4),
                        )
                    )
        return pairs

    # ------------------------------------------------------------------
    # Full scan
    # ------------------------------------------------------------------
    def run(self, *, include_related: bool = True, limit: int = 500) -> DedupeReport:
        report = DedupeReport()
        report.checked = self.repos.count()
        report.exact_duplicates, report.drifted = self.scan_integrity()
        report.host_groups = self.repos.host_groups(min_size=2, limit=50)
        if include_related:
            report.related = self.find_related(limit=limit)
        return report
