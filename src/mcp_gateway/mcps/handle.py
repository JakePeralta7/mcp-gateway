"""Per-MCP connection handle and container-naming helpers.

``McpHandle`` is the runtime state the manager keeps for one connected MCP:
the persistent client session, connection status, tool list, and reconnect /
backoff bookkeeping. The naming helpers produce the deterministic container and
volume names used to run each MCP's container and to tear it down.
"""

from __future__ import annotations

import asyncio
import random
import re
import time
from dataclasses import dataclass, field
from enum import StrEnum
from typing import TYPE_CHECKING, Any

from mcp import ClientSession
from mcp.types import Prompt, Resource, ResourceTemplate, ServerCapabilities, Tool

from mcp_gateway.db.models import Mcp

if TYPE_CHECKING:
    from mcp_gateway.mcps.diagnostics import McpDiagnostic

_CONTAINER_PREFIX = "mcp-gw-"


def mcp_slug(name: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")
    return slug or "mcp"


def container_name(ws_slug: str, mcp_slug_: str) -> str:
    return f"{_CONTAINER_PREFIX}{ws_slug}-{mcp_slug_}"


def data_volume_name(ws_slug: str, mcp_slug_: str) -> str:
    return f"{_CONTAINER_PREFIX}{ws_slug}-{mcp_slug_}-data"


class McpStatus(StrEnum):
    """Connection states for one MCP handle.

    Values stay wire- and log-compatible with the legacy strings
    ``McpHandle.status`` carried before this enum existed.
    """

    REGISTERED = "registered"
    CONNECTING = "connecting"
    CONNECTED = "connected"
    FAILED = "failed"
    STOPPED = "stopped"


@dataclass
class McpHandle:
    """Runtime state for a single connected MCP."""

    mcp: Mcp
    status: str = "registered"  # one of McpStatus; str until consumers migrate
    phase: str = "registered"
    session: ClientSession | None = None
    # Negotiated downstream era from the last successful connect:
    # "legacy" (initialize handshake, <=2025-11-25; default for handles that
    # have not connected yet) or "modern" (server/discover, 2026-07-28).
    # Re-probed on every reconnect, so an MCP whose image switched eras
    # across restarts is picked up by the next connect.
    era: str = "legacy"
    protocol_version: str | None = None
    # Downstream list-result cache hints (spec 2026-07-28: ttlMs/cacheScope
    # ride on the tools/list *result*, not on individual tools). Captured
    # only from a modern-era downstream; None for legacy/fresh handles
    # means no hint was declared (the gateway then treats the source as
    # immediately stale -- see proxy/tools_list.aggregate_cache_hints).
    list_ttl_ms: int | None = None
    list_cache_scope: str | None = None
    tools: list[Tool] = field(default_factory=list)
    # Per-tool definition hashes from the last connect (rug-pull tripwire).
    # In-memory and per-process only: resets on restart, so the first connect
    # after a restart establishes a fresh baseline without firing. None =
    # never snapshotted; {} = snapshotted an empty tool list.
    tool_definition_hashes: dict[str, str] | None = None
    # Primitives substrate (T30a; serving rides it in T30b/T31): negotiated
    # downstream capabilities and captured resources/templates/prompts
    # inventories (definitions only -- contents are never snapshotted).
    # server_capabilities None = unknown/not captured, which visibility
    # treats as not-advertised (fail-safe). Inventories hold downstream
    # (original) definitions post-finalize-filtering, namespaced only at
    # the gatekeeper seam, mirroring tools. primitives_capture_errors maps
    # a degraded primitive ("capabilities" | "resources" |
    # "resource_templates" | "prompts") to its recorded failure reason;
    # a simply-not-advertised primitive is absent from it.
    server_capabilities: ServerCapabilities | None = None
    resources: list[Resource] = field(default_factory=list)
    resource_templates: list[ResourceTemplate] = field(default_factory=list)
    prompts: list[Prompt] = field(default_factory=list)
    primitives_capture_errors: dict[str, str] = field(default_factory=dict)
    # Per-resource-uri / per-prompt-name definition hashes from the last
    # capture (rug-pull baseline; flip detection rides T30b, mirroring
    # tool_definition_hashes). None = never snapshotted.
    # Downstream resources/templates list-result cache hints (modern era
    # only; None = undeclared). Serving aggregates these over contributing
    # handles for its own list results (T30b); prompts carry no hints.
    resources_list_ttl_ms: int | None = None
    resources_list_cache_scope: str | None = None
    resource_templates_list_ttl_ms: int | None = None
    resource_templates_list_cache_scope: str | None = None
    resource_definition_hashes: dict[str, str] | None = None
    prompt_definition_hashes: dict[str, str] | None = None
    error: str | None = None
    diagnostic_code: str | None = None
    diagnostic_message: str | None = None
    attempt_id: str | None = None
    started_at: float | None = None
    finished_at: float | None = None
    last_seen: float | None = None
    reconnect_at: float | None = None
    attempts: int = 0
    slug: str = ""
    ws_slug: str = ""
    container_name: str = ""
    # Captured at first launch so MCP/workspace renames keep the same data.
    volume_name: str = ""
    container_status: str | None = None
    _task: asyncio.Task[Any] | None = None
    _stop: asyncio.Event = field(default_factory=asyncio.Event)
    # SHA-256 of the canonical desired-state string (see
    # ``McpManager._desired_key``); never the plaintext config, whose env
    # values include decrypted secrets, so keep it out of ``repr`` too.
    desired_key: str = field(default="", repr=False)

    @property
    def connected(self) -> bool:
        return self.status == McpStatus.CONNECTED and self.session is not None

    @property
    def status_state(self) -> McpStatus:
        """The status as ``McpStatus``, normalizing legacy string writes."""
        return McpStatus(self.status)

    def transition(self, state: McpStatus, *, session: ClientSession | None = None) -> None:
        """Move to ``state`` while keeping "session only while connected" true.

        ``CONNECTED`` requires a live session (the argument or the current
        one); every other state clears it. This is a pure status/session
        transition: diagnostic fields and backoff bookkeeping live in
        :meth:`record_failure`.
        """
        if state is McpStatus.CONNECTED:
            live_session = session if session is not None else self.session
            if live_session is None:
                raise ValueError("a connected MCP handle requires a live session")
            self.session = live_session
        else:
            self.session = None
        self.status = state

    def mark_connecting(self) -> None:
        self.transition(McpStatus.CONNECTING)

    def mark_connected(self, session: ClientSession) -> None:
        self.transition(McpStatus.CONNECTED, session=session)

    def mark_failed(self) -> None:
        self.transition(McpStatus.FAILED)

    def mark_stopped(self) -> None:
        self.transition(McpStatus.STOPPED)

    def record_failure(
        self,
        diagnostic: McpDiagnostic,
        *,
        now: float | None = None,
        jitter: float | None = None,
    ) -> None:
        """Mark failed and apply the shared diagnostic/backoff bookkeeping.

        ``now``/``jitter`` are injectable so the capped exponential backoff is
        testable without clock or randomness patching; production callers omit
        them.
        """
        timestamp = time.time() if now is None else now
        self.phase = diagnostic.phase
        self.error = diagnostic.message
        self.diagnostic_code = diagnostic.code
        self.diagnostic_message = diagnostic.message
        self.finished_at = timestamp
        self.attempts += 1
        delay = min(60.0, 5.0 * (2 ** min(self.attempts - 1, 5)))
        self.reconnect_at = timestamp + delay + (random.uniform(0, 1) if jitter is None else jitter)
        self.mark_failed()
