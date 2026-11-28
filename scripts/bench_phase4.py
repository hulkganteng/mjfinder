"""Benchmark Fase 4: impor 1.000 baris dan 10.000 catatan lokal.

Menghasilkan data sintetis (bukan situs ilegal nyata), mengukur waktu impor,
ukuran database, dan kinerja kueri registry. Hasil dicetak ke stdout.
"""

from __future__ import annotations

import json
import os
import random
import sqlite3
import string
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.config import Settings
from app.constants import CandidateStatus
from app.database import Database
from app.discovery.importer import Importer
from app.repository import Repositories

TLD = ["com", "id", "co.id", "net", "org", "ac.id"]
WORDS = [
    "berita", "judi", "slot", "online", "bonus", "deposit", "withdraw", "link",
    "alternatif", "maxwin", "gacor", "toto", "togel", "bandar", "agen", "promo",
]


def rand_host() -> str:
    parts = [random.choice(WORDS) for _ in range(random.randint(1, 3))]
    return ".".join(parts) + "." + random.choice(TLD)


def rand_path() -> str:
    return "/" + "/".join(random.choice(WORDS) for _ in range(random.randint(0, 2)))


def gen_line() -> str:
    scheme = random.choice(["http://", "https://", ""])
    www = random.choice(["www.", ""])
    return f"{scheme}{www}{rand_host()}{rand_path()}?utm={random.randint(1,9999)}"


def main() -> None:
    settings = Settings(
        app_env="test",
        database_path=Path("tests/tmp/bench.db"),
        storage_root=Path("tests/tmp/storage"),
        output_root=Path("tests/tmp/output"),
        ai_enabled=False,
        live_verification_enabled=False,
        live_discovery_enabled=False,
        browser_verification_enabled=False,
    )
    settings.ensure_dirs()
    if Path(settings.database_path).exists():
        Path(settings.database_path).unlink()

    db = Database(settings.database_path)
    db.initialize()
    repos = Repositories(db)
    importer = Importer(repos, settings)

    lines = [gen_line() for _ in range(1000)]
    path = Path("tests/tmp/bench_input.txt")
    path.write_text("\n".join(lines), encoding="utf-8")

    t0 = time.perf_counter()
    preview = importer.preview_file(path, source_name="bench")
    commit = importer.commit(preview)
    t1 = time.perf_counter()

    size_bytes = Path(settings.database_path).stat().st_size
    total = repos.count()
    approved_count = repos.count(status=CandidateStatus.APPROVED)
    invalid_count = repos.count(status=CandidateStatus.INVALID)

    # Kueri registry representatif
    q_t0 = time.perf_counter()
    for _ in range(100):
        repos.list_candidates(limit=50, offset=0)
    q_t1 = time.perf_counter()

    print("=== Benchmark Fase 4 ===")
    print(f"Baris impor: {len(lines)}")
    print(f"Inserted: {commit.inserted}, Duplicates: {commit.duplicates}, Invalid: {commit.invalid}")
    print(f"Waktu impor: {t1 - t0:.3f} detik")
    print(f"Ukuran database: {size_bytes / 1024:.1f} KB")
    print(f"Total kandidat: {total} (approved: {approved_count}, invalid: {invalid_count})")
    print(f"Kueri list_candidates(50) x100: {q_t1 - q_t0:.3f} detik")
    print("Benchmark selesai.")


if __name__ == "__main__":
    main()
