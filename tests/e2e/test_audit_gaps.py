"""E2E: audit coverage for user agents, trusted CAs, HITL requests, and datasets."""

from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from tests.e2e.audit_source_guard import load_audit_source_guard, recorded_operations
from tests.e2e.conftest import (
    bootstrap_and_login,
    create_oidc_user,
    create_workspace,
    login_oidc_user,
)

_PEM = "-----BEGIN CERTIFICATE-----\nZmFrZQ==\n-----END CERTIFICATE-----"
_SOURCE_ROOT = Path(__file__).resolve().parents[2] / "src" / "mcp_gateway"


def test_audit_operation_registry_covers_all_recorded_operations() -> None:
    from mcp_gateway.audit.schema import DATASETS

    missing = sorted(recorded_operations(_SOURCE_ROOT) - DATASETS.keys())
    assert not missing, f"unregistered audit operations: {', '.join(missing)}"


def test_implicit_audit_calls_are_bound_to_a_request_actor() -> None:
    guard = load_audit_source_guard(_SOURCE_ROOT)
    calls = ", ".join(str(call) for call in guard.unbound_identity_calls)
    assert not guard.unbound_identity_calls, (
        "audit calls without explicit actor_* overrides must be reachable from an "
        "authenticated route or MCP entry point: " + calls
    )


def test_explicit_audit_identity_overrides_are_reviewed() -> None:
    guard = load_audit_source_guard(_SOURCE_ROOT)
    calls = ", ".join(str(call) for call in guard.unreviewed_override_calls)
    assert not guard.unreviewed_override_calls, (
        "explicit audit actor overrides are only allowed for login/logout, public "
        "approval/catalog, and system bootstrap entry points: " + calls
    )


def test_admin_audit_rows_share_one_request_context(client: TestClient) -> None:
    bootstrap_and_login(client)
    admin_id = str(client.get("/api/me").json()["id"])
    created = client.post(
        "/api/admin/workspaces",
        json={"name": "audit-context-ws"},
        headers={
            "x-trace-id": "api-context-trace",
            "user-agent": "audit-context-agent",
        },
    )
    assert created.status_code == 201, created.text
    workspace_id = created.json()["id"]

    rows = client.get(
        "/api/admin/audit", params={"operation": "workspace_created"}
    ).json()["items"]
    row = next(item for item in rows if item["workspace_id"] == workspace_id)
    assert (row["actor_type"], row["actor_id"]) == ("admin", admin_id)
    assert row["user_agent"] == "audit-context-agent"

    import clickhouse_connect

    ch = clickhouse_connect.get_client(host="127.0.0.1", port=8123, database="gateway_test")
    try:
        traced = ch.query(
            "SELECT count() FROM audit_logs "
            "WHERE operation = 'workspace_created' AND trace_id = 'api-context-trace'"
        ).result_rows
        assert traced[0][0] >= 1
    finally:
        ch.close()


def test_user_agent_mutations_are_audited(client: TestClient) -> None:
    bootstrap_and_login(client)
    ws = create_workspace(client, "audit-agent-ws")
    user = create_oidc_user(client, "audit-agent-user")
    added = client.post(
        f"/api/admin/workspaces/{ws['id']}/members",
        json={"user_id": user["id"], "role": "admin"},
    )
    assert added.status_code == 201, added.text

    client.cookies.clear()
    login_oidc_user(client, user["id"])
    created = client.post(
        "/api/user/agents",
        json={"name": "user-created-agent", "workspace_id": ws["id"], "policy_ids": []},
    )
    assert created.status_code == 201, created.text
    agent_id = created.json()["id"]
    deleted = client.delete(f"/api/user/agents/{agent_id}")
    assert deleted.status_code == 204, deleted.text

    client.cookies.clear()
    bootstrap_and_login(client)
    for operation, action in (("agent_created", "create"), ("agent_deleted", "delete")):
        rows = client.get(
            "/api/admin/audit",
            params={"operation": operation, "workspace_id": ws["id"]},
        ).json()["items"]
        row = next(
            (
                r
                for r in rows
                if r["actor_type"] == "user" and r["actor_id"] == str(user["id"])
            ),
            None,
        )
        assert row is not None, operation
        assert row["action"] == action
        assert row["dataset"] == "agent_change"
        assert row["object_name"] == "user-created-agent"
        assert row["details"]["agent_id"] == agent_id


def test_trusted_ca_mutations_are_audited(
    client: TestClient, tmp_path, monkeypatch
) -> None:
    from mcp_gateway.config import settings

    monkeypatch.setattr(settings, "ca_bundle_path", str(tmp_path / "ca-bundle.pem"))
    bootstrap_and_login(client)
    created = client.post(
        "/api/admin/settings/trusted-cas",
        json={"name": "audit-root", "content": _PEM},
    )
    assert created.status_code == 201, created.text
    ca_id = created.json()["id"]
    deleted = client.delete(f"/api/admin/settings/trusted-cas/{ca_id}")
    assert deleted.status_code == 204, deleted.text

    for operation in ("trusted_ca_created", "trusted_ca_deleted"):
        rows = client.get(
            "/api/admin/audit", params={"operation": operation}
        ).json()["items"]
        row = next((r for r in rows if r["details"].get("ca_id") == ca_id), None)
        assert row is not None, operation
        assert row["actor_type"] == "admin"
        assert row["dataset"] == "configuration_change"
        assert row["object_name"] == "audit-root"
        assert row["details"]["fingerprint"]


def test_hitl_request_is_audited(client: TestClient, monkeypatch) -> None:
    from mcp_gateway.db.models import Agent, Mcp, Policy, Workspace
    from mcp_gateway.db.session import session_factory
    from mcp_gateway.proxy import gatekeeper as gatekeeper_module
    from mcp_gateway.proxy.audit import audit_request_context, bind_audit_identity
    from mcp_gateway.proxy.gatekeeper import Gatekeeper

    async def _no_webhook(**kwargs) -> None:
        return None

    monkeypatch.setattr(gatekeeper_module, "send_approval_request", _no_webhook)
    bootstrap_and_login(client)
    assert session_factory is not None

    async def _trigger() -> tuple[int, int]:
        async with session_factory() as db:
            ws = Workspace(name="hitl-audit-ws", slug="hitl-audit-ws")
            db.add(ws)
            await db.flush()
            mcp = Mcp(workspace_id=ws.id, name="hitl-audit-mcp", catalog_key="everything")
            policy = Policy(workspace_id=ws.id, name="hitl-audit-pol")
            agent = Agent(
                workspace_id=ws.id,
                name="hitl-audit-agent",
                api_key_hash="0" * 64,
                key_prefix="mcpk_test",
            )
            db.add_all([mcp, policy, agent])
            await db.flush()
            scope = {
                "type": "http",
                "client": ("127.0.0.1", 1234),
                "headers": [(b"user-agent", b"hitl-test"), (b"x-trace-id", b"hitl-trace")],
            }
            with audit_request_context(scope):  # type: ignore[arg-type]
                bind_audit_identity(
                    actor_type="agent", actor_id=str(agent.id), actor_name=agent.name
                )
                await Gatekeeper(manager=None, db_factory=None)._create_hitl_approval(
                    db=db,
                    agent_id=agent.id,
                    workspace_id=ws.id,
                    policy_id=policy.id,
                    mcp_id=mcp.id,
                    tool_name="echo",
                    arguments={"text": "hi"},
                    webhook_url="http://approver.test/hook",
                    agent_name=agent.name,
                    mcp_name=mcp.name,
                    policy_name=policy.name,
                )
            return ws.id, agent.id

    # Run in the app's event loop: the ClickHouse writer's async client is
    # bound to it, so a fresh asyncio.run loop would spool the row to disk.
    workspace_id, agent_id = client.portal.call(_trigger)
    rows = client.get(
        "/api/admin/audit",
        params={"operation": "tool_approval_requested", "workspace_id": workspace_id},
    ).json()["items"]
    assert len(rows) == 1
    row = rows[0]
    assert row["actor_type"] == "agent"
    assert row["actor_id"] == str(agent_id)
    assert row["ip"] == "127.0.0.1"
    assert row["user_agent"] == "hitl-test"
    assert row["dataset"] == "approval_decision"
    assert row["action"] == "request"
    assert row["tool"] == "echo"
    assert row["object_type"] == "approval"
    assert row["details"]["agent_name"] == "hitl-audit-agent"


def test_all_recorded_operations_have_dataset_metadata() -> None:
    from mcp_gateway.audit.schema import DATASETS, normalize_event, spec_for

    expected: dict[str, tuple[str, str, str, str]] = {
        # Tool activity
        "tool_call": ("tool_activity", "tool", "call", "tool"),
        "tool_call_denied": ("tool_activity", "tool", "deny", "tool"),
        "tool_call_unavailable": ("tool_activity", "tool", "unavailable", "tool"),
        # Authentication + user management
        "admin_bootstrapped": ("authentication", "authentication", "bootstrap", "admin_user"),
        "admin_login": ("authentication", "authentication", "login", "admin_user"),
        "admin_login_failed": ("authentication", "authentication", "login", "admin_user"),
        "admin_logout": ("authentication", "authentication", "logout", "admin_user"),
        "user_login": ("authentication", "authentication", "login", "user"),
        "user_login_failed": ("authentication", "authentication", "login", "user"),
        "user_logout": ("authentication", "authentication", "logout", "user"),
        "user_updated": ("user_change", "iam", "update", "user"),
        "user_deleted": ("user_change", "iam", "delete", "user"),
        # Groups / teams
        "group_created": ("group_change", "iam", "create", "group"),
        "group_updated": ("group_change", "iam", "update", "group"),
        "group_deleted": ("group_change", "iam", "delete", "group"),
        "group_member_added": ("group_change", "iam", "add_member", "group"),
        "group_member_updated": ("group_change", "iam", "update_member", "group"),
        "group_member_removed": ("group_change", "iam", "remove_member", "group"),
        # Agents / policies
        "agent_created": ("agent_change", "iam", "create", "agent"),
        "agent_updated": ("agent_change", "iam", "update", "agent"),
        "agent_deleted": ("agent_change", "iam", "delete", "agent"),
        "agent_key_rotated": ("agent_change", "iam", "rotate_key", "agent"),
        "policy_created": ("policy_change", "iam", "create", "policy"),
        "policy_updated": ("policy_change", "iam", "update", "policy"),
        "policy_permissions_updated": ("policy_change", "iam", "update_permissions", "policy"),
        "policy_deleted": ("policy_change", "iam", "delete", "policy"),
        # Workspaces
        "workspace_created": ("workspace_change", "configuration", "create", "workspace"),
        "workspace_updated": ("workspace_change", "configuration", "update", "workspace"),
        "workspace_deleted": ("workspace_change", "configuration", "delete", "workspace"),
        "workspace_member_added": ("workspace_change", "configuration", "add_member", "workspace"),
        "workspace_member_updated": (
            "workspace_change",
            "configuration",
            "update_member",
            "workspace",
        ),
        "workspace_member_removed": (
            "workspace_change",
            "configuration",
            "remove_member",
            "workspace",
        ),
        "workspace_group_shared": (
            "workspace_change",
            "configuration",
            "share_group",
            "workspace",
        ),
        "workspace_group_unshared": (
            "workspace_change",
            "configuration",
            "unshare_group",
            "workspace",
        ),
        "workspace_ownership_transferred": (
            "workspace_change",
            "configuration",
            "transfer_ownership",
            "workspace",
        ),
        # MCPs
        "mcp_created": ("mcp_change", "configuration", "create", "mcp"),
        "mcp_updated": ("mcp_change", "configuration", "update", "mcp"),
        "mcp_deleted": ("mcp_change", "configuration", "delete", "mcp"),
        "mcp_preflight": ("mcp_operation", "operations", "preflight", "mcp"),
        "mcp_tested": ("mcp_operation", "operations", "test", "mcp"),
        "mcp_reconnected": ("mcp_operation", "operations", "reconnect", "mcp"),
        "mcp_image_pulled": ("mcp_operation", "operations", "pull_image", "mcp"),
        "connect": ("mcp_operation", "operations", "connect", "mcp"),
        "test": ("mcp_operation", "operations", "test", "mcp"),
        "preflight": ("mcp_operation", "operations", "preflight", "mcp"),
        # Approvals
        "tool_approval_requested": ("approval_decision", "approval", "request", "approval"),
        "tool_approval_approved": ("approval_decision", "approval", "approve", "approval"),
        "tool_approval_rejected": ("approval_decision", "approval", "reject", "approval"),
        # Configuration / cache
        "cache_flushed": ("cache_operation", "cache", "flush", "cache"),
        "setting_updated": ("configuration_change", "configuration", "update", "setting"),
        "trusted_ca_created": ("configuration_change", "configuration", "create", "trusted_ca"),
        "trusted_ca_deleted": ("configuration_change", "configuration", "delete", "trusted_ca"),
        # Hosted skill catalogs
        "skill_catalog_created": (
            "skill_catalog_change",
            "configuration",
            "create",
            "skill_catalog",
        ),
        "skill_catalog_updated": (
            "skill_catalog_change",
            "configuration",
            "update",
            "skill_catalog",
        ),
        "skill_catalog_deleted": (
            "skill_catalog_change",
            "configuration",
            "delete",
            "skill_catalog",
        ),
        "skill_catalog_token_rotated": (
            "skill_catalog_change",
            "configuration",
            "rotate_token",
            "skill_catalog",
        ),
        "skill_catalog_reloaded": (
            "skill_catalog_change",
            "configuration",
            "reload",
            "skill_catalog",
        ),
        "skill_catalog_index_served": (
            "skill_catalog_activity",
            "operations",
            "serve_index",
            "skill_catalog",
        ),
        "skill_catalog_file_served": (
            "skill_catalog_activity",
            "operations",
            "serve_file",
            "skill_catalog",
        ),
    }

    for operation, expected_spec in expected.items():
        assert operation in DATASETS, f"{operation} missing from DATASETS"
        spec = spec_for(operation)
        assert (spec.dataset, spec.category, spec.action, spec.object_type) == expected_spec

    ca_event = normalize_event(
        operation="trusted_ca_created",
        status="ok",
        reason=None,
        details={"ca_id": 7, "ca_name": "corp-root", "fingerprint": "abc"},
        workspace_id=None,
        actor_type="admin",
        actor_id="1",
    )
    assert (ca_event["object_id"], ca_event["object_name"]) == ("7", "corp-root")

    group_event = normalize_event(
        operation="group_member_added",
        status="ok",
        reason=None,
        details={"group_id": 3, "group_name": "eng", "user_id": 9, "username": "alice"},
        workspace_id=None,
        actor_type="admin",
        actor_id="1",
    )
    assert (group_event["object_id"], group_event["object_name"]) == ("3", "eng")

    skill_event = normalize_event(
        operation="skill_catalog_file_served",
        status="ok",
        reason=None,
        details={"skill_catalog_id": 11, "skill_name": "git-release", "file_path": "SKILL.md"},
        workspace_id=4,
        actor_type="skill_catalog",
        actor_id=None,
    )
    assert (skill_event["object_id"], skill_event["object_name"]) == ("11", "git-release")
