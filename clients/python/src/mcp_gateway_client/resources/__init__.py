"""Typed resource methods over registered operation ids.

Every method is a thin wrapper around ``executor.execute(operation_id, ...)``:
resources never build URLs and never touch the transport. Each class declares
``operation_ids`` for the ids its methods use; a test keeps that declaration in
sync with the code and the registry, and the contract report uses it to list
registry operations that are only reachable through ``execute()``.
"""

from __future__ import annotations

from collections.abc import Callable

from ..executor import OperationResult
from .admin_workspaces import AdminWorkspacesResource
from .agents import AgentsResource
from .audit import AuditResource
from .cache import CacheResource
from .groups import GroupsResource
from .mcps import McpsResource
from .me import MeResource
from .policies import PoliciesResource
from .skills import SkillsResource
from .workspaces import WorkspacesResource

__all__ = [
    "AdminWorkspacesResource",
    "AgentsResource",
    "AuditResource",
    "CacheResource",
    "GroupsResource",
    "McpsResource",
    "MeResource",
    "PoliciesResource",
    "Resources",
    "SkillsResource",
    "WorkspacesResource",
    "typed_operation_ids",
]


class Resources:
    """The resource namespaces exposed by :class:`McpGatewayClient`."""

    def __init__(self, execute: Callable[..., OperationResult]) -> None:
        self.admin_workspaces = AdminWorkspacesResource(execute)
        self.agents = AgentsResource(execute)
        self.audit = AuditResource(execute)
        self.cache = CacheResource(execute)
        self.groups = GroupsResource(execute)
        self.mcps = McpsResource(execute)
        self.me = MeResource(execute)
        self.policies = PoliciesResource(execute)
        self.skills = SkillsResource(execute)
        self.workspaces = WorkspacesResource(execute)


def typed_operation_ids() -> frozenset[str]:
    """Every operation id referenced by a typed resource method."""
    classes = (
        AdminWorkspacesResource,
        AgentsResource,
        AuditResource,
        CacheResource,
        GroupsResource,
        McpsResource,
        MeResource,
        PoliciesResource,
        SkillsResource,
        WorkspacesResource,
    )
    return frozenset(
        operation_id for resource in classes for operation_id in resource.operation_ids
    )
