"""Import engine tests: preview, commit, idempotency, legacy tracker handling.

Fixtures deliberately use *real* TLDs: ``.example``/``.test`` are reserved
(RFC 2606) and the validator rejects them, so they cannot represent a candidate.
"""

from __future__ import annotations

import json
from pathlib import Path

from app.config import Settings
from app.discovery.importer import LEGACY_COLUMNS, Importer
from app.repository import Repositories

LEGACY_HEADER = ",".join(LEGACY_COLUMNS)


def _importer(repos: Repositories, settings: Settings) -> Importer:
    return Importer(repos, settings)


def test_shipped_blank_template_row_is_skipped(tmp_path: Path, repositories, tmp_settings) -> None:
    """The reference tracker contains only a header and one empty template row."""
    csv_path = tmp_path / "tracker-domain-judol.csv"
    csv_path.write_text(LEGACY_HEADER + "\n1,,,,,tidak,,,menunggu\n", encoding="utf-8")

    preview = _importer(repositories, tmp_settings).preview_file(csv_path, source_name="legacy")
    assert preview.detected_format == "csv"
    assert preview.summary["total"] == 1
    assert preview.summary["skipped"] == 1
    assert preview.rows[0].reason == "baris kosong"
    assert preview.rows[0].legacy["status"] == "menunggu"


def test_legacy_csv_preserves_metadata_without_approving(tmp_path: Path, repositories, tmp_settings) -> None:
    csv_path = tmp_path / "legacy.csv"
    csv_path.write_text(
        LEGACY_HEADER
        + "\n"
        + "7,https://www.Contoh-Judi.id/Produk,,laporan-warga,2026-11-20,ya,catatan lama,ya,menunggu\n",
        encoding="utf-8",
    )

    importer = _importer(repositories, tmp_settings)
    preview = importer.preview_file(csv_path, source_name="tracker-legacy")
    row = preview.rows[0]
    assert row.action == "new"
    assert row.normalized_url == "contoh-judi.id/Produk"
    assert "metadata legacy" in row.reason
    assert row.legacy["terverifikasi"] == "ya"
    assert preview.legacy_metadata["legacy_statuses"] == json.dumps({"menunggu": 1})

    result = importer.commit(preview)
    assert result.inserted == 1
    assert result.invalid == 0

    stored = repositories.get_by_normalized("contoh-judi.id/Produk")
    assert stored is not None
    # Legacy "terverifikasi=ya" / "sudah_disubmit=ya" must NOT become approval.
    assert stored["status"] == "DISCOVERED"
    assert stored["official_status"] == "NOT_SUBMITTED"


def test_commit_is_idempotent(tmp_path: Path, repositories, tmp_settings) -> None:
    txt = tmp_path / "daftar.txt"
    txt.write_text(
        "https://a-judi.com/\nhttps://www.A-Judi.com/\nhttps://b-judi.xyz/x\n", encoding="utf-8"
    )
    importer = _importer(repositories, tmp_settings)
    first = importer.preview_file(txt, source_name="manual")
    # The two spellings of a-judi.com collapse inside the file already.
    assert first.summary["new"] == 2
    assert first.summary["duplicate"] == 1
    committed = importer.commit(first)
    assert committed.inserted == 2
    assert repositories.count() == 2

    second = importer.preview_file(txt, source_name="manual")
    assert [r.action for r in second.rows] == ["duplicate", "duplicate", "duplicate"]
    again = importer.commit(second)
    assert again.inserted == 0
    assert again.duplicates == 3
    assert repositories.count() == 2


def test_within_file_duplicate_reason_points_at_first_line(
    tmp_path: Path, repositories, tmp_settings
) -> None:
    txt = tmp_path / "dup.txt"
    txt.write_text("example-judi.com/x\nhttps://www.example-judi.com/x/\n", encoding="utf-8")
    preview = _importer(repositories, tmp_settings).preview_file(txt, source_name="manual")
    assert preview.rows[1].action == "duplicate"
    assert "baris 1" in preview.rows[1].reason


def test_invalid_rows_are_reported_and_not_stored_as_candidates(
    tmp_path: Path, repositories, tmp_settings
) -> None:
    txt = tmp_path / "bad.txt"
    txt.write_text(
        "\n".join(
            [
                "https://bad-judi.com:8443/x",
                "https://user:pass@bad-judi.com/",
                "http://127.0.0.1/",
                "-broken-judi.com",
                "https://ok-judi.id/",
            ]
        ),
        encoding="utf-8",
    )
    importer = _importer(repositories, tmp_settings)
    preview = importer.preview_file(txt, source_name="manual")
    assert preview.summary["invalid"] == 4
    assert preview.summary["new"] == 1

    result = importer.commit(preview)
    assert result.invalid == 4
    assert result.inserted == 1
    invalid = repositories.db.q("SELECT * FROM candidates WHERE status = 'INVALID'")
    assert len(invalid) == 4
    assert all(row["normalized_url"] is None for row in invalid)
    assert all(row["invalid_reason"] for row in invalid)


def test_json_dataset_import(tmp_path: Path, repositories, tmp_settings) -> None:
    payload = [
        {"url": "https://j1-judi.id/a", "sumber": "dataset-publik", "catatan": "contoh"},
        {"url": "https://j2-judi.id/b"},
    ]
    path = tmp_path / "dataset.json"
    path.write_text(json.dumps(payload), encoding="utf-8")
    importer = _importer(repositories, tmp_settings)
    preview = importer.preview_file(path, source_name="dataset")
    assert preview.summary["new"] == 2
    assert preview.rows[0].legacy["sumber"] == "dataset-publik"
    assert importer.commit(preview).inserted == 2


def test_json_lines_dataset_import(tmp_path: Path, repositories, tmp_settings) -> None:
    path = tmp_path / "lines.json"
    path.write_text(
        '{"url": "https://l1-judi.id/"}\n{"url": "https://l2-judi.id/"}\n', encoding="utf-8"
    )
    preview = _importer(repositories, tmp_settings).preview_file(path, source_name="ndjson")
    assert preview.summary["new"] == 2


def test_lines_with_prefixes_and_multiple_urls(tmp_path: Path, repositories, tmp_settings) -> None:
    txt = tmp_path / "messy.txt"
    txt.write_text("1. https://satu-judi.id/ dan https://dua-judi.id/\n", encoding="utf-8")
    preview = _importer(repositories, tmp_settings).preview_file(txt, source_name="manual")
    row = preview.rows[0]
    assert row.original_url == "https://satu-judi.id/"
    assert "diabaikan" in row.reason


def test_error_report_contains_only_problem_rows(tmp_path: Path, repositories, tmp_settings) -> None:
    txt = tmp_path / "mix.txt"
    txt.write_text("https://ok-judi.id/\nhttps://bad-judi.id:99/x\n", encoding="utf-8")
    importer = _importer(repositories, tmp_settings)
    preview = importer.preview_file(txt, source_name="manual")
    target = tmp_path / "errors.csv"
    Importer.write_error_report(preview, target)
    content = target.read_text(encoding="utf-8")
    assert "bad-judi.id" in content
    assert "ok-judi.id" not in content


def test_source_provenance_is_recorded_per_row(tmp_path: Path, repositories, tmp_settings) -> None:
    txt = tmp_path / "prov.txt"
    txt.write_text("https://prov-judi.id/\n", encoding="utf-8")
    importer = _importer(repositories, tmp_settings)
    preview = importer.preview_file(txt, source_name="dataset-x")
    importer.commit(preview)
    candidate = repositories.get_by_normalized("prov-judi.id")
    assert candidate is not None
    sources = repositories.list_sources(candidate["id"])
    assert len(sources) == 1
    assert sources[0]["source_name"] == "dataset-x"
    assert sources[0]["method"] == "import"
