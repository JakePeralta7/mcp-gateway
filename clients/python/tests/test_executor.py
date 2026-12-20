"""Executor behaviour over a fake transport: success, errors, retries, secrets."""

from __future__ import annotations

import json

import pytest

from mcp_gateway_client.errors import (
    AuthenticationError,
    ConfigurationError,
    ConflictError,
    NotFoundError,
    PermissionDeniedError,
    ProtocolError,
    RateLimitedError,
    ServerError,
    TransportError,
    ValidationFailedError,
)
from mcp_gateway_client.executor import SyncExecutor
from mcp_gateway_client.models import GroupOut, WorkspaceIn
from mcp_gateway_client.operations import default_registry
from mcp_gateway_client.plugins.base import PluginChain
from mcp_gateway_client.plugins.builtin import AuthPlugin, RedactionPlugin
from mcp_gateway_client.retry import RetryPolicy
from mcp_gateway_client.testing import FakeTransport, make_problem, make_response

TOKEN = "mcpapi_0123456789abcdef0123456789abcdef"
BASE_URL = "https://gateway.example/api/v1"

GROUP = {
    "id": 1,
    "name": "platform",
    "slug": "platform",
    "created_at": "2026-01-01T00:00:00Z",
    "updated_at": "2026-01-01T00:00:00Z",
}
WORKSPACE = {
    "id": 1,
    "name": "default",
    "slug": "default",
    "created_at": "2026-01-01T00:00:00Z",
    "updated_at": "2026-01-01T00:00:00Z",
}


def _executor(
    transport: FakeTransport,
    *,
    retry: RetryPolicy | None = None,
) -> SyncExecutor:
    from pydantic import SecretStr

    chain = PluginChain.build([AuthPlugin(SecretStr(TOKEN)), RedactionPlugin(secrets=[TOKEN])])
    return SyncExecutor(
        transport,
        registry=default_registry(),
        base_url=BASE_URL,
        chain=chain,
        retry=retry or RetryPolicy(max_attempts=1),
        sleep=lambda _seconds: None,
    )


def _no_retry() -> RetryPolicy:
    return RetryPolicy(max_attempts=1)


def test_success_returns_the_typed_model() -> None:
    transport = FakeTransport([make_response(200, GROUP, headers={"x-request-id": "req-1"})])
    result = _executor(transport).execute("getAdminGroupsByGroupId", path_params={"group_id": 1})
    assert isinstance(result.data, GroupOut)
    assert result.data.name == "platform"
    assert result.operation_id == "getAdminGroupsByGroupId"
    assert result.status == 200
    assert result.request_id == "req-1"
    assert result.attempts == 1
    assert result.plugin_issues == ()


def test_list_root_model_unwraps_the_array() -> None:
    transport = FakeTransport([make_response(200, [GROUP, GROUP])])
    result = _executor(transport).execute("getAdminGroups")
    assert result.data is not None
    assert [item.name for item in result.data.root] == ["platform", "platform"]


def test_204_has_no_data() -> None:
    transport = FakeTransport([make_response(204)])
    result = _executor(transport).execute(
        "deleteAdminPoliciesByPolicyId", path_params={"policy_id": 1}
    )
    assert result.status == 204
    assert result.data is None


def test_free_form_object_is_returned_as_a_mapping() -> None:
    transport = FakeTransport([make_response(200, {"hits": 3, "misses": 1})])
    result = _executor(transport).execute("getAdminCache", query={"workspace_id": 1})
    assert result.data == {"hits": 3, "misses": 1}


def test_authentication_error_preserves_the_envelope() -> None:
    transport = FakeTransport(
        [
            make_problem(
                401,
                code="authentication_failed",
                detail="invalid token",
                request_id="req-401",
            )
        ]
    )
    with pytest.raises(AuthenticationError) as caught:
        _executor(transport).execute("getMe")
    error = caught.value
    assert error.code == "authentication_failed"
    assert error.message == "invalid token"
    assert error.request_id == "req-401"
    assert error.status == 401


@pytest.mark.parametrize(
    ("status", "expected"),
    [
        (403, PermissionDeniedError),
        (404, NotFoundError),
        (409, ConflictError),
        (422, ValidationFailedError),
        (429, RateLimitedError),
        (500, ServerError),
    ],
)
def test_problem_statuses_map_to_the_typed_hierarchy(status: int, expected: type) -> None:
    transport = FakeTransport([make_problem(status, code="some_code")])
    with pytest.raises(expected):
        _executor(transport).execute("getMe")


def test_retries_a_safe_method_after_a_transient_status() -> None:
    transport = FakeTransport([make_problem(503, code="unavailable"), make_response(200, GROUP)])
    executor = _executor(transport, retry=RetryPolicy(max_attempts=2, base=0.001, cap=0.001))
    result = executor.execute("getAdminGroupsByGroupId", path_params={"group_id": 1})
    assert result.attempts == 2
    assert len(transport.requests) == 2


def test_never_retries_an_unsafe_method() -> None:
    transport = FakeTransport(
        [make_problem(503, code="unavailable"), make_response(201, WORKSPACE)]
    )
    executor = _executor(transport, retry=RetryPolicy(max_attempts=2, base=0.001, cap=0.001))
    with pytest.raises(ServerError):
        executor.execute("postAdminWorkspaces", body=WorkspaceIn(name="x"))
    assert len(transport.requests) == 1


def test_retries_a_safe_method_after_a_transport_error() -> None:
    transport = FakeTransport([ConnectionError("connection reset"), make_response(200, GROUP)])
    executor = _executor(transport, retry=RetryPolicy(max_attempts=2, base=0.001, cap=0.001))
    result = executor.execute("getAdminGroupsByGroupId", path_params={"group_id": 1})
    assert result.attempts == 2


def test_transport_error_on_unsafe_method_is_not_retried() -> None:
    transport = FakeTransport([ConnectionError("connection reset")])
    executor = _executor(transport, retry=RetryPolicy(max_attempts=2, base=0.001, cap=0.001))
    with pytest.raises(TransportError):
        executor.execute("postAdminWorkspaces", body=WorkspaceIn(name="x"))
    assert len(transport.requests) == 1


def test_the_token_is_redacted_from_error_details() -> None:
    transport = FakeTransport(
        [
            make_problem(
                401,
                code="authentication_failed",
                detail=f"token {TOKEN} is not accepted",
            )
        ]
    )
    with pytest.raises(AuthenticationError) as caught:
        _executor(transport).execute("getMe")
    for rendered in (str(caught.value), repr(caught.value)):
        assert TOKEN not in rendered
        assert "[REDACTED]" in rendered


def test_token_shaped_values_are_redacted_even_when_not_configured() -> None:
    # Not the configured fixture token: only the mcpapi_ pattern catches it.
    pattern_token = "mcpapi_ABCDEFGHIJKLMNOPQRSTUVWXYZ012345"
    transport = FakeTransport(
        [make_problem(401, code="authentication_failed", detail=f"token {pattern_token} rejected")]
    )
    with pytest.raises(AuthenticationError) as caught:
        _executor(transport).execute("getMe")
    for rendered in (str(caught.value), repr(caught.value)):
        assert pattern_token not in rendered
        assert "[REDACTED]" in rendered


def test_the_token_is_in_the_header_but_not_the_request_repr() -> None:
    transport = FakeTransport([make_response(200, {"columns": []})])
    _executor(transport).execute("getAdminAuditColumns")
    request = transport.requests[0]
    assert request.headers["Authorization"] == f"Bearer {TOKEN}"
    assert TOKEN not in repr(request)


def test_path_parameters_are_percent_encoded() -> None:
    transport = FakeTransport([make_response(200, GROUP)])
    _executor(transport).execute("getAdminGroupsByGroupId", path_params={"group_id": "a/b c"})
    assert transport.requests[0].url.endswith("/admin/groups/a%2Fb%20c")


def test_query_values_are_encoded_and_none_is_skipped() -> None:
    transport = FakeTransport([make_response(200, {"items": [], "total": 0, "status_counts": {}})])
    _executor(transport).execute(
        "getAdminAudit",
        query={"limit": 5, "status": "error", "mcp_id": [1, 2], "active": True, "skip": None},
    )
    url = transport.requests[0].url
    assert "limit=5" in url
    assert "status=error" in url
    assert "mcp_id=1&mcp_id=2" in url
    assert "active=true" in url
    assert "skip" not in url


def test_body_serialization_excludes_unset_fields() -> None:
    transport = FakeTransport([make_response(201, WORKSPACE)])
    _executor(transport).execute("postAdminWorkspaces", body=WorkspaceIn(name="only-name"))
    content = json.loads(transport.requests[0].content or b"{}")
    assert content == {"name": "only-name"}
    assert transport.requests[0].headers["Content-Type"] == "application/json"


def test_unknown_operation_is_a_configuration_error() -> None:
    with pytest.raises(ConfigurationError, match="unknown operation id"):
        _executor(FakeTransport()).execute("nope")


def test_missing_path_parameter_is_a_configuration_error() -> None:
    with pytest.raises(ConfigurationError, match="missing path parameter"):
        _executor(FakeTransport()).execute("getAdminGroupsByGroupId")


def test_unexpected_path_parameter_is_a_configuration_error() -> None:
    with pytest.raises(ConfigurationError, match="unexpected path parameter"):
        _executor(FakeTransport()).execute("getMe", path_params={"group_id": 1})


def test_response_that_does_not_match_the_model_is_a_protocol_error() -> None:
    transport = FakeTransport([make_response(200, {"id": "not-an-int"})])
    with pytest.raises(ProtocolError):
        _executor(transport).execute("getAdminGroupsByGroupId", path_params={"group_id": 1})


def test_204_with_a_body_is_a_protocol_error() -> None:
    transport = FakeTransport([make_response(204, {"unexpected": True})])
    with pytest.raises(ProtocolError):
        _executor(transport).execute("deleteAdminPoliciesByPolicyId", path_params={"policy_id": 1})


def test_empty_body_for_a_modelled_response_is_a_protocol_error() -> None:
    transport = FakeTransport([make_response(200)])
    with pytest.raises(ProtocolError):
        _executor(transport).execute("getAdminGroupsByGroupId", path_params={"group_id": 1})
