"""Injected runtime-config reader seams (OBS-01).

The retry policy and the grant-cache TTL are read by deep modules that must stay
unit-testable without configuring the process-wide ``ConfigStore`` singleton.
"""

from __future__ import annotations

from typing import Any

from mcp_gateway.config_reader import ConfigReader
from mcp_gateway.db import retry as db_retry
from mcp_gateway.proxy import rbac


class _Reader:
    """Structural ``ConfigReader`` double that records every lookup."""

    def __init__(
        self,
        values: dict[str, Any] | None = None,
        *,
        error: Exception | None = None,
    ) -> None:
        self.values = dict(values or {})
        self.error = error
        self.calls: list[tuple[str, Any]] = []

    def get(self, key: str, default: Any = None) -> Any:
        self.calls.append((key, default))
        if self.error is not None:
            raise self.error
        return self.values.get(key, default)


def test_config_reader_is_a_runtime_checkable_protocol() -> None:
    assert isinstance(_Reader(), ConfigReader)


async def test_get_retry_config_reads_the_injected_reader() -> None:
    reader = _Reader(
        {
            "db_retry_max_attempts": 7,
            "db_retry_base_delay_ms": 250,
            "db_retry_max_delay_ms": 9000,
        }
    )
    assert await db_retry.get_retry_config(reader=reader) == {
        "max_attempts": 7,
        "base_delay_ms": 250,
        "max_delay_ms": 9000,
    }
    assert [key for key, _default in reader.calls] == [
        "db_retry_max_attempts",
        "db_retry_base_delay_ms",
        "db_retry_max_delay_ms",
    ]


async def test_get_retry_config_uses_defaults_for_missing_keys() -> None:
    assert await db_retry.get_retry_config(reader=_Reader()) == {
        "max_attempts": 3,
        "base_delay_ms": 100,
        "max_delay_ms": 5000,
    }


async def test_get_retry_config_falls_back_when_reader_is_unavailable() -> None:
    reader = _Reader(error=RuntimeError("ConfigStore has not been configured"))
    assert await db_retry.get_retry_config(reader=reader) == {
        "max_attempts": 3,
        "base_delay_ms": 100,
        "max_delay_ms": 5000,
    }


async def test_get_retry_config_falls_back_on_non_numeric_value() -> None:
    reader = _Reader({"db_retry_max_attempts": "many"})
    assert (await db_retry.get_retry_config(reader=reader))["max_attempts"] == 3


async def test_grant_cache_ttl_reads_the_injected_reader() -> None:
    reader = _Reader({"rbac_cache_ttl": "42.5"})
    assert await rbac._get_grant_cache_ttl(reader=reader) == 42.5
    assert reader.calls == [("rbac_cache_ttl", rbac._DEFAULT_GRANT_CACHE_TTL)]


async def test_grant_cache_ttl_uses_the_backstop_for_a_missing_key() -> None:
    assert await rbac._get_grant_cache_ttl(reader=_Reader()) == rbac._DEFAULT_GRANT_CACHE_TTL


async def test_grant_cache_ttl_falls_back_on_a_bad_value() -> None:
    reader = _Reader({"rbac_cache_ttl": "abc"})
    assert await rbac._get_grant_cache_ttl(reader=reader) == rbac._DEFAULT_GRANT_CACHE_TTL


async def test_grant_cache_ttl_falls_back_when_reader_is_unavailable() -> None:
    reader = _Reader(error=RuntimeError("ConfigStore has not been configured"))
    assert await rbac._get_grant_cache_ttl(reader=reader) == rbac._DEFAULT_GRANT_CACHE_TTL
