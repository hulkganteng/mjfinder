"""Tests for strict validation policy.

Normalisation only produces the recorded form; rejecting an IP *address* is a
validation decision, so the two responsibilities are tested separately.
"""

from __future__ import annotations

import pytest

from app.engine.normalizer import canonicalize, normalize
from app.engine.validator import ErrorCode, is_valid_url, submit_value, validate_recorded_form, validate_url


def test_ipv4_is_normalisable_but_not_valid() -> None:
    assert normalize("https://127.0.0.1/") == "127.0.0.1"
    result = validate_url("https://127.0.0.1/")
    assert result.ok is False
    assert result.code == ErrorCode.IP_HOST


@pytest.mark.parametrize(
    ("raw", "code"),
    [
        # --- planing.md §7.1 rejection table --------------------------------
        ("https://example.com:443/", ErrorCode.PORT),
        ("example.com:8080", ErrorCode.PORT),
        ("https://user:pass@example.com/", ErrorCode.CREDENTIALS),
        ("https://user@example.com/", ErrorCode.CREDENTIALS),
        ("https://127.0.0.1/", ErrorCode.IP_HOST),
        ("https://[::1]/", ErrorCode.IP_HOST),
        ("https://169.254.169.254/latest/meta-data/", ErrorCode.IP_HOST),
        ("localhost", ErrorCode.LOCALHOST),
        ("https://app.localhost/x", ErrorCode.LOCALHOST),
        ("-example.com", ErrorCode.BAD_HOST_LABEL),
        ("a..com", ErrorCode.BAD_HOST_LABEL),
        ("example-.com", ErrorCode.BAD_HOST_LABEL),
        ("example.com/a b", ErrorCode.WHITESPACE),
        # --- defensive local policy -----------------------------------------
        ("ftp://example.com/", ErrorCode.BAD_SCHEME),
        ("javascript:alert(1)", ErrorCode.BAD_SCHEME),
        ("mailto:someone@example.com", ErrorCode.BAD_SCHEME),
        ("example", ErrorCode.NO_TLD),
        ("example.123", ErrorCode.NO_TLD),
        ("metadata.google.internal", ErrorCode.RESERVED_HOST),
        ("printer.local", ErrorCode.RESERVED_HOST),
        ("site.onion", ErrorCode.RESERVED_HOST),
        ("foo.test", ErrorCode.RESERVED_HOST),
        ("", ErrorCode.EMPTY),
        ("   ", ErrorCode.EMPTY),
        ("http://", ErrorCode.NO_HOST),
        ("example\\com", ErrorCode.BACKSLASH),
        ("example.com/a\\b", ErrorCode.BACKSLASH),
        ("example.com/a\x01b", ErrorCode.CONTROL_CHAR),
    ],
)
def test_rejections(raw: str, code: str) -> None:
    result = validate_url(raw)
    assert result.ok is False, f"expected rejection for {raw!r}"
    assert result.code == code, f"{raw!r}: expected {code}, got {result.code} ({result.message})"


@pytest.mark.parametrize(
    "raw",
    [
        "example.com",
        "https://example.com",
        "https://www.Example.com/",
        "example.com/Produk",
        "blog.example.com",
        "example.com/a@b",
        "https://example.com?x=a:b",
        "tokobudi.id/produk",
        "sub.domain.example.co.id/path",
        "example.com/a//b",
        "example.com/100%25",
        "xn--toko-epa.com",
    ],
)
def test_accepts_valid_entries(raw: str) -> None:
    result = validate_url(raw)
    assert result.ok is True, f"{raw!r} rejected: {result.code} {result.message}"
    assert result.canonical is not None
    assert is_valid_url(raw) is True


def test_length_limit_is_measured_on_the_typed_text() -> None:
    base = "example.com/"
    ok_300 = base + "a" * (300 - len(base))
    too_long = base + "a" * (301 - len(base))
    assert len(ok_300) == 300
    assert len(too_long) == 301
    assert validate_url(ok_300).ok is True
    assert validate_url(too_long).code == ErrorCode.TOO_LONG


def test_recorded_form_must_be_a_fixed_point() -> None:
    assert validate_recorded_form("example.com/Produk").ok is True
    # A recorded form carrying a query would not be stable -> rejected.
    assert validate_recorded_form("example.com/Produk?x=1").ok is False


def test_submit_value_styles() -> None:
    assert submit_value("tokobudi.id/produk", "https://tokobudi.id/produk", "canonical") == "tokobudi.id/produk"
    assert submit_value("tokobudi.id/produk", "https://tokobudi.id/produk", "original") == "https://tokobudi.id/produk"
    # Falls back to the canonical form when the original is empty.
    assert submit_value("tokobudi.id", "", "original") == "tokobudi.id"


def test_unicode_host_is_punycoded_then_valid() -> None:
    result = validate_url("https://tokoü.com/x")
    assert result.ok is True
    assert result.canonical is not None
    assert result.canonical.host.startswith("xn--")
    assert canonicalize("https://tokoü.com/x").normalized.startswith("xn--")
