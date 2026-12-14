"""Framework-error contract tests: uniform ``{detail}`` shape (service-free).

Builds a minimal app with the real error handlers (mirroring
``tests/static/test_health.py``) so routing/validation/unhandled failures
can be exercised without Postgres, ClickHouse, or Docker, plus one
real-``create_app`` check that the interactive docs UIs are off at runtime
while the OpenAPI schema remains served. The ``{detail}`` bodies asserted
here are the CURRENT shape; the Wave 2 envelope flip changes them in
``error_handlers.py`` only.
"""

from __future__ import annotations

import ast
import logging
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import FastAPI, HTTPException, Query
from fastapi.testclient import TestClient

from mcp_gateway.error_handlers import register_error_handlers

REPO_ROOT = Path(__file__).resolve().parents[2]
_SECRET = "internal-db-password-hunter2"


def _build_client() -> TestClient:
    app = FastAPI(title="error-contract", docs_url=None, redoc_url=None)
    register_error_handlers(app)

    @app.get("/items")
    async def list_items(limit: int = Query(...)) -> dict[str, int]:
        return {"limit": limit}

    @app.get("/structured")
    async def structured() -> dict[str, str]:
        raise HTTPException(
            status_code=409,
            detail={"code": "blocked", "blockers": ["a"]},
            headers={"X-Test": "1"},
        )

    @app.get("/boom")
    async def boom() -> dict[str, str]:
        raise RuntimeError(_SECRET)

    return TestClient(app, raise_server_exceptions=False)


@pytest.fixture(scope="module")
def client() -> TestClient:
    return _build_client()


@pytest.fixture(scope="module")
def real_app() -> FastAPI:
    from mcp_gateway.main import create_app

    # Construction is database-free by design; the fake runtime is never
    # called because no lifespan/request reaches the manager in these tests.
    return create_app(container_runtime=SimpleNamespace())  # type: ignore[arg-type]


def test_unknown_route_returns_404_detail(client: TestClient) -> None:
    resp = client.get("/definitely-missing")
    assert resp.status_code == 404
    assert resp.headers["content-type"].startswith("application/json")
    assert resp.json() == {"detail": "Not Found"}


def test_wrong_method_returns_405_detail_with_allow_header(client: TestClient) -> None:
    resp = client.post("/items", json={})
    assert resp.status_code == 405
    assert resp.headers["content-type"].startswith("application/json")
    assert resp.json() == {"detail": "Method Not Allowed"}
    assert "GET" in resp.headers.get("allow", "")


def test_validation_failure_returns_422_detail_list(client: TestClient) -> None:
    resp = client.get("/items")
    assert resp.status_code == 422
    assert resp.headers["content-type"].startswith("application/json")
    detail = resp.json()["detail"]
    assert isinstance(detail, list)
    assert detail, "expected at least one validation error item"
    first = detail[0]
    assert {"loc", "msg", "type"} <= set(first)
    assert "limit" in first["loc"]


def test_validation_wrong_type_returns_422_detail_list(client: TestClient) -> None:
    resp = client.get("/items", params={"limit": "not-an-int"})
    assert resp.status_code == 422
    detail = resp.json()["detail"]
    assert isinstance(detail, list) and detail
    assert "limit" in detail[0]["loc"]


def test_http_exception_preserves_status_detail_and_headers(client: TestClient) -> None:
    resp = client.get("/structured")
    assert resp.status_code == 409
    assert resp.json() == {"detail": {"code": "blocked", "blockers": ["a"]}}
    assert resp.headers["x-test"] == "1"


def test_unhandled_exception_returns_generic_500_and_logs(
    client: TestClient, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.ERROR, logger="mcp_gateway.error_handlers"):
        resp = client.get("/boom")
    assert resp.status_code == 500
    assert resp.headers["content-type"].startswith("application/json")
    assert resp.json() == {"detail": "internal server error"}
    assert _SECRET not in resp.text
    assert any(
        record.name == "mcp_gateway.error_handlers"
        and record.levelno == logging.ERROR
        and record.exc_info is not None
        and record.exc_info[0] is RuntimeError
        for record in caplog.records
    )


def test_runtime_docs_not_served_on_minimal_app(client: TestClient) -> None:
    for path in ("/api/swagger", "/api/redoc"):
        resp = client.get(path)
        assert resp.status_code == 404, path
        assert resp.json() == {"detail": "Not Found"}


def test_main_app_disables_runtime_docs_but_serves_schema(real_app: FastAPI) -> None:
    assert real_app.docs_url is None
    assert real_app.redoc_url is None
    assert real_app.openapi_url == "/openapi.json"

    http_client = TestClient(real_app, raise_server_exceptions=False)
    for path in ("/api/swagger", "/api/redoc"):
        resp = http_client.get(path)
        assert resp.status_code == 404, path
        assert resp.headers["content-type"].startswith("application/json")
        assert resp.json() == {"detail": "Not Found"}

    schema_resp = http_client.get("/openapi.json")
    assert schema_resp.status_code == 200
    assert "openapi" in schema_resp.json()


def test_main_registers_error_handlers_and_disables_docs() -> None:
    tree = ast.parse((REPO_ROOT / "src" / "mcp_gateway" / "main.py").read_text(encoding="utf-8"))
    fastapi_keywords: dict[str, ast.expr] = {}
    handler_registered = False
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        if isinstance(node.func, ast.Name) and node.func.id == "FastAPI":
            fastapi_keywords = {kw.arg: kw.value for kw in node.keywords if kw.arg}
        if isinstance(node.func, ast.Name) and node.func.id == "register_error_handlers":
            handler_registered = True

    assert handler_registered
    for name in ("docs_url", "redoc_url"):
        value = fastapi_keywords[name]
        assert isinstance(value, ast.Constant) and value.value is None
