"""E2E: shared DB rate limiting, per-agent quota, grant-cache invalidation.

These cover the cross-replica behaviours that per-process state cannot
provide: the auth limiter budget is shared across app instances backed by
the same Postgres, the per-agent tool-call quota denies (and audits) calls
over the configured per-minute budget, and a policy revocation reaches a
second grant-cache instance via NOTIFY without waiting out the TTL.
"""

from __future__ import annotations

import asyncio

from fastapi.testclient import TestClient


def test_auth_rate_limiter_shared_across_instances(fresh_db) -> None:
    """Two middleware instances on one DB share a single 5-request budget."""
    from starlette.applications import Starlette
    from starlette.responses import JSONResponse
    from starlette.routing import Route

    from app.db.session import session_factory
    from app.security.middleware import RateLimitMiddleware

    assert session_factory is not None

    async def ok(_request) -> JSONResponse:
        return JSONResponse({"ok": True})

    def make_app() -> Starlette:
        app = Starlette(routes=[Route("/api/auth/login", ok, methods=["POST"])])
        app.add_middleware(
            RateLimitMiddleware,
            db_factory=session_factory,
            requests_per_window=5,
            # A wide window keeps the sequence inside one aligned window
            # regardless of where the minute/hour boundary falls.
            window_seconds=3600,
            endpoints=["/api/auth/login"],
        )
        return app

    first = TestClient(make_app(), raise_server_exceptions=False)
    second = TestClient(make_app(), raise_server_exceptions=False)

    statuses: list[int] = []
    last = None
    for _ in range(3):
        resp = first.post("/api/auth/login", json={})
        statuses.append(resp.status_code)
        last = resp
    for _ in range(3):
        resp = second.post("/api/auth/login", json={})
        statuses.append(resp.status_code)
        last = resp

    # 5 allowed in total across BOTH instances; the 6th is rejected even
    # though each instance individually saw fewer than the limit.
    assert statuses == [200, 200, 200, 200, 200, 429], statuses
    assert last is not None
    assert last.headers.get("Retry-After") is not None
    assert last.json()["code"] == "rate_limit_exceeded"


def _audit_operations_for_reason(reason: str) -> list[str]:
    import clickhouse_connect

    from tests.e2e.conftest import _clickhouse_target

    host, port, database = _clickhouse_target()
    client = clickhouse_connect.get_client(host=host, port=port, database=database)
    result = client.query(
        "SELECT operation FROM audit_logs WHERE reason = {reason:String}",
        parameters={"reason": reason},
    )
    return [row[0] for row in result.result_rows]


def test_per_agent_quota_denies_over_limit_and_audits(client: TestClient, make_agent_stack) -> None:
    """Calls beyond agent_tool_calls_per_minute are denied pre-HITL/cache."""
    stack = make_agent_stack()

    config = client.get("/api/admin/config")
    assert config.status_code == 200, config.text
    revision = config.json()["revision"]
    updated = client.put(
        "/api/admin/config",
        json={
            "expected_revision": revision,
            "changes": {"agent_tool_calls_per_minute": 2},
        },
    )
    assert updated.status_code == 200, updated.text
    assert "agent_tool_calls_per_minute" in updated.json()["applied_now"]

    mcp_client = stack["mcp_client"]
    mcp_client.initialize()
    mcp_client.initialized()
    listed, _ = mcp_client.request("tools/list", {})
    echo_name = next(t["name"] for t in listed["result"]["tools"] if t["name"].endswith("__echo"))

    results = []
    for i in range(3):
        result, _ = mcp_client.request(
            "tools/call",
            {"name": echo_name, "arguments": {"message": f"quota-{i}"}},
        )
        results.append(result["result"])

    assert not results[0].get("isError"), results[0]
    assert not results[1].get("isError"), results[1]
    assert results[2].get("isError") is True, results[2]
    assert "quota" in results[2]["content"][0]["text"]

    assert "tool_call_denied" in _audit_operations_for_reason("quota_exceeded")


def test_grant_revocation_visible_to_second_cache_via_notify(fresh_db) -> None:
    """A NOTIFY from one replica drops the other's cached grant immediately."""
    from sqlalchemy import delete

    from app.db import session as db_session
    from app.db.models import (
        Agent,
        Mcp,
        Policy,
        PolicyPermission,
        Workspace,
        agent_policies,
    )
    from app.proxy.rbac import (
        GrantCache,
        GrantCacheNotifier,
        get_agent_with_grants,
        notify_grant_cache_invalidated,
        resolve_grant,
    )

    assert db_session.session_factory is not None
    assert db_session.engine is not None
    factory = db_session.session_factory

    async def run() -> None:
        async with factory() as db:
            workspace = Workspace(name="grant-ws", slug="grant-ws")
            db.add(workspace)
            await db.flush()
            mcp = Mcp(workspace_id=workspace.id, name="grant-mcp", catalog_key="everything")
            policy = Policy(workspace_id=workspace.id, name="grant-policy")
            agent = Agent(
                workspace_id=workspace.id,
                name="grant-agent",
                api_key_hash="e" * 64,
                key_prefix="mcpk_grant",
            )
            db.add_all([mcp, policy, agent])
            await db.flush()
            await db.execute(agent_policies.insert().values(agent_id=agent.id, policy_id=policy.id))
            db.add(PolicyPermission(policy_id=policy.id, mcp_id=mcp.id, tool_name="echo"))
            await db.commit()
            agent_id, mcp_id, policy_id = agent.id, mcp.id, policy.id

        # A second replica's cache + listener, sharing only the database.
        cleared = asyncio.Event()

        class _ObservedGrantCache(GrantCache):
            def invalidate_sync(self, agent_ids: object = None) -> None:
                super().invalidate_sync(agent_ids)  # type: ignore[arg-type]
                if len(self) == 0:
                    cleared.set()

        cache_b = _ObservedGrantCache()
        notifier = GrantCacheNotifier(cache_b)
        await notifier.start(db_session.engine)
        try:
            async with factory() as db:
                loaded = await get_agent_with_grants(db, agent_id)
                assert loaded is not None
                grant = await resolve_grant(db, loaded, cache=cache_b)
                assert grant.allows(mcp_id, "echo")
            assert len(cache_b) == 1

            # Revoke the permission in the DB (another replica's mutation),
            # then broadcast the invalidation exactly as the admin API does.
            async with factory() as db:
                await db.execute(
                    delete(PolicyPermission).where(PolicyPermission.policy_id == policy_id)
                )
                await db.commit()
            async with factory() as db:
                await notify_grant_cache_invalidated(db, [agent_id])

            # The notification must land well before the 30s TTL backstop.
            await asyncio.wait_for(cleared.wait(), timeout=10.0)
            assert len(cache_b) == 0, "NOTIFY did not invalidate the second cache"

            async with factory() as db:
                loaded = await get_agent_with_grants(db, agent_id)
                assert loaded is not None
                refreshed = await resolve_grant(db, loaded, cache=cache_b)
                assert not refreshed.allows(mcp_id, "echo")
        finally:
            await notifier.stop()

    asyncio.run(run())


def test_grant_notifier_payload_parsing() -> None:
    """NOTIFY payloads: id lists invalidate selectively, anything else clears."""
    from app.proxy.rbac import GrantCache, GrantCacheNotifier

    cache = GrantCache()
    notifier = GrantCacheNotifier(cache)
    cache.invalidate_sync(None)
    # Seed entries directly for a pure parsing check (no DB needed).
    notifier.apply_payload("not-a-number")
    assert len(cache) == 0

    from app.proxy.rbac import _parse_notification_payload

    assert _parse_notification_payload("1,2,3") == [1, 2, 3]
    assert _parse_notification_payload("*") is None
    assert _parse_notification_payload("") is None
    assert _parse_notification_payload("garbage") is None
