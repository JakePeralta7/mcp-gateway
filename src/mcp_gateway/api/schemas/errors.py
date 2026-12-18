"""Pydantic schemas for the canonical API error envelope.

Based on RFC 9457 (Problem Details for HTTP APIs):
```json
{
  "type": "about:blank",
  "title": "Unprocessable Entity",
  "status": 422,
  "detail": "human-readable explanation",
  "instance": "/api/admin/agents",
  "code": "validation_error",
  "request_id": "correlation-id",
  "errors": [{"field": "body.name", "code": "missing", "detail": "Field required"}]
}
```

The gateway emits the canonical fields as authoritative while keeping the
historical `detail` payload as an additive legacy alias during migration,
so `detail` may still be an object or a list for older consumers. The
schema below documents the canonical shape; `extra="allow"` keeps the
legacy aliases (and app-specific additions such as catalog `blockers`)
visible to generated clients.
"""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, ConfigDict


class FieldError(BaseModel):
    """One field-level error inside `ErrorEnvelope.errors`."""

    field: str
    code: str
    detail: str


class ErrorEnvelope(BaseModel):
    """Canonical error body shared by every gateway HTTP error response."""

    model_config = ConfigDict(extra="allow")

    type: str
    title: str
    status: int
    # Canonical responses carry a string; validation and structured errors
    # keep their historical list/object payload here during migration.
    detail: str | list[dict[str, Any]] | dict[str, Any] | None
    instance: str | None = None
    code: str
    request_id: str | None = None
    errors: list[FieldError] | None = None
