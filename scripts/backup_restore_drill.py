"""Backup/restore drill Fase 4.

Membuat backup database + direktori storage, lalu restore ke lokasi terpisah
dan memverifikasi integritas (jumlah kandidat, checksum evidence, poin resmi).
"""

from __future__ import annotations

import shutil
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.config import Settings
from app.database import Database
from app.engine.evidence import EvidenceStore
from app.repository import Repositories


def main() -> None:
    settings = Settings(
        app_env="test",
        database_path=Path("tests/tmp/restore_src.db"),
        storage_root=Path("tests/tmp/storage_src"),
        output_root=Path("tests/tmp/output_src"),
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
    evidence = EvidenceStore(settings, repos)

    # Buat beberapa kandidat dengan evidence
    from app.engine.normalizer import canonicalize

    for i in range(10):
        cid = repos.ensure_candidate(
            original_url=f"https://backup{i}.example.com/",
            canonical=canonicalize(f"https://backup{i}.example.com/"),
            source_name="manual",
        )[0]
        # Simpan evidence teks
        text = f"evidence for candidate {i}\n" * 100
        evidence.save_text(cid, text, provenance="test")
        # Set status approved dan official VALID
        from app.constants import OfficialStatus
        repos.set_status(cid, __import__("app.constants", fromlist=["CandidateStatus"]).CandidateStatus.APPROVED)
        repos.record_official_status(cid, __import__("app.constants", fromlist=["OfficialStatus"]).OfficialStatus.VALID, reason="test")

    # Backup
    backup_dir = Path("tests/tmp/backup_drill")
    if backup_dir.exists():
        shutil.rmtree(backup_dir)
    backup_dir.mkdir(parents=True)

    t0 = time.perf_counter()
    backup_db = backup_dir / "judolwatch.db"
    shutil.copy2(settings.database_path, backup_db)
    backup_storage = backup_dir / "storage"
    shutil.copytree(settings.storage_root, backup_storage)
    t1 = time.perf_counter()

    # Restore ke lokasi baru
    restore_dir = Path("tests/tmp/restore_dst")
    if restore_dir.exists():
        shutil.rmtree(restore_dir)
    restore_dir.mkdir(parents=True)
    restore_db = restore_dir / "judolwatch.db"
    restore_storage = restore_dir / "storage"

    shutil.copy2(backup_db, restore_db)
    shutil.copytree(backup_storage, restore_storage)
    t2 = time.perf_counter()

    # Verifikasi restore
    restore_settings = Settings(
        app_env="test",
        database_path=restore_db,
        storage_root=restore_storage,
        output_root=restore_dir / "output",
    )
    restore_settings.ensure_dirs()
    restore_db_obj = Database(restore_settings.database_path)
    restore_repos = Repositories(restore_db_obj)
    restore_evidence = EvidenceStore(restore_settings, restore_repos)

    # Verifikasi kandidat
    total_orig = repos.count()
    total_restore = restore_repos.count()
    score_orig = repos.official_score()
    score_restore = restore_repos.official_score()

    # Verifikasi evidence integrity
    integrity_orig = evidence.verify_integrity()
    integrity_restore = restore_evidence.verify_integrity()

    print("=== Backup/Restore Drill ===")
    print(f"Kandidat asli: {total_orig}, restore: {total_restore}")
    print(f"Poin resmi asli: {score_orig}, restore: {score_restore}")
    print(f"Evidence integrity asli: {integrity_orig['ok']} (checked: {integrity_orig['checked']})")
    print(f"Evidence integrity restore: {integrity_restore['ok']} (checked: {integrity_restore['checked']})")
    print(f"Waktu backup: {t1 - t0:.3f}s, restore: {t2 - t1:.3f}s")
    print("Drill selesai." if (total_orig == total_restore and score_orig == score_restore and integrity_orig['ok'] and integrity_restore['ok']) else "Drill GAGAL")


if __name__ == "__main__":
    main()