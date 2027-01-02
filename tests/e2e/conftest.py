"""E2E test fixtures: real Docker runtime, real Postgres, full stack."""

from __future__ import annotations

import asyncio
import json
import os
import tempfile
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from quoin_devtools.pytest_helpers import require_destructive_database_url
from quoin_devtools.testing import (
    DestructiveDatabaseError,
    ensure_destructive_database_name,
    quote_identifier,
)

TEST_DATABASE_URL_ENV = "GATEWAY_TEST_DATABASE_URL"
DESTRUCTIVE_OVERRIDE_ENV = "GATEWAY_TEST_ALLOW_DESTRUCTIVE"
DEFAULT_TEST_DATABASE_URL = "postgresql+asyncpg://gateway:gateway@127.0.0.1:5433/gateway_test"
_GUARD_ERROR_CONTEXT = (
    "the e2e suite drops and recreates every table and the migration tests drop the public schema"
)
# Shared fail-closed guard: normalize the PostgreSQL URL for asyncpg and require
# a disposable database name ending in `_test` unless GATEWAY_TEST_ALLOW_DESTRUCTIVE=1
# explicitly acknowledges destruction. The documented default applies only when
# the URL variable is unset; an explicitly empty value fails closed.
_GUARD_ENV = {
    TEST_DATABASE_URL_ENV: os.environ.get(TEST_DATABASE_URL_ENV, DEFAULT_TEST_DATABASE_URL),
    DESTRUCTIVE_OVERRIDE_ENV: os.environ.get(DESTRUCTIVE_OVERRIDE_ENV, ""),
}
_TEST_DB_URL = require_destructive_database_url(
    TEST_DATABASE_URL_ENV,
    override_env=DESTRUCTIVE_OVERRIDE_ENV,
    match="endswith",
    driver="asyncpg",
    replace_driver=True,
    environ=_GUARD_ENV,
    missing_message=(
        f"{TEST_DATABASE_URL_ENV} is not set. Point it at an empty PostgreSQL database "
        "whose name ends in _test."
    ),
    error_context=_GUARD_ERROR_CONTEXT,
)
_TEST_CH_URL = os.environ.get("GATEWAY_TEST_CLICKHOUSE_URL", "http://127.0.0.1:8123")
_TEST_SPOOL_DIR = str(Path(tempfile.gettempdir()) / f"mcp_gateway_audit_spool_test-{os.getpid()}")


def _clickhouse_target() -> tuple[str, int, str]:
    """(host, port, database) parsed from GATEWAY_TEST_CLICKHOUSE_URL."""
    from urllib.parse import urlparse

    parsed = urlparse(_TEST_CH_URL)
    database = parsed.path.strip("/") or "gateway_test"
    return parsed.hostname or "127.0.0.1", parsed.port or 8123, database


# The suite uses the real bootstrap contract: the test DSN and a fixed master
# key in the two bootstrap environment variables. No GATEWAY_* application env
# vars exist any more.
os.environ["MCP_GATEWAY_DATABASE_URL"] = _TEST_DB_URL
os.environ["MCP_GATEWAY_MASTER_KEY"] = "RzD6XYYH0BvBjQQcgsXJnUtRkQ3hYw1pwR2B2fKeKg4="

# ruff: noqa: E402  (app imports must come after bootstrap env is installed)

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.pool import NullPool

from app.audit.clickhouse_schema import _DDL
from app.db.session import configure_engine
from app.main import create_app
from app.mcps.runtime import DockerContainerRuntime

# db.session no longer builds the process engine as an import side effect.
# The e2e stack configures the real test engine explicitly here; the fresh_db
# fixture re-creates it with NullPool per test.
configure_engine(_TEST_DB_URL, poolclass=NullPool)

ADMIN_USER = "admin"
ADMIN_PASS = "correct-horse-battery-staple-42"
# Known plaintext seeded into setup_state by seed_setup_token() so tests can
# bootstrap through the real token gate without scraping the minted log line.
SETUP_TOKEN = "test-setup-token-do-not-use-in-production"
STRONG_PASSWORD = "correct-horse-battery-staple-42"


def _native_enum_types() -> dict[str, Any]:
    """Native Postgres enum types declared by the ORM (create_type=False).

    Derived from the model metadata so the schema the tests build can never
    drift from ``db/models.py``: adding a new enum (or value) needs no edit to
    the test fixtures.
    """
    from sqlalchemy import Enum as SAEnum

    from app.db import models

    enums: dict[str, SAEnum] = {}
    for table in models.Base.metadata.tables.values():
        for column in table.columns:
            column_type = column.type
            if isinstance(column_type, SAEnum) and column_type.native_enum and column_type.name:
                enums.setdefault(column_type.name, column_type)
    return enums


async def _reset_clickhouse() -> None:
    """Truncate the ClickHouse audit_logs table for a clean test state."""
    import clickhouse_connect

    host, port, database = _clickhouse_target()
    try:
        # The database must exist before a client can bind to it (client init
        # validates it), so bootstrap with an unbound client first.
        bootstrap = await clickhouse_connect.get_async_client(host=host, port=port)
        await bootstrap.command(f"CREATE DATABASE IF NOT EXISTS {database}")
        await bootstrap.close()

        client = await clickhouse_connect.get_async_client(host=host, port=port, database=database)
        # Use the production DDL so the test table can never drift from the
        # columns the writer inserts. Imported at module level so a missing
        # name fails collection instead of being swallowed below.
        await client.command(_DDL)
        await client.command("TRUNCATE TABLE audit_logs")
        await client.close()
    except Exception as exc:  # noqa: BLE001 - ClickHouse may be down; warn and continue
        import warnings

        warnings.warn(
            f"ClickHouse reset failed (tests may have stale audit data): {exc}",
            stacklevel=2,
        )

    # Drop any rows a degraded writer spooled to disk in an earlier test so
    # they cannot drain into this test's table mid-run.
    from pathlib import Path

    for spool_file in Path(_TEST_SPOOL_DIR).glob(  # noqa: ASYNC240 - test fixture cleanup
        "mcp_gateway_audit_spool*.jsonl*"
    ):
        spool_file.unlink(missing_ok=True)


def _ensure_disposable_database_name(
    database_name: str, *, environ: Mapping[str, str] | None = None
) -> None:
    try:
        ensure_destructive_database_name(
            database_name,
            override_env=DESTRUCTIVE_OVERRIDE_ENV,
            match="endswith",
            environ=environ,
            error_context=_GUARD_ERROR_CONTEXT,
        )
    except DestructiveDatabaseError as error:
        raise pytest.UsageError(str(error)) from error


async def _reset_db() -> None:
    from alembic.script import ScriptDirectory

    from app.db import migrate as db_migrate
    from app.db import models  # noqa: F401
    from app.db.session import engine

    assert engine is not None
    head = ScriptDirectory.from_config(db_migrate.alembic_config()).get_current_head()
    enum_types = _native_enum_types()

    async with engine.begin() as conn:
        # Re-check the live connection's database name before any destructive
        # DDL, in case the URL and server-side database disagree.
        database_name = str((await conn.execute(text("SELECT current_database()"))).scalar_one())
        _ensure_disposable_database_name(database_name)

        # Drop enum types first (they persist after drop_all because the ORM
        # declares them with create_type=False).
        for name in enum_types:
            await conn.execute(text(f"DROP TYPE IF EXISTS {quote_identifier(name)} CASCADE"))

        await conn.run_sync(models.Base.metadata.drop_all)

        # Re-create enum types explicitly, deriving the labels from the ORM
        # metadata so this list can never drift from db/models.py.
        for name, enum_type in enum_types.items():
            labels = ", ".join(f"'{value}'" for value in enum_type.enums)
            await conn.execute(text(f"CREATE TYPE {quote_identifier(name)} AS ENUM ({labels})"))

        await conn.run_sync(models.Base.metadata.create_all)

        # Seed the DB config the suite needs. config_state being present stops
        # ConfigStore from seeding env/default values; only these overrides are
        # loaded, everything else falls back to static defaults.
        await conn.execute(models.ConfigState.__table__.insert().values(id=1, revision=1))
        test_config = {
            "clickhouse_url": _TEST_CH_URL,
            "clickhouse_database": "gateway_test",
            "audit_spool_dir": _TEST_SPOOL_DIR,
            "frontend_mode": "dist",
            "mcp_heartbeat_interval_seconds": 1.0,
            "agent_auth_mode": "api_key",
        }
        await conn.execute(
            models.AppConfig.__table__.insert(),
            [
                {
                    "key": key,
                    "value": value,
                    "revision": 1,
                    "updated_by": "test",
                }
                for key, value in test_config.items()
            ],
        )

        # Mark the schema as fully migrated so the app's startup migration is a no-op.
        await conn.execute(text("DROP TABLE IF EXISTS alembic_version"))
        await conn.execute(
            text(
                "CREATE TABLE alembic_version "
                "(version_num VARCHAR(32) NOT NULL, PRIMARY KEY (version_num))"
            )
        )
        await conn.execute(
            text("INSERT INTO alembic_version (version_num) VALUES (:v)"), {"v": head}
        )


def pytest_collection_modifyitems(items: list[pytest.Item]) -> None:
    """Mark every service-bound test so `pytest -m e2e` selects the whole suite."""
    for item in items:
        parts = item.path.parts
        if "tests" in parts and "e2e" in parts:
            item.add_marker(pytest.mark.e2e)


@pytest.fixture
def fresh_db():
    """Reset Postgres + ClickHouse + spool. Requested transitively via
    ``client``/``app``, or directly by tests that use the DB without the app
    (lease/notifier/migration tests). Not autouse: service-free tests live in
    tests/static and must not pay for a reset they never use."""
    configure_engine(_TEST_DB_URL, poolclass=NullPool)
    asyncio.run(_reset_db())
    asyncio.run(_reset_clickhouse())
    yield


@pytest.fixture
def app(fresh_db):
    return create_app(container_runtime=DockerContainerRuntime())


def install_csrf_hook(c: TestClient) -> None:
    """Mirror the SPA's D6 double-submit hook on a raw ``TestClient``.

    Mutating requests echo the ``mcp_csrf`` cookie as the ``X-CSRF-Token``
    header. The helper works headers-direct (httpx bakes the Cookie header
    before hooks run) so fixtures that plant a bare session cookie also pass;
    see ``tests/e2e/csrf_hook.py``. Requests without a session cookie (bearer
    MCP, public, session-establishing) are untouched.
    """
    import httpx

    from app.auth.csrf import mint_for_session
    from app.auth.runtime import AuthRuntime
    from app.config_store import ConfigStore
    from tests.e2e.csrf_hook import attach_csrf_header

    runtime = AuthRuntime.from_reader(ConfigStore.instance().runtime_snapshot())

    def _attach_csrf(request: httpx.Request) -> None:
        attach_csrf_header(
            request,
            c.cookies,
            session_cookie_name=runtime.session_cookie_name,
            mint=lambda raw: mint_for_session(raw, runtime),
        )

    c.event_hooks = {"request": [_attach_csrf]}


@pytest.fixture
def client(app):
    with TestClient(app) as c:
        install_csrf_hook(c)
        yield c


@pytest.fixture
def runtime_config(client: TestClient):
    """Override the request ``RuntimeSnapshot`` for the rest of the test.

    Auth/OIDC tests used to monkeypatch the process settings singleton. Request
    paths now read one injected snapshot, so the supported test seam is a
    FastAPI dependency override that merges explicit values over the store's
    loaded revision (secrets stay available for CSRF/session helpers). The app
    is function-scoped, so the override cannot leak into another test.
    """
    from app.api.deps import get_runtime_snapshot
    from app.config_reader import RuntimeSnapshot
    from app.config_registry import SECRET_KEYS
    from app.config_store import ConfigStore

    def _override(*, secrets: dict[str, str] | None = None, **values: Any) -> None:
        base = ConfigStore.instance().runtime_snapshot()
        # A secret key passed positionally still lands in the secret channel:
        # RuntimeSnapshot reads it through get_effective_secret.
        inline_secrets = {key: value for key, value in values.items() if key in SECRET_KEYS}
        plain_values = {key: value for key, value in values.items() if key not in SECRET_KEYS}
        extra_secrets = {**inline_secrets, **dict(secrets or {})}
        snapshot = RuntimeSnapshot(
            revision=base.revision,
            loaded=True,
            values={**base.values, **plain_values},
            secrets={**base.secrets, **extra_secrets},
            applied_values={**base.applied_values, **plain_values},
            applied_secrets={**base.applied_secrets, **extra_secrets},
        )
        client.app.dependency_overrides[get_runtime_snapshot] = lambda: snapshot

    return _override


def audit_rows_from_clickhouse() -> list[tuple[str, str, str | None]]:
    """Query ClickHouse for audit rows ordered by ts (for test assertions)."""
    import clickhouse_connect

    host, port, database = _clickhouse_target()
    client = clickhouse_connect.get_client(host=host, port=port, database=database)
    result = client.query("SELECT operation, actor_type, actor_id FROM audit_logs ORDER BY ts")
    return [(row[0], row[1], row[2]) for row in result.result_rows]


def _run_coroutine(coro_factory) -> object:
    """Run ``coro_factory()`` to completion from sync or async test code.

    ``asyncio.run`` refuses to nest inside a running loop (async tests call
    ``bootstrap_and_login``), so offload to a helper thread with its own
    loop in that case.
    """
    import asyncio
    import threading

    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(coro_factory())

    outcome: dict[str, object] = {}

    def _target() -> None:
        try:
            outcome["value"] = asyncio.run(coro_factory())
        except BaseException as exc:  # noqa: BLE001 - re-raised in the caller thread
            outcome["error"] = exc

    thread = threading.Thread(target=_target, daemon=True)
    thread.start()
    thread.join()
    if "error" in outcome:
        raise outcome["error"]  # type: ignore[misc]
    return outcome.get("value")


def seed_setup_token(token: str = SETUP_TOKEN, *, attempts: int = 0) -> str:
    """Store ``token``'s hash in the setup_state singleton; return the token."""
    from app.auth.bootstrap import SETUP_STATE_ID, hash_setup_token
    from app.db.models import SetupState
    from app.db.session import session_factory

    async def _seed() -> None:
        assert session_factory is not None
        async with session_factory() as db:
            state = await db.get(SetupState, SETUP_STATE_ID)
            if state is None:
                db.add(
                    SetupState(
                        id=SETUP_STATE_ID,
                        token_hash=hash_setup_token(token),
                        attempts=attempts,
                    )
                )
            else:
                state.token_hash = hash_setup_token(token)
                state.attempts = attempts
            await db.commit()

    _run_coroutine(_seed)
    return token


def read_setup_state() -> tuple[str | None, int] | None:
    """Return ``(token_hash, attempts)`` from setup_state, or None if no row."""
    from app.auth.bootstrap import SETUP_STATE_ID
    from app.db.models import SetupState
    from app.db.session import session_factory

    async def _read() -> tuple[str | None, int] | None:
        assert session_factory is not None
        async with session_factory() as db:
            state = await db.get(SetupState, SETUP_STATE_ID)
            return None if state is None else (state.token_hash, state.attempts)

    result = _run_coroutine(_read)
    return result  # type: ignore[return-value]


def bootstrap_and_login(
    client: TestClient, username: str = ADMIN_USER, password: str = ADMIN_PASS
) -> None:
    status = client.get("/api/admin/bootstrap-status").json()
    if status["needs_bootstrap"]:
        resp = client.post(
            "/api/admin/bootstrap",
            json={
                "username": username,
                "password": password,
                "setup_token": seed_setup_token(),
            },
        )
        assert resp.status_code == 201, resp.text
    resp = client.post("/api/auth/login", json={"login": username, "password": password})
    assert resp.status_code == 204, resp.text


def get_workspace(client: TestClient, name: str = "default") -> dict:
    for ws in client.get("/api/admin/workspaces").json():
        if ws["name"] == name:
            return ws
    raise AssertionError(f"workspace {name!r} not found")


def create_workspace(client: TestClient, name: str) -> dict:
    resp = client.post("/api/admin/workspaces", json={"name": name})
    assert resp.status_code == 201, resp.text
    return resp.json()


def create_mcp(
    client: TestClient,
    name: str,
    workspace_id: int,
    catalog_key: str = "everything",
    enabled: bool = True,
) -> dict:
    body = {
        "name": name,
        "catalog_key": catalog_key,
        "workspace_id": workspace_id,
        "enabled": enabled,
    }
    resp = client.post("/api/admin/mcps", json=body)
    assert resp.status_code == 201, resp.text
    return resp.json()


def wait_mcp_status(client: TestClient, mcp_id: int, status: str, timeout: float = 60.0) -> dict:
    """Wait on the handle's real status transition instead of polling.

    The manager mutates ``McpHandle.transition`` on the app event-loop thread;
    wrap that single method with a ``threading.Event`` barrier so the sync
    test returns the moment the target state lands (and never accepts an
    intermediate state or fixed sleep).
    """
    import threading

    manager = getattr(client.app.state, "manager", None)
    handle = None if manager is None else manager._handles.get(mcp_id)
    if handle is not None and str(handle.status) != status:
        reached = threading.Event()
        original = handle.transition

        def observed(state: object, **kwargs: Any) -> None:
            original(state, **kwargs)  # type: ignore[arg-type]
            if str(state) == status:
                reached.set()

        handle.transition = observed  # type: ignore[method-assign]
        try:
            if str(handle.status) != status and not reached.wait(timeout):
                resp = client.get(f"/api/admin/mcps/{mcp_id}")
                data = resp.json() if resp.status_code == 200 else {}
                raise AssertionError(f"mcp {mcp_id} never reached status {status!r}: {data}")
        finally:
            handle.transition = original  # type: ignore[method-assign]
    resp = client.get(f"/api/admin/mcps/{mcp_id}")
    assert resp.status_code == 200
    data = resp.json()
    assert data["status"] == status, (
        f"mcp {mcp_id} status is {data['status']!r}, expected {status!r}"
    )
    return data


def create_policy(
    client: TestClient,
    name: str,
    permissions: list[dict],
    workspace_id: int,
) -> dict:
    resp = client.post(
        "/api/admin/policies",
        json={"name": name, "permissions": permissions, "workspace_id": workspace_id},
    )
    assert resp.status_code == 201, resp.text
    return resp.json()


def create_agent(
    client: TestClient,
    name: str,
    policy_ids: list[int],
    workspace_id: int,
    tool_exposure_mode: str | None = None,
) -> dict:
    body: dict = {
        "name": name,
        "policy_ids": policy_ids,
        "workspace_id": workspace_id,
    }
    if tool_exposure_mode is not None:
        body["tool_exposure_mode"] = tool_exposure_mode
    resp = client.post("/api/admin/agents", json=body)
    assert resp.status_code == 201, resp.text
    return resp.json()


def create_oidc_user(client: TestClient, username: str, *, enabled: bool = True) -> dict:
    """Create an OIDC user directly in the DB and return its public dict."""
    import asyncio

    from app.db.models import User
    from app.db.session import session_factory

    async def _create() -> dict:
        assert session_factory is not None
        async with session_factory() as db:
            user = User(
                username=username,
                oidc_subject=f"sub-{username}",
                display_name=username.title(),
                email=f"{username}@example.com",
                enabled=enabled,
            )
            db.add(user)
            await db.commit()
            await db.refresh(user)
            return {
                "id": user.id,
                "username": user.username,
                "oidc_subject": user.oidc_subject,
                "display_name": user.display_name,
                "email": user.email,
                "enabled": user.enabled,
            }

    return asyncio.run(_create())


def login_oidc_user(client: TestClient, user_id: int) -> None:
    """Set a valid user session cookie on the TestClient for ``user_id``."""
    import asyncio

    from app.auth.runtime import AuthRuntime
    from app.auth.sessions import create_user_session
    from app.config_store import ConfigStore
    from app.db.models import User
    from app.db.session import session_factory

    runtime = AuthRuntime.from_reader(ConfigStore.instance().runtime_snapshot())

    async def _login() -> str:
        assert session_factory is not None
        async with session_factory() as db:
            user = await db.get(User, user_id)
            assert user is not None
            return await create_user_session(
                db,
                user,
                ip="127.0.0.1",
                user_agent="test",
                ttl_hours=runtime.session_ttl_hours,
            )

    raw = asyncio.run(_login())
    # Replace any admin/previous-user session; httpx keeps cookies with the
    # same name but different domain/path attributes, which would otherwise let
    # the stale admin session win in current_user_or_admin().
    client.cookies.clear()
    client.cookies.set(runtime.session_cookie_name, raw)


def add_workspace_member(
    client: TestClient, workspace_id: int, username: str, role: str = "admin"
) -> dict:
    """Create an OIDC user and add them to a workspace with ``role``."""
    user = create_oidc_user(client, username)
    added = client.post(
        f"/api/workspaces/{workspace_id}/members",
        json={"user_id": user["id"], "role": role},
    )
    assert added.status_code == 201, added.text
    return user


@contextmanager
def as_user(client: TestClient, user_id: int) -> Iterator[None]:
    """Run the block authenticated as ``user_id``, restoring cookies after."""
    saved = list(client.cookies.jar)
    try:
        login_oidc_user(client, user_id)
        yield
    finally:
        client.cookies.clear()
        for cookie in saved:
            client.cookies.jar.set_cookie(cookie)


@pytest.fixture
def make_agent_stack(client: TestClient):
    """Factory: bootstrap + workspace + connected MCP + policy + agent."""

    def _make(
        *,
        catalog_key: str = "everything",
        ws_name: str = "e2e-ws",
        mcp_name: str = "e2e-everything",
        agent_name: str = "e2e-agent",
        policy_name: str = "e2e-policy",
        tool: str = "echo",
        exposure_mode: str | None = None,
        wait: bool = True,
    ) -> dict:
        bootstrap_and_login(client)
        ws = create_workspace(client, ws_name)
        mcp = create_mcp(client, mcp_name, ws["id"], catalog_key=catalog_key)
        if wait:
            wait_mcp_status(client, mcp["id"], "connected")
        policy = create_policy(
            client, policy_name, [{"mcp_id": mcp["id"], "tool_name": tool}], ws["id"]
        )
        agent = create_agent(
            client,
            agent_name,
            [policy["id"]],
            ws["id"],
            tool_exposure_mode=exposure_mode,
        )
        return {
            "client": client,
            "workspace": ws,
            "mcp": mcp,
            "policy": policy,
            "agent": agent,
            "api_key": agent["api_key"],
            "guid": agent["guid"],
            "mcp_client": McpClient(client, agent["api_key"], agent["guid"]),
        }

    return _make


class McpClient:
    """Minimal JSON-RPC client over the gateway's /mcp/{guid} Streamable HTTP endpoint."""

    PROTOCOL = "2025-03-26"

    def __init__(self, client: TestClient, api_key: str, agent_guid: str | None = None) -> None:
        self.client = client
        self.api_key = api_key
        self.agent_guid = agent_guid
        self.session_id: str | None = None
        self._request_id = 0

    def _headers(self) -> dict[str, str]:
        headers = {
            "Authorization": f"Bearer {self.api_key}",
            "Accept": "application/json, text/event-stream",
        }
        if self.session_id:
            headers["Mcp-Session-Id"] = self.session_id
            headers["Mcp-Protocol-Version"] = self.PROTOCOL
        return headers

    @staticmethod
    def _parse_sse(body: str) -> list[dict]:
        events: list[dict] = []
        data_lines: list[str] = []
        for line in body.splitlines():
            if line.startswith("data: "):
                data_lines.append(line[6:])
            elif not line.strip() and data_lines:
                events.append(json.loads("\n".join(data_lines)))
                data_lines = []
        if data_lines:
            events.append(json.loads("\n".join(data_lines)))
        return events

    @property
    def _mcp_url(self) -> str:
        if self.agent_guid:
            return f"/mcp/{self.agent_guid}"
        return "/mcp"

    def initialize(self) -> dict:
        resp = self.client.post(
            self._mcp_url,
            json={
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {
                    "protocolVersion": self.PROTOCOL,
                    "capabilities": {},
                    "clientInfo": {"name": "test-client", "version": "1.0"},
                },
            },
            headers=self._headers(),
        )
        assert resp.status_code in (200, 202), resp.text
        self.session_id = resp.headers.get("mcp-session-id")
        events = self._parse_sse(resp.text)
        assert events, f"empty initialize response: {resp.text!r}"
        result = events[-1]
        assert "result" in result, result
        return result

    def initialized(self) -> None:
        resp = self.client.post(
            self._mcp_url,
            json={"jsonrpc": "2.0", "method": "notifications/initialized"},
            headers=self._headers(),
        )
        assert resp.status_code == 202, resp.text

    def post_raw(self, payload: dict, headers: dict[str, str] | None = None):
        """POST a JSON-RPC payload without the client's auth/session headers.

        For exercising middleware rejections (missing/invalid bearer token,
        disabled agent) that happen before any session exists.
        """
        return self.client.post(self._mcp_url, json=payload, headers=headers or {})

    def request(self, method: str, params: dict) -> tuple[dict, int]:
        self._request_id += 1
        rid = self._request_id
        resp = self.client.post(
            self._mcp_url,
            json={"jsonrpc": "2.0", "id": rid, "method": method, "params": params},
            headers=self._headers(),
        )
        assert resp.status_code in (200, 202), resp.text
        events = self._parse_sse(resp.text)
        assert events, f"empty response for {method}: {resp.text!r}"
        return events[-1], resp.status_code
