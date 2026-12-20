"""Every registered operation has exactly one typed resource method."""

from __future__ import annotations

import ast
import inspect
from pathlib import Path

from mcp_gateway_client import resources as resources_package
from mcp_gateway_client.operations import default_registry
from mcp_gateway_client.resources import Resources, typed_operation_ids


def test_every_registered_operation_is_typed() -> None:
    registry_ids = set(default_registry().ids())
    typed = typed_operation_ids()
    assert typed == registry_ids
    assert len(typed) == 57


def test_no_resource_declares_an_unknown_operation() -> None:
    registry_ids = set(default_registry().ids())
    assert typed_operation_ids() <= registry_ids


RESOURCE_CLASSES = (
    resources_package.AdminWorkspacesResource,
    resources_package.AgentsResource,
    resources_package.AuditResource,
    resources_package.CacheResource,
    resources_package.GroupsResource,
    resources_package.McpsResource,
    resources_package.MeResource,
    resources_package.PoliciesResource,
    resources_package.SkillsResource,
    resources_package.WorkspacesResource,
)


def _executed_operation_ids(class_node: ast.ClassDef) -> tuple[str, ...]:
    """Every literal self._execute("id", ...) call in the class's methods."""
    executed: list[str] = []
    for method in class_node.body:
        if not isinstance(method, ast.FunctionDef | ast.AsyncFunctionDef):
            continue
        for call in ast.walk(method):
            if (
                isinstance(call, ast.Call)
                and isinstance(call.func, ast.Attribute)
                and call.func.attr == "_execute"
                and isinstance(call.func.value, ast.Name)
                and call.func.value.id == "self"
            ):
                assert call.args, f"{class_node.name}.{method.name} calls _execute without an id"
                argument = call.args[0]
                assert isinstance(argument, ast.Constant) and isinstance(argument.value, str), (
                    f"{class_node.name}.{method.name} does not pass a literal operation id"
                )
                executed.append(argument.value)
    return tuple(executed)


def test_resource_method_bodies_match_their_declared_operation_ids() -> None:
    for resource in RESOURCE_CLASSES:
        module = inspect.getmodule(resource)
        assert module is not None and module.__file__ is not None
        tree = ast.parse(Path(module.__file__).read_text(encoding="utf-8"))
        class_node = next(
            node
            for node in tree.body
            if isinstance(node, ast.ClassDef) and node.name == resource.__name__
        )
        executed = _executed_operation_ids(class_node)
        assert executed == resource.operation_ids, (
            f"{resource.__name__}: methods execute {executed}"
            f" but operation_ids declares {resource.operation_ids}"
        )


def test_resources_container_exposes_every_namespace() -> None:
    resources = Resources(lambda *args, **kwargs: None)  # type: ignore[arg-type,return-value]
    assert resources.admin_workspaces.operation_ids
    assert resources.agents.operation_ids
    assert resources.audit.operation_ids
    assert resources.cache.operation_ids
    assert resources.groups.operation_ids
    assert resources.mcps.operation_ids
    assert resources.me.operation_ids
    assert resources.policies.operation_ids
    assert resources.skills.operation_ids
    assert resources.workspaces.operation_ids
