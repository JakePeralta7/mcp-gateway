"""Golden parity: the tool surface and the error-code table never drift.

``tests/golden/tools.json`` pins every registered tool's input/output schema,
annotations and description; ``tests/golden/error_codes.json`` pins the MCP
error code produced for each client failure class. Both files are
deterministic (sorted keys, no timestamps).

Regenerate after an intentional tool-surface change::

    python tests/test_golden_parity.py
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

from mcp_gateway_client.errors import (
    ConfigurationError,
    PluginError,
    ProtocolError,
    TransportError,
    error_from_response,
)

from gateway_admin_mcp import helpers, runtime

GOLDEN_DIR = Path(__file__).resolve().parent / "golden"
TOOLS_GOLDEN = GOLDEN_DIR / "tools.json"
ERRORS_GOLDEN = GOLDEN_DIR / "error_codes.json"

ERROR_BODY = {
    "type": "about:blank",
    "title": "Demo problem",
    "detail": "demo message",
    "code": "demo_code",
    "request_id": "req-demo",
    "errors": [{"field": "name", "code": "invalid", "detail": "bad"}],
}
STATUSES = (400, 401, 403, 404, 409, 418, 422, 429, 500, 502, 503, 504)


def _clean(value: Any) -> Any:
    """Drop nulls recursively so a golden file only records real surface."""
    if isinstance(value, dict):
        return {key: _clean(item) for key, item in value.items() if item is not None}
    if isinstance(value, list):
        return [_clean(item) for item in value]
    return value


def tool_snapshot() -> dict[str, Any]:
    """Deterministic snapshot of every registered MCP tool."""
    runtime.set_read_only(False)
    runtime.set_token_write_scope(True)
    helpers.register_writes()
    snapshot: dict[str, Any] = {}
    for tool in asyncio.run(runtime.mcp.list_tools()):
        dumped = tool.model_dump(mode="json")
        snapshot[tool.name] = _clean(
            {
                "description": dumped.get("description"),
                "input_schema": dumped.get("input_schema"),
                "output_schema": dumped.get("output_schema"),
                "annotations": dumped.get("annotations"),
            }
        )
    return snapshot


def _client_error(status: int):
    return error_from_response(
        status=status,
        content=json.dumps(ERROR_BODY).encode("utf-8"),
        headers={},
        request_id="req-demo",
    )


def _read_only_error() -> runtime.GatewayAdminMcpError:
    runtime.set_read_only(True)
    try:
        runtime.ensure_writes_allowed()
    except runtime.GatewayAdminMcpError as error:
        return error
    finally:
        runtime.set_read_only(True)
    raise AssertionError("read-only mode did not block a write")


def _confirmation_error() -> runtime.GatewayAdminMcpError:
    try:
        runtime.require_confirm(False, "demo")
    except runtime.GatewayAdminMcpError as error:
        return error
    raise AssertionError("missing confirmation was accepted")


ERROR_CASES: dict[str, Any] = {
    **{str(status): (lambda status=status: _client_error(status)) for status in STATUSES},
    "transport": lambda: TransportError("connection refused"),
    "protocol": lambda: ProtocolError("bad body"),
    "configuration": lambda: ConfigurationError("bad url"),
    "plugin": lambda: PluginError("plugin failed", plugin_id="demo"),
    "value_error": lambda: ValueError("bad value"),
    "unexpected": lambda: RuntimeError("boom"),
    "read_only": _read_only_error,
    "confirmation": _confirmation_error,
}


def error_snapshot() -> dict[str, str]:
    """Deterministic snapshot of the coded error table."""
    return {key: runtime.error_code_for(make()) for key, make in ERROR_CASES.items()}


def _golden(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def _serialize_golden(value: Any) -> str:
    return json.dumps(value, indent=2, sort_keys=True) + "\n"


def test_tool_schemas_match_the_golden_snapshot() -> None:
    assert tool_snapshot() == _golden(TOOLS_GOLDEN)


def test_error_codes_match_the_golden_snapshot() -> None:
    assert error_snapshot() == _golden(ERRORS_GOLDEN)


def test_generated_golden_matches_committed_files_deterministically() -> None:
    assert _serialize_golden(tool_snapshot()) == TOOLS_GOLDEN.read_text(encoding="utf-8")
    assert _serialize_golden(error_snapshot()) == ERRORS_GOLDEN.read_text(encoding="utf-8")


def test_tool_snapshot_is_deterministic() -> None:
    committed = TOOLS_GOLDEN.read_text(encoding="utf-8")
    assert _serialize_golden(tool_snapshot()) == committed
    assert _serialize_golden(tool_snapshot()) == committed


def test_error_snapshot_is_deterministic() -> None:
    committed = _golden(ERRORS_GOLDEN)
    snapshot = error_snapshot()
    assert set(snapshot) == set(ERROR_CASES)
    assert set(committed) == set(ERROR_CASES)
    assert snapshot == committed
    assert _serialize_golden(snapshot) == ERRORS_GOLDEN.read_text(encoding="utf-8")


def test_no_timestamp_like_fields_in_the_golden_snapshot() -> None:
    def keys(value: Any):
        if isinstance(value, dict):
            for key, item in value.items():
                yield key
                yield from keys(item)
        elif isinstance(value, list):
            for item in value:
                yield from keys(item)

    forbidden = {"timestamp", "generated_at", "time", "duration_ms"}
    assert not forbidden & set(keys(_golden(TOOLS_GOLDEN)))
    assert not forbidden & set(keys(_golden(ERRORS_GOLDEN)))


def test_every_registered_tool_carries_annotations() -> None:
    for name, entry in tool_snapshot().items():
        annotations = entry.get("annotations")
        assert annotations, name
        assert isinstance(annotations.get("read_only_hint"), bool), name


if __name__ == "__main__":
    GOLDEN_DIR.mkdir(parents=True, exist_ok=True)
    TOOLS_GOLDEN.write_text(
        _serialize_golden(tool_snapshot()),
        encoding="utf-8",
        newline="\n",
    )
    ERRORS_GOLDEN.write_text(
        _serialize_golden(error_snapshot()),
        encoding="utf-8",
        newline="\n",
    )
    print(f"wrote {TOOLS_GOLDEN} and {ERRORS_GOLDEN}")
