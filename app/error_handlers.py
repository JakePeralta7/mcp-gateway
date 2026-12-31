"""Canonical error envelope for framework-generated gateway responses.

Every body produced here carries the canonical RFC 9457-style fields
(``type``, ``title``, ``status``, ``detail``, ``instance``, ``code``, and
when available ``request_id`` and ``errors``) as the authoritative envelope.
``detail`` is always a canonical string (or null). Structured payloads
from historical ``HTTPException`` details are lifted into canonical extension
members instead of travelling inside ``detail``:

* validation errors carry a summary string plus the ``errors`` field-error
  array;
* structured details (for example catalog blockers) contribute their
  ``code``, a readable ``message`` as ``detail``, and named extensions such
  as ``blockers`` and ``errors``.

Responses use ``application/problem+json`` (RFC 9457); clients must also
accept ``application/json`` during migration. The RFC 9457 payload helper,
status title/code helpers, validation field-error flattening and the FastAPI
validation/unhandled handlers come from the exact-pinned ``quoin-web`` package.
The gateway keeps its host-owned wire schema (``ErrorEnvelope``/``FieldError``,
including ``blockers``), status/code map, structured ``HTTPException`` lifting,
request/trace-id coupling and OpenAPI docs.
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping, Sequence
from typing import Any, cast

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from quoin_web import (
    DEFAULT_PROBLEM_TYPE,
    PROBLEM_MEDIA_TYPE,
    LocationPolicy,
    ProblemPolicy,
    flatten_field_errors,
    problem_payload,
    status_code,
    status_title,
)
from quoin_web.fastapi import FastAPIProblemConfig
from quoin_web.fastapi import (
    register_exception_handlers as register_shared_exception_handlers,
)
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.api.schemas.errors import ErrorEnvelope
from app.middleware.trace_id import get_request_id

PROBLEM_JSON = PROBLEM_MEDIA_TYPE
ABOUT_BLANK = DEFAULT_PROBLEM_TYPE
UNHANDLED_EXCEPTION_DETAIL = "internal server error"

#: Keep the gateway's established validation field paths (``body.name``,
#: ``query.limit``) while adopting quoin-web's safe validation-detail allowlist
#: and field-path masking for submitted extra/map-key segments.
_LOCATION_POLICY = LocationPolicy(
    prefixes=frozenset(),
    fallback_field="request",
    default_code="validation_error",
)

#: Existing gateway status codes: quoin-web owns the generic map, while the
#: host explicitly keeps 413/415 and unknown-status fallbacks unchanged.
_STATUS_POLICY = ProblemPolicy(
    code_overrides={413: "http_413", 415: "http_415"},
    default_code=lambda status: f"http_{status}",
)

#: Existing string details that are already stable machine codes
#: (for example ``csrf_invalid`` or ``mcp_runtime_owner_changed``).
_STABLE_CODE = re.compile(r"[a-z][a-z0-9_]*")


def _code_for(status: int, detail: Any) -> str:
    if isinstance(detail, dict):
        candidate = detail.get("code")
        if isinstance(candidate, str) and candidate:
            return candidate
    elif isinstance(detail, str):
        candidate = detail.strip()
        if _STABLE_CODE.fullmatch(candidate):
            return candidate
    return status_code(status, policy=_STATUS_POLICY)


def _stringify(value: Any) -> str:
    """Render an arbitrary structured value as display text."""
    if isinstance(value, str):
        return value
    try:
        return json.dumps(value, ensure_ascii=False, default=str)
    except TypeError, ValueError:
        return str(value)


def _coerce_error_items(items: Sequence[Any], *, default_code: str) -> list[dict[str, str]]:
    """Project arbitrary structured error items onto canonical field errors."""
    projected: list[dict[str, str]] = []
    for item in items:
        if isinstance(item, Mapping):
            if {"field", "code", "detail"} <= item.keys():
                projected.append(
                    {
                        "field": str(item["field"]),
                        "code": str(item["code"]),
                        "detail": str(item["detail"]),
                    }
                )
            elif "loc" in item:
                projected.extend(field_errors([item]))
            else:
                projected.append(
                    {
                        "field": "request",
                        "code": default_code,
                        "detail": _stringify(dict(item)),
                    }
                )
        else:
            projected.append({"field": "request", "code": default_code, "detail": _stringify(item)})
    return projected


def _normalize_errors(value: Any, *, default_code: str) -> list[dict[str, str]] | None:
    """Normalize an ``errors`` extension to canonical field errors."""
    if value is None:
        return None
    if isinstance(value, Mapping):
        items: list[Any] = [
            {"field": field, "code": default_code, "detail": _stringify(message)}
            for field, message in value.items()
        ]
    elif isinstance(value, Sequence) and not isinstance(value, (str, bytes, bytearray)):
        items = list(value)
    else:
        items = [value]
    return _coerce_error_items(items, default_code=default_code) or None


def _split_detail(status: int, detail: Any) -> tuple[str | None, dict[str, Any]]:
    """Split a historical ``detail`` payload into canonical detail + extensions.

    Strings pass through. Mappings contribute their ``message`` (or nested
    ``detail``) as the canonical string and every other structured key
    (``blockers``, ``errors``, ...) as a top-level extension. Lists are
    treated as validation-style payloads and projected onto ``errors``.
    """
    if detail is None:
        return status_title(status), {}
    if isinstance(detail, str):
        return detail, {}
    if isinstance(detail, Mapping):
        payload = dict(detail)
        message = payload.pop("message", None)
        nested_detail = payload.pop("detail", None)
        if message is None:
            message = nested_detail
        code = payload.get("code")
        default_code = (
            code if isinstance(code, str) and code else status_code(status, policy=_STATUS_POLICY)
        )
        extensions: dict[str, Any] = {}
        errors = _normalize_errors(payload.pop("errors", None), default_code=default_code)
        if errors:
            extensions["errors"] = errors
        blockers = payload.pop("blockers", None)
        if blockers is not None:
            if isinstance(blockers, Sequence) and not isinstance(blockers, (str, bytes, bytearray)):
                extensions["blockers"] = [str(item) for item in blockers]
            else:
                extensions["blockers"] = [str(blockers)]
        for key, value in payload.items():
            if key == "code":
                continue
            extensions.setdefault(key, value)
        canonical = message if isinstance(message, str) and message else status_title(status)
        return canonical, extensions
    if isinstance(detail, Sequence) and not isinstance(detail, (str, bytes, bytearray)):
        items = list(detail)
        errors = _coerce_error_items(items, default_code=status_code(status, policy=_STATUS_POLICY))
        looks_like_validation = any(isinstance(item, Mapping) and "loc" in item for item in items)
        canonical = "Request validation failed" if looks_like_validation else status_title(status)
        return canonical, {"errors": errors} if errors else {}
    return _stringify(detail), {}


def build_error_envelope(
    status: int,
    detail: Any = None,
    *,
    code: str | None = None,
    title: str | None = None,
    errors: list[dict[str, str]] | None = None,
    request_id: str | None = None,
    instance: str | None = None,
) -> dict[str, Any]:
    """Build one canonical error body with a string ``detail``.

    Structured historical details are split into canonical extension members
    by :func:`_split_detail`; the explicit keyword arguments stay
    authoritative over anything derived from the payload. Used by the
    exception handlers here and by the trace middleware's last-resort 500 so
    both paths emit the same shape. The final envelope is built by
    ``quoin_web.problem_payload`` with an explicit request id (never the
    package contextvar) and the gateway's structured-detail extensions.
    """
    canonical_detail, extensions = _split_detail(status, detail)
    derived_errors = extensions.pop("errors", None)
    envelope_errors = errors if errors is not None else derived_errors
    payload = problem_payload(
        status=status,
        detail=canonical_detail,
        code=code or _code_for(status, detail),
        title=title or status_title(status),
        instance=instance,
        errors=envelope_errors,
        request_id=request_id,
        extensions=extensions,
    )
    # Preserve historical explicit-empty-key semantics: quoin-web omits an
    # empty instance and an empty errors iterable, while the gateway contract
    # kept caller-provided values.
    if instance == "" and "instance" not in payload:
        payload["instance"] = ""
    if envelope_errors is not None and "errors" not in payload:
        payload["errors"] = []
    return payload


def field_errors(items: Sequence[Any]) -> list[dict[str, str]]:
    """Project FastAPI validation items to canonical ``{field, code, detail}``.

    Validation flattening delegates to ``quoin_web.flatten_field_errors`` with
    the host location policy: non-allowlisted parsing/custom-validator messages
    become ``Invalid value``, allowlisted static messages stay
    credential-redacted, and submitted extra/map-key path segments are masked.
    """
    return flatten_field_errors(items, location_policy=_LOCATION_POLICY)


def error_response(
    status: int,
    detail: Any,
    *,
    code: str | None = None,
    request_id: str | None = None,
    instance: str | None = None,
    errors: list[dict[str, str]] | None = None,
    headers: Mapping[str, str] | None = None,
) -> JSONResponse:
    """Canonical ``JSONResponse`` for middleware that answers directly.

    Middleware rejections (CSRF, body size, rate limit, transport security,
    the API-space 404) bypass the exception handlers, so they use this helper
    to emit the same envelope.
    """
    payload = build_error_envelope(
        status,
        detail,
        code=code,
        errors=errors,
        request_id=request_id,
        instance=instance,
    )
    return JSONResponse(
        status_code=status,
        content=payload,
        headers=dict(headers or {}),
        media_type=PROBLEM_JSON,
    )


def _json_response(
    payload: dict[str, Any],
    *,
    status_code: int,
    headers: Mapping[str, str] | None = None,
) -> JSONResponse:
    return JSONResponse(
        status_code=status_code,
        content=payload,
        headers=headers,
        media_type=PROBLEM_JSON,
    )


def _request_id(request: Request) -> str | None:
    return get_request_id(request) or None


_PROBLEM_CONFIG = FastAPIProblemConfig(
    validation_location_policy=_LOCATION_POLICY,
    validation_detail="Request validation failed",
    internal_error_detail=UNHANDLED_EXCEPTION_DETAIL,
    unhandled_logger_name=__name__,
    request_id_provider=_request_id,
)


async def _http_exception_handler(request: Request, exc: Exception) -> JSONResponse:
    """Host adapter for structured ``HTTPException`` details and extensions.

    ``quoin_web.fastapi.http_error_handler`` does not lift historical mapping
    details (``blockers``/``errors`` extensions, catalog codes) or preserve the
    gateway's status-code fallbacks, so the gateway keeps this thin adapter
    over the shared envelope builder while the shared validation/unhandled
    handlers are registered below.
    """
    http_exc = cast(StarletteHTTPException, exc)
    return _json_response(
        build_error_envelope(
            http_exc.status_code,
            http_exc.detail,
            request_id=_request_id(request),
            instance=request.url.path,
        ),
        status_code=http_exc.status_code,
        headers=http_exc.headers,
    )


def error_responses() -> dict[int | str, dict[str, Any]]:
    """OpenAPI response docs for the canonical envelope on every operation.

    Kept host-owned because the gateway's documented ``ErrorEnvelope`` model
    includes the ``blockers`` extension and documents the existing JSON
    response content; ``quoin_web.fastapi.error_responses`` targets the
    package's narrower ``ProblemDetail``/``problem+json`` schema.
    """
    return {
        "default": {
            "model": ErrorEnvelope,
            "description": (
                "Canonical error envelope (RFC 9457-style fields). Served as "
                "`application/problem+json`; clients must also accept "
                "`application/json`. `detail` is always a string; structured "
                "information rides in `code`, `request_id`, `errors` and "
                "`blockers`."
            ),
        }
    }


def register_error_handlers(app: FastAPI) -> None:
    """Register the framework-error handlers on the gateway app.

    Validation and unhandled failures use ``quoin_web.fastapi``'s handlers
    with the gateway config (safe detail allowlist, fixed 500 body and
    route-template/class log); the HTTP adapter above replaces the package's
    HTTP handler to retain structured detail lifting and extension fields.
    """
    register_shared_exception_handlers(app, config=_PROBLEM_CONFIG)
    app.add_exception_handler(StarletteHTTPException, _http_exception_handler)
