"""Import engine: TXT / CSV / JSON / legacy tracker → preview → transactional commit.

Guarantees
----------
* A preview never mutates the database.
* Commit is idempotent: the same file imported twice inserts nothing the second
  time, but still records any *new* provenance.
* Legacy tracker metadata is preserved as metadata only. ``terverifikasi`` /
  ``sudah_disubmit`` / ``status`` from the old CSV never become approvals or
  official results.
* Blank template rows are skipped with a visible reason (the shipped tracker has
  exactly one such row and no real candidates).
"""

from __future__ import annotations

import csv
import io
import json
import uuid
from collections.abc import Iterable, Iterator, Sequence
from pathlib import Path
from typing import Any

from ..config import Settings
from ..engine.extractor import extract_from_json, extract_from_text, iter_url_tokens
from ..engine.normalizer import safe_normalize
from ..engine.validator import validate_url
from ..logging_setup import get_logger
from ..models import ImportPreview, ImportRowResult
from ..repository import Repositories

logger = get_logger(__name__)

LEGACY_COLUMNS: tuple[str, ...] = (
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

URL_COLUMN_CANDIDATES: tuple[str, ...] = (
    "url_asli",
    "url",
    "link",
    "domain",
    "website",
    "alamat",
    "url_ternormalisasi",
)

#: Fields the legacy tracker carries that must never be reinterpreted as truth.
LEGACY_METADATA_FIELDS = ("sumber", "tanggal_ditemukan", "terverifikasi", "sudah_disubmit", "status", "catatan")


def detect_format(path: Path) -> str:
    suffix = path.suffix.lower()
    if suffix in {".csv", ".tsv"}:
        return "csv"
    if suffix == ".json":
        return "json"
    if suffix in {".html", ".htm"}:
        return "html"
    return "txt"


def _read_text(path: Path) -> str:
    raw = path.read_bytes()
    for encoding in ("utf-8-sig", "utf-8", "cp1252", "latin-1"):
        try:
            return raw.decode(encoding)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", "replace")


class Importer:
    def __init__(self, repos: Repositories, settings: Settings) -> None:
        self.repos = repos
        self.settings = settings

    # ------------------------------------------------------------------
    # Preview
    # ------------------------------------------------------------------
    def preview_file(
        self,
        path: Path | str,
        *,
        source_name: str = "manual-import",
        topic: str = "",
        method: str = "import",
        max_rows: int | None = None,
    ) -> ImportPreview:
        file_path = Path(path)
        if not file_path.exists():
            raise FileNotFoundError(f"file tidak ditemukan: {file_path}")
        fmt = detect_format(file_path)
        text = _read_text(file_path)
        preview = self.preview_text(
            text,
            source_name=source_name,
            topic=topic,
            method=method,
            fmt=fmt,
            max_rows=max_rows,
        )
        preview.path = str(file_path)
        preview.detected_format = fmt
        return preview

    def preview_text(
        self,
        text: str,
        *,
        source_name: str = "manual-import",
        topic: str = "",
        method: str = "import",
        fmt: str = "txt",
        max_rows: int | None = None,
    ) -> ImportPreview:
        if fmt == "csv" or fmt == "tsv":
            items = list(self._iter_csv(text, fmt))
        elif fmt == "json":
            items = list(self._iter_json(text))
        elif fmt == "html":
            items = list(self._iter_text(text, html=True))
        else:
            items = list(self._iter_text(text))

        if max_rows is not None:
            items = items[:max_rows]

        rows = [self._preview_item(line_no, raw, legacy, source_name=source_name) for line_no, raw, legacy in items]
        self._flag_within_file_duplicates(rows)
        preview = ImportPreview(rows=rows, source_name=source_name, detected_format=fmt)
        preview.legacy_metadata = self._summarise_legacy(rows)
        return preview

    def preview_urls(
        self,
        urls: Sequence[str],
        *,
        source_name: str = "manual-input",
        topic: str = "",
        method: str = "manual",
    ) -> ImportPreview:
        items = [(index + 1, url, {}) for index, url in enumerate(urls)]
        rows = [self._preview_item(line_no, raw, legacy, source_name=source_name) for line_no, raw, legacy in items]
        self._flag_within_file_duplicates(rows)
        return ImportPreview(rows=rows, source_name=source_name, detected_format="manual")

    @staticmethod
    def _flag_within_file_duplicates(rows: list[ImportRowResult]) -> None:
        """Mark later occurrences of the same recorded form inside one file."""
        seen: dict[str, int] = {}
        for row in rows:
            if row.action not in {"new", "duplicate"} or not row.normalized_url:
                continue
            first_line = seen.get(row.normalized_url)
            if first_line is None:
                seen[row.normalized_url] = row.line_no
                continue
            if row.action == "new":
                row.action = "duplicate"
                row.reason = f"duplikat dalam file (sama dengan baris {first_line})"

    # ------------------------------------------------------------------
    # Commit
    # ------------------------------------------------------------------
    def commit(self, preview: ImportPreview, *, topic: str = "", method: str = "import") -> Any:
        import_id = f"imp_{uuid.uuid4().hex[:12]}"
        result = self.repos.commit_import_rows(
            preview.rows,
            source_name=preview.source_name,
            method=method,
            topic=topic,
            import_id=import_id,
        )
        return result

    # ------------------------------------------------------------------
    # Row-level preview
    # ------------------------------------------------------------------
    def _preview_item(
        self,
        line_no: int,
        raw: str,
        legacy: dict[str, str],
        *,
        source_name: str,
    ) -> ImportRowResult:
        text = (raw or "").strip()
        legacy_note = self._legacy_note(legacy)

        if not text:
            return ImportRowResult(
                line_no=line_no,
                raw=raw,
                original_url="",
                normalized_url="",
                action="skipped",
                reason="baris kosong",
                legacy=legacy,
            )

        # A row may carry several URLs or a list prefix ("- https://…"), so take
        # the first extractable token when the whole line is not itself a URL.
        primary = text
        extra_tokens = 0
        if not validate_url(text).ok:
            tokens = list(iter_url_tokens(text))
            if tokens:
                primary = tokens[0]
                extra_tokens = max(0, len(tokens) - 1)

        result = validate_url(primary)
        if not result.ok:
            return ImportRowResult(
                line_no=line_no,
                raw=raw,
                original_url=primary,
                normalized_url="",
                action="invalid",
                reason=f"{result.code}: {result.message}",
                source_name=source_name,
                legacy=legacy,
            )

        canonical = result.canonical
        assert canonical is not None

        reason = ""
        if extra_tokens:
            reason = f"{extra_tokens} URL lain pada baris yang sama diabaikan"

        existing = self.repos.get_by_normalized(canonical.normalized)
        if existing:
            return ImportRowResult(
                line_no=line_no,
                raw=raw,
                original_url=primary,
                normalized_url=canonical.normalized,
                action="duplicate",
                reason=("sudah ada di registry" + (f"; {reason}" if reason else "")),
                source_name=source_name,
                legacy=legacy,
                canonical=canonical,
            )

        return ImportRowResult(
            line_no=line_no,
            raw=raw,
            original_url=primary,
            normalized_url=canonical.normalized,
            action="new",
            reason=reason or legacy_note,
            source_name=source_name,
            legacy=legacy,
            canonical=canonical,
        )

    @staticmethod
    def _legacy_note(legacy: dict[str, str]) -> str:
        if not legacy:
            return ""
        parts = []
        for key in LEGACY_METADATA_FIELDS:
            value = (legacy.get(key) or "").strip()
            if value:
                parts.append(f"{key}={value}")
        return ("metadata legacy: " + "; ".join(parts)) if parts else ""

    @staticmethod
    def _summarise_legacy(rows: Iterable[ImportRowResult]) -> dict[str, str]:
        summary: dict[str, str] = {}
        statuses: dict[str, int] = {}
        flagged = 0
        legacy_rows = 0
        for row in rows:
            if row.legacy:
                legacy_rows += 1
            status = (row.legacy.get("status") or "").strip()
            if status:
                statuses[status] = statuses.get(status, 0) + 1
            if (row.legacy.get("terverifikasi") or "").strip() in {"ya", "yes", "true", "1", "sudah"}:
                flagged += 1
        if legacy_rows:
            summary["legacy_rows"] = str(legacy_rows)
            summary["legacy_statuses"] = json.dumps(statuses, ensure_ascii=False)
            summary["legacy_terverifikasi_flagged"] = str(flagged)
            summary["note"] = "metadata legacy tidak dipakai sebagai approval atau status resmi"
        return summary

    # ------------------------------------------------------------------
    # Readers
    # ------------------------------------------------------------------
    def _iter_text(self, text: str, *, html: bool = False) -> Iterator[tuple[int, str, dict[str, str]]]:
        if html:
            from ..engine.extractor import extract_from_html

            report = extract_from_html(text, source_name="html-import", include_text=False)
            for index, item in enumerate(report.urls, start=1):
                yield index, item.original_url, {}
            return
        for line_no, line in enumerate(text.splitlines(), start=1):
            if line_no == 1 and line.lstrip().startswith("\ufeff"):
                line = line.lstrip("\ufeff")
            yield line_no, line, {}

    def _iter_csv(self, text: str, fmt: str) -> Iterator[tuple[int, str, dict[str, str]]]:
        if fmt == "tsv":
            delimiter = "\t"
        else:
            sample = text[:4096]
            delimiter = ","
            for candidate in (",", ";", "\t", "|"):
                if sample.count(candidate) > sample.count(delimiter):
                    delimiter = candidate
        reader = csv.reader(io.StringIO(text), delimiter=delimiter)
        rows = list(reader)
        if not rows:
            return
        header = [cell.strip().lower().lstrip("\ufeff") for cell in rows[0]]
        is_legacy = "url_asli" in header
        url_index = self._url_column_index(header)

        if url_index is None and not is_legacy:
            # Header-less single-column file: treat every row as a URL.
            for line_no, row in enumerate(rows, start=1):
                if row:
                    yield line_no, row[0], {}
            return

        start = 1
        for line_no, row in enumerate(rows[start:], start=start + 1):
            if not any(cell.strip() for cell in row):
                yield line_no, "", {}
                continue
            legacy: dict[str, str] = {}
            if is_legacy:
                for index, key in enumerate(header):
                    if key in LEGACY_COLUMNS and index < len(row):
                        legacy[key] = row[index].strip()
            if url_index is not None and url_index < len(row):
                yield line_no, row[url_index].strip(), legacy
            elif row:
                yield line_no, row[0].strip(), legacy

    @staticmethod
    def _url_column_index(header: Sequence[str]) -> int | None:
        for candidate in URL_COLUMN_CANDIDATES:
            if candidate in header:
                return header.index(candidate)
        return None

    def _iter_json(self, text: str) -> Iterator[tuple[int, str, dict[str, str]]]:
        try:
            payload = json.loads(text)
        except json.JSONDecodeError:
            # Fall back to line-delimited JSON.
            for line_no, line in enumerate(text.splitlines(), start=1):
                line = line.strip()
                if not line:
                    continue
                try:
                    obj = json.loads(line)
                except json.JSONDecodeError:
                    continue
                yield from self._records_from_json(obj)
            return

        yield from self._records_from_json(payload)

    def _records_from_json(self, payload: Any) -> Iterator[tuple[int, str, dict[str, str]]]:
        counter = 0
        if isinstance(payload, dict) and isinstance(payload.get("urls"), list):
            payload = payload["urls"]

        if isinstance(payload, list) and payload and all(isinstance(x, dict) for x in payload):
            keys_lower = {k.lower() for item in payload for k in item}
            if keys_lower & set(URL_COLUMN_CANDIDATES):
                for item in payload:
                    counter += 1
                    lowered = {k.lower(): v for k, v in item.items()}
                    url = ""
                    for candidate in URL_COLUMN_CANDIDATES:
                        if candidate in lowered and isinstance(lowered[candidate], str):
                            url = lowered[candidate]
                            break
                    legacy = {
                        key: str(lowered.get(key, "") or "")
                        for key in LEGACY_METADATA_FIELDS
                        if key in lowered
                    }
                    yield counter, url, legacy
                return

        report = extract_from_json(payload, source_name="json-import")
        for item in report.urls:
            counter += 1
            yield counter, item.original_url, {}

    # ------------------------------------------------------------------
    # Error report
    # ------------------------------------------------------------------
    @staticmethod
    def write_error_report(preview: ImportPreview, path: Path) -> Path:
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("w", encoding="utf-8", newline="") as handle:
            writer = csv.writer(handle)
            writer.writerow(["line_no", "raw", "extracted", "reason"])
            for row in preview.rows:
                if row.action in {"invalid", "skipped"}:
                    writer.writerow([row.line_no, row.raw, row.original_url, row.reason])
        return path


def normalised_or_none(raw: str) -> str | None:
    return safe_normalize(raw)
