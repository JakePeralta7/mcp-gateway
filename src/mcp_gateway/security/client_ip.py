"""Resolve the real client IP when the gateway sits behind a reverse proxy.

The ASGI ``client`` tuple is the immediate TCP peer.  Behind nginx/traefik/
haproxy that is always the proxy, which breaks per-IP rate limiting, audit
trail IPs, and ``allowed_ips`` RBAC (H3).  ``X-Forwarded-For`` is honoured
only when the peer itself is listed in the ``trusted_proxies`` setting; the chain
is then walked right-to-left past trusted hops so the first *untrusted* hop
wins and a direct client cannot spoof its address by sending its own header.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping
from functools import lru_cache
from ipaddress import IPv4Network, IPv6Network, ip_address, ip_network
from typing import Any

from starlette.requests import Request

logger = logging.getLogger(__name__)

type _Network = IPv4Network | IPv6Network


@lru_cache(maxsize=8)
def _trusted_networks(spec: str) -> tuple[_Network, ...]:
    networks: list[_Network] = []
    for entry in spec.split(","):
        entry = entry.strip()
        if not entry:
            continue
        try:
            networks.append(ip_network(entry, strict=False))
        except ValueError:
            # Bad config must not silently widen trust; log-and-skip keeps the
            # remaining entries working while ignoring the typo.
            logger.warning("Ignoring invalid trusted_proxies entry %r", entry)
    return tuple(networks)


def _is_trusted(addr: object, trusted: tuple[_Network, ...]) -> bool:
    return any(addr in net for net in trusted)


def resolve_client_ip(
    peer: str | None,
    forwarded_for: str | None,
    trusted_proxies: str,
) -> str | None:
    """Return the client IP, honouring X-Forwarded-For only from trusted peers.

    ``peer`` is the direct TCP peer, ``forwarded_for`` the raw (comma-joined)
    header value, ``trusted_proxies`` the configured proxy CIDR list.
    """
    if not peer:
        return None
    if not trusted_proxies:
        return peer
    trusted = _trusted_networks(trusted_proxies)
    if not trusted:
        return peer
    try:
        peer_addr = ip_address(peer)
    except ValueError:
        # "unknown", a unix socket name, garbage: never trust a header from it.
        return peer
    if not _is_trusted(peer_addr, trusted):
        return peer
    if not forwarded_for:
        return peer

    last: str | None = None
    for hop in reversed([h.strip() for h in forwarded_for.split(",") if h.strip()]):
        try:
            addr = ip_address(hop)
        except ValueError:
            # Unparseable hop marks the trust boundary; treat it as the client.
            return hop
        last = str(addr)
        if not _is_trusted(addr, trusted):
            return str(addr)
    # Every hop is a trusted proxy: the leftmost is the original caller.
    return last or peer


def _header_values(request: Request, name: str) -> str:
    return ", ".join(request.headers.getlist(name))


def client_ip_from_request(request: Request, trusted_proxies: str) -> str | None:
    """Resolve the client IP for a Starlette/FastAPI request.

    ``trusted_proxies`` is the configured proxy CIDR list, injected by the
    caller (request runtime config or middleware construction).
    """
    peer = request.client.host if request.client else None
    return resolve_client_ip(
        peer,
        _header_values(request, "x-forwarded-for") or None,
        trusted_proxies,
    )


def client_ip_from_scope(scope: Mapping[str, Any], trusted_proxies: str) -> str | None:
    """Resolve the client IP from a raw ASGI scope (the /mcp transport path)."""
    client = scope.get("client")
    peer = client[0] if client else None
    values = [
        value.decode("latin-1").strip()
        for key, value in (scope.get("headers") or [])
        if key.lower() == b"x-forwarded-for"
    ]
    return resolve_client_ip(peer, ", ".join(values) or None, trusted_proxies)
