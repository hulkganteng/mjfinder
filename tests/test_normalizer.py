"""Regression tests for the canonicalisation rules.

The official worked examples are reproduced verbatim, plus the edge cases that
the legacy ``normalisasi-duplikat.py`` got wrong.
"""

from __future__ import annotations

import pytest

from app.engine.normalizer import (
    URLNormalizationError,
    canonicalize,
    normalize,
    safe_normalize,
    same_entry,
)


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        # --- worked examples from the official rules page -------------------
        ("https://www.TokoBudi.id/", "tokobudi.id"),
        ("tokobudi.id", "tokobudi.id"),
        ("http://TOKOBUDI.id/?utm=ig#promo", "tokobudi.id"),
        ("tokobudi.id/produk", "tokobudi.id/produk"),
        ("blog.tokobudi.id", "blog.tokobudi.id"),
        # --- planing.md §7.1 table ------------------------------------------
        ("https://www.Example.com/", "example.com"),
        ("http://EXAMPLE.com/?utm=a#promo", "example.com"),
        ("example.com/Produk", "example.com/Produk"),
        ("example.com/produk", "example.com/produk"),
        ("blog.example.com", "blog.example.com"),
        ("https://example.com/a@b", "example.com/a@b"),
        ("https://example.com?x=a:b", "example.com"),
        # --- whitespace / scheme handling -----------------------------------
        ("  https://example.com/  ", "example.com"),
        ("//example.com/x", "example.com/x"),
        ("HTTPS://WWW.EXAMPLE.COM/Path/", "example.com/Path"),
    ],
)
def test_canonical_forms(raw: str, expected: str) -> None:
    assert normalize(raw) == expected


def test_path_case_is_preserved_and_significant() -> None:
    assert normalize("example.com/Produk") != normalize("example.com/produk")


def test_subdomains_are_distinct() -> None:
    assert normalize("blog.example.com") != normalize("example.com")


def test_only_leading_www_is_removed() -> None:
    assert normalize("www2.example.com") == "www2.example.com"
    assert normalize("www.www.example.com") == "www.example.com"


def test_trailing_slashes_are_removed_but_root_path_stays_empty() -> None:
    assert normalize("example.com/") == "example.com"
    assert normalize("example.com///") == "example.com"
    assert normalize("example.com/a/") == "example.com/a"
    assert normalize("example.com/a//b") == "example.com/a//b"


def test_query_and_fragment_removed_but_path_kept() -> None:
    canonical = canonicalize("https://example.com/Produk?ref=abc#top")
    assert canonical.normalized == "example.com/Produk"
    assert canonical.had_query is True
    assert canonical.had_fragment is True
    assert canonical.path == "/Produk"


def test_at_sign_in_path_is_not_mistaken_for_credentials() -> None:
    """Legacy bug: ``example.com/a@b`` used to become ``b``."""
    canonical = canonicalize("https://example.com/a@b")
    assert canonical.normalized == "example.com/a@b"
    assert canonical.host == "example.com"


def test_at_sign_with_query_is_still_path_material() -> None:
    assert normalize("example.com/user@example.com?x=1") == "example.com/user@example.com"


def test_colon_in_query_is_not_a_port() -> None:
    """Legacy bug: ``example.com?x=a:b`` was rejected as 'mengandung port'."""
    canonical = canonicalize("https://example.com?x=a:b")
    assert canonical.normalized == "example.com"
    assert canonical.had_query is True


def test_colon_in_path_is_preserved() -> None:
    assert normalize("example.com/a:b") == "example.com/a:b"


def test_trailing_dot_hostname_is_stripped_and_noted() -> None:
    canonical = canonicalize("example.com.")
    assert canonical.normalized == "example.com"
    assert "trailing-dot-hostname-stripped" in canonical.notes


def test_idna_host_is_punycoded() -> None:
    canonical = canonicalize("https://tokoü.com/x")
    assert canonical.host.startswith("xn--")
    assert canonical.idna_applied is True


def test_canonical_form_is_idempotent() -> None:
    samples = [
        "https://www.Example.com/",
        "http://TOKOBUDI.id/?utm=ig#promo",
        "example.com/a@b",
        "blog.example.com/Produk/",
        "example.com?x=a:b",
        "tokobudi.id/produk",
    ]
    for raw in samples:
        once = normalize(raw)
        twice = normalize(once)
        assert once == twice, f"not idempotent: {raw!r} -> {once!r} -> {twice!r}"


def test_same_entry_helper() -> None:
    assert same_entry("https://www.Example.com/", "example.com") is True
    assert same_entry("example.com/Produk", "example.com/produk") is False


@pytest.mark.parametrize(
    ("raw", "code"),
    [
        ("", "EMPTY"),
        ("   ", "EMPTY"),
        ("ftp://example.com/", "BAD_SCHEME"),
        ("https://user:pass@example.com/", "CREDENTIALS"),
        ("https://user@example.com/", "CREDENTIALS"),
        ("https://example.com:443/", "PORT"),
        ("example.com:8080/x", "PORT"),
        ("https://[::1]/", "IP_HOST"),
        ("https://[2001:db8::1]/x", "IP_HOST"),
        ("example.com/a b", "WHITESPACE"),
        ("example.com/a\tb", "WHITESPACE"),
        ("example.com/a\x00b", "CONTROL_CHAR"),
        ("example\\com", "BACKSLASH"),
        ("http://", "NO_HOST"),
        ("https:///path", "NO_HOST"),
    ],
)
def test_normalization_errors(raw: str, code: str) -> None:
    with pytest.raises(URLNormalizationError) as excinfo:
        canonicalize(raw)
    assert excinfo.value.code == code


def test_safe_normalize_returns_none_on_error() -> None:
    assert safe_normalize("ftp://example.com") is None
    assert safe_normalize("example.com") == "example.com"
