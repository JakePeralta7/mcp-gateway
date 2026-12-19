"""Parity ratchets for the tool and prompt namespace codecs.

Both codecs live in `mcps/primitives.py`; this module pins that they agree on
the shared wire format and on the edge cases that used to diverge while the
gatekeeper kept a second copy.
"""

from __future__ import annotations

import pytest

from mcp_gateway.mcps.filtering import _invalid_tool_name_reason
from mcp_gateway.mcps.primitives import (
    MAX_NAMESPACED_TOOL_NAME_LEN,
    namespace_prompt_name,
    namespace_tool_name,
    parse_namespaced_prompt_name,
    parse_namespaced_tool_name,
)


@pytest.mark.parametrize(
    ("ws_slug", "mcp_slug", "tool_name"),
    [
        ("ws", "alpha", "echo"),
        ("a1", "b-2", "tool__with__seps"),
        ("ws", "mcp", ""),
    ],
)
def test_tool_and_prompt_formatters_share_the_wire_format(
    ws_slug: str, mcp_slug: str, tool_name: str
) -> None:
    assert namespace_tool_name(ws_slug, mcp_slug, tool_name) == namespace_prompt_name(
        ws_slug, mcp_slug, tool_name
    )


@pytest.mark.parametrize(
    "name",
    ["ws__alpha__echo", "a1__b-2__tool__with__seps", "ws__mcp__a__b"],
)
def test_wellformed_names_parse_identically(name: str) -> None:
    parsed_tool = parse_namespaced_tool_name(name)
    parsed_prompt = parse_namespaced_prompt_name(name)
    assert parsed_tool is not None
    assert parsed_prompt is not None
    assert (parsed_tool.ws_slug, parsed_tool.mcp_slug, parsed_tool.original_name) == (
        parsed_prompt.ws_slug,
        parsed_prompt.mcp_slug,
        parsed_prompt.original_name,
    )


@pytest.mark.parametrize("name", ["ws__mcp__", "ws\n__mcp__tool"])
def test_edge_cases_agree(name: str) -> None:
    # Formerly KNOWN GAPs while the gatekeeper kept a second codec: it
    # accepted an empty tool name and a slug ending in a newline.
    assert parse_namespaced_tool_name(name) is None
    assert parse_namespaced_prompt_name(name) is None


def test_length_limit_constant_is_128() -> None:
    assert MAX_NAMESPACED_TOOL_NAME_LEN == 128


def test_namespaced_length_limit_is_the_formatter_length() -> None:
    for n in (118, 119, 120):
        name = "a" * n
        accepted = _invalid_tool_name_reason(name, "ws", "mcp") is None
        within_budget = len(namespace_tool_name("ws", "mcp", name)) <= MAX_NAMESPACED_TOOL_NAME_LEN
        assert accepted == within_budget, n
    # ws + mcp + two separators is 9 chars: 119 is exactly 128, 120 is 129.
    assert _invalid_tool_name_reason("a" * 119, "ws", "mcp") is None
    reason = _invalid_tool_name_reason("a" * 120, "ws", "mcp")
    assert reason is not None
    assert "129 chars" in reason
    assert "128-char limit" in reason


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("A.b_c-d09", True),
        ("", False),
        ("a b", False),
        ("a/b", False),
        ("é", False),
        ("a\nb", False),
    ],
)
def test_downstream_charset_matches_sep986(name: str, expected: bool) -> None:
    assert (_invalid_tool_name_reason(name, "ws", "mcp") is None) is expected
