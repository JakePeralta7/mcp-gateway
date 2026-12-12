"""Webhook service for human-in-the-loop tool approval notifications.

Outbound deliveries are SSRF-hardened: the target is validated syntactically
when saved and fully re-screened (DNS + reserved ranges) at dispatch, and the
connection dials only the pre-validated IP (see ``security.ssrf``).  Redirects
are never followed blindly: only 307/308 (method- and body-preserving) are
followed, each hop re-screened, and capped.  When the ``webhook_secret`` setting
is configured the raw body is signed with ``X-Gateway-Signature: sha256=<hex>``.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
from typing import Any
from urllib.parse import urljoin, urlsplit

import httpcore
import httpx
from httpcore._backends.auto import AutoBackend

from mcp_gateway.config import settings
from mcp_gateway.security.http_response_limit import CappedAsyncTransport
from mcp_gateway.security.ssrf import check_webhook_url, resolve_webhook_host

logger = logging.getLogger(__name__)

_MAX_REDIRECTS = 3
_REDIRECT_STATUSES = frozenset({307, 308})


class WebhookSSRFError(Exception):
    """Raised when a webhook target fails SSRF screening at dispatch time."""


class _PinnedNetworkBackend(httpcore.AsyncNetworkBackend):
    """Dials ``pinned_ip`` for every TCP connection, ignoring the hostname.

    TLS still uses the original hostname for SNI and certificate verification
    (httpcore starts TLS on the stream with the origin host), so pinning the
    TCP destination does not weaken cert checking.
    """

    def __init__(self, pinned_ip: str) -> None:
        self._pinned_ip = pinned_ip
        self._backend: httpcore.AsyncNetworkBackend = AutoBackend()

    async def connect_tcp(
        self,
        host: str,
        port: int,
        timeout: float | None = None,  # noqa: ASYNC109 - httpcore backend signature, not ours to rename
        local_address: str | None = None,
        socket_options: Any = None,
    ) -> httpcore.AsyncNetworkStream:
        return await self._backend.connect_tcp(
            self._pinned_ip,
            port,
            timeout=timeout,
            local_address=local_address,
            socket_options=socket_options,
        )

    async def sleep(self, seconds: float) -> None:
        await self._backend.sleep(seconds)


class _PinnedAsyncTransport(httpx.AsyncHTTPTransport):
    """httpx transport whose TCP connections go to a pre-validated IP."""

    def __init__(self, pinned_ip: str, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self._pool._network_backend = _PinnedNetworkBackend(pinned_ip)


def _sign(body: bytes) -> str:
    secret = settings.webhook_secret
    return "sha256=" + hmac.new(secret.encode("utf-8"), body, hashlib.sha256).hexdigest()


async def _post_once(url: str, body: bytes, headers: dict[str, str]) -> tuple[int, httpx.Headers]:
    """POST ``body`` to ``url``, dialling only a screened, pinned address.

    Returns ``(status_code, headers)``. The response body is never read:
    dispatch only needs the status and (for redirects) the Location header,
    and not reading the body means a hostile endpoint cannot make the
    gateway decompress anything at all. The capped transport is defence in
    depth should a future caller start consuming the body.
    """
    parts = urlsplit(url)
    host = parts.hostname or ""
    port = parts.port or (443 if parts.scheme == "https" else 80)
    pinned_ip = await resolve_webhook_host(host, port)
    if pinned_ip is None:
        raise WebhookSSRFError(f"host {host!r} failed SSRF screening")
    transport = CappedAsyncTransport(_PinnedAsyncTransport(pinned_ip))
    async with httpx.AsyncClient(
        timeout=10.0, follow_redirects=False, transport=transport
    ) as client:
        async with client.stream("POST", url, content=body, headers=headers) as response:
            return response.status_code, httpx.Headers(response.headers)


async def send_approval_request(
    webhook_url: str,
    approval_id: int,
    agent_name: str,
    tool_name: str,
    mcp_name: str,
    policy_name: str,
    arguments: dict[str, Any],
    ip_address: str | None,
    approve_url: str,
    reject_url: str,
    expires_at: str,
) -> bool:
    """Send an approval request to the configured webhook URL.

    Returns True if the webhook was sent successfully, False otherwise.
    """
    payload = {
        "approval_id": approval_id,
        "agent_name": agent_name,
        "tool_name": tool_name,
        "mcp_name": mcp_name,
        "policy_name": policy_name,
        "arguments": arguments,
        "ip_address": ip_address,
        "approve_url": approve_url,
        "reject_url": reject_url,
        "expires_at": expires_at,
    }
    body = json.dumps(payload).encode("utf-8")
    headers = {"content-type": "application/json"}
    if settings.webhook_secret:
        headers["x-gateway-signature"] = _sign(body)

    try:
        url = webhook_url
        error = check_webhook_url(url)
        if error:
            logger.error("Refusing HITL webhook to %s: %s", webhook_url, error)
            return False

        for _ in range(_MAX_REDIRECTS + 1):
            status_code, response_headers = await _post_once(url, body, headers)
            if status_code not in _REDIRECT_STATUSES:
                break
            location = response_headers.get("location")
            if not location:
                break
            url = urljoin(url, location)
            error = check_webhook_url(url)
            if error:
                logger.error("Refusing HITL webhook redirect to %s: %s", url, error)
                return False
        else:
            logger.error("Too many redirects for HITL webhook %s", webhook_url)
            return False

        if status_code >= 400:
            logger.error(
                "Failed to send HITL approval request to %s (status=%d)",
                url,
                status_code,
            )
            return False
        logger.info("HITL approval request sent to %s (status=%d)", url, status_code)
        return True
    except WebhookSSRFError as exc:
        logger.error("Blocked HITL approval webhook to %s: %s", webhook_url, exc)
        return False
    except httpx.HTTPError as exc:
        logger.error("Failed to send HITL approval request to %s: %s", webhook_url, exc)
        return False
