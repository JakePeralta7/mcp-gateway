"""Read helpers for MCPs, agents, groups, skills, cache and identity."""

from __future__ import annotations

from gateway_admin_mcp import runtime
from gateway_admin_mcp.helpers import agents, cache, groups, identity, mcps, skills

from .fakes import FakeClient


def _rows(count: int) -> list[dict[str, int]]:
    return [{"id": index} for index in range(count)]


def test_identity_calls_me() -> None:
    client = FakeClient({"getMe": {"id": 1, "username": "admin", "role": "admin"}})
    runtime.set_client(client)
    assert identity.gateway_identity()["username"] == "admin"
    assert client.calls[0].operation_id == "getMe"


class TestMcpReads:
    def test_list_mcps_uses_the_workspace_query(self) -> None:
        client = FakeClient({"getAdminMcps": _rows(2)})
        runtime.set_client(client)
        result = mcps.admin_list_mcps(workspace_id=4)
        assert result["returned_count"] == 2
        assert client.calls[0].query == {"workspace_id": 4}
        assert client.calls[0].path_params == {}

    def test_get_and_events(self) -> None:
        client = FakeClient(
            {
                "getAdminMcpsByMcpId": {"id": 3, "env": {"KEY": "***"}},
                "getAdminMcpsByMcpIdEvents": _rows(20),
            }
        )
        runtime.set_client(client)
        assert mcps.admin_get_mcp(3)["id"] == 3
        result = mcps.admin_list_mcp_events(3, page=2, limit=5)
        assert client.calls[1].path_params == {"mcp_id": 3}
        assert client.calls[1].query == {"limit": 11}
        assert [row["id"] for row in result["items"]] == [5, 6, 7, 8, 9]
        assert result["has_more"] is True

    def test_preflight_and_test_are_reads(self) -> None:
        client = FakeClient(
            {
                "postAdminMcpsByMcpIdPreflight": {"ok": True},
                "postAdminMcpsByMcpIdTest": {"ok": True, "tools": 2},
            }
        )
        runtime.set_client(client)
        assert mcps.admin_preflight_mcp(1) == {"ok": True}
        assert mcps.admin_test_mcp(1)["tools"] == 2
        assert [call.operation_id for call in client.calls] == [
            "postAdminMcpsByMcpIdPreflight",
            "postAdminMcpsByMcpIdTest",
        ]


class TestAgentReads:
    def test_agent_reads(self) -> None:
        client = FakeClient(
            {
                "getAdminAgents": _rows(2),
                "getAdminAgentsByAgentId": {"id": 1},
                "getAdminAgentsByAgentIdTools": [{"name": "search"}],
                "getUserAgents": _rows(1),
                "getUserAgentsByAgentId": {"id": 2},
            }
        )
        runtime.set_client(client)
        assert agents.admin_list_agents(workspace_id=1)["returned_count"] == 2
        assert client.calls[0].query == {"workspace_id": 1}
        assert agents.admin_get_agent(1) == {"id": 1}
        assert agents.admin_preview_agent_tools(1) == [{"name": "search"}]
        assert agents.list_my_agents(workspace_id=1)["returned_count"] == 1
        assert agents.get_my_agent(2) == {"id": 2}


class TestGroupReads:
    def test_group_reads(self) -> None:
        client = FakeClient(
            {
                "getAdminGroups": _rows(3),
                "getAdminGroupsByGroupId": {"id": 5},
                "getAdminGroupsByGroupIdMembers": _rows(2),
            }
        )
        runtime.set_client(client)
        assert groups.admin_list_groups()["total_count"] == 3
        assert groups.admin_get_group(5) == {"id": 5}
        assert groups.admin_list_group_members(5)["returned_count"] == 2
        assert client.calls[2].path_params == {"group_id": 5}


class TestSkillReads:
    def test_skill_reads(self) -> None:
        client = FakeClient(
            {
                "getAdminSkills": {"catalogs": [], "entries": [{"id": 1}], "revision": 4},
                "getAdminSkillsSources": {"sources": [{"id": 2}]},
                "getAdminSkillsSourcesBySourceId": {"id": 2},
                "getAdminSkillsSourcesBySourceIdRevisions": _rows(2),
                "getAdminSkillsByEntryId": {"id": 1},
            }
        )
        runtime.set_client(client)
        catalogs = skills.admin_list_skill_catalogs()
        assert catalogs == {"catalogs": [], "entries": [{"id": 1}], "revision": 4}
        assert skills.admin_list_skill_sources()["items"] == [{"id": 2}]
        assert skills.admin_get_skill_source(2) == {"id": 2}
        assert skills.admin_list_skill_source_revisions(2)["returned_count"] == 2
        assert skills.admin_get_skill_entry(1) == {"id": 1}
        assert client.calls[3].path_params == {"source_id": 2}
        assert client.calls[4].path_params == {"entry_id": 1}


class TestCacheRead:
    def test_cache_stats_uses_the_workspace_query(self) -> None:
        client = FakeClient({"getAdminCache": {"entries": 4}})
        runtime.set_client(client)
        assert cache.admin_cache_stats(9) == {"entries": 4}
        assert client.calls[0].query == {"workspace_id": 9}
