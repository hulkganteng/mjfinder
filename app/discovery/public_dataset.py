"""Dataset adapters: local files (offline) and remote public datasets (gated).

Local files never touch the network, so they are safe to enable by default.
Remote datasets require ``LIVE_DISCOVERY_ENABLED=true`` **and** an explicit URL
list in ``config/sources.json`` — the tool never guesses an endpoint.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from ..config import Settings, load_sources
from ..constants import POLICY_VERSION
from ..engine.extractor import extract_any, extract_from_json, extract_from_records
from ..logging_setup import get_logger
from .base import DiscoveryResult, SourceAdapter

logger = get_logger(__name__)

MAX_DATASET_BYTES = 8_000_000


class LocalFileAdapter(SourceAdapter):
    """Read candidates from operator-provided TXT/CSV/JSON/HTML files."""

    kind = "file"
    requires_network = False

    def __init__(self, settings: Settings, config: dict[str, Any] | None = None, *, source_id: str = "manual-file") -> None:
        super().__init__(settings, config)
        self.id = source_id
        self.name = (config or {}).get("name", "Impor file lokal")

    def _paths(self) -> list[Path]:
        paths = []
        for raw in self.config.get("paths", []) or []:
            path = Path(raw)
            if not path.is_absolute():
                path = self.settings.datasets_dir / path
            paths.append(path)
        return paths

    async def discover(
        self, *, topic: str | None = None, limit: int = 100, cursor: dict[str, Any] | None = None
    ) -> DiscoveryResult:
        result = DiscoveryResult(source_id=self.id)
        paths = self._paths()
        if not paths:
            result.errors.append("tidak ada path dataset yang dikonfigurasi")
            return result

        start_index = int((cursor or {}).get("file_index", 0))
        for index in range(start_index, len(paths)):
            path = paths[index]
            if not path.exists():
                result.errors.append(f"file tidak ditemukan: {path}")
                continue
            text = path.read_text(encoding="utf-8", errors="replace")
            report = extract_any(text, source_name=self.id, source_ref=path.name, topic=topic or "")
            result.candidates.extend(report.urls)
            if len(result.candidates) >= limit:
                result.candidates = result.candidates[:limit]
                result.cursor = {"file_index": index}
                result.partial = index < len(paths) - 1
                break
            result.cursor = {"file_index": index + 1}

        result.stats = {"files": len(paths), "candidates": len(result.candidates)}
        return result


class RemoteDatasetAdapter(SourceAdapter):
    """Fetch explicitly configured public dataset URLs over the network."""

    kind = "dataset"
    requires_network = True

    def __init__(self, settings: Settings, config: dict[str, Any] | None = None) -> None:
        super().__init__(settings, config)
        self.id = (config or {}).get("id", "public-dataset")
        self.name = (config or {}).get("name", "Dataset publik")

    def _urls(self) -> list[str]:
        if self.config.get("urls"):
            return [str(url) for url in self.config["urls"] if str(url).strip()]
        for source in load_sources().get("sources", []):
            if source.get("id") == self.id:
                return [str(url) for url in source.get("urls", []) if str(url).strip()]
        return []

    async def discover(
        self, *, topic: str | None = None, limit: int = 100, cursor: dict[str, Any] | None = None
    ) -> DiscoveryResult:
        from ..security.safe_http import SafeFetchError, fetch_bytes

        result = DiscoveryResult(source_id=self.id)
        urls = self._urls()
        if not urls:
            result.errors.append(
                "daftar URL dataset kosong. Isi 'urls' pada config/sources.json dengan sumber publik yang diizinkan."
            )
            return result

        start = int((cursor or {}).get("url_index", 0))
        for index in range(start, len(urls)):
            url = urls[index]
            try:
                fetched = await fetch_bytes(
                    url,
                    self.settings,
                    max_bytes=MAX_DATASET_BYTES,
                    allow_loopback=bool(self.settings.test_mode_allow_loopback and self.settings.app_env != "production"),
                )
            except SafeFetchError as exc:
                result.errors.append(f"{url}: {exc.code} {exc.message}")
                continue
            if fetched.status >= 400:
                result.errors.append(f"{url}: HTTP {fetched.status}")
                continue
            body = fetched.body.decode("utf-8", errors="replace")
            content_type = fetched.headers.get("content-type", "")
            if "json" in content_type:
                try:
                    report = extract_from_json(body, source_name=self.id, source_ref=url, topic=topic or "")
                except Exception:
                    report = extract_any(body, source_name=self.id, source_ref=url, topic=topic or "")
                result.candidates.extend(report.urls)
            elif "csv" in content_type:
                import csv
                import io

                records = list(csv.DictReader(io.StringIO(body)))
                if records:
                    report = extract_from_records(records, source_name=self.id, source_ref=url, topic=topic or "")
                    result.candidates.extend(report.urls)
                else:
                    result.candidates.extend(
                        extract_any(body, source_name=self.id, source_ref=url, topic=topic or "").urls
                    )
            else:
                report = extract_any(body, source_name=self.id, source_ref=url, topic=topic or "")
                result.candidates.extend(report.urls)

            result.cursor = {"url_index": index + 1}
            if len(result.candidates) >= limit:
                result.candidates = result.candidates[:limit]
                result.partial = index < len(urls) - 1
                break

        result.stats = {"urls": len(urls), "candidates": len(result.candidates)}
        return result
