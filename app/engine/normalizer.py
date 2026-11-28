"""URL canonicalisation, following the official competition recording rules.

Official rules (see :data:`app.constants.POLICY_SOURCE`):

* drop ``http``/``https``, ``www.``, uppercase in the domain name, the query
  after ``?``, the fragment after ``#`` and trailing slashes;
* the path is significant and case-sensitive;
* subdomains are distinct entries.

Design notes
------------
The legacy ``normalisasi-duplikat.py`` used ``str.split`` in an order that
corrupted paths containing ``@`` (``example.com/a@b`` became ``b``) and treated
a colon inside a query as a port.  This module parses authority and path
separately, checks credentials/port **only** in the authority, and never
rewrites the path beyond trailing-slash removal and IDNA on the host.

Nothing here decodes percent-escapes, collapses slashes, or merges related
domains: those choices are not part of the official rules.
"""

from __future__ import annotations

import ipaddress
import re
from typing import Final

from ..models import CanonicalURL

_SCHEME_RE: Final = re.compile(r"^[A-Za-z][A-Za-z0-9+.\-]*$")
_SCHEMELESS_PREFIX_RE: Final = re.compile(r"^([A-Za-z][A-Za-z0-9+.\-]*):")
_ALLOWED_SCHEMES: Final = frozenset({"http", "https"})


class URLNormalizationError(ValueError):
    """Raised when a raw string cannot be turned into a recordable form."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


def has_control_characters(text: str) -> bool:
    return any(not ch.isprintable() for ch in text)


def has_whitespace(text: str) -> bool:
    return any(ch.isspace() for ch in text)


def _split_scheme(raw: str) -> tuple[str, str]:
    """Return ``(scheme, rest)``; scheme is ``""`` when the input has none."""
    if "://" in raw:
        prefix, rest = raw.split("://", 1)
        if not _SCHEME_RE.match(prefix):
            # e.g. "example.com/a://b" — the "://" is inside the path.
            return "", raw
        return prefix.lower(), rest
    # Scheme-like prefix without "://" (mailto:, javascript:, data:, tel:).
    # Real schemes never contain a dot, so "example.com:8080" stays a port.
    prefix_match = _SCHEMELESS_PREFIX_RE.match(raw)
    if prefix_match and "." not in prefix_match.group(1):
        raise URLNormalizationError("BAD_SCHEME", f"skema '{prefix_match.group(1).lower()}' bukan http/https")
    return "", raw


def _split_authority(rest: str) -> tuple[str, str]:
    """Split an authority from the remainder at the first ``/``, ``?`` or ``#``."""
    cut = len(rest)
    for marker in ("/", "?", "#"):
        index = rest.find(marker)
        if index != -1 and index < cut:
            cut = index
    return rest[:cut], rest[cut:]


def _idna_encode(host: str) -> str:
    try:
        return host.encode("idna").decode("ascii")
    except (UnicodeError, UnicodeDecodeError) as exc:  # pragma: no cover - rare
        raise URLNormalizationError("IDN_INVALID", "nama domain internasional tidak valid") from exc


def canonicalize(raw: str) -> CanonicalURL:
    """Turn one raw URL/domain into the official recorded form.

    Raises :class:`URLNormalizationError` with a machine-readable ``code``.
    """
    original = (raw or "").strip()
    if not original:
        raise URLNormalizationError("EMPTY", "baris kosong")

    if has_whitespace(original):
        raise URLNormalizationError("WHITESPACE", "mengandung spasi atau whitespace yang tidak di-encode")
    if has_control_characters(original):
        raise URLNormalizationError("CONTROL_CHAR", "mengandung karakter kontrol")

    scheme, rest = _split_scheme(original)
    if scheme and scheme not in _ALLOWED_SCHEMES:
        raise URLNormalizationError("BAD_SCHEME", f"skema '{scheme}' bukan http/https")
    if rest.startswith("//"):  # protocol-relative input such as //example.com/x
        rest = rest[2:]

    authority, remainder = _split_authority(rest)
    if not authority:
        raise URLNormalizationError("NO_HOST", "tidak ada domain")

    if "@" in authority:
        raise URLNormalizationError("CREDENTIALS", "mengandung nama pengguna atau kata sandi")

    if authority.startswith("["):
        end = authority.find("]")
        if end == -1:
            raise URLNormalizationError("MALFORMED", "literal IPv6 tidak tertutup")
        raise URLNormalizationError("IP_HOST", "alamat IP tidak boleh")

    if ":" in authority:
        raise URLNormalizationError("PORT", "mengandung port eksplisit")

    if "\\" in authority:
        raise URLNormalizationError("BACKSLASH", "mengandung backslash")

    notes: list[str] = []
    host = authority.lower()

    if host.endswith("."):
        host = host[:-1]
        notes.append("trailing-dot-hostname-stripped")

    had_www = False
    if host.startswith("www.") and len(host) > 4:
        host = host[4:]
        had_www = True

    idna_applied = False
    if any(ord(ch) > 127 for ch in host):
        host = _idna_encode(host)
        idna_applied = True
        notes.append("idna-punycode-encoded")

    if not host:
        raise URLNormalizationError("NO_HOST", "tidak ada domain")
    if "." in host and host.endswith("."):
        raise URLNormalizationError("BAD_HOST_LABEL", "domain berakhir dengan titik")

    had_query = "?" in remainder
    had_fragment = "#" in remainder
    path_part = remainder.split("?", 1)[0].split("#", 1)[0]

    if "\\" in path_part:
        raise URLNormalizationError("BACKSLASH", "mengandung backslash pada path")

    had_trailing_slash = path_part.endswith("/")
    if had_trailing_slash:
        stripped = path_part.rstrip("/")
        if path_part.count("/") > 1 and len(stripped) != len(path_part) - 1:
            notes.append("multiple-trailing-slashes-collapsed")
        path_part = stripped

    path = path_part

    return CanonicalURL(
        original=original,
        normalized=host + path,
        host=host,
        path=path,
        scheme=scheme,
        had_www=had_www,
        had_query=had_query,
        had_fragment=had_fragment,
        had_trailing_slash=had_trailing_slash,
        idna_applied=idna_applied,
        notes=tuple(notes),
    )


def normalize(raw: str) -> str:
    """Return the recorded form, raising :class:`URLNormalizationError`."""
    return canonicalize(raw).normalized


def safe_normalize(raw: str) -> str | None:
    """Return the recorded form or ``None`` when the input is unusable."""
    try:
        return canonicalize(raw).normalized
    except URLNormalizationError:
        return None


def same_entry(a: str, b: str) -> bool:
    """True when two raw inputs are the *same official entry*."""
    left, right = safe_normalize(a), safe_normalize(b)
    return left is not None and left == right


def ip_literal(host: str) -> str | None:
    """Return the normalised IP address if ``host`` is an IP literal."""
    try:
        return str(ipaddress.ip_address(host))
    except ValueError:
        return None


def original_request_url(canonical: CanonicalURL) -> str:
    """Build a fetchable absolute URL from the original intent.

    Verification must fetch the *original* URL, not the recorded key.
    """
    scheme = canonical.scheme or "http"
    return f"{scheme}://{canonical.host}{canonical.path}"
