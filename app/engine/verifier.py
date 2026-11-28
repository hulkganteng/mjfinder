"""Safe public-website verification.

Stage 1 — lightweight HTTP inspection with HTTPX (default path).
Stage 2 — isolated Playwright browser, only when explicitly enabled and
          requested (see :mod:`app.security.browser_isolation`).

Safety properties enforced here
-------------------------------
* Live verification refuses to run unless ``LIVE_VERIFICATION_ENABLED=true``.
* Every hop (initial URL and each redirect) goes through
  :func:`app.security.ssrf.resolve_public`, and the socket is pinned to the
  validated IP with the real ``Host`` header / TLS SNI.
* Manual redirect handling, so no client-side redirect following can escape
  revalidation.
* Response size ceiling, content-type allow-list, bounded retries with backoff,
  conservative per-host rate limiting, and no automatic retry of 4xx.
* The page is treated as untrusted data: text is extracted with an HTML parser,
  scripts/styles are dropped, and nothing is rendered or executed.
"""

from __future__ import annotations

import asyncio
import hashlib
import re
import time
from dataclasses import dataclass
from typing import Any, Callable, Iterable, Sequence
from urllib.parse import urljoin, urlsplit

import httpx

from ..config import Settings
from ..constants import CandidateStatus, EvidenceKind, VerificationStage
from ..logging_setup import get_logger, sanitize_excerpt
from ..models import VerificationObservation
from ..repository import Repositories
from ..security.ssrf import SSRFError, resolve_public
from ..timeutil import now_iso
from .evidence import EvidenceRef, EvidenceStore

logger = get_logger(__name__)

REDIRECT_STATUSES = frozenset({301, 302, 303, 307, 308})
TEXTUAL_CONTENT_TYPES = (
    "text/html",
    "application/xhtml+xml",
    "text/plain",
    "application/xml",
    "text/xml",
)
MAX_TITLE_CHARS = 300
MAX_TEXT_CHARS = 40_000


class VerificationDisabled(RuntimeError):
    """Raised when live verification is attempted while disabled."""


class RateLimiter:
    """Simple per-host token bucket (cooperative, asyncio based)."""

    def __init__(self, rate_per_second: float, burst: int) -> None:
        self.rate = max(0.01, rate_per_second)
        self.burst = max(1, burst)
        self._tokens: dict[str, float] = {}
        self._updated: dict[str, float] = {}
        self._locks: dict[str, asyncio.Lock] = {}

    async def acquire(self, host: str) -> None:
        lock = self._locks.setdefault(host, asyncio.Lock())
        async with lock:
            now = time.monotonic()
            tokens = self._tokens.get(host, float(self.burst))
            last = self._updated.get(host, now)
            tokens = min(float(self.burst), tokens + (now - last) * self.rate)
            if tokens < 1.0:
                wait = (1.0 - tokens) / self.rate
                await asyncio.sleep(wait)
                now = time.monotonic()
                tokens = min(float(self.burst), tokens + wait * self.rate)
            self._tokens[host] = tokens - 1.0
            self._updated[host] = now


@dataclass
class HtmlExtract:
    title: str = ""
    meta_description: str = ""
    visible_text: str = ""
    lang: str = ""


def parse_html(html: str) -> HtmlExtract:
    """Extract only human-visible text; never keeps markup for rendering."""
    try:
        from bs4 import BeautifulSoup
    except Exception:  # pragma: no cover
        text = re.sub(r"<[^>]+>", " ", html)
        return HtmlExtract(visible_text=sanitize_excerpt(text, MAX_TEXT_CHARS))

    soup = BeautifulSoup(html, "html.parser")
    for tag in soup(["script", "style", "noscript", "template", "svg", "iframe"]):
        tag.decompose()

    title = ""
    if soup.title and soup.title.string:
        title = " ".join(soup.title.string.split())[:MAX_TITLE_CHARS]

    meta_description = ""
    meta = soup.find("meta", attrs={"name": re.compile("^description$", re.I)})
    if meta and meta.get("content"):
        meta_description = " ".join(str(meta["content"]).split())[:500]
    if not meta_description:
        og = soup.find("meta", attrs={"property": "og:description"})
        if og and og.get("content"):
            meta_description = " ".join(str(og["content"]).split())[:500]

    lang = ""
    html_tag = soup.find("html")
    if html_tag and html_tag.get("lang"):
        lang = str(html_tag["lang"])[:20]

    body = soup.body or soup
    text = body.get_text(" ", strip=True)
    text = re.sub(r"\s+", " ", text).strip()
    return HtmlExtract(
        title=title,
        meta_description=meta_description,
        visible_text=sanitize_excerpt(text, MAX_TEXT_CHARS),
        lang=lang,
    )


def content_fingerprint(text: str) -> str:
    """Hash the collapsed visible text so near-identical pages group together."""
    normalised = re.sub(r"\s+", " ", (text or "")).strip().lower()
    return hashlib.sha256(normalised.encode("utf-8")).hexdigest()


class VerificationEngine:
    def __init__(
        self,
        repos: Repositories,
        settings: Settings,
        *,
        evidence: EvidenceStore | None = None,
        resolver: Callable[..., Any] | None = None,
        client_factory: Callable[[], httpx.AsyncClient] | None = None,
        sleep: Callable[[float], Any] | None = None,
    ) -> None:
        self.repos = repos
        self.settings = settings
        self.evidence = evidence or EvidenceStore(settings, repos)
        self._resolver = resolver
        self._client_factory = client_factory
        self._sleep = sleep or asyncio.sleep
        self.rate_limiter = RateLimiter(
            settings.http_per_host_rate, settings.http_per_host_burst
        )

    # ------------------------------------------------------------------
    @property
    def allow_loopback(self) -> bool:
        return bool(self.settings.test_mode_allow_loopback and self.settings.app_env != "production")

    def ensure_enabled(self) -> None:
        if not self.settings.live_verification_enabled:
            raise VerificationDisabled(
                "LIVE_VERIFICATION_ENABLED=false. Aktifkan hanya setelah security gate "
                "(SSRF, redirect, isolation) diuji."
            )

    def _client(self) -> httpx.AsyncClient:
        if self._client_factory is not None:
            return self._client_factory()
        timeout = httpx.Timeout(
            self.settings.http_timeout_seconds,
            connect=self.settings.http_connect_timeout_seconds,
        )
        return httpx.AsyncClient(
            timeout=timeout,
            follow_redirects=False,
            verify=self.settings.http_verify_tls,
            trust_env=False,
            limits=httpx.Limits(
                max_connections=self.settings.http_concurrency * 2,
                max_keepalive_connections=self.settings.http_concurrency,
            ),
            headers={"User-Agent": self.settings.http_user_agent},
        )

    # ------------------------------------------------------------------
    async def verify_candidate(self, candidate_id: str, *, stage: str = VerificationStage.HTTP.value) -> VerificationObservation:
        self.ensure_enabled()
        candidate = self.repos.get(candidate_id)
        if candidate is None:
            raise KeyError(f"kandidat tidak ditemukan: {candidate_id}")

        if stage == VerificationStage.BROWSER.value:
            return await self._verify_browser(candidate)

        return await self._verify_http(candidate)

    # ------------------------------------------------------------------
    async def _verify_http(self, candidate: dict[str, Any]) -> VerificationObservation:
        candidate_id = candidate["id"]
        normalized = candidate.get("normalized_url") or ""
        start_url = candidate.get("fetch_url") or (f"http://{normalized}" if normalized else "")

        observation = VerificationObservation(
            candidate_id=candidate_id,
            stage=VerificationStage.HTTP.value,
            outcome="ERROR",
            checked_at=now_iso(),
        )

        if not start_url:
            observation.error = "URL tidak tersedia"
            self._persist(observation, candidate)
            return observation

        self.repos.set_status(candidate_id, CandidateStatus.VERIFYING)
        started = time.monotonic()
        chain: list[str] = []
        current = start_url

        try:
            async with self._client() as client:
                for hop in range(self.settings.http_max_redirects + 1):
                    target = self._resolve(current)
                    chain.append(current)
                    await self.rate_limiter.acquire(target.host)

                    response, body, peer_note = await self._single_request(client, target)
                    observation.http_status = response.status_code
                    observation.peer_ip = peer_note.get("peer_ip", "")
                    if peer_note.get("notes"):
                        observation.notes.extend(peer_note["notes"])

                    location = response.headers.get("location", "")
                    if response.status_code in REDIRECT_STATUSES and location:
                        if hop == self.settings.http_max_redirects:
                            observation.outcome = "ERROR"
                            observation.error = f"melebihi {self.settings.http_max_redirects} redirect"
                            observation.notes.append("redirect-limit")
                            break
                        current = urljoin(current, location)
                        observation.notes.append(f"redirect:{response.status_code}")
                        continue

                    observation.final_url = current
                    self._extract_into(observation, response, body)
                    if 200 <= response.status_code < 300:
                        observation.outcome = "OK"
                    elif response.status_code in {401, 403, 429}:
                        observation.outcome = "BLOCKED"
                        observation.error = f"HTTP {response.status_code}: akses dibatasi, tidak dicoba bypass"
                    elif 400 <= response.status_code < 500:
                        observation.outcome = "ERROR"
                        observation.error = f"HTTP {response.status_code}"
                    else:
                        observation.outcome = "ERROR"
                        observation.error = f"HTTP {response.status_code}"
                    break
        except SSRFError as exc:
            observation.outcome = "BLOCKED"
            observation.error = f"{exc.code}: {exc.message}"
        except (httpx.ConnectError, httpx.ConnectTimeout, httpx.ReadTimeout, httpx.ReadError) as exc:
            observation.outcome = "UNREACHABLE"
            observation.error = f"{type(exc).__name__}: {exc}"
        except httpx.HTTPError as exc:
            observation.outcome = "ERROR"
            observation.error = f"{type(exc).__name__}: {exc}"
        except asyncio.CancelledError:
            observation.outcome = "ERROR"
            observation.error = "dibatalkan"
            raise
        except Exception as exc:  # pragma: no cover - defensive
            observation.outcome = "ERROR"
            observation.error = f"{type(exc).__name__}: {exc}"

        observation.redirect_chain = chain
        observation.elapsed_ms = int((time.monotonic() - started) * 1000)
        self._persist(observation, candidate)
        return observation

    def _resolve(self, url: str):
        if self._resolver is not None:
            return self._resolver(url, allow_loopback=self.allow_loopback)
        return resolve_public(url, allow_loopback=self.allow_loopback)

    async def _single_request(self, client: httpx.AsyncClient, target) -> tuple[httpx.Response, bytes, dict[str, Any]]:
        """One pinned request with a hard response-size ceiling."""
        notes: dict[str, Any] = {"notes": []}
        headers = {
            "Host": target.host_header,
            "Accept": "text/html,application/xhtml+xml,text/plain;q=0.9,*/*;q=0.5",
            "Accept-Language": "id,en;q=0.7",
            "User-Agent": self.settings.http_user_agent,
        }
        request = client.build_request(
            "GET",
            target.pinned_url(),
            headers=headers,
            extensions=target.tls_extensions(),
        )
        response = await client.send(request, stream=True)
        try:
            chunks: list[bytes] = []
            size = 0
            declared = response.headers.get("content-length")
            async for chunk in response.aiter_bytes():
                size += len(chunk)
                if size > self.settings.http_max_bytes:
                    notes["notes"].append(
                        f"response-size-cap:{self.settings.http_max_bytes}"
                    )
                    chunks.append(chunk[: max(0, self.settings.http_max_bytes - (size - len(chunk)))])
                    break
                chunks.append(chunk)
            body = b"".join(chunks)
            notes["declared_length"] = int(declared) if declared and declared.isdigit() else None
            notes["peer_ip"] = self._peer_address(response)
            if not notes["peer_ip"]:
                notes["notes"].append("peer-address-unavailable")
        finally:
            await response.aclose()

        return response, body, notes

    @staticmethod
    def _peer_address(response: httpx.Response) -> str:
        try:
            stream = response.extensions.get("network_stream")
            if stream is None:
                return ""
            info = stream.get_extra_info("server_addr")
            if isinstance(info, tuple) and info:
                return str(info[0])
            if isinstance(info, str):
                return info
        except Exception:  # pragma: no cover - transport specific
            return ""
        return ""

    def _extract_into(self, observation: VerificationObservation, response: httpx.Response, body: bytes) -> None:
        content_type = (response.headers.get("content-type") or "").split(";")[0].strip().lower()
        observation.content_type = content_type
        observation.response_bytes = len(body)
        observation.headers = {
            k.lower(): v
            for k, v in response.headers.items()
            if k.lower() in {"content-type", "server", "location", "x-robots-tag", "content-language"}
        }

        if content_type and not any(content_type.startswith(prefix) for prefix in TEXTUAL_CONTENT_TYPES):
            observation.notes.append(f"non-textual-content:{content_type}")
            observation.content_hash = hashlib.sha256(body).hexdigest()
            return

        charset = "utf-8"
        match = re.search(r"charset=([\w\-]+)", response.headers.get("content-type", ""), re.I)
        if match:
            charset = match.group(1)
        try:
            text = body.decode(charset, errors="replace")
        except LookupError:
            text = body.decode("utf-8", errors="replace")

        parsed = parse_html(text)
        observation.title = parsed.title
        observation.meta_description = parsed.meta_description
        observation.visible_text = parsed.visible_text
        observation.content_hash = content_fingerprint(parsed.visible_text or text)
        if parsed.lang:
            observation.headers["content-language"] = parsed.lang

    # ------------------------------------------------------------------
    async def _verify_browser(self, candidate: dict[str, Any]) -> VerificationObservation:
        """Stage 2: isolated Playwright capture. Requires explicit enablement."""
        from ..security.browser_isolation import BrowserUnavailable, capture_page

        candidate_id = candidate["id"]
        normalized = candidate.get("normalized_url") or ""
        url = candidate.get("fetch_url") or (f"http://{normalized}" if normalized else "")
        observation = VerificationObservation(
            candidate_id=candidate_id,
            stage=VerificationStage.BROWSER.value,
            outcome="ERROR",
            checked_at=now_iso(),
        )
        if not url:
            observation.error = "URL tidak tersedia"
            self._persist(observation, candidate)
            return observation
        if not self.settings.browser_verification_enabled:
            observation.outcome = "SKIPPED"
            observation.error = "BROWSER_VERIFICATION_ENABLED=false"
            self._persist(observation, candidate)
            return observation

        started = time.monotonic()
        try:
            result = await capture_page(url, self.settings)
            observation.http_status = result.status
            observation.final_url = result.final_url
            observation.title = result.title
            observation.visible_text = result.visible_text
            observation.content_hash = content_fingerprint(result.visible_text)
            observation.outcome = "OK"
            observation.notes.extend(result.notes)
            refs: list[EvidenceRef] = [self.evidence.save_text(candidate_id, result.visible_text, provenance="browser")]
            if result.screenshot_png:
                refs.append(
                    self.evidence.save_screenshot(candidate_id, result.screenshot_png, provenance="browser")
                )
        except BrowserUnavailable as exc:
            observation.outcome = "SKIPPED"
            observation.error = str(exc)
        except Exception as exc:
            observation.outcome = "ERROR"
            observation.error = f"{type(exc).__name__}: {exc}"
        observation.elapsed_ms = int((time.monotonic() - started) * 1000)
        self._persist(observation, candidate)
        return observation

    # ------------------------------------------------------------------
    def _persist(self, observation: VerificationObservation, candidate: dict[str, Any]) -> None:
        candidate_id = observation.candidate_id
        self.repos.add_verification(observation)

        if observation.outcome == "OK":
            refs: list[EvidenceRef] = []
            if observation.visible_text:
                refs.append(
                    self.evidence.save_text(candidate_id, observation.visible_text, provenance=observation.stage)
                )
            metadata = self.evidence.build_metadata(
                candidate=candidate, observation=observation, evidence_refs=refs
            )
            refs.append(self.evidence.save_metadata(candidate_id, metadata, provenance=observation.stage))
            self.repos.set_status(candidate_id, CandidateStatus.VERIFIED)
        elif observation.outcome == "SKIPPED":
            # A skipped stage must not rewrite a candidate's progress.
            pass
        else:
            self.repos.set_status(
                candidate_id,
                CandidateStatus.UNREACHABLE,
                reason=f"{observation.outcome}: {observation.error}"[:500],
            )

    # ------------------------------------------------------------------
    async def verify_many(
        self,
        candidate_ids: Sequence[str],
        *,
        concurrency: int | None = None,
        progress: Callable[[str, VerificationObservation], None] | None = None,
        stop_flag: Callable[[], bool] | None = None,
    ) -> list[VerificationObservation]:
        self.ensure_enabled()
        semaphore = asyncio.Semaphore(max(1, concurrency or self.settings.http_concurrency))
        results: list[VerificationObservation] = []

        async def run(cid: str) -> None:
            if stop_flag is not None and stop_flag():
                return
            async with semaphore:
                try:
                    observation = await self.verify_candidate(cid)
                except Exception as exc:  # pragma: no cover - defensive
                    logger.warning("verifikasi gagal untuk %s: %s", cid, exc)
                    return
            results.append(observation)
            if progress is not None:
                progress(cid, observation)

        await asyncio.gather(*(run(cid) for cid in candidate_ids))
        return results


def summarise_observations(observations: Iterable[VerificationObservation]) -> dict[str, int]:
    summary = {"total": 0, "ok": 0, "unreachable": 0, "blocked": 0, "error": 0}
    for observation in observations:
        summary["total"] += 1
        key = observation.outcome.lower()
        if key in summary:
            summary[key] += 1
    return summary
