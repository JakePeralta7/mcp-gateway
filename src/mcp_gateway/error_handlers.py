"""Uniform framework-error responses in the gateway's current ``{detail}`` shape.

Gateway routes already return ``{"detail": ...}`` bodies via
``HTTPException``; without handlers here, framework-generated errors
(validation, routing 404/405, unexpected exceptions) kept FastAPI/Starlette
defaults. These handlers route every framework error through one place so
bodies stay in the current shape today and become the single flip point when
the envelope changes (Wave 2). Validation bodies preserve FastAPI's default
422 detail structure (list of error items); HTTP errors preserve status,
detail, and headers; unhandled exceptions return a generic 500 detail with
no internal text and are logged server-side.
"""

from __future__ import annotations

import logging
from typing import cast

from fastapi import FastAPI, Request
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

logger = logging.getLogger(__name__)

UNHANDLED_EXCEPTION_DETAIL = "internal server error"


async def _request_validation_handler(request: Request, exc: Exception) -> JSONResponse:
    validation_exc = cast(RequestValidationError, exc)
    return JSONResponse(
        status_code=422, content={"detail": jsonable_encoder(validation_exc.errors())}
    )


async def _http_exception_handler(request: Request, exc: Exception) -> JSONResponse:
    http_exc = cast(StarletteHTTPException, exc)
    return JSONResponse(
        status_code=http_exc.status_code,
        content={"detail": http_exc.detail},
        headers=http_exc.headers,
    )


async def _unhandled_exception_handler(request: Request, exc: Exception) -> JSONResponse:
    logger.exception(
        "unhandled exception on %s %s", getattr(request, "method", ""), request.url.path
    )
    return JSONResponse(status_code=500, content={"detail": UNHANDLED_EXCEPTION_DETAIL})


def register_error_handlers(app: FastAPI) -> None:
    """Register the framework-error handlers on the gateway app."""
    app.add_exception_handler(RequestValidationError, _request_validation_handler)
    app.add_exception_handler(StarletteHTTPException, _http_exception_handler)
    app.add_exception_handler(Exception, _unhandled_exception_handler)
