"""Audit log recording helper — writes to ClickHouse.

Every HTTP request gets one request-scoped :class:`AuditContext` carrying the
transport identity (IP, user agent, trace/MCP session IDs). Auth dependencies
and public entry points bind the actor identity onto that same context, so
audit call sites only supply operation-specific fields. Rows go to ClickHouse
(via :mod:`mcp_gateway.audit.clickhouse`) with a local JSONL spool as a
fail-open buffer when ClickHouse is unreachable.
"""

from __future__ import annotations

import hashlib
import json
import logging
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, replace
from typing import Any

from starlette.types import Scope

from mcp_gateway.security.client_ip import client_ip_from_scope

logger = logging.getLogger(__name__)

_current_audit_context: ContextVar[AuditContext | None] = ContextVar(
    "mcp_gateway_audit_context", default=None
)


def hash_args(arguments: dict | None) -> str | None:
    """Canonical SHA-256 of call arguments, for correlation and cache keys.

    The hash alone does not keep secrets out of the audit log: in the default
    ``audit_arguments_mode="full"`` the complete arguments are ALSO stored in
    ClickHouse/spool. Only ``"keys_hash"`` mode drops the values and keeps
    just the argument keys plus this hash (see ``audit.schema``). Never log
    raw arguments expecting this hash to redact them.
    """
    if arguments is None:
        return None
    return hashlib.sha256(
        json.dumps(arguments, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()


@dataclass(frozen=True)
class AuditContext:
    """Identity and transport metadata shared by every audit row in a request."""

    actor_type: str = "system"
    actor_id: str | None = None
    actor_name: str | None = None
    ip: str | None = None
    user_agent: str | None = None
    trace_id: str | None = None
    mcp_session_id: str | None = None

    @classmethod
    def from_scope(
        cls,
        scope: Scope,
        *,
        actor_type: str = "system",
        actor_id: str | None = None,
        actor_name: str | None = None,
        trusted_proxies: str = "",
    ) -> AuditContext:
        """Build the transport half of the context from an ASGI HTTP scope.

        ``trusted_proxies`` is injected by the audit-context middleware from
        the composition root; empty trusts no proxy header (the safe default).
        """
        headers = {
            key.decode("latin-1").lower(): value.decode("latin-1")
            for key, value in scope.get("headers") or []
        }
        state = scope.get("state") or {}
        mcp_session_id = headers.get("mcp-session-id")
        trace_id = (
            state.get("trace_id")
            or headers.get("x-trace-id")
            or mcp_session_id
            or headers.get("x-request-id")
        )
        return cls(
            actor_type=actor_type,
            actor_id=actor_id,
            actor_name=actor_name,
            ip=client_ip_from_scope(scope, trusted_proxies),
            user_agent=headers.get("user-agent"),
            trace_id=trace_id,
            mcp_session_id=mcp_session_id,
        )


@contextmanager
def audit_request_context(scope: Scope, *, trusted_proxies: str = "") -> Iterator[None]:
    """Install a fresh transport context for one HTTP request."""
    token = _current_audit_context.set(
        AuditContext.from_scope(scope, trusted_proxies=trusted_proxies)
    )
    try:
        yield
    finally:
        _current_audit_context.reset(token)


def current_audit_context() -> AuditContext:
    """Return the active request context (system identity outside HTTP)."""
    return _current_audit_context.get() or AuditContext()


def bind_audit_identity(
    *,
    actor_type: str,
    actor_id: str | None = None,
    actor_name: str | None = None,
) -> AuditContext:
    """Bind the authenticated actor onto the active request context."""
    previous = current_audit_context()
    ctx = replace(
        previous,
        actor_type=actor_type,
        actor_id=actor_id,
        actor_name=actor_name if actor_name is not None else previous.actor_name,
    )
    _current_audit_context.set(ctx)
    return ctx


def details(**kwargs: Any) -> dict[str, Any]:
    """Drop None values from a kwargs dict and return the rest as the JSON
    ``details`` payload. Centralized so call sites stay short."""
    return {k: v for k, v in kwargs.items() if v is not None}


async def record_audit(
    *,
    operation: str,
    status: str = "ok",
    reason: str | None = None,
    details: dict | None = None,
    workspace_id: int | None = None,
    actor_type: str | None = None,
    actor_id: str | None = None,
    actor_name: str | None = None,
) -> None:
    """Write one audit row using the active request context.

    ``actor_*`` overrides are for events whose identity differs from the
    request's authenticated actor (login/logout, public catalog reads, HITL
    decisions). Normal call sites never construct an ``AuditContext``.
    """
    from mcp_gateway.audit.clickhouse import get_writer

    writer = get_writer()
    if writer is None:
        logger.debug("audit_writer_not_ready", extra={"operation": operation})
        return

    ctx = current_audit_context()
    if actor_type is not None or actor_id is not None or actor_name is not None:
        ctx = replace(
            ctx,
            actor_type=actor_type if actor_type is not None else ctx.actor_type,
            actor_id=actor_id if actor_id is not None else ctx.actor_id,
            actor_name=actor_name if actor_name is not None else ctx.actor_name,
        )
    await writer.insert(
        actor_type=ctx.actor_type,
        actor_id=ctx.actor_id,
        actor_name=ctx.actor_name,
        operation=operation,
        status=status,
        reason=reason,
        details=details,
        workspace_id=workspace_id,
        ip=ctx.ip,
        user_agent=ctx.user_agent,
        trace_id=ctx.trace_id,
        mcp_session_id=ctx.mcp_session_id,
    )
