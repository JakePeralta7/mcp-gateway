"""Unified environment bootstrap: validation, redaction, CLI safety, compose.

The gateway reads exactly two bootstrap environment variables:
``MCP_GATEWAY_DATABASE_URL`` (PostgreSQL DSN including password) and
``MCP_GATEWAY_MASTER_KEY`` (base64 32-byte master key). No ``bootstrap.toml``
file is read or required at runtime.
"""

from __future__ import annotations

import asyncio
import base64
import logging
import traceback
from pathlib import Path

import pytest
import yaml

from mcp_gateway import bootstrap as bootstrap_mod
from mcp_gateway.bootstrap import (
    DATABASE_URL_ENV,
    Bootstrap,
    load_bootstrap,
    load_database_url,
)
from mcp_gateway.config import Settings
from mcp_gateway.logging_config import redact_text, redact_value
from mcp_gateway.mcps.env_scrub import scrub_gateway_env
from mcp_gateway.secrets import (
    MASTER_KEY_ENV,
    NEW_MASTER_KEY_ENV,
    SecretsError,
    decode_master_key,
    decrypt,
    encode_master_key,
    encrypt,
    generate_master_key,
)

REPO_ROOT = Path(__file__).resolve().parents[2]
_PASSWORD_SENTINEL = "Db-Pa55-SENTINEL"
_VALID_DSN = "postgresql+asyncpg://gateway:gateway@db:5432/gateway"
_VALID_KEY = base64.b64encode(b"k" * 32).decode("ascii")


def _valid_env() -> dict[str, str]:
    return {DATABASE_URL_ENV: _VALID_DSN, MASTER_KEY_ENV: _VALID_KEY}


@pytest.mark.parametrize("missing", [DATABASE_URL_ENV, MASTER_KEY_ENV])
def test_missing_bootstrap_env_is_names_only(missing: str) -> None:
    env = _valid_env()
    env.pop(missing)
    with pytest.raises(SecretsError, match=missing) as excinfo:
        load_bootstrap(env)
    message = str(excinfo.value)
    assert _PASSWORD_SENTINEL not in message
    assert _VALID_KEY not in message
    assert "gateway@" not in message


def test_missing_both_bootstrap_env_lists_both_names() -> None:
    with pytest.raises(SecretsError) as excinfo:
        load_bootstrap({})
    message = str(excinfo.value)
    assert DATABASE_URL_ENV in message
    assert MASTER_KEY_ENV in message


@pytest.mark.parametrize(
    "raw",
    [
        "",
        "   ",
        f"sqlite:///tmp/x.db?password={_PASSWORD_SENTINEL}",
        f"mysql://u:{_PASSWORD_SENTINEL}@host/db",
        f"postgresql+asyncpg://u@{_PASSWORD_SENTINEL}.invalid/db",
        f"postgresql+asyncpg://u:p@/{_PASSWORD_SENTINEL}",
        f"postgresql+asyncpg://u:{_PASSWORD_SENTINEL}@host",
        f"postgresql+asyncpg://u:{_PASSWORD_SENTINEL}@host:notaport/db",
        f"postgresql+asyncpg://u:{_PASSWORD_SENTINEL}@host:99999/db",
        f"not a dsn {_PASSWORD_SENTINEL}",
    ],
)
def test_invalid_database_url_is_names_only_and_redacted(raw: str) -> None:
    with pytest.raises(SecretsError) as excinfo:
        load_database_url(raw)
    message = str(excinfo.value)
    assert DATABASE_URL_ENV in message
    assert _PASSWORD_SENTINEL not in message
    assert raw not in message or raw == ""
    rendered_tb = "".join(traceback.format_exception(excinfo.value))
    assert _PASSWORD_SENTINEL not in rendered_tb


def test_database_url_requires_password() -> None:
    with pytest.raises(SecretsError, match="password"):
        load_database_url("postgresql+asyncpg://gateway@db:5432/gateway")


@pytest.mark.parametrize("driver", ["postgresql", "postgres"])
def test_bare_postgresql_scheme_normalizes_to_asyncpg(driver: str) -> None:
    assert load_database_url(f"{driver}://gateway:gateway@db:5432/gateway") == _VALID_DSN


def test_valid_bootstrap_roundtrip_and_redacted_repr() -> None:
    bootstrap = load_bootstrap(_valid_env())
    assert bootstrap.database_url == _VALID_DSN
    assert len(bootstrap.master_key) == 32
    for rendered in (repr(bootstrap), str(bootstrap)):
        assert "gateway" not in rendered
        assert _VALID_KEY not in rendered
        assert "redacted" in rendered
    assert _PASSWORD_SENTINEL not in repr(bootstrap)
    assert isinstance(bootstrap, Bootstrap)


def test_invalid_master_key_is_names_only() -> None:
    invalid = "passphrase-SENTINEL-do-not-echo"
    env = {DATABASE_URL_ENV: _VALID_DSN, MASTER_KEY_ENV: invalid}
    with pytest.raises(SecretsError) as excinfo:
        load_bootstrap(env)
    message = str(excinfo.value)
    assert MASTER_KEY_ENV in message
    assert invalid not in message
    assert invalid not in "".join(traceback.format_exception(excinfo.value))


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("REPLACE_WITH_GENERATED_BASE64_KEY", "placeholder"),
        ("human-passphrase", "base64"),
        (base64.b64encode(b"short").decode("ascii"), "32-byte"),
    ],
)
def test_decode_master_key_rejects_bad_values_without_echo(raw: str, expected: str) -> None:
    with pytest.raises(SecretsError, match=expected) as excinfo:
        decode_master_key(raw)
    assert raw not in str(excinfo.value)


def test_legacy_toml_file_is_ignored(monkeypatch, tmp_path) -> None:
    legacy = tmp_path / "bootstrap.toml"
    legacy.write_text(
        "[bootstrap]\n"
        f'database_url = "postgresql+asyncpg://u:{_PASSWORD_SENTINEL}@legacy/db"\n'
        f'master_key = "{base64.b64encode(b"l" * 32).decode("ascii")}"\n',
        encoding="utf-8",
    )
    monkeypatch.setenv("MCP_GATEWAY_BOOTSTRAP", str(legacy))
    monkeypatch.delenv(DATABASE_URL_ENV, raising=False)
    monkeypatch.delenv(MASTER_KEY_ENV, raising=False)
    with pytest.raises(SecretsError, match=DATABASE_URL_ENV):
        load_bootstrap()
    # Even when env is present, only env values are used (never the file).
    monkeypatch.setenv(DATABASE_URL_ENV, _VALID_DSN)
    monkeypatch.setenv(MASTER_KEY_ENV, _VALID_KEY)
    loaded = load_bootstrap()
    assert loaded.database_url == _VALID_DSN
    assert loaded.master_key == base64.b64decode(_VALID_KEY)


def test_same_master_key_bytes_decrypt_legacy_secret() -> None:
    # Existing bootstrap.toml master_key translates verbatim into
    # MCP_GATEWAY_MASTER_KEY; ciphertext stays readable with the same bytes.
    key = generate_master_key()
    encoded = encode_master_key(key)
    legacy_secret = "legacy-secret-value"
    ciphertext = encrypt(legacy_secret, key)
    bootstrap = load_bootstrap({DATABASE_URL_ENV: _VALID_DSN, MASTER_KEY_ENV: encoded})
    assert bootstrap.master_key == key
    assert decrypt(ciphertext, bootstrap.master_key) == legacy_secret
    assert decrypt(ciphertext, decode_master_key(encoded)) == legacy_secret


def test_settings_validation_errors_and_repr_hide_secret_values() -> None:
    dsn = f"postgresql+asyncpg://gateway:{_PASSWORD_SENTINEL}@db:5432/gateway"
    with pytest.raises(Exception) as excinfo:
        Settings(
            _env_file=None,
            database_url=dsn,
            public_base_url="https://mcp.example.test",
            session_cookie_secure=False,
            clickhouse_password=_PASSWORD_SENTINEL,
        )
    assert _PASSWORD_SENTINEL not in str(excinfo.value)
    safe = Settings(
        _env_file=None,
        database_url=dsn,
        clickhouse_password=_PASSWORD_SENTINEL,
        oidc_client_secret=_PASSWORD_SENTINEL,
    )
    assert _PASSWORD_SENTINEL not in repr(safe)


def test_logging_redacts_bootstrap_credentials() -> None:
    dsn = f"postgresql+asyncpg://gateway:{_PASSWORD_SENTINEL}@db:5432/gateway"
    text = redact_text(f"{DATABASE_URL_ENV}={dsn} {MASTER_KEY_ENV}={_VALID_KEY}")
    assert _PASSWORD_SENTINEL not in text
    assert _VALID_KEY not in text
    assert "REDACTED" in text
    value = redact_value({DATABASE_URL_ENV: dsn, MASTER_KEY_ENV: _VALID_KEY})
    assert value[DATABASE_URL_ENV] == "[REDACTED]"
    assert value[MASTER_KEY_ENV] == "[REDACTED]"


def test_child_env_scrubs_bootstrap_credentials(monkeypatch) -> None:
    monkeypatch.setenv(DATABASE_URL_ENV, _VALID_DSN)
    monkeypatch.setenv(MASTER_KEY_ENV, _VALID_KEY)
    monkeypatch.setenv(NEW_MASTER_KEY_ENV, _VALID_KEY)
    monkeypatch.setenv("MCP_GATEWAY_REPLICA_ID", "replica-1")
    cleaned = scrub_gateway_env()
    assert DATABASE_URL_ENV not in cleaned
    assert MASTER_KEY_ENV not in cleaned
    assert NEW_MASTER_KEY_ENV not in cleaned
    assert cleaned["MCP_GATEWAY_REPLICA_ID"] == "replica-1"


def test_bootstrap_failure_does_not_log_secret(caplog) -> None:
    with caplog.at_level(logging.DEBUG):
        with pytest.raises(SecretsError):
            load_bootstrap(
                {
                    DATABASE_URL_ENV: f"mysql://u:{_PASSWORD_SENTINEL}@h/db",
                    MASTER_KEY_ENV: _VALID_KEY,
                }
            )
    assert _PASSWORD_SENTINEL not in caplog.text
    assert _VALID_KEY not in caplog.text


def test_generate_cli_prints_env_assignment(capsys, monkeypatch) -> None:
    monkeypatch.delenv(DATABASE_URL_ENV, raising=False)
    monkeypatch.delenv(MASTER_KEY_ENV, raising=False)
    bootstrap_mod.main(["--generate"])
    lines = [line for line in capsys.readouterr().out.splitlines() if line.strip()]
    assert len(lines) == 1
    prefix = f"{MASTER_KEY_ENV}="
    assert lines[0].startswith(prefix)
    key = decode_master_key(lines[0][len(prefix) :])
    assert len(key) == 32


def test_rewrap_rejects_key_arguments_on_argv(capsys) -> None:
    with pytest.raises(SystemExit) as excinfo:
        bootstrap_mod.main(["--rewrap", "old.toml", "new.toml"])
    assert excinfo.value.code == 2


def test_rewrap_requires_new_key_env_names_only(monkeypatch) -> None:
    monkeypatch.setenv(DATABASE_URL_ENV, _VALID_DSN)
    monkeypatch.setenv(MASTER_KEY_ENV, _VALID_KEY)
    monkeypatch.delenv(NEW_MASTER_KEY_ENV, raising=False)
    with pytest.raises(SecretsError, match=NEW_MASTER_KEY_ENV) as excinfo:
        asyncio.run(bootstrap_mod._rewrap())
    assert _VALID_KEY not in str(excinfo.value)


def test_rewrap_rejects_same_key_names_only(monkeypatch) -> None:
    monkeypatch.setenv(DATABASE_URL_ENV, _VALID_DSN)
    monkeypatch.setenv(MASTER_KEY_ENV, _VALID_KEY)
    monkeypatch.setenv(NEW_MASTER_KEY_ENV, _VALID_KEY)
    with pytest.raises(SecretsError) as excinfo:
        asyncio.run(bootstrap_mod._rewrap())
    message = str(excinfo.value)
    assert NEW_MASTER_KEY_ENV in message
    assert _VALID_KEY not in message


def test_rewrap_uses_env_keys_never_argv(monkeypatch, capsys) -> None:
    new_key = encode_master_key(generate_master_key())
    monkeypatch.setenv(DATABASE_URL_ENV, _VALID_DSN)
    monkeypatch.setenv(MASTER_KEY_ENV, _VALID_KEY)
    monkeypatch.setenv(NEW_MASTER_KEY_ENV, new_key)

    from mcp_gateway import config_store as config_store_mod
    from mcp_gateway.db import session as session_mod

    calls: dict[str, object] = {}
    factory = object()

    class _FakeStore:
        async def rewrap_secrets(self, old_key, new_key_arg, session_factory):
            calls["old"] = old_key
            calls["new"] = new_key_arg
            calls["factory"] = session_factory
            return 3

    class _FakeConfigStore:
        @classmethod
        def configure(cls, master_key):
            calls["configured"] = master_key
            return _FakeStore()

    async def fake_init_db():
        calls["init_db"] = True

    def fake_configure_engine(url):
        calls["url"] = url

    monkeypatch.setattr(config_store_mod, "ConfigStore", _FakeConfigStore)
    monkeypatch.setattr(session_mod, "configure_engine", fake_configure_engine)
    monkeypatch.setattr(session_mod, "init_db", fake_init_db)
    monkeypatch.setattr(session_mod, "session_factory", factory)

    asyncio.run(bootstrap_mod._rewrap())
    assert calls["url"] == _VALID_DSN
    assert calls["init_db"] is True
    assert calls["old"] == base64.b64decode(_VALID_KEY)
    assert calls["new"] == decode_master_key(new_key)
    assert calls["configured"] == decode_master_key(new_key)
    assert calls["factory"] is factory
    out = capsys.readouterr().out
    assert "Re-wrapped 3 secret(s)" in out
    assert _VALID_KEY not in out
    assert new_key not in out


def test_compose_uses_env_bootstrap_and_drops_toml_mount() -> None:
    compose = yaml.safe_load((REPO_ROOT / "compose.yaml").read_text(encoding="utf-8"))
    app = compose["services"]["app"]
    env = app["environment"]
    assert "MCP_GATEWAY_BOOTSTRAP" not in env
    assert (
        any("MCP_GATEWAY_DATABASE_URL" in str(value) for value in env.values())
        or "MCP_GATEWAY_DATABASE_URL" in env
    )
    master = env.get("MCP_GATEWAY_MASTER_KEY")
    assert master is not None
    assert "${MCP_GATEWAY_MASTER_KEY:?" in str(master)
    database = env.get("MCP_GATEWAY_DATABASE_URL")
    assert database is not None
    assert "POSTGRES_USER" in str(database)
    assert "POSTGRES_PASSWORD" in str(database)
    assert "POSTGRES_DB" in str(database)
    volumes = [str(volume) for volume in app["volumes"]]
    assert not any("bootstrap.toml" in volume for volume in volumes)
    assert not (REPO_ROOT / "bootstrap.toml.example").exists()
    assert (REPO_ROOT / ".env.example").is_file()


def test_env_example_is_generic_and_documents_bootstrap_vars() -> None:
    text = (REPO_ROOT / ".env.example").read_text(encoding="utf-8")
    assert "MCP_GATEWAY_DATABASE_URL=" in text
    assert "MCP_GATEWAY_MASTER_KEY=" in text
    assert "REPLACE_WITH_GENERATED_BASE64_KEY" in text
    assert "bootstrap.toml" not in text
    assert "example.test" in text or "db:5432" in text
