"""Health/readiness probes and the SPA catch-all guard (service-free).

Builds a minimal app from the real health + frontend routers (health first,
frontend catch-all last, mirroring composition order) against fake DB
engines/managers and a temp web dist, so no Postgres/ClickHouse/Docker is
needed. Covers: /readyz shape + 2s bound + never-raises, /healthz shallowness,
unknown API-space/probe-shaped paths returning JSON 404 instead of the SPA
shell, SPA deep links still serving HTML, and the Docker/compose liveness
healthchecks.
"""

from __future__ import annotations

import asyncio
import base64
import os
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml
from fastapi import FastAPI
from fastapi.testclient import TestClient

# Bootstrap env must exist before any mcp_gateway import (mirrors
# scripts/export_openapi.py); gateway imports below stay inside helpers.
if not os.environ.get("MCP_GATEWAY_DATABASE_URL"):
    os.environ["MCP_GATEWAY_DATABASE_URL"] = (
        "postgresql+asyncpg://gateway:gateway@127.0.0.1:5432/gateway"
    )
if not os.environ.get("MCP_GATEWAY_MASTER_KEY"):
    os.environ["MCP_GATEWAY_MASTER_KEY"] = base64.b64encode(b"0" * 32).decode()

REPO_ROOT = Path(__file__).resolve().parents[2]
_SPA_MARKER = "<title>gateway-spa</title>"


class _FakeConnection:
    def __init__(self, behaviour: str) -> None:
        self._behaviour = behaviour

    async def execute(self, _statement: object) -> None:
        if self._behaviour == "fail":
            raise RuntimeError("database is down")
        if self._behaviour == "hang":
            await asyncio.sleep(30)


class _FakeConnect:
    def __init__(self, behaviour: str) -> None:
        self._behaviour = behaviour

    async def __aenter__(self) -> _FakeConnection:
        if self._behaviour == "connect_raises":
            raise RuntimeError("cannot connect")
        return _FakeConnection(self._behaviour)

    async def __aexit__(self, *_exc: object) -> None:
        return None


class _FakeEngine:
    def __init__(self, behaviour: str = "ok") -> None:
        self._behaviour = behaviour

    def connect(self) -> _FakeConnect:
        return _FakeConnect(self._behaviour)


class _ExplodingManager:
    @property
    def started(self) -> bool:
        raise RuntimeError("manager probe exploded")


class _ExplodingAuditWriter:
    def audit_readiness(self) -> str:
        raise RuntimeError("audit probe exploded")


def _build_client(tmp_path, monkeypatch, *, engine, manager, audit_writer=None):
    from mcp_gateway import frontend
    from mcp_gateway.api import health as health_module

    dist = tmp_path / "dist"
    dist.mkdir(exist_ok=True)
    (dist / "index.html").write_text(
        "<!doctype html><html><head>" + _SPA_MARKER + "</head><body>spa</body></html>",
        encoding="utf-8",
    )
    monkeypatch.setattr(frontend.settings, "web_dist_dir", dist)
    monkeypatch.setattr(frontend.settings, "frontend_mode", "dist")

    app = FastAPI()
    app.include_router(health_module.router)
    app.include_router(frontend.router)
    app.state.database_engine = engine
    app.state.manager = manager
    # Present-but-None exercises the not_configured audit leg
    # deterministically, independent of the clickhouse writer singleton.
    app.state.audit_writer = audit_writer
    return TestClient(app), health_module


def test_database_engine_prefers_app_state_override() -> None:
    from mcp_gateway.api import health as health_module

    engine = _FakeEngine("ok")
    request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(database_engine=engine)))
    assert health_module._database_engine(request) is engine


def test_database_engine_falls_back_to_configured_session_engine() -> None:
    from mcp_gateway.api import health as health_module
    from mcp_gateway.db import session as db_session_module

    request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace()))
    assert health_module._database_engine(request) is db_session_module.engine


def test_database_engine_present_none_means_not_configured() -> None:
    from mcp_gateway.api import health as health_module

    request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(database_engine=None)))
    assert health_module._database_engine(request) is None


def test_healthz_is_shallow_and_no_store(tmp_path, monkeypatch) -> None:
    # Even with deps that explode on contact, liveness answers 200: it must
    # never touch the database or the manager.
    client, _health = _build_client(
        tmp_path,
        monkeypatch,
        engine=_FakeEngine("connect_raises"),
        manager=_ExplodingManager(),
    )
    resp = client.get("/healthz")
    assert resp.status_code == 200
    assert resp.json() == {"status": "ok"}
    assert resp.headers["cache-control"] == "no-store"
    assert resp.headers["content-type"].startswith("application/json")


def test_readyz_ready_shape_and_no_store(tmp_path, monkeypatch) -> None:
    client, _health = _build_client(
        tmp_path,
        monkeypatch,
        engine=_FakeEngine("ok"),
        manager=SimpleNamespace(started=True),
    )
    resp = client.get("/readyz")
    assert resp.status_code == 200
    assert resp.json() == {
        "status": "ready",
        "checks": {"database": "ok", "manager": "ok", "audit": "not_configured"},
    }
    assert resp.headers["cache-control"] == "no-store"
    # The catch-all must not shadow the canonical probe with SPA HTML.
    assert resp.headers["content-type"].startswith("application/json")


def test_readyz_database_failure_populates_checks(tmp_path, monkeypatch) -> None:
    client, _health = _build_client(
        tmp_path,
        monkeypatch,
        engine=_FakeEngine("fail"),
        manager=SimpleNamespace(started=True),
    )
    resp = client.get("/readyz")
    assert resp.status_code == 503
    assert resp.json() == {
        "status": "not_ready",
        "reason": "database_unavailable",
        "checks": {"database": "unavailable", "manager": "ok", "audit": "not_configured"},
    }
    assert resp.headers["cache-control"] == "no-store"


def test_readyz_engine_not_configured(tmp_path, monkeypatch) -> None:
    client, _health = _build_client(
        tmp_path,
        monkeypatch,
        engine=None,
        manager=SimpleNamespace(started=True),
    )
    resp = client.get("/readyz")
    assert resp.status_code == 503
    assert resp.json() == {
        "status": "not_ready",
        "reason": "database_unavailable",
        "checks": {"database": "not_configured", "manager": "ok", "audit": "not_configured"},
    }


def test_readyz_manager_not_started(tmp_path, monkeypatch) -> None:
    client, _health = _build_client(
        tmp_path,
        monkeypatch,
        engine=_FakeEngine("ok"),
        manager=SimpleNamespace(started=False),
    )
    resp = client.get("/readyz")
    assert resp.status_code == 503
    assert resp.json() == {
        "status": "not_ready",
        "reason": "manager_not_started",
        "checks": {"database": "ok", "manager": "unavailable", "audit": "not_configured"},
    }


def test_readyz_manager_missing_is_not_configured(tmp_path, monkeypatch) -> None:
    client, _health = _build_client(
        tmp_path,
        monkeypatch,
        engine=_FakeEngine("ok"),
        manager=None,
    )
    resp = client.get("/readyz")
    assert resp.status_code == 503
    assert resp.json()["checks"] == {
        "database": "ok",
        "manager": "not_configured",
        "audit": "not_configured",
    }
    assert resp.json()["reason"] == "manager_not_started"


def test_readyz_never_raises_when_deps_explode(tmp_path, monkeypatch) -> None:
    # TestClient re-raises server exceptions by default, so reaching the
    # assertions proves the handler converted failures into a 503 body.
    client, _health = _build_client(
        tmp_path,
        monkeypatch,
        engine=_FakeEngine("connect_raises"),
        manager=_ExplodingManager(),
    )
    resp = client.get("/readyz")
    assert resp.status_code == 503
    assert resp.json() == {
        "status": "not_ready",
        "reason": "database_unavailable",
        "checks": {"database": "unavailable", "manager": "unavailable", "audit": "not_configured"},
    }


def test_readyz_database_ping_bounded_at_two_seconds(tmp_path, monkeypatch) -> None:
    client, health_module = _build_client(
        tmp_path,
        monkeypatch,
        engine=_FakeEngine("hang"),
        manager=SimpleNamespace(started=True),
    )
    assert health_module._DB_PING_TIMEOUT_SECONDS == 2.0
    # Shrink the bound so the test does not wait it out; the default above is
    # the 2s standard. A hanging ping must still surface as unavailable.
    monkeypatch.setattr(health_module, "_DB_PING_TIMEOUT_SECONDS", 0.2)
    started_at = time.monotonic()
    resp = client.get("/readyz")
    elapsed = time.monotonic() - started_at
    assert resp.status_code == 503
    assert resp.json()["checks"]["database"] == "unavailable"
    assert elapsed < 2.0


def test_readyz_audit_ok_when_writer_healthy(tmp_path, monkeypatch) -> None:
    # The fake carries only audit_readiness (no query/ping surface): a
    # healthy verdict comes from writer state, never a live CH probe.
    client, _health = _build_client(
        tmp_path,
        monkeypatch,
        engine=_FakeEngine("ok"),
        manager=SimpleNamespace(started=True),
        audit_writer=SimpleNamespace(audit_readiness=lambda: "ok"),
    )
    resp = client.get("/readyz")
    assert resp.status_code == 200
    assert resp.json() == {
        "status": "ready",
        "checks": {"database": "ok", "manager": "ok", "audit": "ok"},
    }


def test_readyz_audit_unavailable_fails_readiness(tmp_path, monkeypatch) -> None:
    client, _health = _build_client(
        tmp_path,
        monkeypatch,
        engine=_FakeEngine("ok"),
        manager=SimpleNamespace(started=True),
        audit_writer=SimpleNamespace(audit_readiness=lambda: "unavailable"),
    )
    resp = client.get("/readyz")
    assert resp.status_code == 503
    assert resp.json() == {
        "status": "not_ready",
        "reason": "audit_unavailable",
        "checks": {"database": "ok", "manager": "ok", "audit": "unavailable"},
    }
    assert resp.headers["cache-control"] == "no-store"
    # Liveness stays green: readiness failure must not restart-loop.
    assert client.get("/healthz").status_code == 200


def test_readyz_audit_not_configured_does_not_fail(tmp_path, monkeypatch) -> None:
    client, _health = _build_client(
        tmp_path,
        monkeypatch,
        engine=_FakeEngine("ok"),
        manager=SimpleNamespace(started=True),
        audit_writer=None,
    )
    resp = client.get("/readyz")
    assert resp.status_code == 200
    assert resp.json()["checks"]["audit"] == "not_configured"
    assert resp.json()["status"] == "ready"


def test_readyz_audit_writer_explodes_never_raises(tmp_path, monkeypatch) -> None:
    client, _health = _build_client(
        tmp_path,
        monkeypatch,
        engine=_FakeEngine("ok"),
        manager=SimpleNamespace(started=True),
        audit_writer=_ExplodingAuditWriter(),
    )
    resp = client.get("/readyz")
    assert resp.status_code == 503
    assert resp.json()["reason"] == "audit_unavailable"
    assert resp.json()["checks"]["audit"] == "unavailable"


def test_readyz_reason_precedence_database_over_audit(tmp_path, monkeypatch) -> None:
    client, _health = _build_client(
        tmp_path,
        monkeypatch,
        engine=_FakeEngine("fail"),
        manager=SimpleNamespace(started=True),
        audit_writer=SimpleNamespace(audit_readiness=lambda: "unavailable"),
    )
    resp = client.get("/readyz")
    assert resp.status_code == 503
    assert resp.json()["reason"] == "database_unavailable"
    assert resp.json()["checks"] == {
        "database": "unavailable",
        "manager": "ok",
        "audit": "unavailable",
    }


@pytest.mark.parametrize("path", ["/api/unknown", "/api/v1/readyz", "/api/nope/deeper", "/api"])
def test_unknown_api_paths_return_json_404_not_spa(tmp_path, monkeypatch, path) -> None:
    client, _health = _build_client(
        tmp_path,
        monkeypatch,
        engine=_FakeEngine("ok"),
        manager=SimpleNamespace(started=True),
    )
    resp = client.get(path)
    assert resp.status_code == 404
    assert resp.headers["content-type"].startswith("application/problem+json")
    body = resp.json()
    assert body["detail"] == "Not Found"
    assert body["code"] == "not_found"
    assert _SPA_MARKER not in resp.text


def test_unknown_api_post_returns_json_404_not_spa(tmp_path, monkeypatch) -> None:
    client, _health = _build_client(
        tmp_path,
        monkeypatch,
        engine=_FakeEngine("ok"),
        manager=SimpleNamespace(started=True),
    )
    resp = client.post("/api/unknown", json={})
    assert resp.status_code == 404
    assert resp.headers["content-type"].startswith("application/problem+json")
    assert resp.json()["code"] == "not_found"
    assert _SPA_MARKER not in resp.text


@pytest.mark.parametrize("path", ["/health", "/livez", "/ready", "/health/ready", "/readyz/extra"])
def test_probe_shaped_paths_return_json_404_not_spa(tmp_path, monkeypatch, path) -> None:
    client, _health = _build_client(
        tmp_path,
        monkeypatch,
        engine=_FakeEngine("ok"),
        manager=SimpleNamespace(started=True),
    )
    resp = client.get(path)
    assert resp.status_code == 404
    assert resp.headers["content-type"].startswith("application/problem+json")
    body = resp.json()
    assert body["detail"] == "Not Found"
    assert body["code"] == "not_found"
    assert _SPA_MARKER not in resp.text


@pytest.mark.parametrize("path", ["/mcps/catalog", "/settings", "/docs/operations"])
def test_spa_deep_links_still_serve_index_html(tmp_path, monkeypatch, path) -> None:
    client, _health = _build_client(
        tmp_path,
        monkeypatch,
        engine=_FakeEngine("ok"),
        manager=SimpleNamespace(started=True),
    )
    resp = client.get(path)
    assert resp.status_code == 200
    assert resp.headers["content-type"].startswith("text/html")
    assert _SPA_MARKER in resp.text


def test_dockerfile_healthcheck_probes_liveness() -> None:
    text = (REPO_ROOT / "Dockerfile").read_text(encoding="utf-8")
    start = text.index("HEALTHCHECK")
    segment = text[start : text.index("\n\n", start)]
    assert "--interval=30s" in segment
    assert "--timeout=5s" in segment
    assert "--start-period=10s" in segment
    assert "--retries=3" in segment
    assert "http://127.0.0.1:80/healthz" in segment
    assert "readyz" not in segment


def test_compose_app_healthcheck_probes_liveness() -> None:
    compose = yaml.safe_load((REPO_ROOT / "compose.yaml").read_text(encoding="utf-8"))
    healthcheck = compose["services"]["app"]["healthcheck"]
    test_command = " ".join(str(part) for part in healthcheck["test"])
    assert "http://127.0.0.1:80/healthz" in test_command
    assert "readyz" not in test_command
    assert healthcheck["interval"] == "30s"
    assert healthcheck["timeout"] == "5s"
    assert healthcheck["retries"] == 3
    assert healthcheck["start_period"] == "10s"
