"""Targeted website scraper for judol sites and compromised institutional pages (.ac.id / .go.id).

All network fetches go through :func:`app.security.safe_http.fetch_bytes` so
SSRF protections (DNS pinning, private-IP blocking, manual redirect validation,
body size caps, and ``trust_env=False``) are enforced on every hop.
"""

from __future__ import annotations

import hashlib
import json
import re
import uuid
import xml.etree.ElementTree as ET
from collections import deque
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable
from urllib.parse import urljoin, urlsplit

from bs4 import BeautifulSoup

from ..config import Settings
from ..constants import (
    CandidateStatus,
    Category,
    ClassificationLayer,
    POLICY_VERSION,
    REPORTABLE_CATEGORIES,
    VerificationStage,
)
from ..engine.classifier import RuleClassifier
from ..engine.evidence import EvidenceStore
from ..engine.extractor import classify_token, clean_token
from ..engine.validator import validate_url
from ..engine.verifier import RateLimiter, content_fingerprint, parse_html
from ..logging_setup import get_logger
from ..models import VerificationObservation
from ..repository import Repositories
from ..security.safe_http import FetchResult, SafeFetchError, fetch_bytes
from ..timeutil import now_iso

logger = get_logger(__name__)

SCOPE_SUFFIXES: dict[str, tuple[str, ...]] = {
    "all": (),
    "campus": (".ac.id",),
    "government": (".go.id",),
    "institutional": (".ac.id", ".go.id", ".sch.id", ".or.id", ".desa.id", ".mil.id"),
}

_JUDOL_URL_HINTS = (
    "slot",
    "gacor",
    "togel",
    "toto",
    "judi",
    "judol",
    "maxwin",
    "rtp",
    "sbobet",
    "casino",
    "kasino",
    "zeus",
    "scatter",
    "pragmatic",
    "pgsoft",
    "server-thailand",
    "link-alternatif",
    "daftar-slot",
    "bonus-new-member",
    "deposit-dana",
)

_SKIP_LINK_PREFIXES = ("mailto:", "tel:", "javascript:", "data:", "sms:", "#")
_META_REFRESH_RE = re.compile(r"url\s*=\s*['\"]?([^'\"\s;>]+)", re.I)

FetchCallable = Callable[..., Awaitable[FetchResult]]


def host_matches_scope(host: str, scope: str) -> bool:
    """Return True when *host* matches the requested institutional scope."""
    suffixes = SCOPE_SUFFIXES.get(scope, ())
    if not suffixes:
        return True
    lowered = (host or "").lower().rstrip(".")
    return any(lowered.endswith(suffix) or lowered == suffix.lstrip(".") for suffix in suffixes)


def is_institutional_host(host: str) -> bool:
    return host_matches_scope(host, "institutional")


def has_judol_url_hint(url: str) -> bool:
    lowered = (url or "").lower()
    return any(token in lowered for token in _JUDOL_URL_HINTS)


def _same_site(left_host: str, right_host: str) -> bool:
    left = (left_host or "").lower().rstrip(".")
    right = (right_host or "").lower().rstrip(".")
    if not left or not right:
        return False
    return left == right or left.endswith("." + right) or right.endswith("." + left)


def _prepare_seed_url(raw: str) -> str:
    text = (raw or "").strip()
    if not text:
        return ""
    if "://" not in text:
        text = "https://" + text
    return text


def _extract_links_and_outlinks(html: str, base_url: str, seed_host: str) -> tuple[list[str], list[str]]:
    """Return ``(internal_links, external_links)`` parsed passively from HTML."""
    soup = BeautifulSoup(html, "html.parser")
    raw_targets: list[str] = []

    for tag in soup.find_all(["a", "area", "link"]):
        href = tag.get("href")
        if href:
            raw_targets.append(str(href).strip())

    for frame in soup.find_all("iframe"):
        src = frame.get("src")
        if src:
            raw_targets.append(str(src).strip())

    for meta in soup.find_all("meta", attrs={"http-equiv": re.compile("^refresh$", re.I)}):
        content = str(meta.get("content") or "")
        match = _META_REFRESH_RE.search(content)
        if match:
            raw_targets.append(match.group(1).strip())

    internal: list[str] = []
    external: list[str] = []
    seen_in: set[str] = set()
    seen_out: set[str] = set()

    for raw in raw_targets:
        if not raw or raw.lower().startswith(_SKIP_LINK_PREFIXES):
            continue
        joined = clean_token(urljoin(base_url, raw))
        verdict, _reason = classify_token(joined)
        if verdict != "keep":
            continue
        try:
            parts = urlsplit(joined)
        except ValueError:
            continue
        if parts.scheme.lower() not in {"http", "https"} or not parts.hostname:
            continue
        clean_url = f"{parts.scheme.lower()}://{parts.netloc}{parts.path or '/'}"
        if parts.query:
            clean_url += f"?{parts.query}"
        if _same_site(parts.hostname, seed_host):
            if clean_url not in seen_in:
                seen_in.add(clean_url)
                internal.append(clean_url)
        else:
            if clean_url not in seen_out:
                seen_out.add(clean_url)
                external.append(clean_url)

    # Prioritise internal links whose URL path suggests injected judol spam.
    internal.sort(key=lambda u: (0 if has_judol_url_hint(u) else 1, len(u)))
    external.sort(key=lambda u: (0 if has_judol_url_hint(u) else 1, len(u)))
    return internal, external


def _parse_sitemap_locs(xml_bytes: bytes, seed_host: str) -> list[str]:
    """Extract same-site ``<loc>`` entries from an XML sitemap safely."""
    try:
        root = ET.fromstring(xml_bytes[:2_000_000])
    except ET.ParseError:
        return []
    locs: list[str] = []
    seen: set[str] = set()
    for elem in root.iter():
        if not elem.tag.lower().endswith("loc"):
            continue
        text = (elem.text or "").strip()
        if not text:
            continue
        try:
            parts = urlsplit(text)
        except ValueError:
            continue
        if parts.scheme.lower() not in {"http", "https"} or not parts.hostname:
            continue
        if not _same_site(parts.hostname, seed_host):
            continue
        if text not in seen:
            seen.add(text)
            locs.append(text)
    locs.sort(key=lambda u: (0 if has_judol_url_hint(u) else 1, len(u)))
    return locs


@dataclass
class ScrapeRequest:
    targets: list[str]
    scope: str = "all"
    depth: int = 1
    max_pages: int = 20
    include_sitemap: bool = True
    extract_external_links: bool = True
    only_flagged: bool = False
    auto_classify: bool = True


@dataclass
class ScrapedPageItem:
    url: str
    normalized_url: str
    candidate_id: str | None
    host: str
    http_status: int | None
    title: str
    category: str
    confidence: float
    flagged: bool
    institutional: bool
    outlinks_saved: int = 0
    error: str = ""

    def as_dict(self) -> dict[str, Any]:
        return {
            "url": self.url,
            "normalized_url": self.normalized_url,
            "candidate_id": self.candidate_id,
            "host": self.host,
            "http_status": self.http_status,
            "title": self.title,
            "category": self.category,
            "confidence": self.confidence,
            "flagged": self.flagged,
            "institutional": self.institutional,
            "outlinks_saved": self.outlinks_saved,
            "error": self.error,
        }


@dataclass
class ScrapeReport:
    job_id: str
    scope: str
    pages_scanned: int = 0
    flagged_count: int = 0
    saved_count: int = 0
    outlinks_count: int = 0
    skipped_scope: int = 0
    items: list[ScrapedPageItem] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)

    def as_dict(self) -> dict[str, Any]:
        return {
            "job_id": self.job_id,
            "scope": self.scope,
            "pages_scanned": self.pages_scanned,
            "flagged_count": self.flagged_count,
            "saved_count": self.saved_count,
            "outlinks_count": self.outlinks_count,
            "skipped_scope": self.skipped_scope,
            "items": [item.as_dict() for item in self.items],
            "errors": self.errors,
        }


class WebsiteScraper:
    """Bounded, SSRF-pinned scraper for judol sites and institutional domains."""

    def __init__(
        self,
        repos: Repositories,
        settings: Settings,
        *,
        evidence: EvidenceStore | None = None,
        classifier: RuleClassifier | None = None,
        fetch_fn: FetchCallable | None = None,
    ) -> None:
        self.repos = repos
        self.settings = settings
        self.evidence = evidence or EvidenceStore(settings, repos)
        self.classifier = classifier or RuleClassifier()
        self._fetch_fn = fetch_fn or fetch_bytes
        self.rate_limiter = RateLimiter(settings.http_per_host_rate, settings.http_per_host_burst)

    @property
    def allow_loopback(self) -> bool:
        return bool(self.settings.test_mode_allow_loopback and self.settings.app_env != "production")

    def ensure_enabled(self) -> None:
        if not self.settings.live_discovery_enabled:
            raise PermissionError(
                "LIVE_DISCOVERY_ENABLED=false. Aktifkan di .env / config/settings.json "
                "atau klik tombol aktifkan di halaman Discovery."
            )

    def _open_job(self, scope: str) -> str:
        job_id = f"dj_{uuid.uuid4().hex[:12]}"
        now = now_iso()
        self.repos.db.x(
            "INSERT INTO discovery_jobs(id, source_id, topic_id, state, cursor_json, stats_json, created_at, updated_at) "
            "VALUES (?,?,?,?,?,?,?,?)",
            (job_id, "web-scraper", scope, "RUNNING", "{}", "{}", now, now),
        )
        return job_id

    def _finish_job(self, job_id: str, state: str, report: ScrapeReport, error: str | None = None) -> None:
        stats = {
            "pages_scanned": report.pages_scanned,
            "flagged_count": report.flagged_count,
            "saved_count": report.saved_count,
            "outlinks_count": report.outlinks_count,
            "skipped_scope": report.skipped_scope,
        }
        self.repos.db.x(
            "UPDATE discovery_jobs SET state = ?, stats_json = ?, error = ?, updated_at = ? WHERE id = ?",
            (state, json.dumps(stats, ensure_ascii=False), error, now_iso(), job_id),
        )

    async def _fetch(self, url: str, *, max_bytes: int) -> FetchResult:
        return await self._fetch_fn(
            url,
            self.settings,
            max_bytes=max_bytes,
            allow_loopback=self.allow_loopback,
            allow_explicit_port=self.allow_loopback,
        )

    async def _collect_sitemap_urls(self, seed_url: str, seed_host: str, max_urls: int) -> list[str]:
        parts = urlsplit(seed_url)
        sitemap_url = f"{parts.scheme}://{parts.netloc}/sitemap.xml"
        try:
            await self.rate_limiter.acquire(seed_host)
            fetched = await self._fetch(sitemap_url, max_bytes=2_000_000)
        except Exception:
            return []
        if fetched.status >= 400 or not fetched.body:
            return []
        return _parse_sitemap_locs(fetched.body, seed_host)[:max_urls]

    async def scrape(self, request: ScrapeRequest) -> ScrapeReport:
        self.ensure_enabled()
        scope = request.scope if request.scope in SCOPE_SUFFIXES else "all"
        depth_limit = max(0, min(2, int(request.depth)))
        max_pages = max(1, min(100, int(request.max_pages)))

        job_id = self._open_job(scope)
        report = ScrapeReport(job_id=job_id, scope=scope)

        queue: deque[tuple[str, int, str, str]] = deque()
        queued_urls: set[str] = set()
        sitemap_hosts: set[str] = set()

        for raw in request.targets:
            seed_url = _prepare_seed_url(raw)
            if not seed_url:
                continue
            validation = validate_url(seed_url)
            if not validation.ok or validation.canonical is None:
                if not self.allow_loopback:
                    report.errors.append(f"Target ditolak ({validation.code}): {raw}")
                    continue
            parts = urlsplit(seed_url)
            host = (parts.hostname or "").lower()
            if not host:
                report.errors.append(f"Host tidak valid: {raw}")
                continue
            if not host_matches_scope(host, scope):
                report.skipped_scope += 1
                report.errors.append(f"Dilewati (di luar scope '{scope}'): {host}")
                continue
            if seed_url not in queued_urls:
                queued_urls.add(seed_url)
                queue.append((seed_url, 0, seed_url, host))

        if not queue:
            self._finish_job(job_id, "DONE", report)
            return report

        try:
            while queue and report.pages_scanned < max_pages:
                current_url, depth, seed_url, seed_host = queue.popleft()
                current_host = (urlsplit(current_url).hostname or seed_host).lower()

                if request.include_sitemap and depth == 0 and seed_host not in sitemap_hosts:
                    sitemap_hosts.add(seed_host)
                    for sm_url in await self._collect_sitemap_urls(current_url, seed_host, max_pages):
                        if sm_url not in queued_urls:
                            queued_urls.add(sm_url)
                            queue.append((sm_url, 1 if depth_limit >= 1 else 0, seed_url, seed_host))

                await self.rate_limiter.acquire(current_host)
                try:
                    fetched = await self._fetch(current_url, max_bytes=self.settings.http_max_bytes)
                except SafeFetchError as exc:
                    report.errors.append(f"{current_url}: {exc.code} {exc.message}")
                    report.items.append(
                        ScrapedPageItem(
                            url=current_url,
                            normalized_url="",
                            candidate_id=None,
                            host=current_host,
                            http_status=None,
                            title="",
                            category=Category.UNREACHABLE.value,
                            confidence=0.0,
                            flagged=False,
                            institutional=is_institutional_host(current_host),
                            error=f"{exc.code}: {exc.message}",
                        )
                    )
                    continue
                except Exception as exc:
                    report.errors.append(f"{current_url}: {type(exc).__name__}: {exc}")
                    continue

                report.pages_scanned += 1
                content_type = fetched.headers.get("content-type", "").lower()
                html = fetched.body.decode("utf-8", errors="replace")
                extract = parse_html(html) if ("html" in content_type or "<html" in html.lower() or not content_type) else None
                title = extract.title if extract else ""
                meta = extract.meta_description if extract else ""
                visible_text = extract.visible_text if extract else html[:20_000]
                text_hash = content_fingerprint(visible_text)

                rule_result = self.classifier.classify_text(
                    visible_text,
                    title=title,
                    meta_description=meta,
                    http_status=fetched.status,
                    outcome="OK" if fetched.status < 400 else "ERROR",
                    host=current_host,
                    url=fetched.final_url or current_url,
                )
                flagged = rule_result.category in REPORTABLE_CATEGORIES
                if flagged:
                    report.flagged_count += 1

                internal_links: list[str] = []
                external_links: list[str] = []
                if extract is not None:
                    internal_links, external_links = _extract_links_and_outlinks(
                        html, fetched.final_url or current_url, seed_host
                    )

                if depth < depth_limit:
                    for link in internal_links:
                        if link not in queued_urls and len(queued_urls) < max_pages * 3:
                            queued_urls.add(link)
                            queue.append((link, depth + 1, seed_url, seed_host))

                candidate_id: str | None = None
                normalized = ""
                should_save = (not request.only_flagged) or flagged or has_judol_url_hint(current_url)
                if should_save:
                    validation = validate_url(fetched.final_url or current_url)
                    if validation.ok and validation.canonical is not None:
                        normalized = validation.canonical.normalized
                        candidate_id, _created = self.repos.ensure_candidate(
                            fetched.final_url or current_url,
                            validation.canonical,
                            status=CandidateStatus.DISCOVERED,
                            source_name="web-scraper",
                            source_ref=seed_url,
                            method=f"scrape:{scope}",
                            topic=scope,
                            raw_text=title[:300],
                            policy_version=POLICY_VERSION,
                        )
                        report.saved_count += 1

                        obs = VerificationObservation(
                            candidate_id=candidate_id,
                            stage=VerificationStage.HTTP.value,
                            outcome="OK" if fetched.status < 400 else "ERROR",
                            http_status=fetched.status,
                            final_url=fetched.final_url or current_url,
                            title=title,
                            meta_description=meta,
                            content_type=content_type,
                            content_hash=text_hash,
                            response_bytes=len(fetched.body),
                            checked_at=now_iso(),
                        )
                        self.repos.add_verification(obs)
                        candidate_row = self.repos.get(candidate_id) or {"id": candidate_id}
                        refs = [
                            self.evidence.save_text(candidate_id, visible_text, provenance=current_url),
                        ]
                        meta_payload = self.evidence.build_metadata(
                            candidate=candidate_row,
                            observation=obs,
                            classification={
                                "category": rule_result.category.value,
                                "confidence": rule_result.confidence,
                            },
                            evidence_refs=refs,
                        )
                        self.evidence.save_metadata(candidate_id, meta_payload, provenance=current_url)

                        if request.auto_classify:
                            self.repos.add_classification(
                                candidate_id,
                                layer=ClassificationLayer.RULE,
                                category=rule_result.category.value,
                                confidence=rule_result.confidence,
                                reason=rule_result.reason,
                                positive=rule_result.positive,
                                negative=rule_result.negative,
                                evidence=[hit.get("excerpts", []) for hit in rule_result.positive][:10],
                                provider="rules",
                                model=self.classifier.version,
                                prompt_version="",
                            )
                            self.repos.db.x(
                                "UPDATE candidates SET category = ?, confidence = ?, updated_at = ? WHERE id = ?",
                                (rule_result.category.value, rule_result.confidence, now_iso(), candidate_id),
                            )
                            new_status = (
                                CandidateStatus.PENDING_REVIEW
                                if flagged
                                else (
                                    CandidateStatus.VERIFIED
                                    if fetched.status < 400
                                    else CandidateStatus.UNREACHABLE
                                )
                            )
                            self.repos.set_status(candidate_id, new_status)

                outlinks_saved = 0
                if request.extract_external_links and external_links:
                    for ext_url in external_links:
                        if not (flagged or has_judol_url_hint(ext_url) or not request.only_flagged):
                            continue
                        ext_val = validate_url(ext_url)
                        if not ext_val.ok or ext_val.canonical is None:
                            continue
                        self.repos.ensure_candidate(
                            ext_url,
                            ext_val.canonical,
                            status=CandidateStatus.DISCOVERED,
                            source_name="web-scraper",
                            source_ref=current_url,
                            method="scrape-outlink",
                            topic=scope,
                            raw_text=title[:200],
                            policy_version=POLICY_VERSION,
                        )
                        outlinks_saved += 1
                    report.outlinks_count += outlinks_saved

                report.items.append(
                    ScrapedPageItem(
                        url=fetched.final_url or current_url,
                        normalized_url=normalized,
                        candidate_id=candidate_id,
                        host=current_host,
                        http_status=fetched.status,
                        title=title,
                        category=rule_result.category.value,
                        confidence=rule_result.confidence,
                        flagged=flagged,
                        institutional=is_institutional_host(current_host),
                        outlinks_saved=outlinks_saved,
                    )
                )

            self._finish_job(job_id, "DONE", report)
            return report
        except Exception as exc:
            self._finish_job(job_id, "FAILED", report, f"{type(exc).__name__}: {exc}")
            raise
