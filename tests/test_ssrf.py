"""SSRF policy tests.

These run without any network: DNS resolution is injected.
"""

from __future__ import annotations

import pytest

from app.security.ssrf import (
    SSRFError,
    is_blocked_ip,
    is_loopback_ip,
    peer_matches,
    resolve_public,
    validate_redirect_chain,
)


@pytest.mark.parametrize(
    "address",
    [
        "127.0.0.1",
        "127.1.2.3",
        "10.0.0.1",
        "172.16.5.4",
        "172.31.255.255",
        "192.168.1.1",
        "169.254.169.254",  # cloud metadata
        "169.254.170.2",
        "100.64.0.1",  # CGNAT
        "0.0.0.0",
        "224.0.0.1",
        "198.18.0.1",
        "198.51.100.7",
        "203.0.113.9",
        "240.0.0.1",
        "::1",
        "fe80::1",
        "fd00::1",
        "fc00::1",
        "::",
        "2001:db8::1",
        "64:ff9b::7f00:1",  # NAT64 of 127.0.0.1
        "::ffff:127.0.0.1",  # IPv4-mapped loopback
        "not-an-ip",
    ],
)
def test_blocked_addresses(address: str) -> None:
    assert is_blocked_ip(address) is True


@pytest.mark.parametrize("address", ["8.8.8.8", "1.1.1.1", "185.199.108.153", "2606:4700:4700::1111"])
def test_public_addresses_allowed(address: str) -> None:
    assert is_blocked_ip(address) is False


def test_loopback_detection() -> None:
    assert is_loopback_ip("127.0.0.1") is True
    assert is_loopback_ip("::1") is True
    assert is_loopback_ip("8.8.8.8") is False


def _resolver(*addresses: str):
    return lambda host, port: list(addresses)


def test_private_resolution_is_refused() -> None:
    with pytest.raises(SSRFError) as excinfo:
        resolve_public("http://evil.test/", resolver=_resolver("127.0.0.1"))
    assert excinfo.value.code == "SSRF_BLOCKED_IP"


def test_mixed_answers_fail_closed() -> None:
    with pytest.raises(SSRFError) as excinfo:
        resolve_public("http://rebind.test/", resolver=_resolver("8.8.8.8", "127.0.0.1"))
    assert excinfo.value.code == "SSRF_BLOCKED_IP"


def test_public_resolution_is_pinned() -> None:
    target = resolve_public("https://example.com/path?x=1", resolver=_resolver("93.184.216.34"))
    assert target.host == "example.com"
    assert target.pinned_ip == "93.184.216.34"
    assert target.port == 443
    assert target.pinned_url() == "https://93.184.216.34:443/path?x=1"
    assert target.tls_extensions() == {"sni_hostname": "example.com"}


def test_ipv6_pinning_uses_brackets() -> None:
    target = resolve_public("https://example.com/", resolver=_resolver("2606:4700:4700::1111"))
    assert target.pinned_url().startswith("https://[2606:4700:4700::1111]:443/")


def test_loopback_allowed_only_for_tests() -> None:
    target = resolve_public("http://127.0.0.1/", allow_loopback=True, resolver=_resolver("127.0.0.1"))
    assert target.pinned_ip == "127.0.0.1"
    with pytest.raises(SSRFError):
        resolve_public("http://127.0.0.1/", resolver=_resolver("127.0.0.1"))


@pytest.mark.parametrize(
    ("url", "code"),
    [
        ("ftp://example.com/", "SSRF_BAD_SCHEME"),
        ("file:///etc/passwd", "SSRF_BAD_SCHEME"),
        ("https://user:pass@example.com/", "SSRF_CREDENTIALS"),
        ("https://example.com:8443/", "SSRF_PORT"),
        ("https:///nohost", "SSRF_NO_HOST"),
        ("http://169.254.169.254/latest/meta-data/", "SSRF_METADATA"),
        ("http://metadata.google.internal/", "SSRF_METADATA"),
    ],
)
def test_url_policy_rejections(url: str, code: str) -> None:
    with pytest.raises(SSRFError) as excinfo:
        resolve_public(url, resolver=_resolver("8.8.8.8"))
    assert excinfo.value.code == code


def test_dns_failure_is_typed() -> None:
    def boom(host: str, port: int) -> list[str]:
        raise OSError("dns down")

    with pytest.raises(SSRFError) as excinfo:
        resolve_public("http://example.com/", resolver=boom)
    assert excinfo.value.code == "SSRF_DNS_FAILURE"


def test_peer_matching() -> None:
    target = resolve_public("https://example.com/", resolver=_resolver("93.184.216.34", "93.184.216.35"))
    assert peer_matches("93.184.216.34", target) is True
    assert peer_matches("93.184.216.99", target) is False
    assert peer_matches(None, target) is False


def test_redirect_chain_is_revalidated_per_hop() -> None:
    chain = ["https://example.com/a", "https://example.com/b"]
    resolver = lambda host, port: ["93.184.216.34"]  # noqa: E731
    assert len(validate_redirect_chain(chain, allow_loopback=False, resolver=resolver)) == 2

    def redirecting(host: str, port: int) -> list[str]:
        return ["127.0.0.1"] if host == "internal.test" else ["93.184.216.34"]

    with pytest.raises(SSRFError):
        validate_redirect_chain(
            ["https://example.com/a", "http://internal.test/"],
            allow_loopback=False,
            resolver=redirecting,
        )
