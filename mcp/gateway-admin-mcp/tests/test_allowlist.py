"""Allowlist invariants: one curated table, no forbidden family reachable."""

from __future__ import annotations

import inspect
from collections.abc import Callable

from mcp_gateway_client.operations import default_registry

from gateway_admin_mcp import allowlist, runtime
from gateway_admin_mcp.helpers import (
    admin_workspaces,
    agents,
    audit,
    cache,
    groups,
    identity,
    mcps,
    policies,
    skills,
    workspaces,
)

MODULES = (
    identity,
    workspaces,
    admin_workspaces,
    mcps,
    agents,
    policies,
    groups,
    skills,
    audit,
    cache,
)


def tool_functions() -> dict[str, Callable]:
    """Every public function defined by a domain helper module."""
    found: dict[str, Callable] = {}
    for module in MODULES:
        for name, value in vars(module).items():
            if name.startswith("_") or not callable(value):
                continue
            if getattr(value, "__module__", None) == module.__name__:
                found[name] = value
    return found


def test_specs_are_unique() -> None:
    names = [spec.name for spec in allowlist.TOOL_SPECS]
    operations = [spec.operation_id for spec in allowlist.TOOL_SPECS]
    assert len(names) == len(set(names))
    assert len(operations) == len(set(operations))


def test_spec_partitions_are_complete() -> None:
    assert set(allowlist.READ_SPECS) | set(allowlist.WRITE_SPECS) == set(allowlist.TOOL_SPECS)
    assert not set(allowlist.READ_SPECS) & set(allowlist.WRITE_SPECS)


def test_every_spec_operation_exists_in_the_client_registry() -> None:
    registry = default_registry()
    for spec in allowlist.TOOL_SPECS:
        operation = registry.get(spec.operation_id)
        assert operation.id == spec.operation_id
        assert operation.path.startswith("/")


def test_every_spec_access_matches_the_contract_scope() -> None:
    # Defense in depth: the client-seam guard trusts the operation scope, so a
    # ToolSpec must never advertise READ for a write-scope operation (or the
    # reverse) or a read-only process could register a mutating tool.
    registry = default_registry()
    for spec in allowlist.TOOL_SPECS:
        operation = registry.get(spec.operation_id)
        assert operation.required_scope == spec.access.value, spec.name


def test_allowed_operation_ids_is_the_spec_union() -> None:
    assert allowlist.ALLOWED_OPERATION_IDS == {spec.operation_id for spec in allowlist.TOOL_SPECS}


def test_excluded_operations_are_never_tools() -> None:
    for operation_id in allowlist.EXCLUDED_OPERATIONS:
        assert operation_id not in allowlist.ALLOWED_OPERATION_IDS


def test_no_tool_reaches_a_forbidden_family() -> None:
    registry = default_registry()
    for spec in allowlist.TOOL_SPECS:
        operation = registry.get(spec.operation_id)
        path = operation.path
        for prefix in allowlist.FORBIDDEN_PATH_PREFIXES:
            assert not path.startswith(prefix), f"{spec.name} reaches {path}"
        for suffix in allowlist.FORBIDDEN_PATH_SUFFIXES:
            assert not path.endswith(suffix), f"{spec.name} reaches {path}"
        if spec.access is allowlist.Access.WRITE:
            for prefix in allowlist.FORBIDDEN_WRITE_PREFIXES:
                assert not path.startswith(prefix), f"{spec.name} writes {path}"


def test_writes_stay_in_the_contract_write_families() -> None:
    resources = {spec.resource for spec in allowlist.WRITE_SPECS}
    assert resources <= {"workspaces", "admin_workspaces", "policies"}


def test_destructive_specs_are_exactly_the_confirm_tools() -> None:
    functions = tool_functions()
    for spec in allowlist.WRITE_SPECS:
        function = functions[spec.name]
        parameters = inspect.signature(function).parameters
        if spec.destructive:
            assert "confirm" in parameters, spec.name
            assert parameters["confirm"].default is False, spec.name
            assert spec.annotations is runtime.WRITE_DESTRUCTIVE
        else:
            assert "confirm" not in parameters, spec.name
            assert spec.annotations is runtime.WRITE_SAFE


def test_every_spec_has_a_helper_function() -> None:
    functions = tool_functions()
    missing = sorted(spec.name for spec in allowlist.TOOL_SPECS if spec.name not in functions)
    assert not missing


def test_unknown_tool_name_fails_closed() -> None:
    try:
        allowlist.spec_for("not_a_tool")
    except RuntimeError as error:
        assert "no allowlist entry" in str(error)
    else:
        raise AssertionError("spec_for accepted an unknown tool")
