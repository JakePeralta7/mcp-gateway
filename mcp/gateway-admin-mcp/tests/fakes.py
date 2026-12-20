"""Test doubles for the client seam (no network)."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from typing import Any

from mcp_gateway_client.executor import OperationResult

from gateway_admin_mcp.server import Settings


@dataclass
class RecordedCall:
    """One call recorded by the fake client."""

    operation_id: str
    path_params: dict[str, Any]
    query: dict[str, Any]
    body: Any
    request_id: str | None


@dataclass
class FakeClient:
    """Records operation calls and returns scripted outcomes (no network).

    A response value may be an ``OperationResult``, plain JSON data, or an
    exception to raise. Unknown operations return an empty object.
    """

    responses: dict[str, Any] = field(default_factory=dict)
    calls: list[RecordedCall] = field(default_factory=list)

    def execute(
        self,
        operation_id: str,
        *,
        path_params: Mapping[str, Any] | None = None,
        query: Mapping[str, Any] | None = None,
        body: Any = None,
        request_id: str | None = None,
    ) -> OperationResult:
        self.calls.append(
            RecordedCall(operation_id, dict(path_params or {}), dict(query or {}), body, request_id)
        )
        outcome = self.responses.get(operation_id, {})
        if isinstance(outcome, BaseException):
            raise outcome
        if isinstance(outcome, OperationResult):
            return outcome if outcome.request_id else replace(outcome, request_id=request_id)
        return OperationResult(
            operation_id=operation_id,
            status=200,
            data=outcome,
            headers={},
            request_id=request_id,
            attempts=1,
        )


def result(
    data: Any = None, *, status: int = 200, request_id: str | None = "req-fake"
) -> OperationResult:
    """Build an OperationResult for a scripted response."""
    return OperationResult(
        operation_id="scripted",
        status=status,
        data=data,
        headers={},
        request_id=request_id,
        attempts=1,
    )


def make_settings(**overrides: Any) -> Settings:
    """Build Settings with test defaults (fake token, no real secrets)."""
    from pydantic import SecretStr

    values: dict[str, Any] = {
        "url": "https://gateway.invalid",
        "api_token": SecretStr("mcpapi_fake-token"),
        "timeout": 30.0,
        "read_only": False,
        "token_write_scope": True,
        "max_rows": 100,
    }
    values.update(overrides)
    return Settings(**values)


__all__ = ["FakeClient", "RecordedCall", "make_settings", "result"]
