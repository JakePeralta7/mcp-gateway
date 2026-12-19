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
accept ``application/json`` during migration. Framework-generated errors
(validation, routing 404/405, unexpected exceptions) all route through this
module; :func:`error_responses` documents the envelope on every included
router so ``web/src/api/schema.d.ts`` owns the frontend error types.
"""

from __future__ import annotations

import json
import logging
import re
from collections.abc import Mapping, Sequence
from http import HTTPStatus
from typing import Any, cast

from fastapi import FastAPI, Request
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
        return _title(status), {}
    if isinstance(detail, str):
        return detail, {}
    if isinstance(detail, Mapping):
        payload = dict(detail)
        message = payload.pop("message", None)
        nested_detail = payload.pop("detail", None)
        if message is None:
            message = nested_detail
        code = payload.get("code")
        default_code = code if isinstance(code, str) and code else _default_code(status)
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
        canonical = message if isinstance(message, str) and message else _title(status)
        return canonical, extensions
    if isinstance(detail, Sequence) and not isinstance(detail, (str, bytes, bytearray)):
        items = list(detail)
        errors = _coerce_error_items(items, default_code=_default_code(status))
        looks_like_validation = any(isinstance(item, Mapping) and "loc" in item for item in items)
        canonical = "Request validation failed" if looks_like_validation else _title(status)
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
    both paths emit the same shape.
    """
    canonical_detail, extensions = _split_detail(status, detail)
    payload: dict[str, Any] = {
        "type": ABOUT_BLANK,
        "title": title or _title(status),
        "status": status,
        "detail": canonical_detail,
        "code": code or _code_for(status, detail),
    }
    if instance is not None:
        payload["instance"] = instance
    if request_id:
        payload["request_id"] = request_id
    for key, value in extensions.items():
        payload.setdefault(key, value)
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


async def _request_validation_handler(request: Request, exc: Exception) -> JSONResponse:
    validation_exc = cast(RequestValidationError, exc)
    return _json_response(
        build_error_envelope(
            422,
            "Request validation failed",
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
                "`application/json`. `detail` is always a string; structured "
                "information rides in `code`, `request_id`, `errors` and "
                "`blockers`."
            ),
        }
    }


def register_error_handlers(app: FastAPI) -> None:
    """Register the framework-error handlers on the gateway app."""
    app.add_exception_handler(RequestValidationError, _request_validation_handler)
    app.add_exception_handler(StarletteHTTPException, _http_exception_handler)
    app.add_exception_handler(Exception, _unhandled_exception_handler)
