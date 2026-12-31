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
from pydantic import BaseModel, ConfigDict, field_validator

from app.api.schemas.errors import ErrorEnvelope
from app.error_handlers import register_error_handlers
from app.middleware.trace_id import TraceIDMiddleware

_SUBMITTED_SECRET = "planted-validation-secret-123"
_SUBMITTED_EXTRA = "planted-extra-field-key"
_SUBMITTED_MAP_KEY = "planted-tag-key"


class _StrictBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str

    @field_validator("name")
    @classmethod
    def reject_secret_name(cls, value: str) -> str:
        if "reject" in value:
            raise ValueError(f"rejected value {value}")
        return value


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

    @app.post("/strict")
    async def strict(body: _StrictBody) -> dict[str, str]:
        return {"name": body.name}

    @app.post("/map")
    async def map_body(payload: dict[str, int]) -> dict[str, int]:
        return payload

    @app.get("/structured")
    async def structured() -> dict[str, str]:
        raise HTTPException(
            status_code=409,
            detail={
                "code": "blocked",
                "message": "blocked by a",
                "blockers": ["a"],
                "retryable": True,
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

    @app.get("/items/{item_id}/boom")
    async def item_boom(item_id: str) -> dict[str, str]:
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
    from app.main import create_app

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
    assert errors[0] == {"field": "query.limit", "code": "missing", "detail": "Field required"}


def test_validation_wrong_type_returns_canonical_422(client: TestClient) -> None:
    resp = client.get("/items", params={"limit": "not-an-int"})
    body = _assert_problem(resp, status=422, code="validation_error")
    assert body["detail"] == "Request validation failed"
    # Parsing errors are not in quoin-web's static detail allowlist, so the
    # submitted input cannot be echoed back.
    assert body["errors"] == [
        {"field": "query.limit", "code": "int_parsing", "detail": "Invalid value"}
    ]
    assert "not-an-int" not in resp.text


def test_validation_custom_validator_uses_safe_default_detail(client: TestClient) -> None:
    resp = client.post("/strict", json={"name": f"reject-{_SUBMITTED_SECRET}"})
    body = _assert_problem(resp, status=422, code="validation_error")
    assert body["errors"] == [
        {"field": "body.name", "code": "value_error", "detail": "Invalid value"}
    ]
    assert _SUBMITTED_SECRET not in resp.text


def test_validation_masks_extra_forbidden_and_map_key_field_paths(client: TestClient) -> None:
    extra = client.post("/strict", json={"name": "ok", _SUBMITTED_EXTRA: "value"})
    extra_body = _assert_problem(extra, status=422, code="validation_error")
    assert extra_body["errors"] == [
        {
            "field": "body.<extra>",
            "code": "extra_forbidden",
            "detail": "Extra inputs are not permitted",
        }
    ]
    assert _SUBMITTED_EXTRA not in extra.text

    map_resp = client.post("/map", json={_SUBMITTED_MAP_KEY: _SUBMITTED_SECRET})
    map_body = _assert_problem(map_resp, status=422, code="validation_error")
    assert map_body["errors"] == [
        {"field": "body.<key>", "code": "int_parsing", "detail": "Invalid value"}
    ]
    assert _SUBMITTED_MAP_KEY not in map_resp.text
    assert _SUBMITTED_SECRET not in map_resp.text


def test_http_exception_lifts_structured_detail_into_extensions(client: TestClient) -> None:
    resp = client.get("/structured")
    body = _assert_problem(resp, status=409, code="blocked")
    # The message becomes the canonical string detail; structured keys stay
    # available as top-level extension members.
    assert body["detail"] == "blocked by a"
    assert body["blockers"] == ["a"]
    assert body["retryable"] is True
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
    with caplog.at_level(logging.ERROR, logger="app.error_handlers"):
        resp = client.get("/boom")
    body = _assert_problem(resp, status=500, code="internal_error")
    assert body["detail"] == "internal server error"
    assert _SECRET not in resp.text
    records = [record for record in caplog.records if record.name == "app.error_handlers"]
    assert len(records) == 1
    record = records[0]
    assert record.levelno == logging.ERROR
    # Shared quoin-web handler logs only the route template and exception
    # class: no traceback, raw exception text or embedded secret.
    assert record.getMessage() == "unhandled error on /boom (RuntimeError)"
    assert record.exc_info is None
    assert _SECRET not in caplog.text


def test_request_id_is_correlated_in_envelope_and_header() -> None:
    app = _build_app()
    app.add_middleware(TraceIDMiddleware)
    client = TestClient(app, raise_server_exceptions=False)

    resp = client.get("/definitely-missing", headers={"X-Request-ID": "corr-test"})
    body = resp.json()
    assert resp.headers["x-request-id"] == "corr-test"
    assert body["request_id"] == "corr-test"
    assert body["code"] == "not_found"


def test_trace_middleware_unhandled_logging_is_safe(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Both app-owned unhandled-exception log lines are secret-free.

    With the registered middleware stack, TraceIDMiddleware catches the
    escaping exception first and synthesizes the canonical 500 body; it logs
    only the request method, matched route template and exception class (no
    raw path, traceback or exception text). The registered quoin-web unhandled
    handler's own safe log line may also appear for the same exception. The
    exception is still re-raised, so uvicorn's server-level ASGI logger
    outside this app can emit its own traceback record.
    """
    app = _build_app()
    app.add_middleware(TraceIDMiddleware)
    client = TestClient(app, raise_server_exceptions=False)

    with caplog.at_level(logging.ERROR):
        resp = client.get("/items/planted-path-secret/boom", headers={"X-Request-ID": "corr-stack"})
    body = _assert_problem(resp, status=500, code="internal_error")
    assert body["detail"] == "internal server error"
    assert body["request_id"] == "corr-stack"
    assert _SECRET not in resp.text

    trace_records = [r for r in caplog.records if r.name == "app.middleware.trace_id"]
    assert len(trace_records) == 1
    record = trace_records[0]
    assert record.exc_info is None
    assert record.getMessage() == (
        "unhandled exception during request handling method=GET "
        "path=/items/{item_id}/boom (RuntimeError)"
    )
    assert "planted-path-secret" not in caplog.text
    assert _SECRET not in caplog.text
    handler_records = [r for r in caplog.records if r.name == "app.error_handlers"]
    assert len(handler_records) == 1
    assert handler_records[0].exc_info is None
    assert handler_records[0].getMessage() == (
        "unhandled error on /items/{item_id}/boom (RuntimeError)"
    )
    assert "planted-path-secret" not in caplog.text
    assert _SECRET not in caplog.text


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
    tree = ast.parse((REPO_ROOT / "app" / "main.py").read_text(encoding="utf-8"))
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
