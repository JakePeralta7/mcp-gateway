"""Parity ratchets for the two tool/prompt namespace codecs.

Every assertion here characterizes mcp-gateway `main` @ 6de5d13. The cases
marked **KNOWN GAP** deliberately pin today's divergence between the tool
codec in `proxy/gatekeeper.py` and the prompt codec in `mcps/primitives.py`;
when the tool namespace codec moves into `mcps/primitives.py` those cases
must flip to agreement (that rewrite is the ratchet working, not a failure).
"""

from __future__ import annotations

import pytest

from mcp_gateway.mcps.filtering import _MAX_NAMESPACED_TOOL_NAME_LEN, _invalid_tool_name_reason
from mcp_gateway.mcps.primitives import namespace_prompt_name, parse_namespaced_prompt_name
from mcp_gateway.proxy.gatekeeper import _gateway_tool_name, _parse_tool_name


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
    assert _gateway_tool_name(ws_slug, mcp_slug, tool_name) == namespace_prompt_name(
        ws_slug, mcp_slug, tool_name
    )


@pytest.mark.parametrize(
    "name",
    ["ws__alpha__echo", "a1__b-2__tool__with__seps", "ws__mcp__a__b"],
)
def test_wellformed_names_parse_identically(name: str) -> None:
    parsed_tool = _parse_tool_name(name)
    parsed_prompt = parse_namespaced_prompt_name(name)
    assert parsed_tool is not None
    assert parsed_prompt is not None
    assert parsed_tool == (
        parsed_prompt.ws_slug,
        parsed_prompt.mcp_slug,
        parsed_prompt.original_name,
    )


def test_empty_remainder_known_gap() -> None:
    # KNOWN GAP: the prompt codec rejects an empty original name, the tool codec does not.
    assert _parse_tool_name("ws__mcp__") == ("ws", "mcp", "")
    assert parse_namespaced_prompt_name("ws__mcp__") is None


def test_trailing_newline_slug_known_gap() -> None:
    # KNOWN GAP: gatekeeper uses SLUG_PATTERN.match and Python's "$" also matches
    # before a final newline; primitives uses _SLUG_RE.fullmatch.
    assert _parse_tool_name("ws\n__mcp__tool") == ("ws\n", "mcp", "tool")
    assert parse_namespaced_prompt_name("ws\n__mcp__tool") is None


def test_length_limit_constant_is_128() -> None:
    assert _MAX_NAMESPACED_TOOL_NAME_LEN == 128


def test_namespaced_length_limit_is_the_formatter_length() -> None:
    for n in (118, 119, 120):
        name = "a" * n
        accepted = _invalid_tool_name_reason(name, "ws", "mcp") is None
        within_budget = len(_gateway_tool_name("ws", "mcp", name)) <= _MAX_NAMESPACED_TOOL_NAME_LEN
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
