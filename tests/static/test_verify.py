"""Gateway-specific behaviour of the local verifier (tools/verify.py).

Generic argv execution and PostgreSQL container/database management come from
``quoin_devtools.verify``; these tests pin the host contract around them:
COMMANDS order/failure stop, GATEWAY_TEST_DATABASE_URL handling, the
digest-pinned compose image and cleanup, and the fail-closed missing-database
message.
"""

from __future__ import annotations

from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from quoin_devtools.ci_parity import extract_commands_ast
from quoin_devtools.verify import PostgresDatabase, StepResult, read_postgres_image

import tools.verify as verify

ROOT = Path(__file__).resolve().parents[2]
EXAMPLE_URL = "postgresql+asyncpg://gateway:gateway@127.0.0.1:5433/gateway_test"


def _successful_runner(calls: list[tuple[Any, ...]]):
    def run(step, *, root=None, env=None, echo=print, runner=None):
        calls.append((step, root, env))
        return StepResult(step.name, 0)

    return run


def test_commands_stay_host_owned_and_parse_with_shared_steps() -> None:
    steps = verify.parse_steps(verify.COMMANDS)
    assert [step.name for step in steps][0] == "Lockfile is current"
    assert [step.name for step in steps][-1] == "Web contrast check"
    migration = next(step for step in steps if step.name == "Migration tests")
    assert migration.cwd == ""
    assert migration.command == "uv run pytest tests/e2e/test_migrations.py -q"
    assert any(step.cwd == "web" for step in steps)

    parsed = extract_commands_ast((ROOT / "tools" / "verify.py").read_text(encoding="utf-8"))
    assert [(step.cwd, step.command) for step in parsed] == [
        (step.cwd, step.command) for step in steps
    ]


def test_verify_step_order_and_failure_stop(monkeypatch, capsys) -> None:
    monkeypatch.setenv(verify.TEST_DATABASE_URL_ENV, EXAMPLE_URL)
    monkeypatch.setattr(
        verify,
        "COMMANDS",
        [("First", "first command"), ("Second", "second command")],
    )
    calls: list[tuple[Any, ...]] = []

    def run(step, *, root=None, env=None, echo=print, runner=None):
        calls.append((step, root, env))
        return StepResult(step.name, 3 if step.name == "First" else 0)

    monkeypatch.setattr(verify, "run_step", run)
    assert verify.main() == 3
    assert [call[0].name for call in calls] == ["First"]
    assert all(call[1] == verify.ROOT for call in calls)
    assert calls[0][2] is None
    assert "All checks passed." not in capsys.readouterr().out


def test_migration_step_cwd_and_host_env_wiring(monkeypatch) -> None:
    monkeypatch.setenv(verify.TEST_DATABASE_URL_ENV, EXAMPLE_URL)
    monkeypatch.setattr(
        verify,
        "COMMANDS",
        [
            ("Root step", "root command"),
            ("Web step", "web", "web command"),
            ("Migration tests", "uv run pytest tests/e2e/test_migrations.py -q"),
        ],
    )
    calls: list[tuple[Any, ...]] = []
    monkeypatch.setattr(verify, "run_step", _successful_runner(calls))

    assert verify.main() == 0
    assert [(call[0].name, call[0].cwd) for call in calls] == [
        ("Root step", ""),
        ("Web step", "web"),
        ("Migration tests", ""),
    ]
    assert calls[0][2] is None
    assert calls[1][2] is None
    migration_env = calls[2][2]
    assert migration_env[verify.TEST_DATABASE_URL_ENV] == EXAMPLE_URL
    # The runner gets a copy, not a mutated process environment.
    assert verify.os.environ[verify.TEST_DATABASE_URL_ENV] == EXAMPLE_URL
    assert all(call[1] == verify.ROOT for call in calls)


def test_configured_url_is_used_without_reading_compose_image(monkeypatch) -> None:
    monkeypatch.setenv(verify.TEST_DATABASE_URL_ENV, EXAMPLE_URL)
    monkeypatch.setattr(verify, "COMMANDS", [("Migration tests", "migration command")])
    monkeypatch.setattr(
        verify,
        "read_postgres_image",
        lambda path: pytest.fail("configured URL must not require compose.yaml image parsing"),
    )
    calls: list[tuple[Any, ...]] = []
    monkeypatch.setattr(verify, "run_step", _successful_runner(calls))
    assert verify.main() == 0
    assert len(calls) == 1
    assert calls[0][2][verify.TEST_DATABASE_URL_ENV] == EXAMPLE_URL


def test_migration_step_delegates_container_config_to_shared_context(monkeypatch) -> None:
    monkeypatch.delenv(verify.TEST_DATABASE_URL_ENV, raising=False)
    monkeypatch.setattr(verify, "docker_available", lambda: True)
    monkeypatch.setattr(
        verify, "COMMANDS", [("Migration tests", "uv run pytest tests/e2e/test_migrations.py -q")]
    )
    observed: dict[str, Any] = {"entered": False, "exited": False}

    @contextmanager
    def fake_postgres_database(image: str, **kwargs: Any):
        observed["image"] = image
        observed.update(kwargs)
        observed["entered"] = True
        try:
            yield PostgresDatabase(
                host="127.0.0.1",
                port=5544,
                user="gateway",
                database="gateway_test",
                password="secret",
                scheme="postgresql+asyncpg",
            )
        finally:
            observed["exited"] = True

    monkeypatch.setattr(verify, "postgres_database", fake_postgres_database)
    calls: list[tuple[Any, ...]] = []
    monkeypatch.setattr(verify, "run_step", _successful_runner(calls))

    assert verify.main() == 0
    assert observed["entered"] and observed["exited"]
    assert observed["image"] == read_postgres_image(ROOT / "compose.yaml")
    assert observed["user"] == "gateway"
    assert observed["database"] == "gateway_test"
    assert observed["scheme"] == "postgresql+asyncpg"
    assert observed["env_var"] == "GATEWAY_TEST_DATABASE_URL"
    assert observed["container_prefix"] == "gateway-test-postgres"
    assert observed["ready_timeout"] == 90
    assert observed["purpose"] == "migration tests"
    assert observed["example_url"] == EXAMPLE_URL
    assert observed["echo"] is verify._echo
    migration_env = calls[0][2]
    assert migration_env[verify.TEST_DATABASE_URL_ENV] == (
        "postgresql+asyncpg://gateway:secret@127.0.0.1:5544/gateway_test"
    )


def test_migration_context_is_exited_when_step_fails(monkeypatch) -> None:
    monkeypatch.setenv(verify.TEST_DATABASE_URL_ENV, EXAMPLE_URL)
    monkeypatch.setattr(verify, "COMMANDS", [("Migration tests", "migration command")])
    exited = False

    @contextmanager
    def fake_postgres_database(image: str, **kwargs: Any):
        nonlocal exited
        try:
            yield SimpleNamespace(url=EXAMPLE_URL)
        finally:
            exited = True

    monkeypatch.setattr(verify, "postgres_database", fake_postgres_database)
    monkeypatch.setattr(verify, "run_step", lambda step, **kwargs: StepResult(step.name, 7))
    assert verify.main() == 7
    assert exited is True


def test_missing_url_and_docker_fails_closed_before_running_steps(monkeypatch, capsys) -> None:
    monkeypatch.delenv(verify.TEST_DATABASE_URL_ENV, raising=False)
    monkeypatch.setattr(verify, "docker_available", lambda: False)
    monkeypatch.setattr(
        verify,
        "run_step",
        lambda *args, **kwargs: pytest.fail("no step may run without a database"),
    )
    assert verify.main() == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == verify._NO_DATABASE_MESSAGE + "\n"
    assert "GATEWAY_TEST_DATABASE_URL is not set and Docker is not available." in captured.err
    assert EXAMPLE_URL in captured.err


def test_missing_compose_image_reports_gateway_error(monkeypatch, capsys) -> None:
    monkeypatch.delenv(verify.TEST_DATABASE_URL_ENV, raising=False)
    monkeypatch.setattr(verify, "docker_available", lambda: True)
    monkeypatch.setattr(verify, "COMMANDS", [("Migration tests", "migration command")])
    monkeypatch.setattr(
        verify,
        "read_postgres_image",
        lambda path: (_ for _ in ()).throw(ValueError("no digest-pinned postgres image found")),
    )
    assert verify.main() == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "FAILED: compose.yaml has no digest-pinned postgres image to reuse" in captured.err


def test_compose_image_is_digest_pinned() -> None:
    image = verify._compose_postgres_image()
    assert image == read_postgres_image(ROOT / "compose.yaml")
    assert image.startswith("postgres:")
    assert "@sha256:" in image
