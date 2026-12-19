"""Behavioral goldens for the pure module-level audit helpers.

These helpers are the audit-writer code that is pure and survives the OOP-14
split unchanged; pinning their behavior is what makes the extraction
behavior-preserving. Nothing here touches the breaker, flusher, spool or client
state machines.
"""

from __future__ import annotations

import pytest

from mcp_gateway.audit.clickhouse import _parse_url, _url_without_credentials
from mcp_gateway.audit.clickhouse_schema import (
    _COLUMN_DDL,
    _TABLE,
    _column_type,
    _normalize_type,
    _ttl_ddl,
    column_metadata,
)

# -- TTL DDL ----------------------------------------------------------------


@pytest.mark.parametrize(
    ("retention_days", "expected"),
    [
        (-5, None),
        (0, None),
        (1, "ALTER TABLE audit_logs MODIFY TTL ts + INTERVAL 1 DAY"),
        (90, "ALTER TABLE audit_logs MODIFY TTL ts + INTERVAL 90 DAY"),
    ],
)
def test_ttl_ddl_is_characterized(retention_days: int, expected: str | None) -> None:
    assert _ttl_ddl(retention_days) == expected
    # Retention off must never emit a statement.
    assert _ttl_ddl(0) is None


# -- column DDL parsing ------------------------------------------------------


@pytest.mark.parametrize(
    ("ddl", "expected"),
    [
        ("String DEFAULT ''", "String"),
        ("Nullable(String)", "Nullable(String)"),
        ("DateTime64(3, 'UTC') DEFAULT now64(3)", "DateTime64(3, 'UTC')"),
        ("Int32 DEFAULT 0", "Int32"),
        ("String default 'x'", "String"),
    ],
)
def test_column_type_strips_default_expression(ddl: str, expected: str) -> None:
    assert _column_type(ddl) == expected


@pytest.mark.parametrize(
    ("type_name", "expected"),
    [
        ("DateTime64(3, 'UTC')", "DateTime64(3)"),
        ("DateTime64(3)", "DateTime64(3)"),
        ("Nullable( String )", "Nullable(String)"),
        ("String", "String"),
        ("LowCardinality(String)", "LowCardinality(String)"),
        ("DateTime64(6, 'Europe/Berlin')", "DateTime64(6,'Europe/Berlin')"),
    ],
)
def test_normalize_type_is_characterized(type_name: str, expected: str) -> None:
    assert _normalize_type(type_name) == expected


def test_column_metadata_matches_column_ddl() -> None:
    metadata = column_metadata()
    assert len(metadata) == len(_COLUMN_DDL) == 25
    assert [entry["name"] for entry in metadata] == list(_COLUMN_DDL)
    for entry in metadata:
        assert entry["type"] == _column_type(_COLUMN_DDL[entry["name"]])
        assert entry["description"]


# -- URL parsing and redaction ---------------------------------------------


@pytest.mark.parametrize(
    ("url", "user", "password", "expected"),
    [
        ("http://localhost:8123", "", "", {"host": "localhost", "port": 8123, "secure": False}),
        (
            "https://user:pass@clickhouse.example.com:8443/db",
            "",
            "",
            {
                "host": "clickhouse.example.com",
                "port": 8443,
                "secure": True,
                "username": "user",
                "password": "pass",
            },
        ),
        (
            "http://us%40er:p%23ss@10.0.0.5:8123",
            "",
            "",
            {
                "host": "10.0.0.5",
                "port": 8123,
                "secure": False,
                "username": "us@er",
                "password": "p#ss",
            },
        ),
        ("clickhouse://h:9000", "", "", {"host": "h", "port": 9000, "secure": False}),
        ("https://[::1]:8443/path", "", "", {"host": "::1", "port": 8443, "secure": True}),
        ("http://:8123", "", "", {"host": "localhost", "port": 8123, "secure": False}),
        # Explicit settings win per field over URL-embedded credentials.
        (
            "http://u:p@h:8123",
            "cfguser",
            "cfgpass",
            {
                "host": "h",
                "port": 8123,
                "secure": False,
                "username": "cfguser",
                "password": "cfgpass",
            },
        ),
        # Only an explicit user: the URL password is kept.
        (
            "http://u:p@h:8123",
            "cfguser",
            "",
            {"host": "h", "port": 8123, "secure": False, "username": "cfguser", "password": "p"},
        ),
    ],
)
def test_parse_url_is_characterized(
    url: str, user: str, password: str, expected: dict[str, object]
) -> None:
    assert _parse_url(url, user, password) == expected


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        ("http://localhost:8123", "http://localhost:8123"),
        (
            "https://user:pass@clickhouse.example.com:8443/db",
            "https://clickhouse.example.com:8443",
        ),
        ("http://us%40er:p%23ss@10.0.0.5:8123", "http://10.0.0.5:8123"),
        ("clickhouse://h:9000", "clickhouse://h:9000"),
        # Known gap (recorded in the report): IPv6 renders unbracketed today
        # (https://::1:8443), so only the no-credential invariant is pinned.
        ("https://[::1]:8443/path", None),
        ("http://:8123", "http://localhost:8123"),
    ],
)
def test_url_without_credentials_never_leaks_them(url: str, expected: str | None) -> None:
    result = _url_without_credentials(url)
    scheme = url.split("://", 1)[0]
    assert "user" not in result
    assert "pass" not in result
    assert "us@er" not in result
    assert "p#ss" not in result
    assert result.startswith(scheme)
    if expected is not None:
        assert result == expected


# -- table constant ---------------------------------------------------------


def test_table_constant_is_audit_logs() -> None:
    assert _TABLE == "audit_logs"
