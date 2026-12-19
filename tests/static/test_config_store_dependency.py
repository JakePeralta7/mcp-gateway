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
SRC = ROOT / "src" / "mcp_gateway"
API = SRC / "api"
MIGRATED = [
    API / "admin_auth.py",
    API / "config.py",
    API / "settings.py",
    API / "setup.py",
    SRC / "proxy" / "rbac.py",
    SRC / "proxy" / "gatekeeper.py",
]

#: Auth/security request modules migrated off the process ``settings``
#: singleton (OBS-01/EAB-43 auth slice). They take an explicit
#: ``AuthRuntime``/value parameter instead; importing or reading the
#: singleton here is a regression, not a budget.
NO_SETTINGS_AUTH_SECURITY = [
    "auth/csrf.py",
    "auth/dependencies.py",
    "auth/keys.py",
    "auth/oidc_auth.py",
    "auth/sessions.py",
    "middleware/csrf.py",
    "security/approval_tokens.py",
    "security/client_ip.py",
    "security/tls.py",
    "security/transport_security.py",
]

#: Every remaining direct ``ConfigStore.instance()`` call site, by module,
#: with the reason it is justified. Request paths take an injected
#: ``ConfigReader``/``RuntimeSnapshot`` instead; new entries here need a
#: genuine composition/bootstrap/CLI/default-fallback argument.
JUSTIFIED_INSTANCE_SITES = {
    # The request-scoped dependency seam: routers depend on the provider so
    # apps/tests can override it; it is the one runtime locator.
    "api/deps.py": 1,
    # Serving preload and lifespan startup: bootstrap before requests exist.
    "app_factory.py": 2,
    # Standalone CLI process (create-admin) bootstraps its own store.
    "cli.py": 2,
    # Default reader for non-request callers; request paths pass a snapshot.
    "config.py": 1,
    # Default reader for the retry policy; request paths may inject one.
    "db/retry.py": 1,
    # Default reader for non-request retention callers.
    "mcps/catalog_store.py": 1,
    # Master-key default for the runtime launch path; API paths inject a
    # MasterKeyProvider (the request store).
    "mcps/env_secrets.py": 1,
}


def _instance_sites() -> dict[str, int]:
    sites: dict[str, int] = {}
    for path in SRC.rglob("*.py"):
        calls = _direct_instance_calls(path)
        if calls:
            sites[path.relative_to(SRC).as_posix()] = len(calls)
    return sites


def test_config_singleton_call_sites_are_budgeted_and_justified() -> None:
    """No new service-locator call sites: the map above is the whole budget.

    Shrinking it is always allowed; adding a module or a call needs the same
    justification review as this list.
    """
    assert _instance_sites() == JUSTIFIED_INSTANCE_SITES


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


def _settings_singleton_sites(path: Path) -> tuple[list[int], list[int]]:
    """(import lines, attribute-read lines) of the process settings singleton."""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    imports: list[int] = []
    reads: list[int] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module == "mcp_gateway.config":
            if any(alias.name == "settings" for alias in node.names):
                imports.append(node.lineno)
        elif isinstance(node, ast.Import):
            if any(alias.name == "mcp_gateway.config.settings" for alias in node.names):
                imports.append(node.lineno)
        elif (
            isinstance(node, ast.Attribute)
            and isinstance(node.value, ast.Name)
            and node.value.id == "settings"
        ):
            reads.append(node.lineno)
    return imports, reads


def test_auth_security_modules_do_not_reach_the_config_singleton_directly() -> None:
    """The same modules never resolve ``ConfigStore.instance()`` themselves."""
    offenders = {
        module: _direct_instance_calls(SRC / module) for module in NO_SETTINGS_AUTH_SECURITY
    }
    assert offenders == {module: [] for module in NO_SETTINGS_AUTH_SECURITY}


def test_auth_security_modules_do_not_read_the_process_settings_singleton() -> None:
    """The migrated auth/security modules have a zero settings budget.

    They consume an explicitly injected ``AuthRuntime`` (request snapshot or
    middleware constructor argument); a new import or read re-introduces the
    global-state coupling this slice removed.
    """
    offenders = {
        module: _settings_singleton_sites(SRC / module)
        for module in NO_SETTINGS_AUTH_SECURITY
        if any(_settings_singleton_sites(SRC / module))
    }
    assert offenders == {}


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
