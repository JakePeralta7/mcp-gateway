"""Policy and audit helpers: filters, paging, bodies and confirm gates."""

from __future__ import annotations

import pytest
from mcp_gateway_client.models import (
    PolicyIn,
    PolicyPermissionIn,
    PutAdminPoliciesByPolicyIdPermissionsRequest,
)

from gateway_admin_mcp import runtime
from gateway_admin_mcp.helpers import audit, policies

from .fakes import FakeClient


def _rows(count: int) -> list[dict[str, int]]:
    return [{"id": index} for index in range(count)]


class TestPolicies:
    def test_reads(self) -> None:
        client = FakeClient(
            {
                "getAdminPolicies": _rows(2),
                "getAdminPoliciesByPolicyId": {"id": 1, "name": "p"},
            }
        )
        runtime.set_client(client)
        assert policies.admin_list_policies(workspace_id=2)["returned_count"] == 2
        assert client.calls[0].query == {"workspace_id": 2}
        assert policies.admin_get_policy(1)["name"] == "p"

    def test_writes(self, writes_on: None) -> None:
        client = FakeClient()
        runtime.set_client(client)
        policy = PolicyIn(name="p", workspace_id=1)
        policies.admin_create_policy(policy)
        policies.admin_update_policy(1, policy)
        policies.admin_update_policy_permissions(
            1, PutAdminPoliciesByPolicyIdPermissionsRequest([PolicyPermissionIn(mcp_id=3)])
        )
        with pytest.raises(runtime.GatewayAdminMcpError):
            policies.admin_delete_policy(1)
        policies.admin_delete_policy(1, confirm=True)
        assert [call.operation_id for call in client.calls] == [
            "postAdminPolicies",
            "putAdminPoliciesByPolicyId",
            "putAdminPoliciesByPolicyIdPermissions",
            "deleteAdminPoliciesByPolicyId",
        ]
        assert client.calls[0].body.name == "p"
        assert client.calls[2].body.root[0].mcp_id == 3
        assert client.calls[3].path_params == {"policy_id": 1}


class TestAudit:
    def test_list_audit_sends_only_set_filters(self) -> None:
        client = FakeClient(
            {
                "getAdminAudit": {
                    "items": _rows(5),
                    "total": 5,
                    "status_counts": {},
                    "spool_pending": None,
                }
            }
        )
        runtime.set_client(client)
        result = audit.admin_list_audit(
            workspace_id=1,
            actor_type="admin",
            operation="policy_create",
            status="success",
            mcp_id=7,
            ts_from=10,
            page=1,
            limit=5,
        )
        query = client.calls[0].query
        assert query["workspace_id"] == 1
        assert query["actor_type"] == "admin"
        assert query["operation"] == "policy_create"
        assert query["status"] == "success"
        assert query["mcp_id"] == 7
        assert query["ts_from"] == 10
        assert query["offset"] == 0
        assert query["limit"] == 6
        assert "actor_id" not in query
        assert "tool" not in query
        assert result["total_count"] == 5
        assert result["has_more"] is False

    def test_list_audit_has_more_uses_total(self) -> None:
        runtime.set_client(
            FakeClient({"getAdminAudit": {"items": _rows(6), "total": 20, "status_counts": {}}})
        )
        result = audit.admin_list_audit(limit=5)
        assert result["has_more"] is True
        assert result["next_page"] == 2

    def test_audit_columns(self) -> None:
        client = FakeClient({"getAdminAuditColumns": {"columns": [{"name": "operation"}]}})
        runtime.set_client(client)
        assert audit.admin_audit_columns()["columns"][0]["name"] == "operation"
