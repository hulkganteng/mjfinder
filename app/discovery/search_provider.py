"""Search-provider adapters (authorised APIs only).

Every adapter requires:
* ``LIVE_DISCOVERY_ENABLED=true``
* the documented credential(s) for that provider
* an explicit topic configuration

They never bypass CAPTCHA, never scrape the HTML search pages, and never exceed
the configured result/page limits. Search hits are *leads*, not verified sites.
"""

from __future__ import annotations

import asyncio
import json
from typing import Any
from urllib.parse import quote_plus, urlencode

from ..config import Settings, load_sources, load_topics
from ..engine.extractor import classify_token, clean_token
from ..logging_setup import get_logger
from ..models import DiscoveredURL
from .base import DiscoveryResult, SourceAdapter

logger = get_logger(__name__)

MAX_RESULTS_PER_QUERY = 50


def _topic_config(topic_id: str | None) -> dict[str, Any]:
    payload = load_topics()
    defaults = payload.get("defaults", {})
    if not topic_id:
        return {"id": "", "query": "", **defaults}
    for topic in payload.get("topics", []):
        if topic.get("id") == topic_id:
            merged = dict(defaults)
            merged.update(topic)
            return merged
    return {"id": topic_id, "query": topic_id, **defaults}


class SearchAdapter(SourceAdapter):
    kind = "search"
    requires_network = True
    provider = "generic"

    def __init__(self, settings: Settings, config: dict[str, Any] | None = None) -> None:
        super().__init__(settings, config)
        self.id = (config or {}).get("id", f"{self.provider}-search")
        self.name = (config or {}).get("name", f"Search {self.provider}")

    # ------------------------------------------------------------------
    def _require_credentials(self) -> None:
        missing = []
        for env_name in self.config.get("requires_credentials", []):
            from os import getenv

            if not getenv(env_name, "").strip():
                missing.append(env_name)
        if missing:
            raise PermissionError(
                "kredensial belum tersedia: " + ", ".join(missing) + ". Atur pada .env lalu ulangi."
            )

    # ------------------------------------------------------------------
    def _collect(self, result: DiscoveryResult, links: list[str], *, query: str, topic: str | None) -> None:
        for link in links:
            candidate = clean_token(link)
            verdict, _reason = classify_token(candidate)
            if verdict != "keep":
                continue
            result.candidates.append(
                DiscoveredURL(
                    original_url=candidate,
                    source_name=self.id,
                    source_ref=query[:300],
                    method=f"search:{self.provider}",
                    topic=topic or "",
                    raw_text=query[:300],
                )
            )

    async def _fetch_json(self, url: str, headers: dict[str, str]) -> dict[str, Any]:
        from ..security.safe_http import fetch_bytes

        fetched = await fetch_bytes(
            url,
            self.settings,
            max_bytes=2_000_000,
            allow_loopback=bool(self.settings.test_mode_allow_loopback and self.settings.app_env != "production"),
        )
        if fetched.status >= 400:
            raise RuntimeError(f"HTTP {fetched.status} dari {self.provider}")
        return json.loads(fetched.body.decode("utf-8", errors="replace"))


class GoogleCSEAdapter(SearchAdapter):
    provider = "google"

    async def discover(
        self, *, topic: str | None = None, limit: int = 100, cursor: dict[str, Any] | None = None
    ) -> DiscoveryResult:
        self.ensure_available()
        self._require_credentials()
        config = _topic_config(topic)
        query = str(config.get("query") or "").strip()
        result = DiscoveryResult(source_id=self.id)
        if not query:
            result.errors.append("kueri topik kosong; isi config/search_topics.json")
            return result

        api_key = self.settings.google_api_key
        cx = self.settings.google_cx
        if not api_key or not cx:
            raise PermissionError("GOOGLE_API_KEY dan GOOGLE_CX wajib diisi")

        max_results = min(int(config.get("max_results", 10)), MAX_RESULTS_PER_QUERY, limit)
        start = int((cursor or {}).get("start", 1))
        per_page = 10
        while len(result.candidates) < max_results:
            params = {"key": api_key, "cx": cx, "q": query, "num": per_page, "start": start, "hl": "id"}
            url = "https://www.googleapis.com/customsearch/v1?" + urlencode(params)
            try:
                payload = await self._fetch_json(url, {})
            except Exception as exc:
                result.errors.append(f"{type(exc).__name__}: {exc}")
                break
            items = payload.get("items", []) or []
            if not items:
                break
            self._collect(result, [item.get("link", "") for item in items], query=query, topic=topic)
            start += per_page
            result.cursor = {"start": start}
            if len(items) < per_page:
                break
            await asyncio.sleep(float(config.get("request_delay_seconds", 2.0)))

        result.candidates = result.candidates[:max_results]
        result.stats = {"candidates": len(result.candidates), "next_start": start}
        return result


class BingSearchAdapter(SearchAdapter):
    provider = "bing"

    async def discover(
        self, *, topic: str | None = None, limit: int = 100, cursor: dict[str, Any] | None = None
    ) -> DiscoveryResult:
        self.ensure_available()
        self._require_credentials()
        config = _topic_config(topic)
        query = str(config.get("query") or "").strip()
        result = DiscoveryResult(source_id=self.id)
        if not query:
            result.errors.append("kueri topik kosong; isi config/search_topics.json")
            return result
        api_key = self.settings.bing_api_key
        if not api_key:
            raise PermissionError("BING_API_KEY wajib diisi")

        max_results = min(int(config.get("max_results", 10)), MAX_RESULTS_PER_QUERY, limit)
        offset = int((cursor or {}).get("offset", 0))
        while len(result.candidates) < max_results:
            params = {"q": query, "count": 10, "offset": offset, "mkt": "id-ID"}
            url = "https://api.bing.microsoft.com/v7.0/search?" + urlencode(params)
            try:
                payload = await self._fetch_json(url, {"Ocp-Apim-Subscription-Key": api_key})
            except Exception as exc:
                result.errors.append(f"{type(exc).__name__}: {exc}")
                break
            items = ((payload.get("webPages") or {}).get("value") or [])
            if not items:
                break
            self._collect(result, [item.get("url", "") for item in items], query=query, topic=topic)
            offset += 10
            result.cursor = {"offset": offset}
            if len(items) < 10:
                break
            await asyncio.sleep(float(config.get("request_delay_seconds", 2.0)))

        result.candidates = result.candidates[:max_results]
        result.stats = {"candidates": len(result.candidates), "next_offset": offset}
        return result


class GenericSearchAdapter(SearchAdapter):
    """Any authorised JSON search endpoint with a documented response shape."""

    provider = "generic"

    async def discover(
        self, *, topic: str | None = None, limit: int = 100, cursor: dict[str, Any] | None = None
    ) -> DiscoveryResult:
        self.ensure_available()
        self._require_credentials()
        config = _topic_config(topic)
        query = str(config.get("query") or "").strip()
        result = DiscoveryResult(source_id=self.id)
        if not query:
            result.errors.append("kueri topik kosong")
            return result
        if not self.settings.search_base_url:
            raise PermissionError("SEARCH_BASE_URL wajib diisi untuk provider generic")

        max_results = min(int(config.get("max_results", 10)), MAX_RESULTS_PER_QUERY, limit)
        url = self.settings.search_base_url
        separator = "&" if "?" in url else "?"
        url = f"{url}{separator}{urlencode({'q': query, 'limit': max_results})}"
        headers = {}
        if self.settings.search_api_key:
            headers["Authorization"] = f"Bearer {self.settings.search_api_key}"

        try:
            payload = await self._fetch_json(url, headers)
        except Exception as exc:
            result.errors.append(f"{type(exc).__name__}: {exc}")
            return result

        from ..engine.extractor import extract_from_json

        report = extract_from_json(payload, source_name=self.id, source_ref=query[:300], topic=topic or "")
        result.candidates = report.urls[:max_results]
        result.stats = {"candidates": len(result.candidates)}
        return result


PROVIDERS = {
    "google": GoogleCSEAdapter,
    "bing": BingSearchAdapter,
    "generic": GenericSearchAdapter,
}


def build_search_adapter(settings: Settings, source_id: str) -> SearchAdapter:
    for source in load_sources().get("sources", []):
        if source.get("id") == source_id and source.get("kind") == "search":
            provider = source.get("provider", "generic")
            adapter_cls = PROVIDERS.get(provider)
            if adapter_cls is None:
                raise ValueError(f"provider pencarian tidak dikenal: {provider}")
            return adapter_cls(settings, source)
    raise ValueError(f"sumber tidak dikenal: {source_id}")
