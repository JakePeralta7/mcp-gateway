"""Runtime: coded error table, envelope preservation and the write/confirm gates."""

from __future__ import annotations

import json
from typing import Any

import pytest
from mcp_gateway_client.errors import (
    ConfigurationError,
    PluginError,
    ProtocolError,
    TransportError,
    error_from_response,
)

from gateway_admin_mcp import runtime


def problem(
    status: int,
    *,
    code: str = "demo_code",
    detail: str = "demo message",
    errors: list[dict[str, str]] | None = None,
    blockers: list[str] | None = None,
    request_id: str | None = None,
) -> bytes:
    payload: dict[str, Any] = {
        "type": "about:blank",
        "title": "Demo problem",
        "status": status,
        "detail": detail,
        "code": code,
    }
    if errors is not None:
        payload["errors"] = errors
    if blockers is not None:
        payload["blockers"] = blockers
    if request_id is not None:
        payload["request_id"] = request_id
    return json.dumps(payload).encode("utf-8")


def client_error(status: int, **kwargs: Any):
    return error_from_response(
        status=status,
        content=problem(status, **kwargs),
        headers={},
        request_id="hdr-request-id",
    )


@pytest.mark.parametrize(
    ("status", "expected"),
    [
        (400, "INVALID_INPUT"),
        (401, "AUTH_FAILED"),
        (403, "FORBIDDEN"),
        (404, "NOT_FOUND"),
        (409, "CONFLICT"),
        (418, "UPSTREAM_ERROR"),
        (422, "INVALID_INPUT"),
        (429, "RATE_LIMITED"),
        (500, "UPSTREAM_ERROR"),
        (502, "UPSTREAM_ERROR"),
        (503, "UPSTREAM_ERROR"),
        (504, "UPSTREAM_ERROR"),
    ],
)
def test_http_status_maps_to_the_coded_table(status: int, expected: str) -> None:
    assert runtime.error_code_for(client_error(status)) == expected


def test_non_http_errors_map_to_the_coded_table() -> None:
    assert runtime.error_code_for(TransportError("offline")) == "UPSTREAM_ERROR"
    assert runtime.error_code_for(ProtocolError("bad body")) == "UPSTREAM_ERROR"
    assert runtime.error_code_for(ConfigurationError("bad url")) == "CONFIG_ERROR"
    assert runtime.error_code_for(PluginError("plugin failed", plugin_id="x")) == "INTERNAL_ERROR"
    assert runtime.error_code_for(ValueError("bad input")) == "INVALID_INPUT"
    assert runtime.error_code_for(RuntimeError("boom")) == "INTERNAL_ERROR"


def test_read_only_and_confirmation_codes() -> None:
    runtime.set_read_only(True)
    with pytest.raises(runtime.GatewayAdminMcpError) as read_only:
        runtime.ensure_writes_allowed()
    assert read_only.value.code == "READ_ONLY"
    assert runtime.error_code_for(read_only.value) == "READ_ONLY"

    runtime.set_read_only(False)
    runtime.set_token_write_scope(False)
    with pytest.raises(runtime.GatewayAdminMcpError) as no_scope:
        runtime.ensure_writes_allowed()
    assert no_scope.value.code == "READ_ONLY"

    with pytest.raises(runtime.GatewayAdminMcpError) as confirm:
        runtime.require_confirm(False, "delete_thing")
    assert confirm.value.code == "CONFIRMATION_REQUIRED"
    assert runtime.error_code_for(confirm.value) == "CONFIRMATION_REQUIRED"


def test_problem_envelope_fields_are_preserved() -> None:
    error = runtime.error_from_client(
        client_error(
            409,
            code="revision_conflict",
            detail="stale revision",
            errors=[{"field": "name", "code": "invalid", "detail": "too long"}],
            blockers=["mcp is busy"],
            request_id="req-9",
        )
    )
    assert error.code == "CONFLICT"
    assert error.problem_code == "revision_conflict"
    assert error.request_id == "req-9"
    assert error.errors[0].field == "name"
    assert error.blockers == ("mcp is busy",)
    rendered = str(error)
    assert "revision_conflict" in rendered
    assert "req-9" in rendered
    assert "name: too long" in rendered

    assert error.code != "demo_code"
    assert error.message == "stale revision"


def test_read_only_guard_error_wrapped_by_the_plugin_chain_maps_back() -> None:
    guard_error = runtime.GatewayAdminMcpError("READ_ONLY", "writes are disabled")
    plugin_error = PluginError("plugin 'read_only_guard' failed", plugin_id="read_only_guard")
    plugin_error.__cause__ = guard_error
    assert runtime.error_code_for(plugin_error) == "READ_ONLY"
    assert runtime.error_from_client(plugin_error) is guard_error


def test_gateway_errors_maps_and_resets_the_correlation_id() -> None:
    seen: dict[str, Any] = {}

    @runtime.gateway_errors
    def sample(fail: bool) -> str:
        seen["cid"] = runtime.get_correlation_id()
        if fail:
            raise client_error(403, detail="forbidden")
        return "ok"

    assert sample(False) == "ok"
    assert isinstance(seen["cid"], str) and len(seen["cid"]) == 12
    assert runtime.get_correlation_id() is None

    with pytest.raises(runtime.GatewayAdminMcpError) as caught:
        sample(True)
    assert caught.value.code == "FORBIDDEN"
    assert runtime.get_correlation_id() is None


def test_gateway_errors_wraps_value_and_unexpected_errors() -> None:
    @runtime.gateway_errors
    def value_error() -> None:
        raise ValueError("bad value")

    @runtime.gateway_errors
    def unexpected() -> None:
        raise RuntimeError("boom")

    with pytest.raises(runtime.GatewayAdminMcpError) as value:
        value_error()
    assert value.value.code == "INVALID_INPUT"

    with pytest.raises(runtime.GatewayAdminMcpError) as crash:
        unexpected()
    assert crash.value.code == "INTERNAL_ERROR"
    assert "RuntimeError" in str(crash.value)


def test_missing_client_fails_closed() -> None:
    runtime.set_client(None)
    with pytest.raises(runtime.GatewayAdminMcpError) as caught:
        runtime.get_client()
    assert caught.value.code == "CONFIG_ERROR"


def test_annotation_constants():
    assert runtime.READ_ONLY.read_only_hint is True
    assert runtime.READ_ONLY.destructive_hint is False
    assert runtime.WRITE_SAFE.read_only_hint is False
    assert runtime.WRITE_SAFE.destructive_hint is False
    assert runtime.WRITE_DESTRUCTIVE.destructive_hint is True
