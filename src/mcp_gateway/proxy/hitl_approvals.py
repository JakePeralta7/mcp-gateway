"""HITL approval lifecycle for the gatekeeper tool-call path.

Extracted from ``Gatekeeper`` (T62): creating the pending approval, sending
the signed webhook links, waiting for the decision, expiring a timed-out
approval, and marking an approval failed after a post-approval execution
error. The gatekeeper keeps orchestration only (RBAC, IP/quota, cache,
outcome construction) and delegates here; this service owns the commit
boundaries, preserving the pre-extraction session patterns exactly:

* :meth:`HitlApprovalService.create_approval` inserts on the caller's
  session and commits it, then writes the ``tool_approval_requested``
  audit row -- strictly after that commit -- signs the decision tokens,
  and sends the webhook.
* :meth:`HitlApprovalService.wait_for_approval` holds no DB session while
  polling: the per-poll fetch, the timeout expiry, and
  :meth:`HitlApprovalService.mark_approval_failed` all run on fresh
  sessions via ``run_with_fresh_session``.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any

from mcp.types import CallToolResult
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from mcp_gateway.audit.record import current_audit_context, details, hash_args, record_audit
from mcp_gateway.db.approvals import expire_pending_approval
from mcp_gateway.db.enums import ApprovalStatus
from mcp_gateway.db.models import ToolApproval
from mcp_gateway.db.retry import run_with_fresh_session
from mcp_gateway.metrics import record_hitl_approval
from mcp_gateway.proxy.approval_notifier import notifier
from mcp_gateway.proxy.rbac import permission_matches
from mcp_gateway.proxy.webhook import send_approval_request
from mcp_gateway.security.approval_tokens import sign_approval_token

if TYPE_CHECKING:
    from mcp_gateway.mcps.manager import McpManager
    from mcp_gateway.proxy.gatekeeper import ToolCallContext, ToolCallOutcome

logger = logging.getLogger(__name__)

HITL_POLL_INTERVAL = 1.0  # 1 second


@dataclass(frozen=True, slots=True)
class HitlTarget:
    """The policy/webhook covering a HITL-gated permission."""

    webhook_url: str
    policy_id: int
    policy_name: str


class HitlApprovalService:
    """Create/wait/fail lifecycle for HITL approvals.

    ``manager`` executes the tool call once the approval lands; the outcome
    ``ctx`` for a wait is built by the gatekeeper so this module never
    imports gatekeeper types at runtime.
    """

    def __init__(
        self,
        manager: McpManager,
        db_factory: async_sessionmaker[AsyncSession],
        *,
        timeout_seconds: float = 300.0,
        public_base_url: str = "",
        poll_interval: float = HITL_POLL_INTERVAL,
        approval_secret_provider: Callable[[], str] | None = None,
    ) -> None:
        self.manager = manager
        self.db_factory = db_factory
        self.timeout_seconds = timeout_seconds
        self.public_base_url = public_base_url
        self.poll_interval = poll_interval
        # Explicit provider injected by the composition root (GatewayServer);
        # no module reads the process settings singleton for the signing key.
        self.approval_secret_provider = approval_secret_provider

    def _approval_secret(self) -> str:
        if self.approval_secret_provider is None:
            return ""
        return self.approval_secret_provider()

    @staticmethod
    def resolve_target(
        agent: Any, mcp_id: int, tool_name: str, tool_class: str | None
    ) -> HitlTarget | None:
        """The first workspace-local policy webhook covering this HITL permission.

        Uses the same matcher as grant resolution (``permission_matches``), so a
        wildcard ``(mcp_id, "*")`` permission matches any tool on that MCP.
        ``None`` means HITL is required but unconfigured (confirm fallback).
        """
        for policy in agent.policies:
            if policy.workspace_id != agent.workspace_id or not policy.hitl_webhook_url:
                continue
            for perm in policy.permissions:
                if perm.requires_hitl and permission_matches(perm, mcp_id, tool_name, tool_class):
                    return HitlTarget(policy.hitl_webhook_url, policy.id, policy.name)
        return None

    @staticmethod
    def strip_confirm(arguments: dict[str, Any]) -> dict[str, Any] | None:
        """Forward arguments without the top-level confirm flag, or ``None``.

        ``confirm=true`` is the explicit fallback for a HITL-gated call with
        no configured webhook; the flag is gateway-only and must never reach
        the downstream MCP.
        """
        if arguments.get("confirm") is not True:
            return None
        return {key: value for key, value in arguments.items() if key != "confirm"}

    async def create_approval(
        self,
        db: Any,
        agent_id: int,
        workspace_id: int | None,
        policy_id: int,
        mcp_id: int,
        tool_name: str,
        arguments: dict[str, Any],
        webhook_url: str,
        agent_name: str,
        mcp_name: str,
        policy_name: str,
    ) -> int:
        """Create a HITL approval record and send webhook notification.

        Runs within an active DB session. Returns the approval ID.
        """
        args_hash = hash_args(arguments)
        now = datetime.now(UTC)
        expires_at = now + timedelta(seconds=self.timeout_seconds)

        approval = ToolApproval(
            agent_id=agent_id,
            policy_id=policy_id,
            mcp_id=mcp_id,
            tool_name=tool_name,
            arguments=arguments,
            args_hash=args_hash,
            status=ApprovalStatus.PENDING,
            webhook_url=webhook_url,
            expires_at=expires_at,
        )
        db.add(approval)
        await db.commit()
        await db.refresh(approval)

        # The request itself is an auditable event — decisions are recorded by
        # the approval callbacks, but a request that never gets a decision must
        # still leave a row in ClickHouse.
        await record_audit(
            operation="tool_approval_requested",
            workspace_id=workspace_id,
            details=details(
                approval_id=approval.id,
                agent_id=agent_id,
                agent_name=agent_name,
                mcp_id=mcp_id,
                mcp_name=mcp_name,
                tool_name=tool_name,
                policy_id=policy_id,
                policy_name=policy_name,
                args_hash=args_hash,
                expires_at=expires_at.isoformat(),
            ),
        )

        # Send webhook notification with one-time signed decision links: the
        # approval endpoints are unauthenticated, so the token (bound to id,
        # action and expiry) is the only thing authorizing a decision.
        base_url = self.public_base_url or "http://localhost:8000"
        approve_token = await sign_approval_token(
            db,
            secret=self._approval_secret(),
            approval_id=approval.id,
            action="approve",
            expires_at=expires_at,
        )
        reject_token = await sign_approval_token(
            db,
            secret=self._approval_secret(),
            approval_id=approval.id,
            action="reject",
            expires_at=expires_at,
        )
        approve_url = f"{base_url}/api/approvals/{approval.id}/approve?token={approve_token}"
        reject_url = f"{base_url}/api/approvals/{approval.id}/reject?token={reject_token}"

        await send_approval_request(
            webhook_url=webhook_url,
            approval_id=approval.id,
            agent_name=agent_name,
            tool_name=tool_name,
            mcp_name=mcp_name,
            policy_name=policy_name,
            arguments=arguments,
            ip_address=current_audit_context().ip,
            approve_url=approve_url,
            reject_url=reject_url,
            expires_at=expires_at.isoformat(),
        )

        logger.info(
            "hitl_approval_created",
            extra={
                "approval_id": approval.id,
                "agent_id": agent_id,
                "agent_name": agent_name,
                "mcp_id": mcp_id,
                "mcp_name": mcp_name,
                "tool": tool_name,
                "policy_id": policy_id,
                "policy_name": policy_name,
                "expires_at": expires_at.isoformat(),
            },
        )

        return approval.id

    async def wait_for_approval(
        self,
        ctx: ToolCallContext,
        *,
        approval_id: int,
        handle: Any,
        arguments: dict[str, Any],
        mcp_id: int,
        tool_name: str,
    ) -> ToolCallOutcome:
        """Poll for HITL approval decision using fresh DB sessions.

        Does not hold a DB session during the polling wait.
        """
        loop = asyncio.get_running_loop()
        start = loop.time()
        deadline = start + self.timeout_seconds

        async def _fetch_approval(db: Any) -> ToolApproval | None:
            return await db.get(ToolApproval, approval_id)

        def _record_decision(status: str) -> None:
            record_hitl_approval(
                workspace=getattr(handle, "ws_slug", "") or "",
                status=status,
                duration=loop.time() - start,
            )

        while loop.time() < deadline:
            # Wake immediately when the decision lands on any replica (Postgres
            # NOTIFY); the timeout keeps a bounded fallback poll so a missed
            # notification cannot strand the caller.
            event = notifier.subscribe(approval_id)
            try:
                timeout = max(0.0, min(self.poll_interval, deadline - loop.time()))
                await asyncio.wait_for(event.wait(), timeout=timeout)
            except TimeoutError:
                pass
            finally:
                notifier.unsubscribe(approval_id, event)

            approval = await run_with_fresh_session(
                self.db_factory, _fetch_approval, operation_name="fetch HITL approval"
            )
            if approval is None:
                logger.error(
                    "hitl_approval_not_found",
                    extra={"approval_id": approval_id},
                )
                _record_decision("not_found")
                return ctx.error("approval record not found", reason="approval_not_found")

            if approval.status == ApprovalStatus.APPROVED:
                logger.info(
                    "hitl_approved",
                    extra={
                        "approval_id": approval_id,
                        "mcp_id": mcp_id,
                        "tool": tool_name,
                    },
                )
                # Proceed with tool execution
                if handle.connected:
                    try:
                        result = await self.manager.call_tool(
                            handle,
                            tool_name,
                            arguments,
                        )
                        is_error = isinstance(result, CallToolResult) and result.is_error
                        status = "error" if is_error else "ok"
                        _record_decision("approved" if not is_error else "failed")
                        return ctx.outcome(result, status)
                    except Exception as exc:  # noqa: BLE001 - HITL errors surface as tool errors
                        logger.error(
                            "hitl_tool_call_error",
                            extra={
                                "approval_id": approval_id,
                                "mcp_id": mcp_id,
                                "tool": tool_name,
                                "error": str(exc),
                            },
                        )
                        # Mark approval as FAILED since tool execution failed after approval
                        await self.mark_approval_failed(approval_id, str(exc))
                        _record_decision("failed")
                        return ctx.error(f"tool call failed: {exc}")
                logger.warning(
                    "hitl_mcp_unavailable",
                    extra={
                        "approval_id": approval_id,
                        "mcp_id": mcp_id,
                        "tool": tool_name,
                    },
                )
                _record_decision("unavailable")
                return ctx.unavailable("mcp is not connected after approval")
            elif approval.status == ApprovalStatus.REJECTED:
                logger.info(
                    "hitl_rejected",
                    extra={
                        "approval_id": approval_id,
                        "mcp_id": mcp_id,
                        "tool": tool_name,
                        "rejection_reason": approval.rejection_reason,
                    },
                )
                reason = approval.rejection_reason or "tool call rejected by approver"
                _record_decision("rejected")
                return ctx.denied(reason, reason="hitl_rejected")
            elif approval.status == ApprovalStatus.EXPIRED:
                logger.info(
                    "hitl_expired",
                    extra={
                        "approval_id": approval_id,
                        "mcp_id": mcp_id,
                        "tool": tool_name,
                    },
                )
                _record_decision("expired")
                return ctx.denied("tool call approval timed out", reason="hitl_timeout")
            elif approval.status == ApprovalStatus.FAILED:
                logger.warning(
                    "hitl_approval_failed",
                    extra={
                        "approval_id": approval_id,
                        "mcp_id": mcp_id,
                        "tool": tool_name,
                    },
                )
                _record_decision("failed")
                return ctx.error(
                    "previous tool execution failed after approval", reason="hitl_failed"
                )

        # Timeout - mark as expired
        async def _mark_expired(db: Any) -> None:
            # Only a still-pending row can expire. A concurrent approve/reject
            # on another replica must not be overwritten by this timeout.
            if await expire_pending_approval(db, approval_id):
                await db.commit()

        await run_with_fresh_session(
            self.db_factory, _mark_expired, operation_name="mark HITL approval expired"
        )

        logger.warning(
            "hitl_timeout",
            extra={
                "approval_id": approval_id,
                "mcp_id": mcp_id,
                "tool": tool_name,
            },
        )
        _record_decision("timeout")
        return ctx.denied("tool call approval timed out", reason="hitl_timeout")

    async def mark_approval_failed(self, approval_id: int, error: str) -> None:
        """Mark a HITL approval as FAILED after tool execution error."""

        async def _update_approval(db: Any) -> None:
            approval = await db.get(ToolApproval, approval_id)
            if approval and approval.status == ApprovalStatus.APPROVED:
                approval.status = ApprovalStatus.FAILED
                await db.commit()

        await run_with_fresh_session(
            self.db_factory, _update_approval, operation_name="mark HITL approval failed"
        )
