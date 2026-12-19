"""Static tests for the typed audit query/columns responses (XAPP-04 F7).

The ad-hoc SQL editor and the filtered list share one backend row shaper, and
both audit read endpoints declare response models so the generated frontend
schema owns the row shape.
"""

import asyncio
from datetime import UTC, datetime

import pytest

import mcp_gateway.api.audit_log as audit_api
from mcp_gateway.api.schemas.audit_log import (
    AuditEntryOut,
    AuditQueryRequest,
    AuditQueryResultOut,
)

FULL_ROW = {
    "id": "evt-1",
    "ts": datetime(2026, 12, 19, 1, 2, 3, tzinfo=UTC),
    "workspace_id": 2,
    "actor_type": "agent",
    "actor_id": "agent-1",
    "actor_name": None,
    "operation": "tool_call",
    "dataset": "tool_activity",
    "category": "tool",
    "action": "call",
    "status": "ok",
    "severity": "info",
    "reason": None,
    "details": '{"tool": "search"}',
    "mcp_id": 4,
    "mcp_name": "everything",
    "tool": "search",
    "object_type": "tool",
    "object_id": None,
    "object_name": None,
    "duration_ms": 12,
    "ip": None,
    "user_agent": None,
}

# Captured verbatim from the untouched base query_audit() with FULL_ROW.
FULL_ROW_GOLDEN = {
    "id": "evt-1",
    "ts": 1797642123,
    "workspace_id": 2,
    "actor_type": "agent",
    "actor_id": "agent-1",
    "actor_name": None,
    "operation": "tool_call",
    "dataset": "tool_activity",
    "category": "tool",
    "action": "call",
    "status": "ok",
    "severity": "info",
    "reason": None,
    "details": {"tool": "search"},
    "mcp_id": 4,
    "mcp_name": "everything",
    "tool": "search",
    "object_type": "tool",
    "object_id": None,
    "object_name": None,
    "duration_ms": 12,
    "ip": None,
    "user_agent": None,
    "summary": "agent called everything / search (12 ms)",
}

SPARSE_ROW = {
    "id": "evt-2",
    "ts": 1700000000,
    "operation": "login",
    "actor_type": "admin",
    "details": {"user": "root"},
}

# Captured verbatim from the untouched base query_audit() with SPARSE_ROW.
SPARSE_ROW_GOLDEN = {
    "id": "evt-2",
    "ts": 1700000000,
    "workspace_id": None,
    "actor_type": "admin",
    "actor_id": None,
    "actor_name": None,
    "operation": "login",
    "dataset": "",
    "category": "",
    "action": "",
    "status": "ok",
    "severity": "info",
    "reason": None,
    "details": {"user": "root"},
    "mcp_id": None,
    "mcp_name": None,
    "tool": None,
    "object_type": "",
    "object_id": None,
    "object_name": None,
    "duration_ms": None,
    "ip": None,
    "user_agent": None,
    "summary": "admin: login",
}


class _ReaderWriter:
    """Fake reader writer: canned rows, count/status SQL answered from them."""

    def __init__(self, rows: list[dict]) -> None:
        self._rows = rows

    async def query(self, sql: str, params: dict | None = None) -> list[dict]:
        if "count()" in sql:
            return [{"count()": len(self._rows)}]
        if "GROUP BY" in sql:
            return [{"status": "ok", "count": len(self._rows)}]
        return list(self._rows)


@pytest.mark.parametrize("endpoint", ["query", "columns"])
def test_endpoints_declare_typed_responses(endpoint: str) -> None:
    from fastapi import FastAPI

    app = FastAPI()
    app.include_router(audit_api.router)
    schema = app.openapi()
    if endpoint == "query":
        ok = schema["paths"]["/api/admin/audit/query"]["post"]["responses"]["200"]
        expected = "AuditQueryResultOut"
    else:
        ok = schema["paths"]["/api/admin/audit/columns"]["get"]["responses"]["200"]
        expected = "AuditColumnsOut"
    assert ok["content"]["application/json"]["schema"] == {
        "$ref": f"#/components/schemas/{expected}"
    }


def test_columns_payload_is_unchanged() -> None:
    result = asyncio.run(audit_api.audit_columns())
    columns = result["columns"]
    assert columns == audit_api.column_metadata()
    assert all(set(column) == {"name", "type", "description"} for column in columns)


def test_query_rows_are_full_audit_entries(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(audit_api, "get_writer", lambda: _ReaderWriter([FULL_ROW]))
    result = asyncio.run(
        audit_api.run_audit_query(AuditQueryRequest(query="SELECT * FROM audit_logs"))
    )
    assert isinstance(result, AuditQueryResultOut)
    assert result.count == len(result.rows) == 1
    row = result.rows[0].model_dump()
    assert set(row) == set(AuditEntryOut.model_fields)
    assert row["details"] == {"tool": "search"}
    assert row["ts"] == int(FULL_ROW["ts"].timestamp())
    assert row["summary"]


def test_query_rows_use_the_client_id_fallback(monkeypatch: pytest.MonkeyPatch) -> None:
    sparse = {"ts": 1700000000, "operation": "login"}
    monkeypatch.setattr(audit_api, "get_writer", lambda: _ReaderWriter([sparse]))
    result = asyncio.run(
        audit_api.run_audit_query(AuditQueryRequest(query="SELECT * FROM audit_logs"))
    )
    assert result.rows[0].id == "row-0"


def test_both_audit_reads_share_one_row_shaper(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[dict] = []
    original = audit_api.audit_row_out

    def spy(raw, **kwargs):
        calls.append(dict(raw))
        return original(raw, **kwargs)

    monkeypatch.setattr(audit_api, "audit_row_out", spy)
    monkeypatch.setattr(audit_api, "get_writer", lambda: _ReaderWriter([FULL_ROW]))
    asyncio.run(audit_api.query_audit())
    asyncio.run(audit_api.run_audit_query(AuditQueryRequest(query="SELECT * FROM audit_logs")))
    assert len(calls) == 2


@pytest.mark.parametrize(
    ("row", "golden"),
    [(FULL_ROW, FULL_ROW_GOLDEN), (SPARSE_ROW, SPARSE_ROW_GOLDEN)],
)
def test_list_goldens_are_unchanged(
    monkeypatch: pytest.MonkeyPatch, row: dict, golden: dict
) -> None:
    monkeypatch.setattr(audit_api, "get_writer", lambda: _ReaderWriter([row]))
    result = asyncio.run(audit_api.query_audit())
    assert result["items"] == [golden]


@pytest.mark.parametrize(
    "value",
    [None, "", "abc", 12.5, [], {}, True, "1700000000", "2026-01-01T00:00:00Z", 1_800_000_000_123],
)
def test_row_shaper_tolerates_hostile_values(value: object) -> None:
    row = audit_api.audit_row_out(
        {
            "ts": value,
            "workspace_id": value,
            "mcp_id": value,
            "duration_ms": value,
            "actor_id": value,
            "details": value,
        }
    )
    assert set(row) == set(AuditEntryOut.model_fields)
    AuditEntryOut(**row)
