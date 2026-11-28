"""Isolated browser verification (Stage 2).

Isolation model
---------------
* Ephemeral browser context: no persistent profile, no cookies retained.
* **DNS pinning at the browser layer**: Chromium is started with
  ``--host-resolver-rules="MAP <host> <validated-ip>, MAP * ~NOTFOUND"`` so the
  target name resolves only to the IP that passed :mod:`app.security.ssrf`, and
  every other hostname fails to resolve inside the browser.
* Request interception aborts any subresource whose host is not the target host
  (this is why a screenshot may look incomplete — that is a deliberate,
  recorded trade-off, not an error).
* Downloads disabled, permissions never granted, service workers blocked,
  HTTPS errors never ignored, no host mounts, no credentials passed in.
* Interactive elements are never used: navigation + read-only capture only.

If Playwright or its browser binaries are missing, the call raises
:class:`BrowserUnavailable` with an actionable message and the caller records a
SKIPPED observation instead of inventing evidence.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from typing import Any

from ..config import Settings
from ..logging_setup import get_logger, sanitize_excerpt
from ..security.ssrf import SSRFError, resolve_public

logger = get_logger(__name__)

MAX_VISIBLE_TEXT = 40_000
MAX_SCREENSHOT_BYTES = 4_000_000


class BrowserUnavailable(RuntimeError):
    """Playwright or its browser binaries are not installed/usable."""


@dataclass
class BrowserCapture:
    status: int | None
    final_url: str
    title: str
    visible_text: str
    screenshot_png: bytes = b""
    notes: list[str] = field(default_factory=list)


async def capture_page(url: str, settings: Settings, *, allow_loopback: bool = False) -> BrowserCapture:
    try:
        from playwright.async_api import Error as PlaywrightError
        from playwright.async_api import async_playwright
    except ImportError as exc:  # pragma: no cover - environment dependent
        raise BrowserUnavailable(
            "Playwright tidak terpasang. Jalankan: pip install playwright && playwright install chromium"
        ) from exc

    try:
        target = resolve_public(url, allow_loopback=allow_loopback)
    except SSRFError as exc:
        raise BrowserUnavailable(f"target ditolak kebijakan jaringan: {exc.code}") from exc

    notes: list[str] = []
    resolver_rules = f"MAP {target.host} {target.pinned_ip}, MAP * ~NOTFOUND"
    args = [
        f"--host-resolver-rules={resolver_rules}",
        "--disable-gpu",
        "--disable-dev-shm-usage",
        "--no-first-run",
        "--no-default-browser-check",
        "--disable-extensions",
        "--disable-background-networking",
        "--disable-sync",
        "--metrics-recording-only",
        "--mute-audio",
    ]

    async def _run() -> BrowserCapture:
        async with async_playwright() as playwright:
            try:
                browser = await playwright.chromium.launch(headless=True, args=args)
            except PlaywrightError as exc:  # pragma: no cover - environment dependent
                raise BrowserUnavailable(
                    "Chromium Playwright tidak dapat dijalankan. Jalankan: playwright install chromium"
                ) from exc

            context = await browser.new_context(
                accept_downloads=False,
                ignore_https_errors=False,
                service_workers="block",
                locale="id-ID",
                timezone_id="Asia/Jakarta",
                viewport={
                    "width": settings.browser_viewport_width,
                    "height": settings.browser_viewport_height,
                },
                extra_http_headers={"User-Agent": settings.http_user_agent},
            )

            blocked = {"count": 0}

            async def _route(route: Any) -> None:
                request = route.request
                try:
                    host = (request.url.split("://", 1)[-1].split("/", 1)[0] or "").lower()
                    host = host.split("@")[-1].split(":")[0]
                except Exception:
                    host = ""
                scheme = request.url.split("://", 1)[0].lower()
                if scheme in {"data", "blob", "about"}:
                    await route.continue_()
                    return
                if host and host != target.host:
                    blocked["count"] += 1
                    await route.abort()
                    return
                await route.continue_()

            await context.route("**/*", _route)

            page = await context.new_page()
            status: int | None = None
            final_url = target.original_url
            title = ""
            text = ""
            png = b""

            try:
                response = await page.goto(
                    target.original_url,
                    wait_until="domcontentloaded",
                    timeout=settings.browser_timeout_seconds * 1000,
                )
                if response is not None:
                    status = response.status
                await page.wait_for_timeout(1200)
                final_url = page.url
                title = (await page.title())[:300]
                body_text = await page.evaluate("() => document.body ? document.body.innerText : ''")
                text = sanitize_excerpt(" ".join(str(body_text).split()), MAX_VISIBLE_TEXT)
                png = await page.screenshot(full_page=False, type="png")
                if len(png) > MAX_SCREENSHOT_BYTES:
                    notes.append("screenshot-size-cap")
                    png = b""
            finally:
                await context.close()
                await browser.close()

            if blocked["count"]:
                notes.append(f"subresource-blocked:{blocked['count']}")
            notes.append("browser-isolated:ephemeral-context")
            notes.append("dns-pinned-by-host-resolver-rules")

            return BrowserCapture(
                status=status,
                final_url=final_url,
                title=title,
                visible_text=text,
                screenshot_png=png,
                notes=notes,
            )

    try:
        return await asyncio.wait_for(_run(), timeout=settings.browser_timeout_seconds + 20)
    except asyncio.TimeoutError as exc:
        raise BrowserUnavailable("browser timeout") from exc
