"""Connect-time capture and finalisation for downstream MCP sessions.

Stage 1 of the OOP-13 ``McpConnectionRunner`` split: owning the post-connect
tool/primitive finalisation and the rug-pull tripwires so ``McpManager`` stays
a facade. Connection establishment and ``_run`` orchestration remain in the
manager for later slices.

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

import hashlib
import json
import logging
from collections.abc import Callable
from typing import Any, Protocol

from mcp.types import Tool

from mcp_gateway.mcps.filtering import (
    apply_catalog_annotations,
    filter_invalid_tool_names,
    filter_namespaceable_resources,
    filter_namespaceable_templates,
    filter_prompts,
)
from mcp_gateway.mcps.handle import McpHandle
from mcp_gateway.mcps.primitives import PrimitivesCapture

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
    ) -> None:
        self._fire_tools_changed = fire_tools_changed
        self._fire_primitives_changed = fire_primitives_changed
        self._record_security_event = record_security_event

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
        handle.tools = valid
        await self._record_annotation_flips(handle, flips)
        await self._detect_tool_definition_changes(handle)
        # The handle's visible tool set just settled (initial connect or
        # downstream refresh): let per-session diffing see it.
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
        # connect or downstream refresh): let per-session diffing see them.
        self._fire_primitives_changed()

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
        a definition change landing on reconnect -- the classic rug-pull --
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
