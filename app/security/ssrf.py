"""SSRF protection: destination policy, DNS pinning and redirect revalidation.

Threat model
------------
The verifier fetches URLs that came from untrusted datasets. Without controls a
candidate could be ``http://169.254.169.254/latest/meta-data/`` or a hostname
that resolves to ``127.0.0.1`` (including DNS-rebinding tricks that change the
answer between the policy check and the connection).

Controls implemented here
-------------------------
1. Only ``http``/``https``, no credentials, no explicit port.
2. Every resolved address must be globally routable. Any non-global answer
   (private, loopback, link-local, CGNAT, documentation, multicast, reserved,
   IPv4-mapped, NAT64) rejects the whole target — fail closed on mixed answers.
3. The connection is **pinned** to a validated IP: the request goes to that IP
   with the real ``Host`` header and TLS SNI hostname, so a second DNS lookup
   cannot redirect the socket somewhere else.
4. After the response, the peer address is compared against the validated set
   (``peer_matches``); when the transport does not expose it the caller records
   that as a limitation instead of claiming verification.
5. Every redirect hop is revalidated from scratch by the verifier.
"""

from __future__ import annotations

import ipaddress
import socket
from concurrent.futures import ThreadPoolExecutor, TimeoutError as FuturesTimeout
from dataclasses import dataclass, field
from typing import Callable, Iterable
from urllib.parse import urlsplit

from ..logging_setup import get_logger
logger = get_logger(__name__)

DNS_TIMEOUT_SECONDS = 6.0

#: Explicit extra blocks. ``is_global`` already covers most of these; they are
#: listed so the policy is auditable without reading CPython's ipaddress.
BLOCKED_NETWORKS: tuple[ipaddress._BaseNetwork, ...] = tuple(  # type: ignore[attr-defined]
    ipaddress.ip_network(n)
    for n in (
        "0.0.0.0/8",
        "10.0.0.0/8",
        "100.64.0.0/10",  # CGNAT
        "127.0.0.0/8",
        "169.254.0.0/16",  # link-local + cloud metadata
        "172.16.0.0/12",
        "192.0.0.0/24",
        "192.0.2.0/24",
        "192.168.0.0/16",
        "198.18.0.0/15",
        "198.51.100.0/24",
        "203.0.113.0/24",
        "224.0.0.0/4",
        "240.0.0.0/4",
        "::/128",
        "::1/128",
        "64:ff9b::/96",  # NAT64
        "100::/64",
        "2001:db8::/32",
        "fc00::/7",
        "fe80::/10",
        "ff00::/8",
    )
)

#: Well-known cloud metadata endpoints (host or IP), always refused.
METADATA_TARGETS = frozenset(
    {
        "169.254.169.254",
        "169.254.170.2",
        "100.100.100.200",
        "fd00:ec2::254",
        "metadata.google.internal",
        "metadata",
        "instance-data",
        "metadata.azure.internal",
    }
)

LOOPBACK_NETWORKS = (
    ipaddress.ip_network("127.0.0.0/8"),
    ipaddress.ip_network("::1/128"),
)

ALLOWED_SCHEMES = frozenset({"http", "https"})
DEFAULT_PORTS = {"http": 80, "https": 443}
REDIRECT_LIMIT_DEFAULT = 5


class SSRFError(Exception):
    """Raised when a destination violates the outbound request policy."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


@dataclass(frozen=True)
class ResolvedTarget:
    """A destination that passed policy, with the IP to pin the socket to."""

    original_url: str
    scheme: str
    host: str
    port: int
    ips: tuple[str, ...]
    pinned_ip: str
    path_query: str = ""
    host_header: str = ""

    @property
    def is_ipv6(self) -> bool:
        return ":" in self.pinned_ip

    def pinned_url(self) -> str:
        """URL whose host is the validated IP (Host header carries the real name)."""
        literal = f"[{self.pinned_ip}]" if self.is_ipv6 else self.pinned_ip
        return f"{self.scheme}://{literal}:{self.port}{self.path_query or '/'}"

    def tls_extensions(self) -> dict[str, object]:
        """Extensions so TLS validates the real hostname, not the pinned IP."""
        return {"sni_hostname": self.host}


def _parse_ip(value: str) -> ipaddress._BaseAddress | None:  # type: ignore[attr-defined]
    try:
        return ipaddress.ip_address(value.strip().strip("[]").split("%", 1)[0])
    except ValueError:
        return None


def is_blocked_ip(value: str) -> bool:
    """True when this address must never be contacted."""
    address = _parse_ip(value)
    if address is None:
        return True  # unparsable answers are treated as hostile

    if isinstance(address, ipaddress.IPv6Address):
        mapped = address.ipv4_mapped
        if mapped is not None:
            return is_blocked_ip(str(mapped))
        if address.sixtofour is not None:
            return is_blocked_ip(str(address.sixtofour))

    if str(address) in METADATA_TARGETS:
        return True

    if not address.is_global:
        return True

    for network in BLOCKED_NETWORKS:
        if address.version == network.version and address in network:
            return True
    return False


def is_loopback_ip(value: str) -> bool:
    address = _parse_ip(value)
    if address is None:
        return False
    return any(address.version == net.version and address in net for net in LOOPBACK_NETWORKS)


def _split(url: str, *, allow_explicit_port: bool = False) -> tuple[str, str, int, str]:
    try:
        parts = urlsplit(url)
    except ValueError as exc:
        raise SSRFError("SSRF_MALFORMED", f"URL tidak dapat diparse: {exc}") from exc

    scheme = (parts.scheme or "").lower()
    if scheme not in ALLOWED_SCHEMES:
        raise SSRFError("SSRF_BAD_SCHEME", f"skema '{scheme or '(kosong)'}' tidak diizinkan")
    if parts.username or parts.password:
        raise SSRFError("SSRF_CREDENTIALS", "URL memuat kredensial")

    port = parts.port
    if port is not None and not allow_explicit_port:
        raise SSRFError("SSRF_PORT", "URL memuat port eksplisit")
    if port is None:
        port = DEFAULT_PORTS[scheme]

    host = (parts.hostname or "").lower().rstrip(".")
    if not host:
        raise SSRFError("SSRF_NO_HOST", "URL tidak memiliki host")
    if host in METADATA_TARGETS:
        raise SSRFError("SSRF_METADATA", "target metadata cloud tidak diizinkan")

    path_query = parts.path or "/"
    if parts.query:
        path_query = f"{path_query}?{parts.query}"
    return scheme, host, port, path_query


def _system_resolver(host: str, port: int) -> list[str]:
    infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    addresses: list[str] = []
    for info in infos:
        sockaddr = info[4]
        if sockaddr and sockaddr[0] not in addresses:
            addresses.append(sockaddr[0])
    return addresses


def resolve_public(
    url: str,
    *,
    allow_loopback: bool = False,
    allow_explicit_port: bool = False,
    resolver: Callable[[str, int], list[str]] | None = None,
    timeout: float = DNS_TIMEOUT_SECONDS,
) -> ResolvedTarget:
    """Validate a URL and pin it to a validated public IP.

    ``allow_loopback`` exists **only** for the automated test-suite against a
    loopback fixture server. Production configuration refuses to enable it.

    ``allow_explicit_port`` permits an explicit port in the URL (used for
    verification fixture servers; competition submission URLs still forbid it).
    """
    scheme, host, port, path_query = _split(url, allow_explicit_port=allow_explicit_port)
    resolve = resolver or _system_resolver

    literal = _parse_ip(host)
    if literal is not None:
        addresses = [str(literal)]
    else:
        try:
            with ThreadPoolExecutor(max_workers=1) as pool:
                future = pool.submit(resolve, host, port)
                addresses = future.result(timeout=timeout)
        except FuturesTimeout as exc:
            raise SSRFError("SSRF_DNS_TIMEOUT", f"resolusi DNS melebihi {timeout}s") from exc
        except socket.gaierror as exc:
            raise SSRFError("SSRF_DNS_FAILURE", f"DNS gagal: {exc}") from exc
        except OSError as exc:
            raise SSRFError("SSRF_DNS_FAILURE", f"DNS gagal: {exc}") from exc

    if not addresses:
        raise SSRFError("SSRF_NO_ADDRESS", "tidak ada alamat IP dari resolusi")

    unique = tuple(dict.fromkeys(addresses))
    allowed: list[str] = []
    for address in unique:
        if allow_loopback and is_loopback_ip(address):
            allowed.append(address)
            continue
        if is_blocked_ip(address):
            raise SSRFError(
                "SSRF_BLOCKED_IP",
                f"{host} resolve ke alamat non-publik ({address}); permintaan ditolak",
            )
        allowed.append(address)

    if not allowed:
        raise SSRFError("SSRF_BLOCKED_IP", "tidak ada alamat publik yang diizinkan")

    return ResolvedTarget(
        original_url=url,
        scheme=scheme,
        host=host,
        port=port,
        ips=tuple(allowed),
        pinned_ip=allowed[0],
        path_query=path_query,
        host_header=host,
    )


def peer_matches(peer: str | None, target: ResolvedTarget) -> bool:
    """True when the observed peer address is one we validated."""
    if not peer:
        return False
    parsed = _parse_ip(peer)
    if parsed is None:
        return False
    return str(parsed) in target.ips


def is_safe_fetch_url(url: str, *, allow_loopback: bool = False) -> tuple[bool, str]:
    """Cheap pre-check used before any network client is constructed."""
    try:
        resolve_public(url, allow_loopback=allow_loopback)
        return True, ""
    except SSRFError as exc:
        return False, f"{exc.code}: {exc.message}"


def summarise_policy() -> dict[str, object]:
    return {
        "allowed_schemes": sorted(ALLOWED_SCHEMES),
        "default_ports": DEFAULT_PORTS,
        "blocked_networks": [str(n) for n in BLOCKED_NETWORKS],
        "metadata_targets": sorted(METADATA_TARGETS),
        "dns_timeout_seconds": DNS_TIMEOUT_SECONDS,
    }


def validate_redirect_chain(
    urls: Iterable[str],
    *,
    allow_loopback: bool = False,
    resolver: Callable[[str, int], list[str]] | None = None,
) -> list[ResolvedTarget]:
    """Revalidate every hop; raises on the first hop that violates policy."""
    targets: list[ResolvedTarget] = []
    for url in urls:
        targets.append(resolve_public(url, allow_loopback=allow_loopback, resolver=resolver))
    return targets
