"""E2E: Audit query API v2 (read-only SQL + column metadata)."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from mcp_gateway.audit.clickhouse import get_writer
from tests.e2e.conftest import bootstrap_and_login, create_workspace


def _query(client: TestClient, sql: str) -> dict:
    resp = client.post("/api/admin/audit/query", json={"query": sql})
    assert resp.status_code == 200, resp.text
    return resp.json()


def test_columns_metadata(client: TestClient) -> None:
    bootstrap_and_login(client)
    resp = client.get("/api/admin/audit/columns")
    assert resp.status_code == 200, resp.text
    columns = {c["name"]: c for c in resp.json()["columns"]}
    # Envelope fields the query editor relies on are all documented.
    assert {"id", "ts", "dataset", "category", "action", "severity", "operation"} <= set(columns)
    assert columns["ts"]["type"].startswith("DateTime64")
    assert "timestamp" in columns["ts"]["description"].lower()


def test_query_returns_matching_rows(client: TestClient) -> None:
    bootstrap_and_login(client)
    create_workspace(client, "audit-query-ws")

    body = _query(client, "SELECT operation, dataset FROM audit_logs ORDER BY ts DESC")
    assert body["success"] is True
    assert body["count"] == len(body["rows"])
    assert body["count"] >= 1
    assert any(row["operation"] == "workspace_created" for row in body["rows"])


def test_list_category_filter(client: TestClient) -> None:
    bootstrap_and_login(client)
    create_workspace(client, "audit-category-ws")

    resp = client.get("/api/admin/audit", params={"category": "configuration"})
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["total"] >= 1
    assert all(item["category"] == "configuration" for item in body["items"])

    empty = client.get("/api/admin/audit", params={"category": "no-such-category"})
    assert empty.status_code == 200, empty.text
    assert empty.json()["total"] == 0


def test_query_with_where_clause(client: TestClient) -> None:
    bootstrap_and_login(client)
    create_workspace(client, "audit-query-filter-ws")

    body = _query(
        client,
        "SELECT operation FROM audit_logs "
        "WHERE dataset = 'workspace_change' ORDER BY ts DESC",
    )
    assert body["count"] >= 1
    assert all(row["operation"].startswith("workspace_") for row in body["rows"])


def test_query_allows_keyword_inside_string_literal(client: TestClient) -> None:
    bootstrap_and_login(client)
    create_workspace(client, "audit-query-literal-ws")

    for sql in (
        "SELECT operation FROM audit_logs WHERE operation LIKE '%format%' OR operation != ''",
        # `limit` inside a string literal is data, not a user-supplied clause.
        "SELECT operation FROM audit_logs WHERE operation LIKE '%limit 10%'",
        # `//` inside a single-quoted literal is data, not a comment.
        "SELECT operation FROM audit_logs WHERE operation LIKE 'http://example.com'",
    ):
        body = _query(client, sql)
        assert body["success"] is True
        assert body["count"] <= 1000


@pytest.mark.parametrize(
    "sql",
    [
        "DELETE FROM audit_logs",
        "SELECT * FROM audit_logs; DROP TABLE audit_logs",
        "SELECT * FROM system.tables",
        "SELECT * FROM otherdb.audit_logs",
        'SELECT * FROM "otherdb"."audit_logs"',
        "SELECT * FROM #x\notherdb.audit_logs",
        "SELECT * FROM audit_logs LIMIT 100000000",
        "SELECT * FROM audit_logs -- comment\n",
        "SELECT * FROM audit_logs /* comment */",
        "SELECT * FROM url('http://example.com')",
        'SELECT "url"(\'http://example.com\') FROM audit_logs',
        "SELECT * FROM file('/etc/passwd')",
        "SELECT * FROM audit_logs FORMAT JSON",
        "INSERT INTO audit_logs (operation) VALUES ('x')",
    ],
)
def test_query_rejects_unsafe_sql(client: TestClient, sql: str) -> None:
    bootstrap_and_login(client)
    resp = client.post("/api/admin/audit/query", json={"query": sql})
    assert resp.status_code == 400, resp.text


def test_query_driver_error_returns_503(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    bootstrap_and_login(client)
    writer = get_writer()
    assert writer is not None

    async def _fail(*args: object, **kwargs: object) -> None:
        raise TimeoutError("clickhouse query timed out")

    monkeypatch.setattr(writer, "query", _fail)
    resp = client.post("/api/admin/audit/query", json={"query": "SELECT * FROM audit_logs"})
    assert resp.status_code == 503, resp.text
