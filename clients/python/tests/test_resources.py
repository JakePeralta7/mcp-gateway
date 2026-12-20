"""Every registered operation has exactly one typed resource method."""

from __future__ import annotations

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
