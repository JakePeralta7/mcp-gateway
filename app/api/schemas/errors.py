"""Pydantic schemas for the canonical API error envelope.

Based on RFC 9457 (Problem Details for HTTP APIs):
```json
{
  "type": "about:blank",
  "title": "Unprocessable Entity",
  "status": 422,
  "detail": "Request validation failed",
  "instance": "/api/admin/agents",
  "code": "validation_error",
  "request_id": "correlation-id",
  "errors": [{"field": "body.name", "code": "missing", "detail": "Field required"}]
}
```

`detail` is always a string (or null): RFC 9457 requires it, so structured
information never travels there. The canonical extension members carry it
instead: `code` and `request_id` identify the failure, `errors` holds field
errors, and `blockers` names resources that prevent an operation.
`extra="forbid"` keeps the documented contract canonical: a removed legacy
alias (`message`, `fields`, `error`, `validation_errors`, `error_code`) or a
non-string `detail` fails schema validation instead of silently reappearing.

Payload construction and FastAPI exception handlers come from ``quoin_web``;
these Pydantic models stay the host-owned wire/OpenAPI schema because the
shared FastAPI ``ProblemDetail`` model does not carry the gateway's
``blockers`` extension.
"""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict


class FieldError(BaseModel):
    """One field-level error inside `ErrorEnvelope.errors`."""

    field: str
    code: str
    detail: str


class ErrorEnvelope(BaseModel):
    """Canonical error body shared by every gateway HTTP error response."""

    model_config = ConfigDict(extra="forbid")

    type: str
    title: str
    status: int
    detail: str | None
    instance: str | None = None
    code: str
    request_id: str | None = None
    errors: list[FieldError] | None = None
    blockers: list[str] | None = None
