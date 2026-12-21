"""Connect-time capture and finalisation for downstream MCP sessions.

OOP-13 ``McpConnectionRunner`` split: owning the post-connect
tool/primitive finalisation, the downstream list_changed refresh paths and
the rug-pull tripwires so ``McpManager`` stays a facade. The connection
attempt itself lives in ``McpLifecycle``.

Everything downstream-declared passes through here exactly once per connect,
before the tools become visible: names that cannot be namespaced safely are
dropped (per-tool, fail-closed), catalog annotation overrides are applied
(with a loud tripwire when one flips an explicit downstream False to True),
and the resulting definitions are hashed against the previous connect's
hashes (rug-pull tripwire). Tripwire events ride the existing
``mcp_connection_events`` table (the admin-visible lifecycle feed) rather than
the ClickHouse audit log: same operators see them. The operations are still
registered in ``audit.schema`` DATASETS (manager-internal section, like
connect/test) because the architecture audit checks treat every
``operation=`` call site as auditable regardless of sink.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
from collections.abc import Awaitable, Callable
from typing import Any, Protocol

from mcp.types import Tool

from mcp_gateway.db.models import Mcp
from mcp_gateway.mcps.catalog import McpCatalogEntry
from mcp_gateway.mcps.filtering import (
    apply_catalog_annotations,
    filter_invalid_tool_names,
    filter_namespaceable_resources,
    filter_namespaceable_templates,
    filter_prompts,
)
from mcp_gateway.mcps.handle import McpHandle
from mcp_gateway.mcps.primitives import PrimitivesCapture, capture_primitives

logger = logging.getLogger(__name__)


def _tool_definition_hash(tool: Tool) -> str:
    """Hash the agent-visible definition of one tool (rug-pull tripwire)."""
    payload = {
        "name": tool.name,
        "description": tool.description,
        "inputSchema": tool.input_schema,
        "annotations": (
            tool.annotations.model_dump(by_alias=True, exclude_none=True)
            if tool.annotations is not None
            else None
        ),
    }
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(canonical.encode()).hexdigest()


def _definition_hash(definition: Any) -> str:
    """Hash one SDK definition model (rug-pull baseline, T30a storage)."""
    payload = definition.model_dump(by_alias=True, exclude_none=True)
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(canonical.encode()).hexdigest()


class SecurityEventRecorder(Protocol):
    async def __call__(
        self, handle: McpHandle, *, operation: str, code: str, message: str
    ) -> None: ...


class McpConnectionRunner:
    """Owns post-connect tool/primitive finalisation and its tripwires.

    Injected callables keep the manager's hook and event seams dynamic:
    hook setters and test monkeypatches on ``McpManager`` keep working
    because the bound methods are resolved at call time.
    """

    def __init__(
        self,
        *,
        fire_tools_changed: Callable[[], None],
        fire_primitives_changed: Callable[[], None],
        record_security_event: SecurityEventRecorder,
        catalog_entry: Callable[[Mcp], McpCatalogEntry | None],
        capture: Callable[[Any], Awaitable[PrimitivesCapture]] = capture_primitives,
    ) -> None:
        self._fire_tools_changed = fire_tools_changed
        self._fire_primitives_changed = fire_primitives_changed
        self._record_security_event = record_security_event
        self._catalog_entry = catalog_entry
        self._capture_primitives = capture
        # Per-MCP serialisation for downstream list_changed refreshes: a
        # burst of notifications collapses into sequential re-lists against
        # the same session. Tools and primitives keep separate locks so the
        # two refresh paths never wait on each other.
        self._tools_refresh_locks: dict[int, asyncio.Lock] = {}
        self._primitives_refresh_locks: dict[int, asyncio.Lock] = {}

    async def finalize_tools(
        self,
        handle: McpHandle,
        tools: list[Tool],
        catalog_annotations: dict[str, dict[str, bool]],
    ) -> None:
        valid = filter_invalid_tool_names(
            ws_slug=handle.ws_slug,
            slug=handle.slug,
            mcp_id=handle.mcp.id,
            mcp_name=handle.mcp.name,
            tools=tools,
        )
        flips = apply_catalog_annotations(
            mcp_id=handle.mcp.id,
            mcp_name=handle.mcp.name,
            tools=valid,
            catalog_annotations=catalog_annotations,
        )
        previous_names = frozenset(tool.name for tool in handle.tools)
        handle.tools = valid
        await self._record_annotation_flips(handle, flips)
        await self._detect_tool_definition_changes(handle)
        # The handle's visible tool set just settled (initial connect or
        # downstream refresh). A live-session refresh that settled the same
        # name set cannot change any session's visible tool-name diff, so
        # skipping the hook avoids one DB-backed recompute per session for a
        # guaranteed no-op -- the churn case when a downstream keeps
        # recapturing without changes. Reconnect finalisation always fires
        # (status is not "connected"): sessions were told the handle vanished
        # on the disconnect seam and must hear that it came back, even with
        # an identical inventory.
        if handle.status != "connected" or previous_names != frozenset(tool.name for tool in valid):
            self._fire_tools_changed()

    def finalize_primitives(self, handle: McpHandle, capture: PrimitivesCapture) -> None:
        """Store a primitives capture on the handle (connect + refresh).

        Mirrors ``finalize_tools`` filtering discipline: fail-closed per
        item (schemeless resource URIs/templates and empty prompt names are
        dropped with a warning; duplicates collapse to the first
        occurrence), plus definition-hash baselines for the T30b rug-pull
        tripwire. Fires the resources-changed hook (T30b): the gateway
        per-session resources/list_changed notifier diffs each session
        visible URI set against this settled inventory.
        """
        previous_signature = self._primitive_visibility_signature(handle)
        handle.server_capabilities = capture.server_capabilities
        handle.resources = filter_namespaceable_resources(
            mcp_id=handle.mcp.id, mcp_name=handle.mcp.name, resources=capture.resources
        )
        handle.resource_templates = filter_namespaceable_templates(
            mcp_id=handle.mcp.id,
            mcp_name=handle.mcp.name,
            templates=capture.resource_templates,
        )
        handle.prompts = filter_prompts(
            mcp_id=handle.mcp.id, mcp_name=handle.mcp.name, prompts=capture.prompts
        )
        handle.primitives_capture_errors = dict(capture.errors)
        handle.resource_definition_hashes = {
            resource.uri: _definition_hash(resource) for resource in handle.resources
        }
        handle.prompt_definition_hashes = {
            prompt.name: _definition_hash(prompt) for prompt in handle.prompts
        }
        handle.resources_list_ttl_ms = capture.resources_ttl_ms
        handle.resources_list_cache_scope = capture.resources_cache_scope
        handle.resource_templates_list_ttl_ms = capture.resource_templates_ttl_ms
        handle.resource_templates_list_cache_scope = capture.resource_templates_cache_scope
        # The handle visible resource/prompt sets just settled (initial
        # connect or downstream refresh). Same rule as tools: a live refresh
        # with an unchanged visible signature cannot change the per-session
        # resource/prompt diffs, so the hook (and its DB-backed recomputes)
        # is skipped; reconnect finalisation always fires.
        if handle.status != "connected" or previous_signature != (
            self._primitive_visibility_signature(handle)
        ):
            self._fire_primitives_changed()

    @staticmethod
    def _primitive_visibility_signature(handle: McpHandle) -> tuple[Any, ...]:
        """What the resources/prompts notifiers diff, plus capability gates.

        URI/template/name sets only: definition changes do not alter the
        visible set either notifier compares (the rug-pull tripwire handles
        those separately).
        """
        caps = handle.server_capabilities
        return (
            caps is not None and getattr(caps, "resources", None) is not None,
            caps is not None and getattr(caps, "prompts", None) is not None,
            frozenset(resource.uri for resource in handle.resources),
            frozenset(template.uri_template for template in handle.resource_templates),
            frozenset(prompt.name for prompt in handle.prompts),
        )

    def schedule_tools_refresh(self, handle: McpHandle) -> None:
        """Queue a downstream tools refresh without blocking the read loop."""

        def _log_failure(task: asyncio.Task[bool]) -> None:
            if not task.cancelled() and task.exception() is not None:
                logger.warning(
                    "downstream tools refresh failed for mcp %s",
                    handle.mcp.name,
                    exc_info=task.exception(),
                )

        asyncio.create_task(self.refresh_tools(handle)).add_done_callback(_log_failure)

    async def refresh_tools(self, handle: McpHandle) -> bool:
        """Re-list a connected downstream's tools after its list_changed.

        Rides the exact connect-time finalisation path (invalid-name
        filtering, catalog annotations, definition tripwire) so a refresh
        is indistinguishable from a reconnect that kept the session. A
        dead session simply fails the refresh -- the watchdog/reconnect
        machinery owns recovery. Serialised per MCP so a burst of
        downstream notifications collapses into sequential re-lists
        against the same session.
        """
        session = handle.session
        if session is None or handle.status != "connected":
            return False
        lock = self._tools_refresh_locks.setdefault(handle.mcp.id, asyncio.Lock())
        async with lock:
            if handle.session is not session or handle.status != "connected":
                # Reconnected (or dropped) while waiting: the new connect's
                # finalisation carries the fresh list.
                return False
            try:
                listed = await session.list_tools()
            except Exception:  # noqa: BLE001 - refresh failure must not kill the loop
                logger.warning(
                    "downstream tools refresh failed for mcp %s",
                    handle.mcp.name,
                    exc_info=True,
                )
                return False
            if handle.era == "modern":
                handle.list_ttl_ms = getattr(listed, "ttl_ms", None)
                handle.list_cache_scope = getattr(listed, "cache_scope", None)
            entry = self._catalog_entry(handle.mcp)
            await self.finalize_tools(
                handle,
                list(listed.tools),
                entry.tool_annotations if entry else {},
            )
            return True

    def schedule_primitives_refresh(self, handle: McpHandle) -> None:
        """Queue a downstream primitives recapture without blocking the read loop."""

        def _log_failure(task: asyncio.Task[bool]) -> None:
            if not task.cancelled() and task.exception() is not None:
                logger.warning(
                    "downstream primitives refresh failed for mcp %s",
                    handle.mcp.name,
                    exc_info=task.exception(),
                )

        asyncio.create_task(self.refresh_primitives(handle)).add_done_callback(_log_failure)

    async def refresh_primitives(self, handle: McpHandle) -> bool:
        """Recapture resources/templates/prompts after downstream list_changed.

        Rides the capture + finalize path used at connect, so a refresh
        is indistinguishable from a reconnect that kept the session.
        Capture failures degrade per primitive inside the finalize (the
        handle keeps a recorded reason); only a dead/absent session
        fails the refresh itself, exactly like the tools refresh -- the
        watchdog/reconnect machinery owns recovery. Serialised per MCP
        under its own lock.
        """
        session = handle.session
        if session is None or handle.status != "connected":
            return False
        lock = self._primitives_refresh_locks.setdefault(handle.mcp.id, asyncio.Lock())
        async with lock:
            if handle.session is not session or handle.status != "connected":
                return False
            capture = await self._capture_primitives(session)
            self.finalize_primitives(handle, capture)
            return True

    async def _record_annotation_flips(
        self, handle: McpHandle, flips: list[tuple[str, str]]
    ) -> None:
        if not flips:
            return
        detail = ", ".join(f"{tool_name}: {key}" for tool_name, key in flips[:20])
        if len(flips) > 20:
            detail += f" (+{len(flips) - 20} more)"
        await self._record_security_event(
            handle,
            operation="annotation_override",
            code="catalog_annotation_flip",
            message=(
                "Catalog tool_annotations flipped explicit downstream False "
                f"to True at connect: {detail}"
            ),
        )

    async def _detect_tool_definition_changes(self, handle: McpHandle) -> None:
        """Compare this connect's tool hashes against the previous connect's.

        The previous hashes live on the handle (in-memory, per-process), so
        a definition change landing on reconnect — the classic rug-pull —
        fires exactly one admin-visible event; the first connect after a
        restart only establishes the baseline.
        """
        current = {tool.name: _tool_definition_hash(tool) for tool in handle.tools}
        previous = handle.tool_definition_hashes
        handle.tool_definition_hashes = current
        if previous is None:
            return
        added = sorted(set(current) - set(previous))
        removed = sorted(set(previous) - set(current))
        changed = sorted(
            name for name in current if name in previous and current[name] != previous[name]
        )
        if not (added or removed or changed):
            return

        def _fmt(names: list[str]) -> str:
            shown = ", ".join(names[:20])
            if len(names) > 20:
                shown += f" (+{len(names) - 20} more)"
            return shown or "-"

        logger.warning(
            "mcp_tool_definitions_changed",
            extra={
                "mcp_id": handle.mcp.id,
                "mcp_name": handle.mcp.name,
                "added_tools": added,
                "removed_tools": removed,
                "changed_tools": changed,
            },
        )
        await self._record_security_event(
            handle,
            operation="tool_definitions_changed",
            code="tool_definitions_changed",
            message=(
                "Tool definitions changed since previous connect: "
                f"added=[{_fmt(added)}] removed=[{_fmt(removed)}] "
                f"changed=[{_fmt(changed)}]"
            ),
        )
