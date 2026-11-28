"""URL extraction from untrusted text, HTML, CSV and JSON sources.

The extractor never fetches anything and never follows links. Its job is to
turn a blob or a record into candidate strings, drop obvious noise (search
engine redirect wrappers, tracking pixels, static assets, platform pages) and
keep the provenance that came with the record.

Anything not extracted here is reported in ``ExtractionReport.skipped`` with a
reason, so import previews can be honest about what was discarded.
"""

from __future__ import annotations

import json
import re
from typing import Any, Iterable, Iterator, Sequence
from urllib.parse import parse_qs, unquote, urlsplit

from ..models import DiscoveredURL, ExtractionReport

#: A conservative URL matcher: scheme-optional host + optional path.
_URL_RE = re.compile(
    r"""
    (?:
        https?://                                    # explicit scheme
        |
        (?<![A-Za-z0-9@._\-/])                       # or a bare domain
        (?=[A-Za-z0-9])                              # must start with alnum
    )
    (?:
        (?:[A-Za-z0-9](?:[A-Za-z0-9\-]{0,61}[A-Za-z0-9])?\.)+
        [A-Za-z]{2,63}
      | \[[0-9A-Fa-f:]+\]
    )
    (?::[0-9]{1,5})?                                 # optional port
    (?:/[^\s<>"'`{}|\\^\[\]]*)?                      # optional path
    (?:\?[^\s<>"'`{}\\]*)?                           # optional query
    """,
    re.VERBOSE,
)

_TRAILING_JUNK = ".,;:!?)]}'\"»”’"
_MAX_URL_LENGTH = 2048

#: Search-engine / ad-network redirect wrappers: unwrap to the real target.
_WRAPPER_HOSTS = {
    "www.google.com",
    "google.com",
    "www.google.co.id",
    "google.co.id",
    "l.google.com",
    "www.bing.com",
    "bing.com",
    "duckduckgo.com",
    "html.duckduckgo.com",
    "search.yahoo.com",
    "yandex.com",
    "www.ecosia.org",
    "www.baidu.com",
    "www.facebook.com",
    "l.facebook.com",
    "lm.facebook.com",
}
_WRAPPER_QUERY_KEYS = ("q", "u", "url", "uddg", "target", "dest", "redirect", "r")

#: Hosts that are never a submission candidate (search pages, social, apps).
_PLATFORM_HOSTS = {
    "google.com",
    "www.google.com",
    "google.co.id",
    "www.google.co.id",
    "maps.google.com",
    "bing.com",
    "www.bing.com",
    "duckduckgo.com",
    "yahoo.com",
    "search.yahoo.com",
    "youtube.com",
    "www.youtube.com",
    "m.youtube.com",
    "facebook.com",
    "www.facebook.com",
    "m.facebook.com",
    "instagram.com",
    "www.instagram.com",
    "twitter.com",
    "www.twitter.com",
    "x.com",
    "www.x.com",
    "tiktok.com",
    "www.tiktok.com",
    "linkedin.com",
    "www.linkedin.com",
    "reddit.com",
    "www.reddit.com",
    "wikipedia.org",
    "www.wikipedia.org",
    "id.wikipedia.org",
    "play.google.com",
    "apps.apple.com",
    "github.com",
    "www.github.com",
    "raw.githubusercontent.com",
    "gist.githubusercontent.com",
    "pinterest.com",
    "www.pinterest.com",
    "telegram.me",
    "t.me",
    "wa.me",
    "api.whatsapp.com",
    "whatsapp.com",
    "www.whatsapp.com",
    "doubleclick.net",
    "googleadservices.com",
    "googlesyndication.com",
    "google-analytics.com",
    "gstatic.com",
    "googleusercontent.com",
}

#: File extensions that are assets, never entries.
_SKIP_EXTENSIONS = {
    ".png", ".jpg", ".jpeg", ".gif", ".webp", ".svg", ".ico", ".bmp", ".tif", ".tiff", ".avif",
    ".css", ".js", ".mjs", ".map", ".json", ".xml", ".txt", ".pdf", ".doc", ".docx", ".xls", ".xlsx",
    ".zip", ".rar", ".7z", ".tar", ".gz", ".bz2", ".xz", ".apk", ".exe", ".msi", ".dmg", ".iso",
    ".mp3", ".mp4", ".avi", ".mkv", ".mov", ".wav", ".ogg", ".webm", ".woff", ".woff2", ".ttf", ".eot",
    ".php", ".asp", ".aspx", ".cgi", ".htm", ".html",
}

_SKIP_SCHEMES = {"mailto", "tel", "javascript", "data", "sms", "whatsapp", "ftp", "file", "blob", "about", "chrome"}


def _strip_wrapper(url: str) -> str | None:
    """Unwrap a known search/ad redirect. Returns ``None`` to drop the URL."""
    try:
        parts = urlsplit(url if "://" in url else f"http://{url}")
    except ValueError:
        return None
    host = parts.netloc.lower().split("@")[-1]
    if host not in _WRAPPER_HOSTS:
        return url
    query = parse_qs(parts.query)
    for key in _WRAPPER_QUERY_KEYS:
        values = query.get(key)
        if values:
            candidate = unquote(values[0]).strip()
            if candidate and "://" in candidate:
                return candidate
    # A wrapper URL without a target is pure noise.
    return None


def clean_token(token: str) -> str:
    """Trim wrapping punctuation that the regex happily swallows."""
    value = token.strip()
    while value and value[-1] in _TRAILING_JUNK:
        # Keep a trailing slash, drop sentence punctuation.
        value = value[:-1]
    return value


def looks_like_url(token: str) -> bool:
    return bool(_URL_RE.fullmatch(token.strip()))


def classify_token(token: str) -> tuple[str, str]:
    """Return ``(verdict, reason)`` where verdict is ``keep`` or ``skip``."""
    lowered = token.lower()
    if len(token) > _MAX_URL_LENGTH:
        return "skip", "too-long-token"
    scheme = ""
    if "://" in lowered:
        scheme = lowered.split("://", 1)[0]
    if scheme in _SKIP_SCHEMES or lowered.startswith(tuple(f"{s}:" for s in _SKIP_SCHEMES)):
        return "skip", f"unsupported-scheme:{scheme or 'pseudo'}"

    host = ""
    path = ""
    try:
        parts = urlsplit(token if "://" in token else f"http://{token}")
        host = (parts.hostname or "").lower()
        path = parts.path or ""
    except ValueError:
        return "skip", "malformed"

    if not host:
        return "skip", "no-host"
    if host in _PLATFORM_HOSTS:
        return "skip", f"platform-host:{host}"

    lowered_path = path.lower()
    for ext in _SKIP_EXTENSIONS:
        if lowered_path.endswith(ext):
            return "skip", f"asset:{ext}"
    return "keep", ""


def iter_url_tokens(text: str) -> Iterator[str]:
    for match in _URL_RE.finditer(text or ""):
        token = clean_token(match.group(0))
        if token:
            yield token


def extract_from_text(
    text: str,
    *,
    source_name: str,
    source_ref: str = "",
    method: str = "text",
    topic: str = "",
    max_items: int | None = None,
) -> ExtractionReport:
    """Extract candidate URLs from free text (search results, advisories, notes)."""
    report = ExtractionReport()
    seen: set[str] = set()
    for token in iter_url_tokens(text):
        if max_items is not None and len(report.urls) >= max_items:
            break
        unwrapped = _strip_wrapper(token)
        if unwrapped is None:
            report.skipped.append((token, "search-wrapper-without-target"))
            continue
        candidate = clean_token(unwrapped)
        verdict, reason = classify_token(candidate)
        if verdict == "skip":
            report.skipped.append((token, reason))
            continue
        if candidate in seen:
            continue
        seen.add(candidate)
        report.urls.append(
            DiscoveredURL(
                original_url=candidate,
                source_name=source_name,
                source_ref=source_ref,
                method=method,
                topic=topic,
                raw_text=token,
            )
        )
    return report


def extract_from_html(
    html: str,
    *,
    source_name: str,
    source_ref: str = "",
    topic: str = "",
    max_items: int | None = None,
    include_text: bool = True,
) -> ExtractionReport:
    """Extract anchors plus (optionally) bare URLs from a user-supplied document.

    This parses the document locally; it never fetches anything referenced.
    """
    report = ExtractionReport()
    seen: set[str] = set()

    try:
        from bs4 import BeautifulSoup

        soup = BeautifulSoup(html, "html.parser")
    except Exception:  # pragma: no cover - bs4 is a hard dependency, but be safe
        return extract_from_text(
            html, source_name=source_name, source_ref=source_ref, method="html", topic=topic
        )

    for tag in soup.find_all(["a", "link", "form"]):
        raw_href = tag.get("href") or tag.get("action") or ""
        if not raw_href:
            continue
        unwrapped = _strip_wrapper(raw_href.strip())
        if unwrapped is None:
            continue
        candidate = clean_token(unwrapped)
        verdict, reason = classify_token(candidate)
        if verdict == "skip":
            report.skipped.append((raw_href, reason))
            continue
        if candidate in seen:
            continue
        seen.add(candidate)
        report.urls.append(
            DiscoveredURL(
                original_url=candidate,
                source_name=source_name,
                source_ref=source_ref,
                method="html-anchor",
                topic=topic,
                raw_text=raw_href[:500],
            )
        )
        if max_items is not None and len(report.urls) >= max_items:
            return report

    if include_text:
        text_report = extract_from_text(
            soup.get_text(" ", strip=True),
            source_name=source_name,
            source_ref=source_ref,
            method="html-text",
            topic=topic,
            max_items=max_items,
        )
        for item in text_report.urls:
            if item.original_url in seen:
                continue
            seen.add(item.original_url)
            report.urls.append(item)
        report.skipped.extend(text_report.skipped)

    return report


def _walk_json(node: Any, *, depth: int = 0) -> Iterator[str]:
    if depth > 12:
        return
    if isinstance(node, str):
        yield node
    elif isinstance(node, dict):
        for value in node.values():
            yield from _walk_json(value, depth=depth + 1)
    elif isinstance(node, (list, tuple)):
        for value in node:
            yield from _walk_json(value, depth=depth + 1)


def extract_from_json(
    payload: Any,
    *,
    source_name: str,
    source_ref: str = "",
    topic: str = "",
    max_items: int | None = None,
) -> ExtractionReport:
    """Extract URL-looking strings from an arbitrary JSON document."""
    report = ExtractionReport()
    seen: set[str] = set()
    blob = payload if isinstance(payload, (dict, list)) else json.loads(payload)
    for value in _walk_json(blob):
        for token in iter_url_tokens(value):
            if max_items is not None and len(report.urls) >= max_items:
                return report
            unwrapped = _strip_wrapper(token)
            if unwrapped is None:
                continue
            candidate = clean_token(unwrapped)
            verdict, _reason = classify_token(candidate)
            if verdict == "skip" or candidate in seen:
                continue
            seen.add(candidate)
            report.urls.append(
                DiscoveredURL(
                    original_url=candidate,
                    source_name=source_name,
                    source_ref=source_ref,
                    method="json",
                    topic=topic,
                    raw_text=value[:300],
                )
            )
    return report


def extract_from_records(
    records: Iterable[dict[str, Any]],
    *,
    fields: Sequence[str] | None = None,
    source_name: str,
    source_ref: str = "",
    topic: str = "",
) -> ExtractionReport:
    """Extract from structured records (CSV rows or JSON objects)."""
    report = ExtractionReport()
    seen: set[str] = set()
    for index, record in enumerate(records):
        keys = list(fields) if fields else list(record.keys())
        for key in keys:
            value = record.get(key)
            if not isinstance(value, str):
                continue
            for token in iter_url_tokens(value):
                unwrapped = _strip_wrapper(token)
                if unwrapped is None:
                    continue
                candidate = clean_token(unwrapped)
                verdict, reason = classify_token(candidate)
                if verdict == "skip":
                    report.skipped.append((token, reason))
                    continue
                if candidate in seen:
                    continue
                seen.add(candidate)
                report.urls.append(
                    DiscoveredURL(
                        original_url=candidate,
                        source_name=source_name,
                        source_ref=source_ref or f"record-{index + 1}",
                        method="record",
                        topic=topic,
                        raw_text=str(value)[:300],
                    )
                )
    return report


def extract_any(payload: str, *, source_name: str, source_ref: str = "", topic: str = "") -> ExtractionReport:
    """Best-effort extraction: try JSON, then HTML, then plain text."""
    text = payload.lstrip()
    if text[:1] in "{[":
        try:
            return extract_from_json(json.loads(text), source_name=source_name, source_ref=source_ref, topic=topic)
        except json.JSONDecodeError:
            pass
    if "<a " in text.lower() or "<html" in text.lower():
        return extract_from_html(payload, source_name=source_name, source_ref=source_ref, topic=topic)
    return extract_from_text(payload, source_name=source_name, source_ref=source_ref, topic=topic)
