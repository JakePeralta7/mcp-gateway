"""Adoption ratchet for the exact-pinned quoin-web problem/error package.

``quoin-web`` owns the RFC 9457 payload helpers, status title/code maps,
validation field-error flattening, safe validation-detail policy and the
FastAPI validation/unhandled handlers. The gateway keeps its host-owned
``ErrorEnvelope``/``FieldError`` wire schema (including ``blockers``),
status/code fallbacks, structured ``HTTPException`` extension lifting,
request/trace-id coupling, media type and OpenAPI ``error_responses`` contract.
"""

from __future__ import annotations

import ast
import json
import tomllib
from importlib.metadata import version
from pathlib import Path

import pytest
import quoin_web
import quoin_web.fastapi
from fastapi import FastAPI
from fastapi.exceptions import RequestValidationError
from starlette.exceptions import HTTPException as StarletteHTTPException

from app import error_handlers
from app.api.schemas.errors import ErrorEnvelope

ROOT = Path(__file__).resolve().parents[2]
SOURCE_ROOT = ROOT / "app"
CONTRACT = ROOT / "contracts" / "openapi-v1.json"

REQUIRED_CORE_SYMBOLS = {
    "DEFAULT_PROBLEM_TYPE",
    "PROBLEM_MEDIA_TYPE",
    "LocationPolicy",
    "ProblemPolicy",
    "flatten_field_errors",
    "problem_payload",
    "status_code",
    "status_title",
}
REQUIRED_FASTAPI_SYMBOLS = {
    "FastAPIProblemConfig",
    "register_exception_handlers",
}
FORBIDDEN_LOCAL_DEFINITIONS = {"_title", "_STATUS_CODES", "_default_code"}


def _source(relative_path: str) -> str:
    return (SOURCE_ROOT / relative_path).read_text(encoding="utf-8")


def _tree(relative_path: str) -> ast.Module:
    return ast.parse(_source(relative_path), filename=relative_path)


def _imported_from(tree: ast.Module, prefix: str) -> set[str]:
    symbols: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module and node.module.startswith(prefix):
            symbols.update(alias.name for alias in node.names)
    return symbols


def _defined_names(tree: ast.Module) -> set[str]:
    return {
        node.name
        for node in ast.walk(tree)
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
    }


def _version_tuple(value: str) -> tuple[int, ...]:
    return tuple(int(part) for part in value.split(".")[:3])


def test_quoin_web_pin_lock_and_fastapi_floor() -> None:
    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    dependencies = project["project"]["dependencies"]
    assert "quoin-web[fastapi]==0.1.0" in dependencies
    assert "fastapi>=0.168.1,<1" in dependencies
    assert version("quoin-web") == "0.1.0"

    lock = tomllib.loads((ROOT / "uv.lock").read_text(encoding="utf-8"))
    packages = {package["name"]: package for package in lock["package"]}
    web = packages["quoin-web"]
    assert web["version"] == "0.1.0"
    assert web["source"] == {"registry": "https://pypi.org/simple"}
    assert web["wheels"], "uv.lock carries no hashed wheel for quoin-web"
    assert web["optional-dependencies"]["fastapi"] == [{"name": "fastapi"}]

    fastapi_package = packages["fastapi"]
    assert _version_tuple(fastapi_package["version"]) >= (0, 168, 1)

    root = packages["mcp-gateway"]
    assert {"name": "quoin-web", "extra": ["fastapi"]} in root["dependencies"]
    assert {
        "name": "quoin-web",
        "extras": ["fastapi"],
        "specifier": "==0.1.0",
    } in root["metadata"]["requires-dist"]


def test_error_handlers_uses_shared_quoin_web_symbols() -> None:
    tree = _tree("error_handlers.py")
    assert REQUIRED_CORE_SYMBOLS <= _imported_from(tree, "quoin_web")
    assert REQUIRED_FASTAPI_SYMBOLS <= _imported_from(tree, "quoin_web.fastapi")
    defined = _defined_names(tree)
    assert not (defined & FORBIDDEN_LOCAL_DEFINITIONS)
    # Host-owned compatibility surface stays available and wired.
    assert {
        "build_error_envelope",
        "field_errors",
        "error_response",
        "error_responses",
        "register_error_handlers",
        "_http_exception_handler",
    } <= defined


def test_field_errors_wrapper_delegates_to_shared_flattening(
    monkeypatch,
) -> None:
    calls: list[tuple[object, object]] = []

    def fake_flatten(items, *, location_policy=None):  # noqa: ANN001, ANN202
        calls.append((items, location_policy))
        return [{"field": "sentinel", "code": "sentinel", "detail": "sentinel"}]

    monkeypatch.setattr(error_handlers, "flatten_field_errors", fake_flatten)
    items = [{"loc": ("body", "name"), "type": "missing", "msg": "Field required"}]
    assert error_handlers.field_errors(items) == [
        {"field": "sentinel", "code": "sentinel", "detail": "sentinel"}
    ]
    assert calls and calls[0][0] is items
    policy = calls[0][1]
    assert isinstance(policy, quoin_web.LocationPolicy)
    assert policy.prefixes == frozenset()
    assert policy.fallback_field == "request"
    assert policy.default_code == "validation_error"


def test_build_error_envelope_delegates_to_shared_problem_payload(
    monkeypatch,
) -> None:
    captured: dict[str, object] = {}

    def fake_problem_payload(**kwargs):  # noqa: ANN003, ANN202
        captured.update(kwargs)
        return {"sentinel": True}

    monkeypatch.setattr(error_handlers, "problem_payload", fake_problem_payload)
    result = error_handlers.build_error_envelope(
        409,
        {
            "code": "catalog_in_use",
            "message": "catalog entry is in use and cannot be deleted",
            "blockers": ["mcp-a"],
            "retryable": True,
        },
        request_id="corr-1",
        instance="/api/admin/mcp-catalog/everything",
    )
    assert result == {"sentinel": True}
    assert captured["status"] == 409
    assert captured["code"] == "catalog_in_use"
    assert captured["detail"] == "catalog entry is in use and cannot be deleted"
    assert captured["title"] == "Conflict"
    assert captured["request_id"] == "corr-1"
    assert captured["instance"] == "/api/admin/mcp-catalog/everything"
    assert captured["extensions"] == {"blockers": ["mcp-a"], "retryable": True}
    assert captured["errors"] is None

    # Even without an explicit id, the host passes None instead of letting the
    # shared contextvar provider inject an unrelated correlation id.
    error_handlers.build_error_envelope(404, "Not Found")
    assert "request_id" in captured and captured["request_id"] is None


def test_build_error_envelope_matches_shared_payload_for_plain_detail() -> None:
    host = error_handlers.build_error_envelope(
        404,
        "Not Found",
        request_id="corr-404",
        instance="/api/admin/agents/999",
    )
    shared = quoin_web.problem_payload(
        status=404,
        detail="Not Found",
        code="not_found",
        title="Not Found",
        instance="/api/admin/agents/999",
        request_id="corr-404",
    )
    assert host == shared


def test_structured_http_extensions_and_blockers_stay_intact() -> None:
    body = error_handlers.build_error_envelope(
        409,
        {
            "code": "catalog_in_use",
            "message": "catalog entry is in use and cannot be deleted",
            "blockers": ["mcp-a"],
            "errors": ["mcp-a uses everything"],
            "retryable": True,
        },
        request_id="corr-409",
        instance="/api/admin/mcp-catalog/everything",
    )
    assert body == {
        "type": "about:blank",
        "title": "Conflict",
        "status": 409,
        "detail": "catalog entry is in use and cannot be deleted",
        "instance": "/api/admin/mcp-catalog/everything",
        "code": "catalog_in_use",
        "request_id": "corr-409",
        "errors": [
            {
                "field": "request",
                "code": "catalog_in_use",
                "detail": "mcp-a uses everything",
            }
        ],
        "blockers": ["mcp-a"],
        "retryable": True,
    }


def test_intentional_validation_safety_contract() -> None:
    items = [
        {"loc": ("body", "name"), "type": "missing", "msg": "Field required"},
        {
            "loc": ("query", "limit"),
            "type": "int_parsing",
            "msg": "Input should be a valid integer, unable to parse 'secret'",
        },
        {
            "loc": ("body", "password"),
            "type": "value_error",
            "msg": "Value error, rejected planted-secret",
        },
        {
            "loc": ("body", "planted-extra-key"),
            "type": "extra_forbidden",
            "msg": "Extra inputs are not permitted",
        },
        {
            "loc": ("body", "items", 0, "planted-tag-key"),
            "type": "int_parsing",
            "msg": "secret submitted value",
        },
        {
            "loc": ("body", "token"),
            "type": "string_type",
            "msg": "Bearer planted-token-secret",
        },
    ]
    errors = error_handlers.field_errors(items)
    assert errors == [
        {"field": "body.name", "code": "missing", "detail": "Field required"},
        {"field": "query.limit", "code": "int_parsing", "detail": "Invalid value"},
        {"field": "body.password", "code": "value_error", "detail": "Invalid value"},
        {
            "field": "body.<extra>",
            "code": "extra_forbidden",
            "detail": "Extra inputs are not permitted",
        },
        {"field": "body.items.0.<key>", "code": "int_parsing", "detail": "Invalid value"},
        {"field": "body.token", "code": "string_type", "detail": "Bearer [REDACTED]"},
    ]
    rendered = json.dumps(errors)
    for secret in (
        "planted-secret",
        "planted-extra-key",
        "planted-tag-key",
        "planted-token-secret",
    ):
        assert secret not in rendered


def test_registration_uses_shared_validation_and_unhandled_handlers() -> None:
    app = FastAPI()
    error_handlers.register_error_handlers(app)
    assert app.exception_handlers[RequestValidationError].__module__ == quoin_web.fastapi.__name__
    assert app.exception_handlers[Exception].__module__ == quoin_web.fastapi.__name__
    # The host HTTP adapter stays registered for structured detail/extension
    # lifting and catalog codes.
    assert app.exception_handlers[StarletteHTTPException] is error_handlers._http_exception_handler


def test_openapi_keeps_host_error_envelope_with_blockers() -> None:
    response = error_handlers.error_responses()["default"]
    assert response["model"] is ErrorEnvelope
    assert "blockers" in response["description"]

    contract = json.loads(CONTRACT.read_text(encoding="utf-8"))
    schemas = contract["components"]["schemas"]
    assert "ErrorEnvelope" in schemas
    assert "blockers" in schemas["ErrorEnvelope"]["properties"]
    assert "ProblemDetail" not in schemas


# --- logging / redaction / request-id adoption -----------------------------

LOGGING_QUOIN_SYMBOLS = {
    "logging_config.py": {
        "CORE_KEYS",
        "MANAGED_LOGGERS",
        "JsonFormatter",
        "configure_logging",
        "uvicorn_log_config",
    },
    "logging_redaction.py": {
        "LogExemption",
        "RedactionFilter",
        "RedactionPolicy",
        "RESERVED",
        "redact_text",
        "redact_value",
    },
    "middleware/trace_id.py": {
        "ProblemResponse",
        "RequestIdFilter",
        "RequestIdMiddleware",
        "build_problem_response",
        "request_id_var",
    },
}
FORBIDDEN_LOGGING_REIMPLEMENTATIONS = {
    "logging_config.py": {
        "_rfc3339_utc",
    },
    "logging_redaction.py": {
        "_SENSITIVE_KEY",
        "_SENSITIVE_VALUE",
        "_URL_USERINFO",
        "_BEARER",
        "_QUOTED",
        "_QUOTED_SECRET",
        "_AUTH_SCHEME_LINE",
        "_HEADER_KEY_VALUE",
        "_KEY_VALUE",
        "_redact_quoted",
    },
    "middleware/trace_id.py": {
        "normalize_request_id",
        "valid_request_id",
        "default_error_responder",
        "_unhandled_exception_body",
    },
}


@pytest.mark.parametrize(("relative_path", "symbols"), sorted(LOGGING_QUOIN_SYMBOLS.items()))
def test_logging_paths_use_shared_quoin_web_symbols(relative_path: str, symbols: set[str]) -> None:
    tree = _tree(relative_path)
    assert symbols <= _imported_from(tree, "quoin_web"), relative_path


@pytest.mark.parametrize(
    ("relative_path", "names"), sorted(FORBIDDEN_LOGGING_REIMPLEMENTATIONS.items())
)
def test_logging_paths_do_not_reimplement_shared_primitives(
    relative_path: str, names: set[str]
) -> None:
    assert not (_defined_names(_tree(relative_path)) & names), relative_path


def test_host_logging_and_trace_types_subclass_shared_implementations() -> None:
    import quoin_web

    from app.logging_config import JsonFormatter
    from app.logging_redaction import REDACTION_POLICY, RedactionFilter
    from app.middleware.trace_id import (
        TraceIDFilter,
        TraceIDMiddleware,
        request_id_var,
        trace_id_var,
    )

    assert issubclass(JsonFormatter, quoin_web.JsonFormatter)
    assert issubclass(RedactionFilter, quoin_web.RedactionFilter)
    assert isinstance(REDACTION_POLICY, quoin_web.RedactionPolicy)
    assert type(REDACTION_POLICY).__name__ == "_GatewayRedactionPolicy"
    assert issubclass(TraceIDFilter, quoin_web.RequestIdFilter)
    assert issubclass(TraceIDMiddleware, quoin_web.RequestIdMiddleware)
    # quoin-web owns request-id correlation; the gateway keeps only trace id.
    assert request_id_var is quoin_web.request_id_var
    assert trace_id_var is not quoin_web.request_id_var


def test_uvicorn_config_is_derived_from_shared_template_with_host_trace_filter() -> None:
    import quoin_web

    from app.logging_config import JsonFormatter, RedactionFilter, uvicorn_log_config
    from app.middleware.trace_id import TraceIDFilter

    config = uvicorn_log_config()
    assert config["formatters"]["default"]["()"] == "app.logging_config.JsonFormatter"
    assert isinstance(JsonFormatter(), quoin_web.JsonFormatter)
    for name in ("default", "access"):
        filters = config["filters"]
        assert filters["redact"]["()"] == "app.logging_config.RedactionFilter"
        assert filters["trace"]["()"] == "app.middleware.trace_id.TraceIDFilter"
        assert {"request_id", "redact", "trace"} <= set(config["handlers"][name]["filters"])
    # The dictConfig classes must construct host subclasses, not bare shared
    # defaults (which would lose trace_id and the bootstrap exemption).
    assert issubclass(RedactionFilter, quoin_web.RedactionFilter)
    assert issubclass(TraceIDFilter, quoin_web.RequestIdFilter)


def test_host_redaction_policy_restores_legacy_boundaries() -> None:
    from app.logging_redaction import redact_text

    assert quoin_web.redact_text("token=abc,def") == "token=[REDACTED],def"
    assert redact_text("token=abc,def") == "token=[REDACTED]"
    assert quoin_web.redact_text("password=o'brien") == "password=[REDACTED]'brien"
    assert redact_text("password=o'brien") == "password=[REDACTED]"
    assert quoin_web.redact_text("secret=a;b") == "secret=[REDACTED];b"
    assert redact_text("secret=a;b") == "secret=[REDACTED]"
    assert quoin_web.redact_text("token=a&b") == "token=[REDACTED]&b"
    assert redact_text("token=a&b") == "token=[REDACTED]"
    assert redact_text("password=tr0ub4dor&3") == "password=[REDACTED]"
    raw_url = "connect postgres://user:pass?word@host/db"
    assert "pass?word" in quoin_web.redact_text(raw_url)
    assert redact_text(raw_url) == "connect postgres://user:[REDACTED]@host/db"
    assert redact_text('{"password":[REDACTED]}') == '{"password":[REDACTED]}'
