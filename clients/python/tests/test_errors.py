"""The RFC 9457 error hierarchy and the single envelope parser."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from email.utils import format_datetime

import pytest

from mcp_gateway_client.errors import (
    AuthenticationError,
    ConflictError,
    FieldError,
    McpGatewayClientError,
    NotFoundError,
    PermissionDeniedError,
    RateLimitedError,
    ServerError,
    ValidationFailedError,
    error_from_response,
)


def _problem(status: int, **payload: object) -> bytes:
    body = {
        "type": "about:blank",
        "title": "Error",
        "status": status,
        "detail": "something went wrong",
        "code": "some_code",
        **payload,
    }
    return json.dumps(body).encode("utf-8")


@pytest.mark.parametrize(
    ("status", "expected"),
    [
        (400, ValidationFailedError),
        (401, AuthenticationError),
        (403, PermissionDeniedError),
        (404, NotFoundError),
        (409, ConflictError),
        (422, ValidationFailedError),
        (429, RateLimitedError),
        (500, ServerError),
        (502, ServerError),
        (503, ServerError),
        (504, ServerError),
    ],
)
def test_status_maps_to_the_canonical_class(status: int, expected: type) -> None:
    error = error_from_response(status=status, content=_problem(status))
    assert type(error) is expected
    assert error.status == status
    assert error.code == "some_code"
    assert error.message == "something went wrong"


def test_envelope_preserves_code_detail_errors_blockers_and_request_id() -> None:
    content = _problem(
        409,
        code="catalog_revision_conflict",
        detail="expected revision 3",
        errors=[
            {"field": "name", "code": "too_long", "detail": "at most 64 characters"},
            {"field": "name", "code": "reserved", "detail": "reserved word"},
            {"field": "workspace_id", "code": "missing", "detail": "required"},
        ],
        blockers=["mcp is running", "policy still attached"],
        request_id="req-from-body",
    )
    error = error_from_response(status=409, content=content, request_id="req-from-header")
    assert isinstance(error, ConflictError)
    assert error.code == "catalog_revision_conflict"
    assert error.detail == "expected revision 3"
    assert error.errors == (
        FieldError("name", "too_long", "at most 64 characters"),
        FieldError("name", "reserved", "reserved word"),
        FieldError("workspace_id", "missing", "required"),
    )
    assert error.fields == {
        "name": ["at most 64 characters", "reserved word"],
        "workspace_id": ["required"],
    }
    assert error.blockers == ("mcp is running", "policy still attached")
    assert error.request_id == "req-from-body"


def test_request_id_falls_back_to_the_header() -> None:
    error = error_from_response(status=404, content=_problem(404), request_id="req-header")
    assert error.request_id == "req-header"


def test_non_envelope_body_still_maps_by_status() -> None:
    error = error_from_response(status=401, content=b"<html>denied</html>")
    assert isinstance(error, AuthenticationError)
    assert error.code == "http_401"
    assert error.message == "HTTP 401"
    assert error.errors == ()
    assert error.blockers == ()


def test_empty_body_still_maps_by_status() -> None:
    error = error_from_response(status=500)
    assert isinstance(error, ServerError)
    assert error.code == "http_500"


def test_malformed_entries_are_skipped() -> None:
    content = _problem(
        422,
        errors=[
            {"field": "age", "code": "bad", "detail": "not a number"},
            {"field": None, "code": "bad", "detail": "no field"},
            "not-an-object",
        ],
        blockers=["first", 7, None],
    )
    error = error_from_response(status=422, content=content)
    assert error.errors == (FieldError("age", "bad", "not a number"),)
    assert error.blockers == ("first",)


def test_retryable_flags_follow_the_status() -> None:
    assert error_from_response(status=503).retryable is True
    assert error_from_response(status=502).retryable is True
    assert error_from_response(status=429).retryable is True
    assert error_from_response(status=500).retryable is False
    assert error_from_response(status=404).retryable is False


def test_retry_after_seconds_and_http_date() -> None:
    error = error_from_response(status=429, content=_problem(429), headers={"Retry-After": "2.5"})
    assert isinstance(error, RateLimitedError)
    assert error.retry_after == 2.5

    future = format_datetime(datetime.now(UTC) + timedelta(seconds=30))
    dated = error_from_response(
        status=429,
        content=_problem(429),
        headers={"Retry-After": future},
    )
    assert isinstance(dated, RateLimitedError)
    assert dated.retry_after is not None
    assert 25 <= dated.retry_after <= 31

    invalid = error_from_response(
        status=429, content=_problem(429), headers={"Retry-After": "soon"}
    )
    assert isinstance(invalid, RateLimitedError)
    assert invalid.retry_after is None


def test_error_from_response_preserves_the_detail_unredacted_by_itself() -> None:
    """The parser keeps the server detail; redaction is the executor's job."""
    content = _problem(401, detail="token mcpapi_supersecretvalue rejected")
    error = error_from_response(status=401, content=content, request_id="req-1")
    rendered = str(error)
    assert "req-1" in rendered
    assert "HTTP 401" in rendered
    assert "mcpapi_supersecretvalue" in rendered


def test_base_error_defaults() -> None:
    error = McpGatewayClientError("boom")
    assert error.code == "mcp_gateway_client_error"
    assert error.status is None
    assert error.fields == {}
    assert error.retryable is False
