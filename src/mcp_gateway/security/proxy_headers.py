"""The gateway's single forwarded-header resolver for the ASGI stack.

Uvicorn ships its own ``ProxyHeadersMiddleware`` and enables it by default
(trusting ``127.0.0.1`` unless ``FORWARDED_ALLOW_IPS`` says otherwise). That
is a second resolver layered on top of the gateway's ``trusted_proxies``
policy, and the two disagree about who is trusted. ADR 0019 requires removing
one layer during adoption: both launchers now pass ``--no-proxy-headers``
(``proxy_headers=False``), and this adapter applies quoin-net's resolver with
the gateway policy instead:

- lenient ``trusted_proxies`` parsing (``InvalidEntryPolicy.SKIP`` with host
  logging, shared with ``client_ip``);
- ``InvalidHopPolicy.HOP``: the first unparseable hop walking right to left
  is the client boundary, exactly as ``client_ip`` resolves it;
- ``SchemePolicy.WHOLE``: ``X-Forwarded-Proto`` is honoured only as one known
  scheme value, matching uvicorn's whole-value comparison;
- ``HopFormat.IP`: ``X-Forwarded-For`` hops are bare addresses, the gateway's
  existing contract.

Forwarded values are honoured only from a peer inside ``trusted_proxies``;
with the default empty setting nothing is rewritten, matching the documented
"trust nobody" default.
"""

from __future__ import annotations

from quoin_net import (
    InvalidHopPolicy,
    SchemePolicy,
)
from quoin_net import (
    ProxyHeadersMiddleware as QuoinProxyHeadersMiddleware,
)

from mcp_gateway.security.client_ip import trusted_networks


class ProxyHeadersMiddleware:
    """Resolve ``scope["client"]``/``scope["scheme"]`` from trusted peers."""

    def __init__(self, app, *, trusted_proxies: str = "") -> None:
        self.app = QuoinProxyHeadersMiddleware(
            app,
            trusted_networks(trusted_proxies),
            invalid_hop=InvalidHopPolicy.HOP,
            scheme_policy=SchemePolicy.WHOLE,
        )

    async def __call__(self, scope, receive, send) -> None:
        await self.app(scope, receive, send)
