"""Audit log recording helper — writes to ClickHouse.

Audit rows carry an explicit :class:`AuditContext`; no SQLAlchemy session is
needed. All rows go to ClickHouse (via ``mcp_gateway.audit.clickhouse``), with a
local JSONL spool as a fail-open buffer when ClickHouse is unreachable.
"""

from __future__ import annotations

import hashlib
import json
import logging
from dataclasses import dataclass
from typing import Any

from mcp_gateway.security.client_ip import client_ip_from_request

logger = logging.getLogger(__name__)


def hash_args(arguments: dict | None) -> str | None:
    """Canonical hash of call arguments so secrets never reach the log."""
    if arguments is None:
        return None
    return hashlib.sha256(
        json.dumps(arguments, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()


@dataclass(frozen=True)
class AuditContext:
    """Per-request info that every audit row should carry.

    Use ``AuditContext.from_request`` for FastAPI handlers; the tool-call path
    constructs one directly from the values already on its contextvar.
    """

    actor_type: str
    actor_id: str | None
    ip: str | None
    user_agent: str | None
    actor_name: str | None = None
    trace_id: str | None = None
    mcp_session_id: str | None = None

    @classmethod
    def from_request(
        cls,
        request: Any,
        *,
        actor_type: str,
        actor_id: str | None,
        actor_name: str | None = None,
    ) -> AuditContext:
        ip: str | None = None
        user_agent: str | None = None
        trace_id: str | None = None
        mcp_session_id: str | None = None
        if actor_name is None and request is not None:
            # Set by the auth dependencies; avoids a per-call DB lookup.
            actor_name = getattr(request.state, "actor_name", None)
        if request is not None:
            ip = client_ip_from_request(request)
            user_agent = request.headers.get("user-agent")
            trace_id = getattr(request.state, "trace_id", None)
        # mcp_session_id comes from current_request_info contextvar in gatekeeper path
        return cls(
            actor_type=actor_type,
            actor_id=actor_id,
            ip=ip,
            user_agent=user_agent,
            actor_name=actor_name,
            trace_id=trace_id,
            mcp_session_id=mcp_session_id,
        )


def details(**kwargs: Any) -> dict[str, Any]:
    """Drop None values from a kwargs dict and return the rest as the JSON
    ``details`` payload. Centralized so call sites stay short."""
    return {k: v for k, v in kwargs.items() if v is not None}


async def record_audit(
    *,
    ctx: AuditContext,
    operation: str,
    status: str = "ok",
    reason: str | None = None,
    details: dict | None = None,
    workspace_id: int | None = None,
) -> None:
    """Write one audit row to ClickHouse (spools to disk on failure)."""
    from mcp_gateway.audit.clickhouse import get_writer

    writer = get_writer()
    if writer is None:
        logger.debug("audit_writer_not_ready", extra={"operation": operation})
        return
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
