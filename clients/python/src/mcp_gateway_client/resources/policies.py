"""``policies`` resource."""

from __future__ import annotations

from collections.abc import Callable, Sequence

from ..executor import OperationResult
from ..models import (
    PolicyIn,
    PolicyPermissionIn,
    PutAdminPoliciesByPolicyIdPermissionsRequest,
)

__all__ = ["PoliciesResource"]


class PoliciesResource:
    """Typed wrappers for the ``policies.*`` operations."""

    operation_ids: tuple[str, ...] = (
        "getAdminPolicies",
        "postAdminPolicies",
        "getAdminPoliciesByPolicyId",
        "putAdminPoliciesByPolicyId",
        "deleteAdminPoliciesByPolicyId",
        "putAdminPoliciesByPolicyIdPermissions",
    )

    def __init__(self, execute: Callable[..., OperationResult]) -> None:
        self._execute = execute

    def list(self, workspace_id: int) -> OperationResult:
        """Policies of a workspace (``getAdminPolicies``)."""
        return self._execute("getAdminPolicies", query={"workspace_id": workspace_id})

    def create(self, body: PolicyIn) -> OperationResult:
        """Create a policy (``postAdminPolicies``)."""
        return self._execute("postAdminPolicies", body=body)

    def get(self, policy_id: int) -> OperationResult:
        """One policy (``getAdminPoliciesByPolicyId``)."""
        return self._execute("getAdminPoliciesByPolicyId", path_params={"policy_id": policy_id})

    def update(self, policy_id: int, body: PolicyIn) -> OperationResult:
        """Replace a policy (``putAdminPoliciesByPolicyId``)."""
        return self._execute(
            "putAdminPoliciesByPolicyId",
            path_params={"policy_id": policy_id},
            body=body,
        )

    def delete(self, policy_id: int) -> OperationResult:
        """Delete a policy; 204 with no body (``deleteAdminPoliciesByPolicyId``)."""
        return self._execute("deleteAdminPoliciesByPolicyId", path_params={"policy_id": policy_id})

    def replace_permissions(
        self, policy_id: int, permissions: Sequence[PolicyPermissionIn]
    ) -> OperationResult:
        """Replace a policy's permissions (``putAdminPoliciesByPolicyIdPermissions``)."""
        body = PutAdminPoliciesByPolicyIdPermissionsRequest(list(permissions))
        return self._execute(
            "putAdminPoliciesByPolicyIdPermissions",
            path_params={"policy_id": policy_id},
            body=body,
        )
