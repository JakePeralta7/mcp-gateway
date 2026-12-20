"""Canonical error-envelope contract tests (service-free).

Builds a minimal app with the real error handlers (mirroring
``tests/static/test_health.py``) so routing/validation/unhandled failures can
be exercised without Postgres, ClickHouse, or Docker, plus one real-``create_app``
check that the interactive docs UIs are off at runtime while the OpenAPI schema
remains served. Every error carries the canonical RFC 9457-style fields,
``detail`` is always a string, and structured payloads live in the canonical
extension members (``errors``, ``blockers``, ``code``) instead of legacy
aliases or a list/object ``detail``.
"""

from __future__ import annotations

import ast
import json
import logging
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import FastAPI, HTTPException, Query
from fastapi.testclient import TestClient

from mcp_gateway.api.schemas.errors import ErrorEnvelope
from mcp_gateway.error_handlers import register_error_handlers
from mcp_gateway.middleware.trace_id import TraceIDMiddleware

REPO_ROOT = Path(__file__).resolve().parents[2]
# Backend-only copy: the frontend contract test reads the shared
# errorEnvelopes table from @jakeperalta7/ui-components/test/errorEnvelopes.
CONTRACT_FIXTURE = REPO_ROOT / "web" / "src" / "test" / "error-envelopes.contract.json"
_SECRET = "internal-db-password-hunter2"
_PROBLEM_JSON = "application/problem+json"
_LEGACY_MEMBERS = ("message", "fields", "error", "validation_errors", "error_code")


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
            detail={
                "code": "blocked",
                "message": "blocked by a",
                "blockers": ["a"],
            },
            headers={"X-Test": "1"},
        )

    @app.get("/preflight")
    async def preflight() -> dict[str, str]:
        raise HTTPException(
            status_code=422,
            detail={
                "code": "catalog_preflight_failed",
                "message": "catalog revision preflight failed; live catalog untouched",
                "errors": ["mcp everything has an invalid image"],
            },
        )

    @app.get("/validation-http")
    async def validation_http() -> dict[str, str]:
        raise HTTPException(
            status_code=422,
            detail=[{"loc": ["body", "name"], "msg": "Required", "type": "missing"}],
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
    assert isinstance(body["detail"], str) and body["detail"]
    assert body["instance"] == resp.request.url.path
    for legacy in _LEGACY_MEMBERS:
        assert legacy not in body, legacy
    return body


def _contract_envelopes() -> dict[str, dict]:
    return json.loads(CONTRACT_FIXTURE.read_text(encoding="utf-8"))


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


def test_validation_failure_returns_canonical_422_with_string_detail(
    client: TestClient,
) -> None:
    body = _assert_problem(client.get("/items"), status=422, code="validation_error")
    assert body["detail"] == "Request validation failed"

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
    assert body["detail"] == "Request validation failed"
    assert body["errors"][0]["field"] == "query.limit"


def test_http_exception_lifts_structured_detail_into_extensions(client: TestClient) -> None:
    resp = client.get("/structured")
    body = _assert_problem(resp, status=409, code="blocked")
    # The message becomes the canonical string detail; structured keys stay
    # available as top-level extension members.
    assert body["detail"] == "blocked by a"
    assert body["blockers"] == ["a"]
    assert resp.headers["x-test"] == "1"


def test_http_exception_lifts_preflight_errors_into_canonical_errors(
    client: TestClient,
) -> None:
    body = _assert_problem(client.get("/preflight"), status=422, code="catalog_preflight_failed")
    assert body["detail"] == "catalog revision preflight failed; live catalog untouched"
    assert body["errors"] == [
        {
            "field": "request",
            "code": "catalog_preflight_failed",
            "detail": "mcp everything has an invalid image",
        }
    ]


def test_http_exception_list_detail_is_projected_onto_errors(client: TestClient) -> None:
    body = _assert_problem(client.get("/validation-http"), status=422, code="validation_error")
    assert body["detail"] == "Request validation failed"
    assert body["errors"] == [{"field": "body.name", "code": "missing", "detail": "Required"}]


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


@pytest.mark.parametrize(
    ("status_key", "body"),
    sorted(_contract_envelopes().items()),
    ids=sorted(_contract_envelopes()),
)
def test_error_envelope_contract_table(status_key: str, body: dict) -> None:
    """Every host runs the same canonical 400/401/403/404/409/422 table."""
    envelope = ErrorEnvelope.model_validate(body)
    assert envelope.status == int(status_key)
    assert isinstance(envelope.detail, str) and envelope.detail
    assert envelope.code
    assert envelope.request_id
    for legacy in _LEGACY_MEMBERS:
        assert legacy not in body, legacy
    assert isinstance(body.get("detail"), str)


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
