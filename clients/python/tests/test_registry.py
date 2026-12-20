"""Registry validation and the ``--check`` CLI."""

from __future__ import annotations

from dataclasses import replace

import pytest

from mcp_gateway_client.errors import ConfigurationError
from mcp_gateway_client.operations import OPERATIONS, default_registry
from mcp_gateway_client.registry import Operation, OperationRegistry, Scope, main


def test_default_registry_is_valid() -> None:
    registry = default_registry()
    registry.validate()
    assert len(registry) == len(OPERATIONS) == 57
    assert len(set(registry.ids())) == len(registry)


def test_duplicate_ids_are_rejected() -> None:
    registry = OperationRegistry([OPERATIONS[0], OPERATIONS[0]])
    with pytest.raises(ConfigurationError, match="duplicate operation id"):
        registry.validate()


def test_duplicate_routes_are_rejected() -> None:
    first = OPERATIONS[0]
    second = replace(first, id="another_id")
    with pytest.raises(ConfigurationError, match="duplicate route"):
        OperationRegistry([first, second]).validate()


def test_placeholder_must_be_declared() -> None:
    operation = replace(OPERATIONS[0], path="/admin/agents/{agent_id}", path_params=(), id="x")
    with pytest.raises(ConfigurationError, match="not declared in path_params"):
        OperationRegistry([operation]).validate()


def test_declared_parameter_must_appear() -> None:
    operation = replace(OPERATIONS[0], path="/admin/agents", path_params=("agent_id",), id="x")
    with pytest.raises(ConfigurationError, match="does not appear in the path"):
        OperationRegistry([operation]).validate()


def test_path_must_be_relative_to_the_api_prefix() -> None:
    operation = replace(OPERATIONS[0], path="/api/v1/admin/agents", id="x")
    with pytest.raises(ConfigurationError, match="relative to /api/v1"):
        OperationRegistry([operation]).validate()


def test_read_scope_on_post_needs_a_reason() -> None:
    operation = replace(
        OPERATIONS[0],
        id="x",
        method="POST",
        path="/x",
        required_scope=Scope.READ,
        scope_reason="",
        retry_safe=False,
    )
    with pytest.raises(ConfigurationError, match="needs an explicit scope_reason"):
        OperationRegistry([operation]).validate()
    allowed = replace(operation, scope_reason="read-only diagnostic")
    OperationRegistry([allowed]).validate()


def test_write_scope_on_safe_method_is_rejected() -> None:
    operation = replace(OPERATIONS[0], id="x", required_scope=Scope.WRITE)
    with pytest.raises(ConfigurationError, match="write scope on safe method"):
        OperationRegistry([operation]).validate()


def test_retry_safe_write_needs_a_reason() -> None:
    operation = replace(
        OPERATIONS[0], id="x", method="DELETE", path="/x", retry_safe=True, retry_reason=""
    )
    with pytest.raises(ConfigurationError, match="needs a retry_reason"):
        OperationRegistry([operation]).validate()


def test_unknown_api_version_is_rejected() -> None:
    operation = replace(OPERATIONS[0], id="x", api_version="v2")
    with pytest.raises(ConfigurationError, match="unknown api_version"):
        OperationRegistry([operation]).validate()


def test_unsupported_method_is_rejected() -> None:
    operation = Operation(
        id="x",
        method="CONNECT",
        path="/x",
        resource="me",
        required_scope=Scope.WRITE,
        request_model=None,
        response_model=None,
    )
    with pytest.raises(ConfigurationError, match="unsupported HTTP method"):
        OperationRegistry([operation]).validate()


def test_get_lookup_and_resources() -> None:
    registry = default_registry()
    assert registry.get("getMe").resource == "me"
    assert {op.id for op in registry.for_resource("policies")} == {
        "getAdminPolicies",
        "postAdminPolicies",
        "getAdminPoliciesByPolicyId",
        "putAdminPoliciesByPolicyId",
        "deleteAdminPoliciesByPolicyId",
        "putAdminPoliciesByPolicyIdPermissions",
    }
    with pytest.raises(KeyError):
        registry.get("does_not_exist")


def test_check_cli_passes(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["--check"]) == 0
    captured = capsys.readouterr()
    assert "registry OK: 57 operations" in captured.out
