"""Strict, defensive URL validation.

This is *local defensive* policy. The official page states the entry must be a
single link or domain, http/https, without port, without username/password, not
an IP address or localhost, at most 300 characters. Everything beyond that
(hostname label syntax, reserved TLDs, backslashes, control characters) is a
local safety choice recorded in :data:`app.constants.ASSUMPTIONS`.
"""

from __future__ import annotations

import ipaddress
import re
from typing import Final

from ..constants import MAX_HOST_LENGTH, MAX_LABEL_LENGTH, MAX_URL_LENGTH, MIN_HOST_LABELS
from ..models import CanonicalURL, ValidationResult
from .normalizer import URLNormalizationError, canonicalize, has_whitespace, ip_literal

_LABEL_RE: Final = re.compile(r"^[a-z0-9](?:[a-z0-9-]*[a-z0-9])?$")
_TLD_RE: Final = re.compile(r"^(?:[a-z]{2,}|xn--[a-z0-9-]{2,})$")

#: Not delegated for public DNS use; never valid competition entries.
RESERVED_TLDS: Final = frozenset(
    {"localhost", "local", "internal", "intranet", "lan", "home", "corp", "test", "invalid", "example", "onion"}
)

#: Hostname used by cloud metadata services — always refused.
METADATA_HOSTNAMES: Final = frozenset(
    {
        "metadata.google.internal",
        "metadata",
        "instance-data",
        "metadata.azure.internal",
    }
)


class ErrorCode:
    EMPTY = "EMPTY"
    TOO_LONG = "TOO_LONG"
    BAD_SCHEME = "BAD_SCHEME"
    CREDENTIALS = "CREDENTIALS"
    PORT = "PORT"
    IP_HOST = "IP_HOST"
    LOCALHOST = "LOCALHOST"
    RESERVED_HOST = "RESERVED_HOST"
    BAD_HOST_LABEL = "BAD_HOST_LABEL"
    NO_TLD = "NO_TLD"
    HOST_TOO_LONG = "HOST_TOO_LONG"
    WHITESPACE = "WHITESPACE"
    CONTROL_CHAR = "CONTROL_CHAR"
    BACKSLASH = "BACKSLASH"
    IDN_INVALID = "IDN_INVALID"
    MALFORMED = "MALFORMED"
    NO_HOST = "NO_HOST"


def _host_problem(host: str) -> tuple[str, str] | None:
    """Return ``(code, message)`` when the host is not an acceptable public name."""
    if not host:
        return ErrorCode.NO_HOST, "tidak ada domain"

    literal = ip_literal(host)
    if literal is not None:
        return ErrorCode.IP_HOST, "alamat IP tidak boleh"

    if host in METADATA_HOSTNAMES or host.startswith("metadata."):
        return ErrorCode.RESERVED_HOST, "host metadata cloud tidak boleh"

    if host == "localhost" or host.endswith(".localhost"):
        return ErrorCode.LOCALHOST, "localhost tidak boleh"

    labels = host.split(".")
    if any(label == "" for label in labels):
        return ErrorCode.BAD_HOST_LABEL, "label domain kosong (titik ganda atau di ujung)"
    if len(labels) < MIN_HOST_LABELS:
        return ErrorCode.NO_TLD, "domain harus memiliki TLD"
    if len(host) > MAX_HOST_LENGTH:
        return ErrorCode.HOST_TOO_LONG, f"domain melebihi {MAX_HOST_LENGTH} karakter"
    for label in labels:
        if len(label) > MAX_LABEL_LENGTH:
            return ErrorCode.BAD_HOST_LABEL, f"label domain melebihi {MAX_LABEL_LENGTH} karakter"
        if not _LABEL_RE.match(label):
            return ErrorCode.BAD_HOST_LABEL, f"label domain '{label}' tidak valid"

    tld = labels[-1]
    if not _TLD_RE.match(tld):
        return ErrorCode.NO_TLD, f"TLD '{tld}' tidak valid"
    if tld in RESERVED_TLDS:
        return ErrorCode.RESERVED_HOST, f"TLD '.{tld}' bukan domain publik"

    try:
        ipaddress.ip_address(host)
        return ErrorCode.IP_HOST, "alamat IP tidak boleh"
    except ValueError:
        pass

    return None


def validate_url(raw: str, *, max_length: int = MAX_URL_LENGTH) -> ValidationResult:
    """Canonicalise and validate one raw entry.

    The length limit is measured on the text as typed (what an operator would
    paste into the official form), and re-checked on the recorded form because
    both must satisfy the 300-character rule.
    """
    text = (raw or "").strip()
    if not text:
        return ValidationResult(ok=False, code=ErrorCode.EMPTY, message="baris kosong")
    if len(text) > max_length:
        return ValidationResult(
            ok=False, code=ErrorCode.TOO_LONG, message=f"melebihi {max_length} karakter ({len(text)})"
        )

    try:
        canonical: CanonicalURL = canonicalize(text)
    except URLNormalizationError as exc:
        return ValidationResult(ok=False, code=exc.code, message=exc.message)

    if len(canonical.normalized) > max_length:
        return ValidationResult(
            ok=False,
            code=ErrorCode.TOO_LONG,
            message=f"bentuk tercatat melebihi {max_length} karakter",
        )

    host_problem = _host_problem(canonical.host)
    if host_problem:
        code, message = host_problem
        return ValidationResult(ok=False, canonical=canonical, code=code, message=message)

    if has_whitespace(canonical.normalized):
        return ValidationResult(ok=False, canonical=canonical, code=ErrorCode.WHITESPACE, message="mengandung whitespace")

    return ValidationResult(ok=True, canonical=canonical)


def is_valid_url(raw: str) -> bool:
    return validate_url(raw).ok


def validate_recorded_form(normalized: str) -> ValidationResult:
    """Validate an already-recorded form and confirm it is a fixed point."""
    result = validate_url(normalized)
    if not result.ok or result.canonical is None:
        return result
    if result.canonical.normalized != normalized:
        return ValidationResult(
            ok=False,
            canonical=result.canonical,
            code=ErrorCode.MALFORMED,
            message=f"bentuk tercatat tidak stabil: {result.canonical.normalized}",
        )
    return result


def submit_value(normalized: str, original_url: str, style: str = "canonical") -> str:
    """Return the literal string an operator should paste into the form.

    ``canonical`` matches the recorded form used by the official dedupe
    examples; ``original`` keeps the scheme. The official page does not state
    which one the form accepts, so this is configurable and must be confirmed
    in the official preview before submitting.
    """
    if style == "original":
        candidate = (original_url or "").strip()
        if candidate:
            return candidate
    return normalized
