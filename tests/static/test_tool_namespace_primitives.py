"""Canonical tool namespace codec in mcps/primitives.py (OOP-16 F5 stage 1).

Service-free: no database, Docker or network.
"""

from __future__ import annotations

import pytest

from mcp_gateway.mcps.primitives import (
    MAX_NAMESPACED_TOOL_NAME_LEN,
    ParsedToolName,
    namespace_tool_name,
    parse_namespaced_tool_name,
)


@pytest.mark.parametrize(
    ("ws_slug", "mcp_slug", "tool_name"),
    [
        ("ws", "alpha", "echo"),
        ("a1", "b-2", "tool__with__seps"),
        ("ws", "mcp", "UPPER.case_dots-and-dashes"),
    ],
)
def test_tool_codec_round_trips(ws_slug: str, mcp_slug: str, tool_name: str) -> None:
    parsed = parse_namespaced_tool_name(namespace_tool_name(ws_slug, mcp_slug, tool_name))
    assert parsed == ParsedToolName(ws_slug=ws_slug, mcp_slug=mcp_slug, original_name=tool_name)


def test_parse_splits_on_the_first_two_separators() -> None:
    parsed = parse_namespaced_tool_name("ws__mcp__a__b")
    assert parsed is not None
    assert parsed.original_name == "a__b"


@pytest.mark.parametrize("name", ["", "ws", "ws__mcp", "tool_only"])
def test_parse_rejects_missing_parts(name: str) -> None:
    assert parse_namespaced_tool_name(name) is None


@pytest.mark.parametrize(
    "name",
    [
        "WS__mcp__tool",
        "ws__MCP__tool",
        "ws\n__mcp__tool",
        "ws__mcp\n__tool",
        "ws __mcp__tool",
        "é__mcp__tool",
    ],
)
def test_parse_rejects_invalid_slugs(name: str) -> None:
    assert parse_namespaced_tool_name(name) is None


def test_parse_rejects_empty_original_name() -> None:
    assert parse_namespaced_tool_name("ws__mcp__") is None


def test_parsed_tool_name_is_frozen() -> None:
    parsed = parse_namespaced_tool_name("ws__mcp__tool")
    assert parsed is not None
    with pytest.raises(AttributeError):
        parsed.ws_slug = "other"  # type: ignore[misc]


def test_namespaced_length_limit_is_128() -> None:
    assert MAX_NAMESPACED_TOOL_NAME_LEN == 128


def test_formatter_length_accounts_for_slugs_and_separators() -> None:
    # ws + mcp + two "__" separators is 9 chars: 119 + 9 == 128.
    assert len(namespace_tool_name("ws", "mcp", "a" * 119)) == MAX_NAMESPACED_TOOL_NAME_LEN
    assert len(namespace_tool_name("ws", "mcp", "a" * 120)) == MAX_NAMESPACED_TOOL_NAME_LEN + 1
