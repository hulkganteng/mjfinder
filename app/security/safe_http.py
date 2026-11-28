"""Minimal pinned HTTP fetch used by discovery adapters.

Same policy as the verifier: validate + pin the destination, follow redirects
manually with per-hop revalidation, cap the body, no retries beyond a single
bounded attempt. Kept separate because dataset downloads are not "verification"
and must never be recorded as page evidence.
"""

from __future__ import annotations

from dataclasses import dataclass
from urllib.parse import urljoin

import httpx

from ..config import Settings
from ..logging_setup import get_logger
from .ssrf import REDIRECT_LIMIT_DEFAULT, SSRFError, resolve_public

logger = get_logger(__name__)

REDIRECT_STATUSES = frozenset({301, 302, 303, 307, 308})


@dataclass
class FetchResult:
    status: int
    headers: dict[str, str]
    body: bytes
    final_url: str
    chain: list[str]


class SafeFetchError(RuntimeError):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


async def fetch_bytes(
    url: str,
    settings: Settings,
    *,
    max_bytes: int = 5_000_000,
    allow_loopback: bool = False,
    allow_explicit_port: bool = False,
    max_redirects: int = REDIRECT_LIMIT_DEFAULT,
    client: httpx.AsyncClient | None = None,
) -> FetchResult:
    chain: list[str] = []
    current = url
    own_client = client is None
    client = client or httpx.AsyncClient(
        timeout=httpx.Timeout(settings.http_timeout_seconds, connect=settings.http_connect_timeout_seconds),
        follow_redirects=False,
        verify=settings.http_verify_tls,
        trust_env=False,
        headers={"User-Agent": settings.http_user_agent},
    )
    try:
        for hop in range(max_redirects + 1):
            try:
                target = resolve_public(current, allow_loopback=allow_loopback, allow_explicit_port=allow_explicit_port)
            except SSRFError as exc:
                raise SafeFetchError(exc.code, exc.message) from exc
            chain.append(current)
            request = client.build_request(
                "GET",
                target.pinned_url(),
                headers={
                    "Host": target.host_header,
                    "Accept": "*/*",
                    "User-Agent": settings.http_user_agent,
                },
                extensions=target.tls_extensions(),
            )
            try:
                response = await client.send(request, stream=True)
            except httpx.HTTPError as exc:
                raise SafeFetchError("FETCH_FAILED", f"{type(exc).__name__}: {exc}") from exc
            try:
                location = response.headers.get("location", "")
                if response.status_code in REDIRECT_STATUSES and location:
                    if hop == max_redirects:
                        raise SafeFetchError("TOO_MANY_REDIRECTS", f"melebihi {max_redirects} redirect")
                    current = urljoin(current, location)
                    continue
                chunks: list[bytes] = []
                size = 0
                async for chunk in response.aiter_bytes():
                    size += len(chunk)
                    if size > max_bytes:
                        chunks.append(chunk[: max(0, max_bytes - (size - len(chunk)))])
                        break
                    chunks.append(chunk)
                return FetchResult(
                    status=response.status_code,
                    headers={k.lower(): v for k, v in response.headers.items()},
                    body=b"".join(chunks),
                    final_url=current,
                    chain=chain,
                )
            finally:
                await response.aclose()
        raise SafeFetchError("TOO_MANY_REDIRECTS", "rantai redirect tidak selesai")
    finally:
        if own_client:
            await client.aclose()
