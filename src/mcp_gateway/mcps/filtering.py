"""Pure filtering/annotation helpers for MCP primitives.

Extracted from McpManager (OOP-13 F1): no manager state, DB or runtime
access - just the fail-closed primitive filters, downstream tool-name
validation and the catalog annotation overlay.
"""

from __future__ import annotations

import logging
import re

from mcp.types import Prompt, Resource, ResourceTemplate, Tool, ToolAnnotations

from mcp_gateway.mcps.primitives import (
    MAX_NAMESPACED_TOOL_NAME_LEN,
    is_namespaceable_uri,
    namespace_tool_name,
)
from mcp_gateway.mcps.tool_annotations import apply_annotations, false_to_true_flips

logger = logging.getLogger(__name__)

# Downstream tool-name charset per SEP-986 (mirrored by the SDK's
# mcp.shared.tool_name_validation): the installed mcp.types.Tool
# accepts any string, so the gateway must validate itself before a name
# this untrusted is embedded in the {ws}__{mcp}__{tool} namespace.
_DOWNSTREAM_TOOL_NAME_RE = re.compile(r"[A-Za-z0-9._-]{1,128}")


def _invalid_tool_name_reason(tool_name: str, ws_slug: str, slug: str) -> str | None:
    """Why tool_name cannot be namespaced safely, or None when it can."""
    if not _DOWNSTREAM_TOOL_NAME_RE.fullmatch(tool_name):
        return (
            f"downstream tool name {tool_name!r} is empty, over 128 chars, or "
            "contains characters outside [A-Za-z0-9._-]"
        )
    namespaced_len = len(namespace_tool_name(ws_slug, slug, tool_name))
    if namespaced_len > MAX_NAMESPACED_TOOL_NAME_LEN:
        return (
            f"namespaced tool name for {tool_name!r} is {namespaced_len} chars, "
            f"over the {MAX_NAMESPACED_TOOL_NAME_LEN}-char limit"
        )
    return None


def filter_namespaceable_resources(
    *, mcp_id: int, mcp_name: str, resources: list[Resource]
) -> list[Resource]:
    """Drop schemeless/duplicate resource URIs (fail-closed per item)."""
    valid: list[Resource] = []
    seen: set[str] = set()
    for resource in resources:
        if not is_namespaceable_uri(resource.uri):
            logger.warning(
                "invalid_resource_uri_skipped",
                extra={
                    "mcp_id": mcp_id,
                    "mcp_name": mcp_name,
                    "resource_uri": resource.uri,
                    "reason": "resource URI has no parseable scheme: prefix",
                },
            )
            continue
        if resource.uri in seen:
            continue
        seen.add(resource.uri)
        valid.append(resource)
    return valid


def filter_namespaceable_templates(
    *, mcp_id: int, mcp_name: str, templates: list[ResourceTemplate]
) -> list[ResourceTemplate]:
    """Drop schemeless/duplicate template URIs (fail-closed per item)."""
    valid: list[ResourceTemplate] = []
    seen: set[str] = set()
    for template in templates:
        if not is_namespaceable_uri(template.uri_template):
            logger.warning(
                "invalid_resource_template_skipped",
                extra={
                    "mcp_id": mcp_id,
                    "mcp_name": mcp_name,
                    "resource_uri_template": template.uri_template,
                    "reason": "resource template URI has no parseable scheme: prefix",
                },
            )
            continue
        if template.uri_template in seen:
            continue
        seen.add(template.uri_template)
        valid.append(template)
    return valid


def filter_prompts(*, mcp_id: int, mcp_name: str, prompts: list[Prompt]) -> list[Prompt]:
    """Drop empty/duplicate prompt names (fail-closed per item)."""
    valid: list[Prompt] = []
    seen: set[str] = set()
    for prompt in prompts:
        if not prompt.name:
            logger.warning(
                "invalid_prompt_name_skipped",
                extra={
                    "mcp_id": mcp_id,
                    "mcp_name": mcp_name,
                    "prompt_name": prompt.name,
                    "reason": "prompt name is empty",
                },
            )
            continue
        if prompt.name in seen:
            continue
        seen.add(prompt.name)
        valid.append(prompt)
    return valid


def filter_invalid_tool_names(
    *,
    ws_slug: str,
    slug: str,
    mcp_id: int,
    mcp_name: str,
    tools: list[Tool],
) -> list[Tool]:
    """Drop tools whose names cannot be namespaced safely (fail-closed per tool)."""
    valid: list[Tool] = []
    for tool in tools:
        reason = _invalid_tool_name_reason(tool.name, ws_slug, slug)
        if reason is not None:
            logger.warning(
                "invalid_tool_name_skipped",
                extra={
                    "mcp_id": mcp_id,
                    "mcp_name": mcp_name,
                    "tool_name": tool.name,
                    "reason": reason,
                },
            )
            continue
        valid.append(tool)
    return valid


def apply_catalog_annotations(
    *,
    mcp_id: int,
    mcp_name: str,
    tools: list[Tool],
    catalog_annotations: dict[str, dict[str, bool]],
) -> list[tuple[str, str]]:
    """Overlay catalog annotations; return (tool, key) False->True flips."""
    flips: list[tuple[str, str]] = []
    if not catalog_annotations:
        return flips
    for tool in tools:
        ann = catalog_annotations.get(tool.name, catalog_annotations.get("default"))
        if not ann:
            continue
        if tool.annotations is None:
            tool.annotations = ToolAnnotations(**ann)  # type: ignore[arg-type]
        else:
            for key in false_to_true_flips(tool.annotations, ann):
                flips.append((tool.name, key))
                logger.warning(
                    "catalog_annotation_override_flip",
                    extra={
                        "mcp_id": mcp_id,
                        "mcp_name": mcp_name,
                        "tool_name": tool.name,
                        "annotation": key,
                    },
                )
            apply_annotations(tool.annotations, ann)
    return flips
