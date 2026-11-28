"""Evidence storage with SHA-256 integrity manifests.

Layout (per candidate)::

    storage/evidence/<candidate_id>/
        metadata.json
        extracted-text.txt
        screenshot.png      (browser stage only)

Every file is hashed, size-checked and registered in the ``evidence`` table.
Untrusted HTML is never stored for rendering — only plain text and metadata —
so the local UI cannot execute page markup.
"""

from __future__ import annotations

import hashlib
import json
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ..config import Settings
from ..constants import EvidenceKind
from ..logging_setup import get_logger, sanitize_excerpt
from ..repository import Repositories
from ..timeutil import now_iso

logger = get_logger(__name__)

MAX_TEXT_BYTES = 512_000
MAX_SCREENSHOT_BYTES = 5_000_000


@dataclass(frozen=True)
class EvidenceRef:
    kind: str
    path: str
    sha256: str
    size: int


def sha256_bytes(payload: bytes) -> str:
    return hashlib.sha256(payload).hexdigest()


class EvidenceStore:
    def __init__(self, settings: Settings, repos: Repositories) -> None:
        self.settings = settings
        self.repos = repos

    # ------------------------------------------------------------------
    def candidate_dir(self, candidate_id: str) -> Path:
        safe = "".join(ch for ch in candidate_id if ch.isalnum() or ch in "_-") or "unknown"
        return self.settings.evidence_dir / safe

    def _write_private(self, path: Path, payload: bytes) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(path.suffix + ".tmp")
        tmp.write_bytes(payload)
        os.replace(tmp, path)
        if os.name == "posix":
            try:
                os.chmod(path, 0o600)
                os.chmod(path.parent, 0o700)
            except OSError:
                pass

    def _register(
        self,
        candidate_id: str,
        kind: EvidenceKind,
        path: Path,
        payload: bytes,
        provenance: str,
    ) -> EvidenceRef:
        digest = sha256_bytes(payload)
        ref = EvidenceRef(kind=kind.value, path=str(path), sha256=digest, size=len(payload))
        self.repos.add_evidence(
            candidate_id,
            kind=kind.value,
            path=ref.path,
            sha256=ref.sha256,
            size=ref.size,
            provenance=provenance,
        )
        return ref

    # ------------------------------------------------------------------
    def save_text(self, candidate_id: str, text: str, *, provenance: str = "") -> EvidenceRef:
        payload = (text or "").encode("utf-8")[:MAX_TEXT_BYTES]
        path = self.candidate_dir(candidate_id) / "extracted-text.txt"
        self._write_private(path, payload)
        return self._register(candidate_id, EvidenceKind.TEXT, path, payload, provenance)

    def save_screenshot(self, candidate_id: str, png: bytes, *, provenance: str = "") -> EvidenceRef:
        if len(png) > MAX_SCREENSHOT_BYTES:
            raise ValueError(f"screenshot melebihi {MAX_SCREENSHOT_BYTES} byte")
        if not png.startswith(b"\x89PNG\r\n\x1a\n"):
            raise ValueError("screenshot bukan PNG yang valid")
        path = self.candidate_dir(candidate_id) / "screenshot.png"
        self._write_private(path, png)
        return self._register(candidate_id, EvidenceKind.SCREENSHOT, path, png, provenance)

    def save_metadata(self, candidate_id: str, metadata: dict[str, Any], *, provenance: str = "") -> EvidenceRef:
        payload = json.dumps(metadata, ensure_ascii=False, indent=2, sort_keys=True).encode("utf-8")
        path = self.candidate_dir(candidate_id) / "metadata.json"
        self._write_private(path, payload)
        return self._register(candidate_id, EvidenceKind.METADATA, path, payload, provenance)

    # ------------------------------------------------------------------
    def build_metadata(
        self,
        *,
        candidate: dict[str, Any],
        observation: Any,
        classification: dict[str, Any] | None = None,
        evidence_refs: list[EvidenceRef] | None = None,
    ) -> dict[str, Any]:
        """Metadata payload described by the spec, plus integrity sidecars."""
        return {
            "candidate_id": candidate.get("id"),
            "original_url": candidate.get("original_url"),
            "normalized_url": candidate.get("normalized_url"),
            "final_url": getattr(observation, "final_url", ""),
            "source": _join_sources(self.repos, candidate.get("id", "")),
            "page_title": getattr(observation, "title", ""),
            "http_status": getattr(observation, "http_status", None),
            "category": (classification or {}).get("category") or candidate.get("category"),
            "confidence": (classification or {}).get("confidence") or candidate.get("confidence"),
            "evidence_excerpt": sanitize_excerpt(getattr(observation, "visible_text", ""), 1200),
            "screenshot_path": next(
                (ref.path for ref in (evidence_refs or []) if ref.kind == EvidenceKind.SCREENSHOT.value), ""
            ),
            "content_hash": getattr(observation, "content_hash", ""),
            "verified_at": getattr(observation, "checked_at", "") or now_iso(),
            "review_status": candidate.get("status"),
            "checksum_sha256": {
                ref.kind: ref.sha256 for ref in (evidence_refs or [])
            },
            "limitations": list(getattr(observation, "notes", []) or []),
        }

    # ------------------------------------------------------------------
    def verify_integrity(self, candidate_id: str | None = None) -> dict[str, Any]:
        rows = (
            self.repos.list_evidence(candidate_id)
            if candidate_id
            else self.repos.all_evidence()
        )
        checked = 0
        mismatches: list[dict[str, Any]] = []
        missing: list[str] = []
        for row in rows:
            checked += 1
            path = Path(row["path"])
            if not path.exists():
                missing.append(row["path"])
                continue
            actual = sha256_bytes(path.read_bytes())
            if actual != row["sha256"]:
                mismatches.append(
                    {"path": row["path"], "expected": row["sha256"], "actual": actual}
                )
        return {
            "checked": checked,
            "missing": missing,
            "mismatches": mismatches,
            "ok": not missing and not mismatches,
        }


def _join_sources(repos: Repositories, candidate_id: str) -> str:
    try:
        sources = repos.list_sources(candidate_id)
    except Exception:  # pragma: no cover - defensive
        return ""
    return ", ".join(sorted({s["source_name"] for s in sources}))


def evidence_manifest(repos: Repositories) -> dict[str, Any]:
    """Complete manifest for exports and backup verification."""
    rows = repos.all_evidence()
    manifest = {
        "generated_at": now_iso(),
        "count": len(rows),
        "items": [
            {
                "candidate_id": row["candidate_id"],
                "kind": row["kind"],
                "path": row["path"],
                "sha256": row["sha256"],
                "bytes": row["bytes"],
                "created_at": row["created_at"],
                "provenance": row["provenance"],
            }
            for row in rows
        ],
    }
    manifest["manifest_sha256"] = sha256_bytes(
        json.dumps(manifest["items"], sort_keys=True, ensure_ascii=False).encode("utf-8")
    )
    return manifest
