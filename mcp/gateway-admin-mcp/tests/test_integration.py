"""Opt-in integration suite against a live seeded mcp-gateway.

Explicitly gated: nothing runs unless ``MCP_GATEWAY_INTEGRATION=1``. When it is
set, the gateway URL/token are required (a missing value fails, never skips),
and rows are discovered by name prefix from ``evals/seed.py`` - never
hardcoded ids. Tokens are never printed.

The full stack (Postgres, ClickHouse, Docker for MCP containers) is needed;
this suite does not start it.
"""

from __future__ import annotations

import os
from typing import Any

import pytest

from gateway_admin_mcp import runtime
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
from gateway_admin_mcp.server import create_client, load_settings

PREFIX = "eab80-admin-mcp"

if os.environ.get("MCP_GATEWAY_INTEGRATION") != "1":
    pytest.skip(
        "integration suite is opt-in: set MCP_GATEWAY_INTEGRATION=1 (needs a live"
        " seeded gateway; see evals/seed.py)",
        allow_module_level=True,
    )

if not os.environ.get("MCP_GATEWAY_URL") or not os.environ.get("MCP_GATEWAY_API_TOKEN"):
    pytest.fail(
        "MCP_GATEWAY_INTEGRATION=1 requires MCP_GATEWAY_URL and MCP_GATEWAY_API_TOKEN",
        pytrace=False,
    )

# The documented opt-in command selects this suite with `-m integration`; the
# module-level gates above still keep a default run from touching the network.
pytestmark = pytest.mark.integration


@pytest.fixture(scope="module")
def live() -> Any:
    settings = load_settings()
    runtime.set_read_only(True)
    runtime.set_token_write_scope(False)
    runtime.set_max_rows(settings.max_rows)
    client = create_client(settings)
    runtime.set_client(client)
    yield client
    client.close()
    runtime.set_client(None)


def _items(payload: Any) -> list[dict[str, Any]]:
    if isinstance(payload, dict):
        raw = payload.get("items")
        if isinstance(raw, list):
            return [row for row in raw if isinstance(row, dict)]
        for value in payload.values():
            if isinstance(value, list):
                return [row for row in value if isinstance(row, dict)]
    if isinstance(payload, list):
        return [row for row in payload if isinstance(row, dict)]
    return []


def _seeded_workspace(live: Any) -> dict[str, Any]:
    rows = _items(workspaces.list_workspaces(limit=100))
    match = next((row for row in rows if str(row.get("name", "")).startswith(PREFIX)), None)
    if match is None:
        me = identity.gateway_identity()
        if me.get("role") == "admin":
            rows = _items(admin_workspaces.admin_list_workspaces(limit=100))
            match = next((row for row in rows if str(row.get("name", "")).startswith(PREFIX)), None)
    assert match is not None, (
        f"no workspace named {PREFIX}-* found; run evals/seed.py against this gateway first"
    )
    return match


def test_identity(live: Any) -> None:
    me = identity.gateway_identity()
    assert isinstance(me.get("username"), str)
    assert me.get("role") in {"admin", "user"}


def test_workspace_reads(live: Any) -> None:
    workspace = _seeded_workspace(live)
    workspace_id = int(workspace["id"])
    assert workspaces.get_workspace(workspace_id)["id"] == workspace_id
    for read in (
        workspaces.list_workspace_agents,
        workspaces.list_workspace_groups,
        workspaces.list_workspace_invitable_groups,
        workspaces.list_workspace_invitable_users,
        workspaces.list_workspace_catalog,
        workspaces.list_workspace_mcps,
        workspaces.list_workspace_members,
        workspaces.list_workspace_policies,
    ):
        result = read(workspace_id, limit=10)
        assert result["returned_count"] <= 10
        assert result["meta"] is not None
    stats = workspaces.get_workspace_cache_stats(workspace_id)
    assert isinstance(stats, dict)
    audit_page = workspaces.list_workspace_audit(workspace_id, limit=5)
    assert audit_page["returned_count"] <= 5


def test_admin_reads(live: Any) -> None:
    me = identity.gateway_identity()
    if me.get("role") != "admin":
        pytest.skip("admin reads need an AdminUser-owned token (the seeded principal is a User)")
    assert _items(admin_workspaces.admin_list_workspaces(limit=5))
    assert _items(groups.admin_list_groups(limit=5))
    assert skills.admin_list_skill_catalogs()
    assert isinstance(skills.admin_list_skill_sources(), dict)
    assert audit.admin_audit_columns()
    assert audit.admin_list_audit(limit=5)["returned_count"] <= 5


def test_resource_details_when_present(live: Any) -> None:
    workspace_id = int(_seeded_workspace(live)["id"])
    mcp_rows = _items(mcps.admin_list_mcps(workspace_id, limit=5))
    if mcp_rows:
        mcp_id = int(mcp_rows[0]["id"])
        assert mcps.admin_get_mcp(mcp_id)["id"] == mcp_id
        assert mcps.admin_list_mcp_events(mcp_id, limit=5)["returned_count"] <= 5
    agent_rows = _items(agents.admin_list_agents(workspace_id, limit=5))
    if agent_rows:
        assert agents.admin_get_agent(int(agent_rows[0]["id"]))["id"] == agent_rows[0]["id"]
    policy_rows = _items(policies.admin_list_policies(workspace_id, limit=5))
    if policy_rows:
        policy_id = int(policy_rows[0]["id"])
        assert policies.admin_get_policy(policy_id)["id"] == policy_id
    cache_stats = cache.admin_cache_stats(workspace_id)
    assert isinstance(cache_stats, dict)
