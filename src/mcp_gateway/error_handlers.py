"""Canonical error envelope for framework-generated gateway responses.

Every body produced here carries the canonical RFC 9457-style fields
(``type``, ``title``, ``status``, ``detail``, ``instance``, ``code``, and
when available ``request_id`` and ``errors``) as the authoritative envelope.
The historical ``detail`` payload is preserved as an additive legacy alias so
existing clients keep working during migration:

* a string detail is both the canonical and the legacy detail;
* validation errors keep FastAPI's list-of-items detail and add the
  canonical ``errors`` field-error array;
* structured ``HTTPException`` details (for example catalog blockers) keep
  their object under ``detail`` and contribute their ``code``.

Responses use ``application/problem+json`` (RFC 9457); clients must also
accept ``application/json`` during migration. Framework-generated errors
(validation, routing 404/405, unexpected exceptions) all route through this
module; :func:`error_responses` documents the envelope on every included
router so ``web/src/api/schema.d.ts`` owns the frontend error types.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Mapping, Sequence
from http import HTTPStatus
from typing import Any, cast

from fastapi import FastAPI, Request
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from mcp_gateway.api.schemas.errors import ErrorEnvelope
from mcp_gateway.middleware.trace_id import get_request_id

logger = logging.getLogger(__name__)

PROBLEM_JSON = "application/problem+json"
ABOUT_BLANK = "about:blank"
UNHANDLED_EXCEPTION_DETAIL = "internal server error"

#: Statuses with a stable gateway code; anything else falls back to
#: ``http_<status>`` so the code is always machine-readable.
_STATUS_CODES: dict[int, str] = {
    400: "bad_request",
    401: "unauthorized",
    403: "forbidden",
    404: "not_found",
    405: "method_not_allowed",
    409: "conflict",
    422: "validation_error",
    429: "rate_limited",
    500: "internal_error",
    502: "bad_gateway",
    503: "service_unavailable",
    504: "gateway_timeout",
}

#: Existing string details that are already stable machine codes
#: (for example ``csrf_invalid`` or ``mcp_runtime_owner_changed``).
_STABLE_CODE = re.compile(r"[a-z][a-z0-9_]*")


def _title(status: int) -> str:
    try:
        return HTTPStatus(status).phrase
    except ValueError:
        return "Error"


def _default_code(status: int) -> str:
    return _STATUS_CODES.get(status, f"http_{status}")


def _code_for(status: int, detail: Any) -> str:
    if isinstance(detail, dict):
        candidate = detail.get("code")
        if isinstance(candidate, str) and candidate:
            return candidate
    elif isinstance(detail, str):
        candidate = detail.strip()
        if _STABLE_CODE.fullmatch(candidate):
            return candidate
    return _default_code(status)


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
    """Build one canonical error body, preserving ``detail`` verbatim.

    Used by the exception handlers here and by the trace middleware's
    last-resort 500 so both paths emit the same shape.
    """
    payload: dict[str, Any] = {
        "type": ABOUT_BLANK,
        "title": title or _title(status),
        "status": status,
        "detail": detail,
        "code": code or _code_for(status, detail),
    }
    if instance is not None:
        payload["instance"] = instance
    if request_id:
        payload["request_id"] = request_id
    if errors is not None:
        payload["errors"] = errors
    return payload


def field_errors(items: Sequence[Any]) -> list[dict[str, str]]:
    """Project FastAPI validation items to canonical ``{field, code, detail}``."""
    errors: list[dict[str, str]] = []
    for item in items:
        loc = item.get("loc")
        field = ".".join(str(part) for part in loc) if isinstance(loc, (list, tuple)) else ""
        errors.append(
            {
                "field": field or "request",
                "code": str(item.get("type") or "validation_error"),
                "detail": str(item.get("msg") or ""),
            }
        )
    return errors


def error_response(
    status: int,
    detail: Any,
    *,
    code: str | None = None,
    request_id: str | None = None,
    instance: str | None = None,
    errors: list[dict[str, str]] | None = None,
    headers: Mapping[str, str] | None = None,
    extra: Mapping[str, Any] | None = None,
) -> JSONResponse:
    """Canonical ``JSONResponse`` for middleware that answers directly.

    Middleware rejections (CSRF, body size, rate limit, transport security,
    the API-space 404) bypass the exception handlers, so they use this helper
    to emit the same envelope. ``extra`` keeps their legacy keys (for example
    ``error``) as additive aliases without overwriting canonical fields.
    """
    payload = build_error_envelope(
        status,
        detail,
        code=code,
        errors=errors,
        request_id=request_id,
        instance=instance,
    )
    for key, value in (extra or {}).items():
        payload.setdefault(key, value)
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


async def _request_validation_handler(request: Request, exc: Exception) -> JSONResponse:
    validation_exc = cast(RequestValidationError, exc)
    raw_errors = jsonable_encoder(validation_exc.errors())
    return _json_response(
        build_error_envelope(
            422,
            raw_errors,
            code="validation_error",
            errors=field_errors(validation_exc.errors()),
            request_id=get_request_id(request) or None,
            instance=request.url.path,
        ),
        status_code=422,
    )


async def _http_exception_handler(request: Request, exc: Exception) -> JSONResponse:
    http_exc = cast(StarletteHTTPException, exc)
    return _json_response(
        build_error_envelope(
            http_exc.status_code,
            http_exc.detail,
            request_id=get_request_id(request) or None,
            instance=request.url.path,
        ),
        status_code=http_exc.status_code,
        headers=http_exc.headers,
    )


async def _unhandled_exception_handler(request: Request, exc: Exception) -> JSONResponse:
    logger.exception(
        "unhandled exception on %s %s", getattr(request, "method", ""), request.url.path
    )
    return _json_response(
        build_error_envelope(
            500,
            UNHANDLED_EXCEPTION_DETAIL,
            code="internal_error",
            request_id=get_request_id(request) or None,
            instance=request.url.path,
        ),
        status_code=500,
    )


def error_responses() -> dict[int | str, dict[str, Any]]:
    """OpenAPI response docs for the canonical envelope on every operation."""
    return {
        "default": {
            "model": ErrorEnvelope,
            "description": (
                "Canonical error envelope (RFC 9457-style fields). Served as "
                "`application/problem+json`; clients must also accept "
                "`application/json`. The historical `detail` payload is kept as "
                "an additive legacy alias during migration."
            ),
        }
    }


def register_error_handlers(app: FastAPI) -> None:
    """Register the framework-error handlers on the gateway app."""
    app.add_exception_handler(RequestValidationError, _request_validation_handler)
    app.add_exception_handler(StarletteHTTPException, _http_exception_handler)
    app.add_exception_handler(Exception, _unhandled_exception_handler)
