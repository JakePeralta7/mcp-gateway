"""Service-free architecture and audit registry checks."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

from scripts.architecture.api import check_api
from scripts.architecture.audit import SOURCE_ROOT, check_audit, main_py_path
from scripts.architecture.auth import check_auth
from scripts.architecture.boundaries import check_boundaries
from scripts.architecture.catalogs import check_catalogs
from scripts.architecture.composition import check_composition
from scripts.architecture.config import check_config
from scripts.architecture.middleware import check_middleware
from scripts.architecture.persistence import check_persistence
from scripts.architecture.resources import check_resources

_VIOLATING_MAIN = """\
from starlette.routing import Mount


def create_app(app):
    app.router.routes.insert(0, Mount("/mcp", app=object()))
    app.include_router(object())
    app.add_middleware(object)
    app.add_route("/metrics", object())
    include_features(app)
"""

_COMPLIANT_MAIN = """\
def create_app(app):
    apply_middlewares(app)
    app.mount("/mcp", app=object())
    register_http_routes(app, object())
    include_features(app)
"""

_COMPLIANT_HTTP_ROUTES = """\
def register_http_routes(app, context):
    oauth_routes_enabled({})
    as_facade_enabled({})
"""

_COMPLIANT_APP_FACTORY = """\
def build(app):
    apply_agent_auth(app)
    for spec in CATALOG_DOMAINS.values():
        pass
    resource_reloaders = {"config": object()}
    names = REVISIONED_RESOURCES
"""


def _main_tree(
    tmp_path: Path,
    main_source: str = _VIOLATING_MAIN,
    *,
    http_routes_source: str = _COMPLIANT_HTTP_ROUTES,
    app_factory_source: str = _COMPLIANT_APP_FACTORY,
) -> Path:
    """Build a minimal source tree whose ``main.py`` exercises the main.py gates.

    The companion files are the ones composition/middleware/auth/resources
    read; everything else is reported, not raised, on a temp tree.
    """
    (tmp_path / "middleware").mkdir(parents=True, exist_ok=True)
    (tmp_path / "middleware" / "metrics.py").write_text("", encoding="utf-8")
    (tmp_path / "proxy").mkdir(parents=True, exist_ok=True)
    (tmp_path / "proxy" / "auth_strategies.py").write_text("", encoding="utf-8")
    runtime_dir = tmp_path / "mcps" / "runtime"
    runtime_dir.mkdir(parents=True, exist_ok=True)
    (runtime_dir / "factory.py").write_text("", encoding="utf-8")
    (tmp_path / "main.py").write_text(main_source, encoding="utf-8")
    (tmp_path / "http_routes.py").write_text(http_routes_source, encoding="utf-8")
    (tmp_path / "app_factory.py").write_text(app_factory_source, encoding="utf-8")
    return tmp_path


def test_main_py_path_honors_source_and_repo_roots(tmp_path: Path) -> None:
    repo_main = tmp_path / "app" / "main.py"
    repo_main.parent.mkdir(parents=True)
    repo_main.write_text("", encoding="utf-8")
    assert main_py_path(tmp_path / "app") == repo_main
    assert main_py_path(tmp_path) == repo_main

    source_root = tmp_path / "direct"
    source_root.mkdir()
    direct_main = source_root / "main.py"
    direct_main.write_text("", encoding="utf-8")
    assert main_py_path(source_root) == direct_main


def test_composition_check_rejects_direct_include_router_in_main(tmp_path: Path) -> None:
    violations = check_composition(_main_tree(tmp_path))
    assert any("main.py still includes routers directly" in v for v in violations)
    assert any("mutates the route list directly" in v for v in violations)


def test_middleware_check_rejects_direct_add_middleware_in_main(tmp_path: Path) -> None:
    violations = check_middleware(_main_tree(tmp_path))
    assert any("main.py still adds middleware directly" in v for v in violations)
    assert any("does not apply middleware from the registry" in v for v in violations)


def test_auth_check_rejects_http_routes_without_registry_helpers(tmp_path: Path) -> None:
    bare = "def register_http_routes(app, ctx):\n    pass\n"
    root = _main_tree(tmp_path, http_routes_source=bare)
    violations = check_auth(root)
    assert any("http_routes.py does not use oauth_routes_enabled()" in v for v in violations)
    assert any("http_routes.py does not use as_facade_enabled()" in v for v in violations)


def test_main_checks_accept_compliant_main(tmp_path: Path) -> None:
    root = _main_tree(tmp_path, _COMPLIANT_MAIN)
    composition_violations = check_composition(root)
    assert not any("includes routers directly" in v for v in composition_violations)
    assert not any("registers routes directly" in v for v in composition_violations)
    assert not any("mounts routes directly" in v for v in composition_violations)
    assert not any("route list directly" in v for v in composition_violations)
    assert not any("no longer mounts" in v for v in composition_violations)
    assert not any("allow-list entry" in v for v in composition_violations)
    assert not any("register_http_routes" in v for v in composition_violations)
    middleware_violations = check_middleware(root)
    assert not any("adds middleware directly" in v for v in middleware_violations)
    assert not any("does not apply middleware" in v for v in middleware_violations)
    assert not any("apply_agent_auth" in v for v in middleware_violations)
    auth_violations = check_auth(root)
    assert not any("does not use oauth_routes_enabled" in v for v in auth_violations)
    assert not any("does not use as_facade_enabled" in v for v in auth_violations)
    resource_violations = check_resources(root)
    assert not any("resource_reloaders" in v for v in resource_violations)


def test_composition_check_rejects_add_route_in_main(tmp_path: Path) -> None:
    main = _COMPLIANT_MAIN.replace(
        "register_http_routes(app, object())", 'app.add_route("/metrics", object())'
    )
    violations = check_composition(_main_tree(tmp_path, main))
    assert any("registers routes directly via add_route" in v for v in violations)


def test_composition_check_rejects_non_allowlisted_mount(tmp_path: Path) -> None:
    main = _COMPLIANT_MAIN.replace('app.mount("/mcp"', 'app.mount("/other"')
    violations = check_composition(_main_tree(tmp_path, main))
    assert any("mounts routes directly" in v for v in violations)
    assert any("allow-list entry" in v for v in violations)


def test_composition_check_rejects_duplicate_allowlisted_mount(tmp_path: Path) -> None:
    main = _COMPLIANT_MAIN.replace(
        'app.mount("/mcp", app=object())',
        'app.mount("/mcp", app=object())\n    app.mount("/mcp", app=object())',
    )
    violations = check_composition(_main_tree(tmp_path, main))
    assert any("matched 2 call sites; exactly one permitted" in v for v in violations)


def test_composition_check_rejects_routes_append_in_main(tmp_path: Path) -> None:
    main = _COMPLIANT_MAIN.replace(
        "include_features(app)", "app.router.routes.append(object())\n    include_features(app)"
    )
    violations = check_composition(_main_tree(tmp_path, main))
    assert any("mutates the route list directly" in v for v in violations)


def test_composition_check_rejects_mount_after_features(tmp_path: Path) -> None:
    main = (
        "def create_app(app):\n"
        "    apply_middlewares(app)\n"
        "    register_http_routes(app, object())\n"
        "    include_features(app)\n"
        '    app.mount("/mcp", app=object())\n'
    )
    violations = check_composition(_main_tree(tmp_path, main))
    assert any("before included features" in v for v in violations)


def test_middleware_check_rejects_add_middleware_on_any_receiver(tmp_path: Path) -> None:
    main = _COMPLIANT_MAIN.replace(
        "register_http_routes(app, object())", "mcp_app.add_middleware(object)"
    )
    violations = check_middleware(_main_tree(tmp_path, main))
    assert any("adds middleware directly" in v for v in violations)


def test_missing_main_py_is_loud_in_every_main_checker(tmp_path: Path) -> None:
    for checker in (check_composition, check_middleware, check_auth, check_resources):
        violations = checker(tmp_path)
        assert any("main.py is missing" in v for v in violations), checker.__name__


def test_resource_reloaders_cover_every_revisioned_resource() -> None:
    from app.app_factory import build_resource_reloaders
    from app.db.revisioned import REVISIONED_RESOURCES

    reloaders = build_resource_reloaders(config_store=object(), manager=None)
    assert set(reloaders) == set(REVISIONED_RESOURCES)


def test_api_check_rejects_stale_snapshot(monkeypatch) -> None:
    import scripts.export_openapi as exporter

    original = exporter.build_schema

    def with_synthetic_route() -> dict:
        schema = original()
        paths = schema.setdefault("paths", {})
        paths["/api/synthetic"] = {
            "get": {
                "operationId": "synthetic_get",
                "responses": {"200": {"description": "ok"}},
            }
        }
        return schema

    monkeypatch.setattr(exporter, "build_schema", with_synthetic_route)
    violations = check_api()
    assert any("stale" in message for message in violations)


def test_config_check_rejects_unregistered_key(monkeypatch) -> None:
    from app.config_registry import CONFIG_SPECS

    spec = CONFIG_SPECS["app_name"]
    monkeypatch.setitem(CONFIG_SPECS, "synthetic_key", replace(spec, key="synthetic_key"))
    violations = check_config(SOURCE_ROOT)
    assert any("synthetic_key" in message for message in violations)


def test_config_check_rejects_unknown_visibility_key(monkeypatch) -> None:
    from app.config_registry import CONFIG_SPECS

    spec = CONFIG_SPECS["app_name"]
    monkeypatch.setitem(
        CONFIG_SPECS,
        "app_name",
        replace(spec, visible_when={"key": "not_a_config_key", "equals": "x"}),
    )
    violations = check_config(SOURCE_ROOT)
    assert any("visible_when for unknown key" in message for message in violations)


def test_auth_check_rejects_unregistered_auth_type(monkeypatch) -> None:
    from app.auth import registry as auth_registry

    monkeypatch.delitem(auth_registry.AUTH_STRATEGIES, "oidc")
    violations = check_auth(SOURCE_ROOT)
    assert any("AUTH_STRATEGIES and AuthType disagree" in message for message in violations)


def test_catalog_check_rejects_unknown_revision(monkeypatch) -> None:
    from app.catalog_registry import CATALOG_DOMAINS

    spec = CATALOG_DOMAINS["mcp_catalog"]
    monkeypatch.setitem(CATALOG_DOMAINS, "mcp_catalog", replace(spec, revision="not_a_revision"))
    violations = check_catalogs(SOURCE_ROOT)
    assert any("unknown revision" in message for message in violations)


def test_composition_check_rejects_missing_frontend(monkeypatch) -> None:
    import app.composition as composition

    features = tuple(feature for feature in composition.BASE_FEATURES if feature.name != "frontend")
    monkeypatch.setattr(composition, "BASE_FEATURES", features)
    violations = check_composition(SOURCE_ROOT)
    assert any("frontend_last sentinel" in message for message in violations)


def test_resource_check_rejects_channel_drift(monkeypatch) -> None:
    from app.db.revisioned import REVISIONED_RESOURCES

    spec = REVISIONED_RESOURCES["config"]
    monkeypatch.setitem(REVISIONED_RESOURCES, "config", replace(spec, channel="mcp_gateway_wrong"))
    violations = check_resources(SOURCE_ROOT)
    assert any("db/channels.py and REVISIONED_RESOURCES disagree" in v for v in violations)


def test_resource_check_rejects_hardcoded_revision_sql(tmp_path: Path) -> None:
    source = tmp_path / "store.py"
    source.write_text(
        'SQL = "SELECT revision FROM config_state WHERE id = 1"\n',
        encoding="utf-8",
    )
    violations = check_resources(tmp_path)
    assert any("hardcodes revision SQL" in message for message in violations)


def _db_source(tmp_path: Path, source: str) -> Path:
    (tmp_path / "db").mkdir()
    (tmp_path / "db" / "retention.py").write_text(source, encoding="utf-8")
    return tmp_path


def test_persistence_check_rejects_db_importing_mcps(tmp_path: Path) -> None:
    root = _db_source(tmp_path, "from app.mcps.catalog_revisions import STATE_STAGED\n")
    violations = check_persistence(root)
    assert len(violations) == 1
    assert "db -> mcps is forbidden" in violations[0]


def test_persistence_check_rejects_relative_mcps_import(tmp_path: Path) -> None:
    root = _db_source(tmp_path, "from ..mcps.catalog_revisions import STATE_STAGED\n")
    violations = check_persistence(root)
    assert len(violations) == 1
    assert "db -> mcps is forbidden" in violations[0]


def test_persistence_check_accepts_db_only_imports(tmp_path: Path) -> None:
    root = _db_source(
        tmp_path,
        "from app.db.models import ToolApproval\nfrom .enums import ApprovalStatus\n",
    )
    assert check_persistence(root) == []


def test_persistence_check_passes_on_repo_source() -> None:
    assert check_persistence(SOURCE_ROOT) == []


def _boundary_source(tmp_path: Path, relative: str, source: str) -> Path:
    path = tmp_path / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(source, encoding="utf-8")
    return tmp_path


def test_boundaries_check_rejects_auth_importing_mcps_trust(tmp_path: Path) -> None:
    root = _boundary_source(
        tmp_path,
        "auth/login.py",
        "from app.mcps.ca_bundle import oidc_ssl_verify\n",
    )
    violations = check_boundaries(root)
    assert len(violations) == 1
    assert "app.auth.login imports app.mcps.ca_bundle" in violations[0]


def test_boundaries_check_rejects_auth_importing_api(tmp_path: Path) -> None:
    root = _boundary_source(
        tmp_path,
        "auth/dependencies.py",
        "from app.api.deps import get_auth_runtime\n",
    )
    violations = check_boundaries(root)
    assert len(violations) == 1
    assert "app.auth.dependencies imports app.api" in violations[0]


def test_boundaries_check_rejects_api_importing_proxy_rbac(tmp_path: Path) -> None:
    root = _boundary_source(
        tmp_path,
        "api/policies.py",
        "from app.proxy.rbac import notify_grant_cache_invalidated\n",
    )
    violations = check_boundaries(root)
    assert len(violations) == 1
    assert "app.api.policies imports app.proxy" in violations[0]


def test_boundaries_check_rejects_api_importing_proxy_approval_notifier(tmp_path: Path) -> None:
    root = _boundary_source(
        tmp_path,
        "api/approvals.py",
        "from app.proxy.approval_notifier import notifier\n",
    )
    violations = check_boundaries(root)
    assert len(violations) == 1
    assert "app.api.approvals imports app.proxy" in violations[0]


def test_boundaries_check_rejects_proxy_importing_api(tmp_path: Path) -> None:
    root = _boundary_source(
        tmp_path,
        "proxy/rbac.py",
        "from app.api.deps import get_runtime_snapshot\n",
    )
    violations = check_boundaries(root)
    assert len(violations) == 1
    assert "app.proxy.rbac imports app.api" in violations[0]


def test_boundaries_check_passes_on_repo_source() -> None:
    assert check_boundaries(SOURCE_ROOT) == []


def test_audit_check_rejects_unregistered_operations(tmp_path: Path) -> None:
    source = tmp_path / "app.py"
    source.write_text(
        "from app.audit.record import record_audit\n\n"
        "async def go():\n"
        "    await record_audit(operation='synthetic_unregistered')\n",
        encoding="utf-8",
    )
    violations = check_audit(tmp_path)
    assert any("synthetic_unregistered" in message for message in violations)


def test_audit_check_rejects_unsupported_summary_kind(monkeypatch) -> None:
    from app.audit.schema import DATASETS, EventSpec, SummarySpec

    monkeypatch.setitem(
        DATASETS,
        "synthetic_unsupported",
        EventSpec(
            "x",
            "x",
            "x",
            "x",
            summary=SummarySpec(kind="bogus"),  # type: ignore[arg-type]
        ),
    )
    violations = check_audit(SOURCE_ROOT)
    assert any("unsupported summary kind" in message for message in violations)


def test_audit_summaries_render_correctly() -> None:
    from app.audit.schema import parse_details, summarize_audit_row

    cases = [
        (
            {
                "operation": "tool_call",
                "actor_type": "admin",
                "actor_name": "alice",
                "mcp_name": "filesystem",
                "tool": "read_file",
                "duration_ms": 12,
                "details": '{"cached": true}',
            },
            "alice called filesystem / read_file (12 ms) (cached)",
        ),
        (
            {
                "operation": "tool_call_denied",
                "actor_type": "agent",
                "tool": "exec",
                "reason": "rbac",
                "details": "{}",
            },
            "agent was denied exec — rbac",
        ),
        (
            {
                "operation": "admin_login_failed",
                "actor_type": "admin",
                "object_name": "root",
                "details": "{}",
            },
            "admin: failed login for 'root'",
        ),
        (
            {
                "operation": "group_member_added",
                "actor_type": "admin",
                "object_name": "eng",
                "details": "{}",
            },
            "admin: group eng — member added",
        ),
        (
            {
                "operation": "mcp_image_pulled",
                "actor_type": "admin",
                "mcp_name": "git",
                "details": "{}",
            },
            "admin: MCP git — image pulled",
        ),
        (
            {
                "operation": "skill_catalog_index_served",
                "actor_type": "skill_catalog",
                "details": '{"name": "docs", "skill_count": 3}',
            },
            "skill_catalog served skill catalog docs index (3 skills)",
        ),
        (
            {"operation": "config_updated", "actor_type": "admin", "details": "{}"},
            "admin: config updated",
        ),
        (
            {
                "operation": "tool_approval_approved",
                "actor_type": "approver",
                "details": "{}",
            },
            "approver: tool approval approved",
        ),
        (
            {
                "operation": "cache_flushed",
                "actor_type": "admin",
                "details": '{"cache_entries": 4}',
            },
            "admin flushed the tool cache (4 entries)",
        ),
        (
            {
                "operation": "setting_updated",
                "actor_type": "admin",
                "details": '{"setting_key": "otel_exporter_otlp_endpoint"}',
            },
            "admin: updated setting otel_exporter_otlp_endpoint",
        ),
        (
            {"operation": "brand_new_operation", "actor_type": "admin", "details": "{}"},
            "admin: brand new operation",
        ),
    ]
    for row, expected in cases:
        assert summarize_audit_row(row) == expected, row["operation"]

    assert parse_details("not json") == {}
    assert parse_details(None) == {}
    assert parse_details('{"a": 1}') == {"a": 1}
