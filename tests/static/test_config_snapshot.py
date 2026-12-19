"""Immutable runtime-config snapshots and their request-scoped read (OBS-01).

``ConfigStore`` used to expose only the mutable process singleton: a handler
that read two settings could observe two different revisions when a Postgres
NOTIFY reload landed between the reads. These tests pin the replacement view
(one frozen, versioned object per request) and the rules around it.
"""

from __future__ import annotations

import ast
from dataclasses import FrozenInstanceError
from pathlib import Path
from typing import Any

import pytest
from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient

from mcp_gateway.api import (
    admin_auth,
    agents,
    config,
    setup,
    skills,
    user_agents,
    user_resources,
)
from mcp_gateway.api import settings as settings_api
from mcp_gateway.api.deps import get_config_store, get_runtime_snapshot
from mcp_gateway.config_reader import RuntimeSnapshot
from mcp_gateway.config_registry import CONFIG_SPECS
from mcp_gateway.config_store import ConfigStore

_MASTER_KEY = b"0123456789abcdef0123456789abcdef"
ROOT = Path(__file__).resolve().parents[2]
SRC = ROOT / "src" / "mcp_gateway"


class _SettingsDouble:
    """Record writes instead of mutating the process settings object."""

    def __init__(self, values: dict[str, Any] | None = None) -> None:
        object.__setattr__(self, "_values", dict(values or {}))
        object.__setattr__(self, "writes", [])

    def __getattr__(self, name: str) -> object:
        return object.__getattribute__(self, "_values").get(name, "")

    def __setattr__(self, name: str, value: object) -> None:
        if name.startswith("_"):
            object.__setattr__(self, name, value)
        else:
            self.writes.append((name, value))


def _store(
    values: dict[str, Any] | None = None,
    secrets: dict[str, str] | None = None,
    *,
    revision: int = 1,
) -> ConfigStore:
    store = ConfigStore(_MASTER_KEY)
    # Same narrow internal seam the overlay tests use: drive the pure applier
    # without a database or the process singleton.
    store._values = dict(values or {})
    store._secret_values = dict(secrets or {})
    store._revision = revision
    store._loaded = True
    return store


def test_snapshot_is_frozen_and_copies_its_mappings() -> None:
    values = {"rbac_cache_ttl": 60}
    secrets = {"csrf_secret": "s3cr3t"}
    snapshot = RuntimeSnapshot(revision=4, loaded=True, values=values, secrets=secrets)

    values["rbac_cache_ttl"] = 99
    secrets["csrf_secret"] = "changed"

    assert snapshot.get("rbac_cache_ttl") == 60
    assert snapshot.get_secret("csrf_secret") == "s3cr3t"
    with pytest.raises(FrozenInstanceError):
        snapshot.revision = 5  # type: ignore[misc]
    with pytest.raises(TypeError):
        snapshot.values["rbac_cache_ttl"] = 99  # type: ignore[index]
    with pytest.raises(TypeError):
        snapshot.secrets["csrf_secret"] = "x"  # type: ignore[index]


def test_get_falls_back_to_the_registry_default_then_the_explicit_default() -> None:
    snapshot = RuntimeSnapshot(revision=0, loaded=False)

    assert snapshot.get("rbac_cache_ttl") is None
    assert snapshot.get("rbac_cache_ttl", CONFIG_SPECS["rbac_cache_ttl"].default) == (
        CONFIG_SPECS["rbac_cache_ttl"].default
    )
    assert snapshot.get("not_a_setting", "fallback") == "fallback"
    assert snapshot.get_secret("csrf_secret") is None


def test_secret_values_never_render_in_repr() -> None:
    snapshot = RuntimeSnapshot(
        revision=2,
        loaded=True,
        values={"public_base_url": "https://example.test"},
        secrets={"csrf_secret": "s3cr3t"},
    )

    assert snapshot.get_secret("csrf_secret") == "s3cr3t"
    assert "s3cr3t" not in repr(snapshot)


def test_effective_reads_prefer_applied_values() -> None:
    snapshot = RuntimeSnapshot(
        revision=3,
        loaded=True,
        values={"public_base_url": "https://desired.test"},
        secrets={"csrf_secret": "new"},
        applied_values={"public_base_url": "https://running.test"},
        applied_secrets={"csrf_secret": "old"},
    )

    assert snapshot.get("public_base_url") == "https://desired.test"
    assert snapshot.get_effective("public_base_url") == "https://running.test"
    assert snapshot.get_effective_secret("csrf_secret") == "old"
    assert snapshot.get_effective("rbac_cache_ttl") is None


def test_new_store_publishes_an_empty_snapshot() -> None:
    snapshot = ConfigStore(_MASTER_KEY).runtime_snapshot()

    assert snapshot.revision == 0
    assert snapshot.loaded is False
    assert snapshot.values == {}
    assert snapshot.secrets == {}


def test_published_snapshot_keeps_its_revision_across_store_changes() -> None:
    store = _store({"rbac_cache_ttl": 60}, revision=1)
    target = _SettingsDouble()
    store._apply_to_settings(initial=True, target=target)
    first = store.runtime_snapshot()

    store._values = {"rbac_cache_ttl": 120}
    store._revision = 2
    store._apply_to_settings(initial=True, target=target)
    second = store.runtime_snapshot()

    assert (first.revision, first.get("rbac_cache_ttl")) == (1, 60)
    assert (second.revision, second.get("rbac_cache_ttl")) == (2, 120)
    assert first is not second


def test_two_stores_publish_independent_snapshots() -> None:
    one = _store({"rbac_cache_ttl": 10}, revision=1)
    two = _store({"rbac_cache_ttl": 20}, revision=7)
    one._apply_to_settings(initial=True, target=_SettingsDouble())
    two._apply_to_settings(initial=True, target=_SettingsDouble())

    assert (one.runtime_snapshot().revision, one.runtime_snapshot().get("rbac_cache_ttl")) == (
        1,
        10,
    )
    assert (two.runtime_snapshot().revision, two.runtime_snapshot().get("rbac_cache_ttl")) == (
        7,
        20,
    )


class _CountingStore:
    """Fake store: every runtime_snapshot() call is a new revision."""

    def __init__(self) -> None:
        self.calls = 0

    def runtime_snapshot(self) -> RuntimeSnapshot:
        self.calls += 1
        return RuntimeSnapshot(revision=self.calls, loaded=True)


def _probe_app(store: _CountingStore) -> FastAPI:
    app = FastAPI()

    @app.get("/probe")
    def probe(
        first: RuntimeSnapshot = Depends(get_runtime_snapshot),
        second: RuntimeSnapshot = Depends(get_runtime_snapshot),
    ) -> dict[str, int]:
        return {"first": first.revision, "second": second.revision}

    app.dependency_overrides[get_config_store] = lambda: store
    return app


def test_snapshot_dependency_is_cached_per_request() -> None:
    store = _CountingStore()
    client = TestClient(_probe_app(store))

    assert client.get("/probe").json() == {"first": 1, "second": 1}
    assert client.get("/probe").json() == {"first": 2, "second": 2}
    assert store.calls == 2


def _dependency_names(dependant: Any) -> set[str]:
    names: set[str] = set()
    for dependency in dependant.dependencies:
        call = getattr(dependency, "call", None)
        if call is not None:
            names.add(call.__name__)
        names |= _dependency_names(dependency)
    return names


@pytest.mark.parametrize(
    ("router", "path"),
    [
        (config.router, "/api/admin/config"),
        (settings_api.router, "/api/admin/settings"),
        (settings_api.router, "/api/admin/settings/{key}"),
        (setup.router, "/api/setup/status"),
        (admin_auth.router, "/api/admin/bootstrap-status"),
        (agents.router, "/api/admin/agents"),
        (user_agents.router, "/api/user/agents"),
        (skills.router, "/api/admin/skills"),
        (user_resources.router, "/api/workspaces/{workspace_id}/agents"),
    ],
)
def test_read_routes_resolve_the_request_snapshot(router: Any, path: str) -> None:
    routes = [route for route in router.routes if route.path == path]
    assert routes
    for route in routes:
        assert "get_runtime_snapshot" in _dependency_names(route.dependant), path


def test_agent_mcp_url_reads_the_injected_snapshot() -> None:
    """URL fields resolve from the caller's snapshot, never the store singleton."""

    from mcp_gateway.api.services import _mcp_url

    snapshot = RuntimeSnapshot(
        revision=2,
        loaded=True,
        values={"public_base_url": "https://snap.example/"},
    )

    assert _mcp_url("agent-guid", snapshot) == "https://snap.example/mcp/agent-guid"


def test_settings_object_is_only_mutated_by_the_config_applier() -> None:
    offenders: list[tuple[str, int, str]] = []
    for path in SRC.rglob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            targets: list[ast.expr] = []
            if isinstance(node, ast.Assign):
                targets = node.targets
            elif isinstance(node, (ast.AugAssign, ast.AnnAssign)):
                targets = [node.target]
            for target in targets:
                if (
                    isinstance(target, ast.Attribute)
                    and isinstance(target.value, ast.Name)
                    and target.value.id == "settings"
                ):
                    offenders.append((path.name, target.lineno, target.attr))
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Name)
                and node.func.id == "setattr"
                and node.args
                and isinstance(node.args[0], ast.Name)
                and node.args[0].id == "settings"
            ):
                offenders.append((path.name, node.lineno, "setattr"))

    assert offenders == []
