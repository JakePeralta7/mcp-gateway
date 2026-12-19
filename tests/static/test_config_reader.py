"""Injected runtime-config reader seams (OBS-01).

The retry policy, the grant-cache TTL, the public base URL and the
catalog-revision retention window are read by deep modules that must stay
unit-testable without configuring the process-wide ``ConfigStore`` singleton.
"""

from __future__ import annotations

from typing import Any

import pytest

from mcp_gateway import config
from mcp_gateway import secrets as secret_crypto
from mcp_gateway.config import settings
from mcp_gateway.config_reader import ConfigReader, MasterKeyProvider
from mcp_gateway.config_store import ConfigStore
from mcp_gateway.db import retry as db_retry
from mcp_gateway.mcps import catalog_store, env_secrets
from mcp_gateway.mcps.runtime import ContainerConfig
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


class _KeyProvider:
    """Structural ``MasterKeyProvider`` double that counts key reads."""

    def __init__(self, key: bytes, *, error: Exception | None = None) -> None:
        self._key = key
        self.error = error
        self.reads = 0

    @property
    def master_key(self) -> bytes:
        self.reads += 1
        if self.error is not None:
            raise self.error
        return self._key


def test_master_key_provider_is_a_runtime_checkable_protocol() -> None:
    assert isinstance(_KeyProvider(b"k" * 32), MasterKeyProvider)
    assert not isinstance(object(), MasterKeyProvider)


def test_encrypt_env_reads_the_injected_key_provider() -> None:
    provider = _KeyProvider(secret_crypto.generate_master_key())
    stored = env_secrets.encrypt_env_for_storage(
        {"TOKEN": "s3cret"}, {"TOKEN"}, key_provider=provider
    )
    assert provider.reads == 1
    assert env_secrets.is_encrypted_env_value(stored["TOKEN"])


def test_encrypt_env_without_secret_values_never_reads_the_provider() -> None:
    provider = _KeyProvider(b"k" * 32, error=AssertionError("master key must not be read"))
    stored = env_secrets.encrypt_env_for_storage(
        {"URL": "http://x"}, {"TOKEN"}, key_provider=provider
    )
    assert stored == {"URL": "http://x"}
    assert provider.reads == 0


def test_decrypt_env_reads_the_injected_key_provider() -> None:
    key = secret_crypto.generate_master_key()
    stored = env_secrets.encrypt_env_for_storage(
        {"TOKEN": "s3cret"}, {"TOKEN"}, key_provider=_KeyProvider(key)
    )
    provider = _KeyProvider(key)
    assert env_secrets.decrypt_env_from_storage(stored, key_provider=provider) == {
        "TOKEN": "s3cret"
    }
    assert provider.reads == 1


def test_decrypt_env_plaintext_never_reads_the_provider() -> None:
    provider = _KeyProvider(b"k" * 32, error=AssertionError("master key must not be read"))
    assert env_secrets.decrypt_env_from_storage({"A": "b"}, key_provider=provider) == {"A": "b"}
    assert provider.reads == 0


def test_config_with_stored_env_threads_the_key_provider() -> None:
    key = secret_crypto.generate_master_key()
    stored = env_secrets.encrypt_env_for_storage(
        {"TOKEN": "s3cret"}, {"TOKEN"}, key_provider=_KeyProvider(key)
    )
    provider = _KeyProvider(key)
    cfg = ContainerConfig(image="example/mcp", env={"A": "1"})
    merged = env_secrets.config_with_stored_env(cfg, stored, key_provider=provider)
    assert merged.env == {"A": "1", "TOKEN": "s3cret"}
    assert provider.reads == 1


def test_catalog_revision_keep_reads_the_injected_reader() -> None:
    reader = _Reader({"catalog_revision_retention": 9})
    assert catalog_store._catalog_revision_keep(reader) == 9
    assert [key for key, _default in reader.calls] == ["catalog_revision_retention"]


def test_catalog_revision_keep_rejects_bool_and_non_numeric() -> None:
    fallback = int(settings.catalog_revision_retention)
    assert (
        catalog_store._catalog_revision_keep(_Reader({"catalog_revision_retention": True}))
        == fallback
    )
    assert (
        catalog_store._catalog_revision_keep(_Reader({"catalog_revision_retention": "many"}))
        == fallback
    )


def test_catalog_revision_keep_falls_back_when_reader_is_unavailable() -> None:
    reader = _Reader(error=RuntimeError("ConfigStore has not been configured"))
    assert catalog_store._catalog_revision_keep(reader) == int(settings.catalog_revision_retention)


def test_public_base_url_reads_the_injected_reader() -> None:
    reader = _Reader({"public_base_url": "https://gw.example/"})
    assert config.get_public_base_url(reader) == "https://gw.example"
    assert [key for key, _default in reader.calls] == ["public_base_url"]


def test_public_base_url_keeps_the_settings_default_for_a_missing_key() -> None:
    assert config.get_public_base_url(_Reader()) == settings.public_base_url.rstrip("/")


def test_public_base_url_rejects_a_non_string_value() -> None:
    assert config.get_public_base_url(_Reader({"public_base_url": 42})) == ""


def test_public_base_url_falls_back_when_reader_is_unavailable() -> None:
    reader = _Reader(error=RuntimeError("ConfigStore has not been configured"))
    assert config.get_public_base_url(reader) == settings.public_base_url.rstrip("/")


def test_injected_readers_never_touch_the_config_store_singleton(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def _boom(cls: type[ConfigStore]) -> ConfigStore:
        raise AssertionError("the singleton must not be used when a reader is injected")

    monkeypatch.setattr(ConfigStore, "instance", classmethod(_boom))
    assert config.get_public_base_url(_Reader({"public_base_url": "https://x"})) == "https://x"
    assert catalog_store._catalog_revision_keep(_Reader({"catalog_revision_retention": 3})) == 3


def test_public_base_url_without_reader_prefers_the_loaded_store(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class _Store:
        loaded = True

        def get(self, key: str, default: Any = None) -> Any:
            return "https://store.example/"

    monkeypatch.setattr(ConfigStore, "instance", classmethod(lambda cls: _Store()))
    assert config.get_public_base_url() == "https://store.example"


def test_public_base_url_without_reader_ignores_an_unloaded_store(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class _Store:
        loaded = False

        def get(self, key: str, default: Any = None) -> Any:
            raise AssertionError("an unloaded store must not be read")

    monkeypatch.setattr(ConfigStore, "instance", classmethod(lambda cls: _Store()))
    assert config.get_public_base_url() == settings.public_base_url.rstrip("/")


def test_catalog_revision_keep_without_reader_uses_get_effective(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class _Store:
        def get_effective(self, key: str, default: Any = None) -> Any:
            return 11

    monkeypatch.setattr(ConfigStore, "instance", classmethod(lambda cls: _Store()))
    assert catalog_store._catalog_revision_keep() == 11
