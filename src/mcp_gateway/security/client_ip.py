"""Resolve the real client IP when the gateway sits behind a reverse proxy.

The ASGI ``client`` tuple is the immediate TCP peer.  Behind nginx/traefik/
haproxy that is always the proxy, which breaks per-IP rate limiting, audit
trail IPs, and ``allowed_ips`` RBAC (H3).  ``X-Forwarded-For`` is honoured
only when the peer itself is listed in the ``trusted_proxies`` setting; the chain
is then walked right-to-left past trusted hops so the first *untrusted* hop
wins and a direct client cannot spoof its address by sending its own header.

The parsing, matching and chain walk live in the shared ``quoin-net``
package (ADR 0019). This module keeps the gateway policy: lenient
configuration (invalid entries are skipped, never widening trust, and are
logged here because the package owns no logging), the HOP invalid-hop rule,
and the lru-cached matcher keyed on the raw setting.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping
from functools import lru_cache
from typing import Any

from quoin_net import (
    InvalidEntryPolicy,
    InvalidHopPolicy,
    TrustedNetworks,
    parse_network,
    resolve_client,
)
from starlette.requests import Request

logger = logging.getLogger(__name__)


@lru_cache(maxsize=8)
def trusted_networks(spec: str) -> TrustedNetworks:
    """Compile *spec* leniently, caching by the raw configuration string.

    Bad config must not silently widen trust: invalid entries are skipped so
    the remaining entries keep working, while the typo is logged. quoin-net
    applies no logging of its own, so the host owns this diagnostic.
    """
    for entry in spec.split(","):
        entry = entry.strip()
        if entry and parse_network(entry) is None:
            logger.warning("Ignoring invalid trusted_proxies entry %r", entry)
    return TrustedNetworks(spec, policy=InvalidEntryPolicy.SKIP)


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
    trusted = trusted_networks(trusted_proxies)
    if not trusted.entries:
        return peer
    return resolve_client(
        peer,
        forwarded_for,
        trusted,
        invalid_hop=InvalidHopPolicy.HOP,
    )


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
