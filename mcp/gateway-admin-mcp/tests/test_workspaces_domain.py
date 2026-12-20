"""Workspace and admin-workspace helpers: routing, paging, bodies and confirm gates."""

from __future__ import annotations

import pytest
from mcp_gateway_client.models import (
    ShareGroupIn,
    TransferOwnershipBody,
    WorkspaceIn,
    WorkspaceMemberIn,
    WorkspaceMemberUpdate,
)

from gateway_admin_mcp import runtime
from gateway_admin_mcp.helpers import admin_workspaces, workspaces

from .fakes import FakeClient


def _rows(count: int) -> list[dict[str, int]]:
    return [{"id": index} for index in range(count)]


class TestWorkspaceReads:
    def test_list_workspaces_slices_locally(self) -> None:
        client = FakeClient({"getWorkspaces": _rows(120)})
        runtime.set_client(client)
        result = workspaces.list_workspaces(page=2, limit=10)
        assert [row["id"] for row in result["items"]] == list(range(10, 20))
        assert result["total_count"] == 120
        assert result["returned_count"] == 10
        assert result["has_more"] is True
        assert result["next_page"] == 3
        assert len(result["request_id"] or "") == 12
        assert client.calls[0].operation_id == "getWorkspaces"

    def test_limit_is_clamped_to_max_rows(self) -> None:
        runtime.set_max_rows(5)
        runtime.set_client(FakeClient({"getWorkspaces": _rows(20)}))
        result = workspaces.list_workspaces(limit=50)
        assert result["returned_count"] == 5
        assert result["has_more"] is True

    def test_get_workspace_uses_the_path_parameter(self) -> None:
        client = FakeClient({"getWorkspacesByWorkspaceId": {"id": 7, "name": "Ops"}})
        runtime.set_client(client)
        assert workspaces.get_workspace(7)["name"] == "Ops"
        assert client.calls[0].path_params == {"workspace_id": 7}

    def test_workspace_audit_filters_and_server_paging(self) -> None:
        client = FakeClient(
            {
                "getWorkspacesByWorkspaceIdAudit": {
                    "items": _rows(25),
                    "total": 25,
                    "status_counts": {"ok": 25},
                }
            }
        )
        runtime.set_client(client)
        result = workspaces.list_workspace_audit(
            workspace_id=3,
            page=2,
            limit=10,
            operation="tool_call",
            status="ok",
            tool="search",
            ts_from=100,
            ts_to=200,
        )
        call = client.calls[0]
        assert call.path_params == {"workspace_id": 3}
        assert call.query["offset"] == 10
        assert call.query["limit"] == 11
        assert call.query["operation"] == "tool_call"
        assert call.query["tool"] == "search"
        assert call.query["ts_from"] == 100
        assert call.query["ts_to"] == 200
        assert "mcp_id" not in call.query
        assert result["total_count"] == 25
        assert result["meta"] == {"status_counts": {"ok": 25}}

    def test_workspace_cache_stats(self) -> None:
        client = FakeClient({"getWorkspacesByWorkspaceIdCacheStats": {"hits": 3}})
        runtime.set_client(client)
        assert workspaces.get_workspace_cache_stats(4) == {"hits": 3}

    def test_workspace_list_family_uses_path_parameters(self) -> None:
        client = FakeClient()
        runtime.set_client(client)
        workspaces.list_workspace_agents(1, limit=1)
        workspaces.list_workspace_groups(1, limit=1)
        workspaces.list_workspace_invitable_groups(1, limit=1)
        workspaces.list_workspace_invitable_users(1, limit=1)
        workspaces.list_workspace_catalog(1, limit=1)
        workspaces.list_workspace_mcps(1, limit=1)
        workspaces.list_workspace_members(1, limit=1)
        workspaces.list_workspace_policies(1, limit=1)
        assert [call.operation_id for call in client.calls] == [
            "getWorkspacesByWorkspaceIdAgents",
            "getWorkspacesByWorkspaceIdGroups",
            "getWorkspacesByWorkspaceIdInvitableGroups",
            "getWorkspacesByWorkspaceIdInvitableUsers",
            "getWorkspacesByWorkspaceIdMcpCatalog",
            "getWorkspacesByWorkspaceIdMcps",
            "getWorkspacesByWorkspaceIdMembers",
            "getWorkspacesByWorkspaceIdPolicies",
        ]
        assert all(call.path_params == {"workspace_id": 1} for call in client.calls)


class TestWorkspaceWrites:
    def test_create_workspace_sends_the_model(self, writes_on: None) -> None:
        client = FakeClient({"postWorkspaces": {"id": 1}})
        runtime.set_client(client)
        assert workspaces.create_workspace(WorkspaceIn(name="Ops")) == {"id": 1}
        assert client.calls[0].operation_id == "postWorkspaces"
        assert client.calls[0].body.name == "Ops"

    def test_share_group(self, writes_on: None) -> None:
        client = FakeClient({"postWorkspacesByWorkspaceIdGroups": {"id": 2}})
        runtime.set_client(client)
        workspaces.share_workspace_group(1, ShareGroupIn(group_id=2, role="member"))
        assert client.calls[0].path_params == {"workspace_id": 1}
        assert client.calls[0].body.group_id == 2

    def test_unshare_requires_confirm(self, writes_on: None) -> None:
        client = FakeClient()
        runtime.set_client(client)
        with pytest.raises(runtime.GatewayAdminMcpError) as caught:
            workspaces.unshare_workspace_group(1, 2)
        assert caught.value.code == "CONFIRMATION_REQUIRED"
        assert client.calls == []
        workspaces.unshare_workspace_group(1, 2, confirm=True)
        assert client.calls[0].operation_id == "deleteWorkspacesByWorkspaceIdGroupsByGroupId"
        assert client.calls[0].path_params == {"workspace_id": 1, "group_id": 2}

    def test_member_lifecycle(self, writes_on: None) -> None:
        client = FakeClient()
        runtime.set_client(client)
        workspaces.add_workspace_member(1, WorkspaceMemberIn(user_id=5, role="admin"))
        workspaces.update_workspace_member(1, 5, WorkspaceMemberUpdate(role="member"))
        with pytest.raises(runtime.GatewayAdminMcpError):
            workspaces.remove_workspace_member(1, 5)
        workspaces.remove_workspace_member(1, 5, confirm=True)
        assert [call.operation_id for call in client.calls] == [
            "postWorkspacesByWorkspaceIdMembers",
            "patchWorkspacesByWorkspaceIdMembersByUserId",
            "deleteWorkspacesByWorkspaceIdMembersByUserId",
        ]
        assert client.calls[0].body.user_id == 5
        assert client.calls[1].body.role == "member"

    def test_transfer_requires_confirm(self, writes_on: None) -> None:
        client = FakeClient()
        runtime.set_client(client)
        with pytest.raises(runtime.GatewayAdminMcpError):
            workspaces.transfer_workspace_ownership(1, TransferOwnershipBody(new_owner_id=9))
        workspaces.transfer_workspace_ownership(
            1, TransferOwnershipBody(new_owner_id=9), confirm=True
        )
        assert client.calls[0].body.new_owner_id == 9


class TestAdminWorkspaceHelpers:
    def test_reads(self) -> None:
        client = FakeClient(
            {
                "getAdminWorkspaces": _rows(3),
                "getAdminWorkspacesByWorkspaceId": {"id": 1},
                "getAdminWorkspacesByWorkspaceIdMembers": _rows(2),
            }
        )
        runtime.set_client(client)
        assert admin_workspaces.admin_list_workspaces()["total_count"] == 3
        assert admin_workspaces.admin_get_workspace(1) == {"id": 1}
        assert admin_workspaces.admin_list_workspace_members(1)["returned_count"] == 2
        assert client.calls[1].path_params == {"workspace_id": 1}

    def test_writes(self, writes_on: None) -> None:
        client = FakeClient()
        runtime.set_client(client)
        admin_workspaces.admin_create_workspace(WorkspaceIn(name="Ops"))
        admin_workspaces.admin_update_workspace(1, WorkspaceIn(name="Renamed"))
        with pytest.raises(runtime.GatewayAdminMcpError):
            admin_workspaces.admin_delete_workspace(1)
        admin_workspaces.admin_delete_workspace(1, confirm=True)
        admin_workspaces.admin_add_workspace_member(1, WorkspaceMemberIn(user_id=3))
        admin_workspaces.admin_update_workspace_member(1, 3, WorkspaceMemberUpdate(role="admin"))
        admin_workspaces.admin_remove_workspace_member(1, 3, confirm=True)
        assert [call.operation_id for call in client.calls] == [
            "postAdminWorkspaces",
            "putAdminWorkspacesByWorkspaceId",
            "deleteAdminWorkspacesByWorkspaceId",
            "postAdminWorkspacesByWorkspaceIdMembers",
            "patchAdminWorkspacesByWorkspaceIdMembersByUserId",
            "deleteAdminWorkspacesByWorkspaceIdMembersByUserId",
        ]
