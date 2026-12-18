"""Canonical error-envelope contract tests (service-free).

Builds a minimal app with the real error handlers (mirroring
``tests/static/test_health.py``) so routing/validation/unhandled failures can
be exercised without Postgres, ClickHouse, or Docker, plus one real-``create_app``
check that the interactive docs UIs are off at runtime while the OpenAPI schema
remains served. Every error carries the canonical RFC 9457-style fields
asserted here while keeping the historical ``detail`` payload as an additive
legacy alias.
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
from mcp_gateway.middleware.trace_id import TraceIDMiddleware

REPO_ROOT = Path(__file__).resolve().parents[2]
_SECRET = "internal-db-password-hunter2"
_PROBLEM_JSON = "application/problem+json"


def _build_app() -> FastAPI:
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

    return app


def _assert_problem(resp, *, status: int, code: str) -> dict:  # noqa: ANN001
    assert resp.status_code == status
    assert resp.headers["content-type"].startswith(_PROBLEM_JSON)
    body = resp.json()
    assert body["type"] == "about:blank"
    assert body["status"] == status
    assert body["code"] == code
    assert isinstance(body["title"], str) and body["title"]
    assert body["instance"] == resp.request.url.path
    return body


@pytest.fixture(scope="module")
def client() -> TestClient:
    return TestClient(_build_app(), raise_server_exceptions=False)


@pytest.fixture(scope="module")
def real_app() -> FastAPI:
    from mcp_gateway.main import create_app

    # Construction is database-free by design; the fake runtime is never
    # called because no lifespan/request reaches the manager in these tests.
    return create_app(container_runtime=SimpleNamespace())  # type: ignore[arg-type]


def test_unknown_route_returns_canonical_404(client: TestClient) -> None:
    body = _assert_problem(client.get("/definitely-missing"), status=404, code="not_found")
    assert body["detail"] == "Not Found"
    # No trace middleware on this app: the optional correlation id is omitted.
    assert "request_id" not in body


def test_wrong_method_returns_canonical_405_with_allow_header(client: TestClient) -> None:
    resp = client.post("/items", json={})
    body = _assert_problem(resp, status=405, code="method_not_allowed")
    assert body["detail"] == "Method Not Allowed"
    assert "GET" in resp.headers.get("allow", "")


def test_validation_failure_returns_canonical_422_and_legacy_detail_list(
    client: TestClient,
) -> None:
    body = _assert_problem(client.get("/items"), status=422, code="validation_error")
    detail = body["detail"]
    assert isinstance(detail, list)
    assert detail, "expected at least one validation error item"
    first = detail[0]
    assert {"loc", "msg", "type"} <= set(first)
    assert "limit" in first["loc"]

    errors = body["errors"]
    assert isinstance(errors, list) and errors
    assert errors[0]["field"] == "query.limit"
    assert errors[0]["code"]
    assert errors[0]["detail"]


def test_validation_wrong_type_returns_canonical_422(client: TestClient) -> None:
    body = _assert_problem(
        client.get("/items", params={"limit": "not-an-int"}),
        status=422,
        code="validation_error",
    )
    detail = body["detail"]
    assert isinstance(detail, list) and detail
    assert "limit" in detail[0]["loc"]
    assert body["errors"][0]["field"] == "query.limit"


def test_http_exception_preserves_status_detail_and_headers(client: TestClient) -> None:
    resp = client.get("/structured")
    body = _assert_problem(resp, status=409, code="blocked")
    # The structured legacy detail is preserved verbatim.
    assert body["detail"] == {"code": "blocked", "blockers": ["a"]}
    assert resp.headers["x-test"] == "1"


def test_unhandled_exception_returns_generic_500_and_logs(
    client: TestClient, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.ERROR, logger="mcp_gateway.error_handlers"):
        resp = client.get("/boom")
    body = _assert_problem(resp, status=500, code="internal_error")
    assert body["detail"] == "internal server error"
    assert _SECRET not in resp.text
    assert any(
        record.name == "mcp_gateway.error_handlers"
        and record.levelno == logging.ERROR
        and record.exc_info is not None
        and record.exc_info[0] is RuntimeError
        for record in caplog.records
    )


def test_request_id_is_correlated_in_envelope_and_header() -> None:
    app = _build_app()
    app.add_middleware(TraceIDMiddleware)
    client = TestClient(app, raise_server_exceptions=False)

    resp = client.get("/definitely-missing", headers={"X-Request-ID": "corr-test"})
    body = resp.json()
    assert resp.headers["x-request-id"] == "corr-test"
    assert body["request_id"] == "corr-test"
    assert body["code"] == "not_found"


def test_runtime_docs_not_served_on_minimal_app(client: TestClient) -> None:
    for path in ("/api/swagger", "/api/redoc"):
        resp = client.get(path)
        assert resp.status_code == 404, path
        body = resp.json()
        assert body["detail"] == "Not Found"
        assert body["code"] == "not_found"


def test_main_app_disables_runtime_docs_but_serves_schema(real_app: FastAPI) -> None:
    assert real_app.docs_url is None
    assert real_app.redoc_url is None
    assert real_app.openapi_url == "/openapi.json"

    http_client = TestClient(real_app, raise_server_exceptions=False)
    for path in ("/api/swagger", "/api/redoc"):
        resp = http_client.get(path)
        assert resp.status_code == 404, path
        assert resp.headers["content-type"].startswith(_PROBLEM_JSON)
        body = resp.json()
        assert body["detail"] == "Not Found"
        assert body["code"] == "not_found"
        # The real app runs the trace middleware, so errors carry the id.
        assert body["request_id"] == resp.headers["x-request-id"]

    schema_resp = http_client.get("/openapi.json")
    assert schema_resp.status_code == 200
    schema = schema_resp.json()
    assert "openapi" in schema
    # The canonical envelope is documented on operations (generated TS owns it).
    assert "ErrorEnvelope" in schema["components"]["schemas"]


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
