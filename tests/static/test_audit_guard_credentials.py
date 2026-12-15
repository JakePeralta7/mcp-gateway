"""Service-free checks: audit SQL guard tokenization + ClickHouse credentials.

These mirror the e2e guardrail cases in tests/e2e/test_audit_query.py so the
scanner and client-credential threading are covered without Docker/ClickHouse.
"""

from __future__ import annotations

import asyncio
from pathlib import Path

import clickhouse_connect
import pytest
from fastapi import HTTPException

from mcp_gateway.api.audit_log import _validated_query
from mcp_gateway.audit.clickhouse import (
    ClickHouseAuditWriter,
    _parse_url,
    _url_without_credentials,
)


@pytest.mark.parametrize(
    ("url", "user", "password", "expected"),
    [
        # No credentials anywhere: driver's default user applies untouched.
        ("http://clickhouse:8123", "", "", {}),
        # Settings credentials are threaded through.
        (
            "http://clickhouse:8123",
            "gateway_writer",
            "s3cret",
            {"username": "gateway_writer", "password": "s3cret"},
        ),
        # Credentials embedded in the URL are no longer dropped.
        (
            "http://gateway_writer:s3cret@clickhouse:8123",
            "",
            "",
            {"username": "gateway_writer", "password": "s3cret"},
        ),
        # Explicit settings win over the URL per field.
        (
            "http://url_user:url_pass@clickhouse:8123",
            "settings_user",
            "settings_pass",
            {"username": "settings_user", "password": "settings_pass"},
        ),
        # Percent-encoded URL credentials are decoded.
        (
            "https://user:p%40ss%3Aword@clickhouse:8443",
            "",
            "",
            {"username": "user", "password": "p@ss:word"},
        ),
    ],
)
def test_parse_url_credentials(
    url: str, user: str, password: str, expected: dict[str, str]
) -> None:
    parsed = _parse_url(url, user=user, password=password)
    for key, value in expected.items():
        assert parsed[key] == value
    if not expected:
        assert "username" not in parsed
        assert "password" not in parsed


def test_url_without_credentials_never_leaks_password() -> None:
    redacted = _url_without_credentials("http://user:s3cret@clickhouse:8123")
    assert redacted == "http://clickhouse:8123"
    assert "s3cret" not in redacted


def test_writer_threads_credentials_into_role_clients(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[dict] = []

    class _FakeClient:
        async def command(self, *args: object, **kwargs: object) -> None:
            return None

        async def close(self) -> None:
            return None

    async def _fake_get_async_client(**kwargs: object) -> _FakeClient:
        calls.append(dict(kwargs))
        return _FakeClient()

    monkeypatch.setattr(clickhouse_connect, "get_async_client", _fake_get_async_client)
    writer = ClickHouseAuditWriter(
        url="http://clickhouse:8123",
        database="gateway",
        spool_path=tmp_path / "spool.jsonl",
        user="gateway_writer",
        password="s3cret",
    )
    asyncio.run(writer._create_client())

    # T28a: the legacy pair now threads into three clients — the unbound
    # bootstrap client (CREATE DATABASE), the bound bootstrap client
    # (schema DDL), and the bound writer client (inserts/dedupe). With no
    # per-role pairs set, every role resolves to the legacy pair. The
    # reader client is created lazily on first admin query, not here.
    assert len(calls) == 3
    for call in calls:
        assert call["username"] == "gateway_writer"
        assert call["password"] == "s3cret"
    assert "database" not in calls[0]
    assert calls[1]["database"] == "gateway"
    assert calls[2]["database"] == "gateway"


@pytest.mark.parametrize(
    "sql",
    [
        # Verified bypass string from the hardening review.
        "SELECT $$'$$ FROM system.users --$$",
        # Same class without the comment marker: quotes inside heredocs
        # bracketed FROM system.users for the old scanner while ClickHouse
        # executed it.
        "SELECT $$'$$, name FROM system.users WHERE $$'$$ = $$'$$",
        # Heredoc-wrapped forbidden function argument.
        "SELECT * FROM url($$http://example.com$$)",
        # Tagged heredoc.
        "SELECT $tag$'x'$tag$ FROM system.users",
        # Exotic tags: any $...$ opener outside a literal/identifier counts,
        # whatever characters the tag contains (review probe + dotted tag).
        "SELECT $a-b$'$a-b$ FROM system.users WHERE $a-b$'$a-b$ = $a-b$'x'$a-b$",
        "SELECT $a.b$'$a.b$ FROM system.users WHERE $a.b$'$a.b$ = $a.b$'x'$a.b$",
    ],
)
def test_validated_query_rejects_heredocs(sql: str) -> None:
    with pytest.raises(HTTPException) as excinfo:
        _validated_query(sql)
    assert excinfo.value.status_code == 400
    assert "heredoc" in str(excinfo.value.detail)


@pytest.mark.parametrize(
    "sql",
    [
        # Backslash-escaped quote keeps the keyword inside the literal.
        r"SELECT operation FROM audit_logs WHERE operation LIKE '%it\'s format%'",
        # Doubled quote is an escaped quote, not a string terminator.
        "SELECT operation FROM audit_logs WHERE operation LIKE '%it''s format%'",
        # Heredoc markers inside a single-quoted literal are data.
        "SELECT operation FROM audit_logs WHERE operation LIKE '%$$%'",
        # Backtick-quoted identifier stays visible and valid.
        "SELECT operation FROM `audit_logs`",
        # {name:Type} parameters contain no heredoc opener.
        "SELECT operation FROM audit_logs WHERE operation = {op:String}",
        # $ inside a quoted identifier is identifier content, not a heredoc.
        "SELECT `weird$name` FROM audit_logs",
    ],
)
def test_validated_query_allows_escaped_literals(sql: str) -> None:
    assert _validated_query(sql).startswith("SELECT * FROM (")
