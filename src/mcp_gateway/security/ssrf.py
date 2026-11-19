"""SSRF guard for outbound URLs (HITL webhooks).

Two layers:

* ``check_webhook_url`` — syntactic validation run when an admin saves a URL
  (scheme, absolute host, no embedded credentials, literal addresses screened).
* ``resolve_webhook_host`` — DNS resolution + full reserved-range screening run
  at dispatch time; the returned literal address is what the connection dials
  (see ``proxy.webhook``), so DNS rebinding between check and connect is
  closed.

The reserved ranges cover RFC1918, loopback, link-local (cloud metadata at
169.254.169.254), CGNAT, benchmarking, multicast/reserved and their IPv6
equivalents, including IPv4-mapped IPv6.
"""

from __future__ import annotations

import asyncio
import logging
import socket
from ipaddress import IPv4Address, IPv6Address, ip_address, ip_network
from urllib.parse import urlsplit

logger = logging.getLogger(__name__)

ALLOWED_SCHEMES = frozenset({"http", "https"})
_MAX_URL_LENGTH = 2048

_RESERVED_NETWORKS = tuple(
    ip_network(cidr)
    for cidr in (
        "0.0.0.0/8",
        "10.0.0.0/8",
        "100.64.0.0/10",
        "127.0.0.0/8",
        "169.254.0.0/16",
        "172.16.0.0/12",
        "192.168.0.0/16",
        "198.18.0.0/15",
        "224.0.0.0/4",
        "240.0.0.0/4",
        "::/128",
        "::1/128",
        "fc00::/7",
        "fe80::/10",
        "ff00::/8",
    )
)


def is_reserved_ip(addr: IPv4Address | IPv6Address) -> bool:
    """True if the address is in a range a webhook must never reach."""
    if isinstance(addr, IPv6Address) and addr.ipv4_mapped is not None:
        addr = addr.ipv4_mapped
    return any(addr in network for network in _RESERVED_NETWORKS)


def check_webhook_url(url: str) -> str | None:
    """Syntactic validation of a webhook URL. Returns None if acceptable.

    DNS is deliberately not consulted here (a save must not depend on
    resolution); the host is re-resolved and screened at dispatch time.
    """
    if not url or len(url) > _MAX_URL_LENGTH:
        return "URL is empty or too long"

    parts = urlsplit(url)
    if parts.scheme.lower() not in ALLOWED_SCHEMES:
        return "scheme must be http or https"
    if not parts.hostname:
        return "URL must be absolute and include a host"
    if parts.username is not None or parts.password is not None:
        return "embedded credentials are not allowed"
    try:
        _ = parts.port
    except ValueError:
        return "invalid port"

    try:
        literal = ip_address(parts.hostname)
    except ValueError:
        return None  # a hostname: resolved and screened at dispatch
    if is_reserved_ip(literal):
        return f"host is a reserved address ({literal})"
    return None


async def resolve_webhook_host(host: str, port: int) -> str | None:
    """Resolve ``host`` and screen every address; return the pinned literal IP.

    Returns None (with a log line) if resolution fails or *any* address falls
    in a reserved range — an attacker-controlled resolver must not be able to
    pass screening with one public address while rotating to a private one.
    """
    try:
        infos = await asyncio.get_running_loop().getaddrinfo(
            host, port, type=socket.SOCK_STREAM
        )
    except (socket.gaierror, UnicodeError, OSError) as exc:
        logger.warning("Webhook DNS resolution failed for %r: %s", host, exc)
        return None

    addresses: set[str] = set()
    for family, _type, _proto, _canon, sockaddr in infos:
        if family in (socket.AF_INET, socket.AF_INET6):
            addresses.add(str(sockaddr[0]))
    if not addresses:
        logger.warning("Webhook host %r resolved to no usable address", host)
        return None

    for raw in addresses:
        try:
            addr = ip_address(raw)
        except ValueError:
            logger.warning("Webhook host %r resolved to unparseable %r", host, raw)
            return None
        if is_reserved_ip(addr):
            logger.warning("Webhook host %r resolved to reserved address %s", host, raw)
            return None

    # Prefer IPv4 for the pinned dial (its literal form is unambiguous).
    return sorted(addresses, key=lambda a: ":" in a)[0]
