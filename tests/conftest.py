"""Shared pytest fixtures.

Every test runs against a temporary SQLite file and a temporary storage tree,
so the real ``storage/`` directory is never touched by the suite.
"""

from __future__ import annotations

import sys
from collections.abc import Iterator
from pathlib import Path

import pytest

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from app.config import Settings  # noqa: E402
from app.database import Database  # noqa: E402


@pytest.fixture()
def tmp_settings(tmp_path: Path) -> Settings:
    settings = Settings(
        database_path=tmp_path / "jw.db",
        storage_root=tmp_path / "storage",
        output_root=tmp_path / "output",
        app_env="test",
        log_level="WARNING",
        ai_enabled=False,
        live_verification_enabled=False,
        live_discovery_enabled=False,
        browser_verification_enabled=False,
    )
    settings.ensure_dirs()
    return settings


@pytest.fixture()
def db(tmp_settings: Settings) -> Iterator[Database]:
    database = Database(tmp_settings.database_path)
    database.initialize()
    yield database


@pytest.fixture()
def repositories(db: Database):
    from app.repository import Repositories

    return Repositories(db)
