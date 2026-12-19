"""Request-scoped ConfigStore dependency for the API layer (OBS-01 F7)."""

from __future__ import annotations

import ast
from pathlib import Path
from typing import Any, cast

from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient

from mcp_gateway.api import admin_auth, config, setup
from mcp_gateway.api import settings as settings_api
from mcp_gateway.api.deps import get_config_store
from mcp_gateway.config_store import ConfigStore

ROOT = Path(__file__).resolve().parents[2]
API = ROOT / "src" / "mcp_gateway" / "api"
MIGRATED = [API / "admin_auth.py", API / "config.py", API / "settings.py", API / "setup.py"]

# Routes that read the store today: (router, path) -> every method on that path.
# A list, not a set: APIRouter instances are unhashable in current FastAPI.
STORE_ROUTES = [
    (admin_auth.router, "/api/admin/bootstrap-status"),
    (config.router, "/api/admin/config"),
    (config.router, "/api/admin/config/secrets"),
    (config.router, "/api/admin/config/secrets/{key}"),
    (config.router, "/api/admin/config/reload"),
    (settings_api.router, "/api/admin/settings"),
    (settings_api.router, "/api/admin/settings/{key}"),
    (setup.router, "/api/setup/status"),
    (setup.router, "/api/setup/complete"),
]


def _dependency_names(dependant: Any) -> set[str]:
    """Every provider reachable from a route, including nested dependencies."""
    names: set[str] = set()
    for dependency in dependant.dependencies:
        call = getattr(dependency, "call", None)
        if call is not None:
            names.add(call.__name__)
        names |= _dependency_names(dependency)
    return names


def _direct_instance_calls(path: Path) -> list[int]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    return [
        node.lineno
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == "instance"
        and isinstance(node.func.value, ast.Name)
        and node.func.value.id == "ConfigStore"
    ]


def test_api_modules_do_not_reach_the_config_singleton_directly() -> None:
    offenders = {path.name: _direct_instance_calls(path) for path in MIGRATED}
    assert offenders == {path.name: [] for path in MIGRATED}


def test_every_store_using_route_declares_the_dependency() -> None:
    seen: set[tuple[str, str]] = set()
    for router, path in STORE_ROUTES:
        for route in router.routes:
            if route.path != path:
                continue
            seen.add((router.prefix, path))
            assert "get_config_store" in _dependency_names(route.dependant), path
    assert len(seen) == len(STORE_ROUTES)


class _FakeStore:
    def __init__(self, revision: int) -> None:
        self.revision = revision


def _probe_app() -> FastAPI:
    app = FastAPI()

    @app.get("/probe")
    def probe(store: Any = Depends(get_config_store)) -> dict[str, int]:
        return {"revision": store.revision}

    return app


def test_dependency_is_overridable() -> None:
    app = _probe_app()
    client = TestClient(app)
    app.dependency_overrides[get_config_store] = lambda: _FakeStore(1)
    assert client.get("/probe").json() == {"revision": 1}
    app.dependency_overrides[get_config_store] = lambda: _FakeStore(2)
    assert client.get("/probe").json() == {"revision": 2}


def test_default_provider_resolves_per_request_without_caching(
    monkeypatch: Any,
) -> None:
    revisions = iter([1, 2])
    monkeypatch.setattr(
        ConfigStore, "instance", classmethod(lambda cls: _FakeStore(next(revisions)))
    )
    client = TestClient(_probe_app())
    assert client.get("/probe").json() == {"revision": 1}
    assert client.get("/probe").json() == {"revision": 2}


def test_default_provider_reads_the_composition_singleton(
    monkeypatch: Any,
) -> None:
    fake = cast(ConfigStore, _FakeStore(7))
    monkeypatch.setattr(ConfigStore, "instance", classmethod(lambda cls: fake))
    assert get_config_store() is fake
