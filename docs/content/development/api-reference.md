---
title: "Admin API reference"
section: "Development"
order: 25
---

# API reference (administrative)

This reference covers the config/catalog/setup and observability endpoints
introduced by the database-authoritative configuration program. The OpenAPI
schema (served at `/openapi.json`; no interactive Swagger/ReDoc UI is served
at runtime) remains the authoritative request/response contract.

## Error envelope

HTTP errors use the canonical RFC 9457-style envelope, served as
`application/problem+json` (clients must also accept `application/json`):

| Field | Meaning |
| --- | --- |
| `type` | URI reference; currently `about:blank` |
| `title` | Short human-readable summary |
| `status` | HTTP status (matches the response) |
| `detail` | Human-readable explanation for this occurrence; always a string (or null) |
| `instance` | Request path |
| `code` | Stable machine-readable code (`validation_error`, `not_found`, ...) |
| `request_id` | Request correlation id (also `x-request-id`), when available |
| `errors` | Optional `[{field, code, detail}]` field errors (validation, preflight) |
| `blockers` | Optional resource names preventing an operation (for example MCPs still using a catalog entry) |

`detail` is always a canonical string. Structured information travels in the
canonical extension members instead of inside `detail`: `code` and
`request_id` identify the failure, `errors` carries field-level problems, and
`blockers` names resources that prevent an operation.

Validation `errors[].detail` follows a static allowlist: safe built-in
messages are kept (credential-redacted), while parsing and custom-validator
messages become `Invalid value` so submitted input is never echoed. Field
paths keep identifier-like schema segments (`body.name`, `query.limit`) and
mask submitted `extra_forbidden` keys as `<extra>` and non-identifier map-key
segments as `<key>`. Unhandled failures return the fixed
`internal server error` detail. Both the registered quoin-web unhandled
handler and the outer `TraceIDMiddleware` log only the matched route template
and exception class (`TraceIDMiddleware` also records the request method);
neither logs the raw request path, traceback or exception text. The synthesized
500 envelope still carries the request path in `instance` and the request id
per the envelope contract. Because the exception is re-raised after that safe
body is sent, uvicorn's server-level ASGI exception logger outside the gateway
can still emit its own traceback/exception record (credential-shape redaction
applies, but arbitrary secret text should not be raised; see
[Observability](../operations/observability.md#logs)).

## Setup

| Method | Path | Purpose |
| --- | --- | --- |
| GET | `/api/admin/bootstrap-status` | `{needs_bootstrap, setup_completed, token_required}`; safe unauthenticated routing info (`token_required` is true exactly while `needs_bootstrap`) |
| GET | `/api/setup/status` | `{needs_admin, setup_completed}`; safe unauthenticated setup state |
| POST | `/api/admin/bootstrap` | Atomically create the first admin; requires the per-boot `setup_token` (see below); returns a session |
| POST | `/api/setup/complete` | Mark setup complete; admin-only; requires `expected_revision` |

Bootstrap is atomic: two racing requests cannot both create the first admin.
Conflicts return `409`. Bootstrap also requires the setup token minted at
the latest startup while no admin exists (logged once as `setup_token=` in
the server log; see the getting-started bootstrap guide): a missing, wrong,
or exhausted token (10-attempt budget) returns `403`.

## Configuration

| Method | Path | Purpose |
| --- | --- | --- |
| GET | `/api/admin/config` | All keys with values, effective values, metadata, and revision |
| PUT | `/api/admin/config` | Update typed `changes` and draft `secrets` (string sets, `null` clears) atomically; requires `expected_revision` |
| POST | `/api/admin/config/reload` | Re-read DB snapshot and apply hot-reloadable settings |
| PUT/DELETE | `/api/admin/config/secrets/{key}` | Deprecated immediate write-only rotation/clear; prefer `PUT /api/admin/config` (no GET; metadata rides on `GET /api/admin/config`) |

Important response fields:

- `revision`: global monotonically increasing config revision.
- `value`: desired DB value.
- `effective_value`: value currently applied in this process.
- `pending_restart`: desired value differs but needs a process restart.
- `configured`, `hint`, `updated_by`, `updated_at`: write-only secret metadata.

Every mutation requires `expected_revision`. A stale revision returns `409`;
the UI reseeds from the server and shows “server values loaded; unsaved changes
discarded.”

Numeric keys carry `minimum`, `maximum`, and `exclusive_minimum` metadata so the
UI and API agree on validation.

## Catalog

| Method | Path | Purpose |
| --- | --- | --- |
| GET | `/api/admin/mcp-catalog` | Entries plus revision (admin view) |
| POST | `/api/admin/mcp-catalog` | Create entry |
| PUT | `/api/admin/mcp-catalog/{key}` | Update entry; read-only GET metadata may be round-tripped |
| DELETE | `/api/admin/mcp-catalog/{key}` | Tombstone entry (blocked while an MCP uses it) |
| POST | `/api/admin/mcp-catalog/reload` | Apply catalog snapshot and reconcile MCPs |

Catalog writes use a global revision and `pg_notify('mcp_gateway_catalog')`.
Unknown fields are rejected. A deletion referenced by an MCP returns `409`
with `code: "catalog_in_use"`, a string `detail`, and `blockers: ["mcp-a"]`;
revision conflicts use a separate `409` so the UI can keep the in-use dialog open.
A failed revision preflight returns `422` with
`code: "catalog_preflight_failed"` and the rejected entries in `errors`.

## Audit query

| Method | Path | Purpose |
| --- | --- | --- |
| GET | `/api/admin/audit/columns` | Column names/types for the query builder |
| POST | `/api/admin/audit/query` | Read-only SELECT/WITH against `audit_logs`, capped at 1000 rows |

Ad-hoc SQL is admin-only and restricted to a single SELECT/WITH over unqualified
`audit_logs`, with a function denylist, no user `LIMIT`/`OFFSET`, and an enforced
outer 1000-row cap. The editor’s Ctrl/Cmd+Enter always runs the current editor text.

## Metrics

`GET /metrics` is unauthenticated. HA-oriented series include:

- `gateway_notifier_healthy{channel}`
- `gateway_notifier_reconnects_total{channel}`
- `gateway_mcp_leases_owned{owner}`
- `gateway_mcp_non_owner_responses_total{workspace}`
- `gateway_audit_write_total{status}`
