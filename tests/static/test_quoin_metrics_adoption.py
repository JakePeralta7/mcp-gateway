"""ADR 0021 ratchet: HTTP RED instrumentation comes from quoin-metrics.

The package owns the RED pair, the fleet bucket set, the raw-ASGI middleware
(fail-open recording, 500-on-exception, route-template label) and the text
render. The gateway keeps its registry, domain metrics, skip prefixes and
`/metrics` endpoint. This test also records the OTel/Prometheus ownership
boundary: the OpenTelemetry Prometheus exporter and quoin-metrics must never
emit the same series name.
"""

from __future__ import annotations

import ast
import asyncio
import math
import re
from importlib.metadata import version
from pathlib import Path
from types import SimpleNamespace

import pytest
from prometheus_client import CollectorRegistry
from quoin_metrics import FLEET_BUCKETS, HttpMetrics

ROOT = Path(__file__).resolve().parents[2]
SOURCE_ROOT = ROOT / "src" / "mcp_gateway"
PYPROJECT = ROOT / "pyproject.toml"
LOCKFILE = ROOT / "uv.lock"

PIN = "quoin-metrics==0.1.1"
PINNED_VERSION = "0.1.1"

#: The gateway's historical HTTP bucket set; adoption must not move it.
GATEWAY_HTTP_BUCKETS = (0.001, 0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1.0, 2.5, 5.0)


def _source(relative_path: str) -> str:
    return (SOURCE_ROOT / relative_path).read_text(encoding="utf-8")


def _tree(relative_path: str) -> ast.Module:
    return ast.parse(_source(relative_path), filename=relative_path)


def _imported_quoin_symbols(tree: ast.Module) -> set[str]:
    symbols: set[str] = set()
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.ImportFrom)
            and node.module
            and node.module.startswith("quoin_metrics")
        ):
            symbols.update(alias.name for alias in node.names)
    return symbols


def _defined_names(tree: ast.Module) -> set[str]:
    return {
        node.name
        for node in ast.walk(tree)
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
    }


def test_dependency_is_the_exact_reviewed_pin() -> None:
    assert PIN in PYPROJECT.read_text(encoding="utf-8")
    lock = LOCKFILE.read_text(encoding="utf-8")
    assert re.search(r'name = "quoin-metrics"\r?\nversion = "0\.1\.1"', lock)
    assert 'specifier = "==0.1.1"' in lock


def test_installed_distribution_is_the_pinned_version() -> None:
    # quoin_metrics.__version__ is a stale module constant in the 0.1.1
    # release; the installed distribution metadata is authoritative.
    assert version("quoin-metrics") == PINNED_VERSION


def test_metrics_module_uses_the_shared_red_pair_and_render() -> None:
    assert {"HttpMetrics", "render"} <= _imported_quoin_symbols(_tree("metrics.py"))


def test_middleware_module_uses_the_shared_asgi_middleware() -> None:
    assert {"MetricsMiddleware"} <= _imported_quoin_symbols(_tree("middleware/metrics.py"))


def test_middleware_does_not_redefine_the_asgi_seam() -> None:
    defined = _defined_names(_tree("middleware/metrics.py"))
    assert "_endpoint" not in defined
    assert "MetricsMiddleware" in defined  # the registry needs the host name


def test_skip_prefixes_stay_owned_by_the_registry() -> None:
    from mcp_gateway.middleware.registry import METRICS_SKIP_PREFIXES

    source = _source("middleware/metrics.py")
    for prefix in METRICS_SKIP_PREFIXES:
        assert f'"{prefix}"' not in source
        assert f"'{prefix}'" not in source


def test_gateway_pair_reproduces_the_existing_series_contract() -> None:
    from mcp_gateway.metrics import http_metrics

    assert http_metrics.prefix == "gateway"
    assert http_metrics.route_label == "endpoint"
    assert tuple(http_metrics.duration._upper_bounds) == (*GATEWAY_HTTP_BUCKETS, math.inf)
    assert FLEET_BUCKETS == GATEWAY_HTTP_BUCKETS


def test_recorded_sample_labels_and_buckets_are_unchanged() -> None:
    registry = CollectorRegistry()
    pair = HttpMetrics("gateway", registry, route_label="endpoint")
    pair.record("GET", "/api/x", 201, 0.002)
    families = {family.name: family for family in registry.collect()}

    counter = families["gateway_http_requests"]
    assert counter.type == "counter"
    sample = next(s for s in counter.samples if s.name == "gateway_http_requests_total")
    assert set(sample.labels) == {"method", "endpoint", "status"}
    assert sample.labels == {"method": "GET", "endpoint": "/api/x", "status": "201"}

    histogram = families["gateway_http_request_duration_seconds"]
    assert histogram.type == "histogram"
    bucket_labels = [s.labels["le"] for s in histogram.samples if s.name.endswith("_bucket")]
    assert bucket_labels == [*(str(bound) for bound in GATEWAY_HTTP_BUCKETS), "+Inf"]
    sum_sample = next(s for s in histogram.samples if s.name.endswith("_sum"))
    assert set(sum_sample.labels) == {"method", "endpoint"}


def test_method_label_is_bounded() -> None:
    registry = CollectorRegistry()
    pair = HttpMetrics("gateway", registry, route_label="endpoint")
    pair.record("get", "/known", 200, 0.001)
    pair.record("FOO", "/unknown", 200, 0.001)
    methods = {
        sample.labels["method"]
        for family in registry.collect()
        for sample in family.samples
        if sample.name == "gateway_http_requests_total"
    }
    assert methods == {"GET", "OTHER"}


# --- middleware behaviour ---------------------------------------------------


def _scope(path: str = "/api/x", *, route: str | None = "/api/x", method: str = "GET") -> dict:
    scope = {
        "type": "http",
        "method": method,
        "path": path,
        "scheme": "http",
        "client": ("127.0.0.1", 1234),
        "headers": [],
        "server": ("testserver", 80),
    }
    if route is not None:
        scope["route"] = SimpleNamespace(path=route)
    return scope


def _sample_names(registry: CollectorRegistry) -> list[str]:
    return [sample.name for family in registry.collect() for sample in family.samples]


async def _run(app, scope: dict, *, respond: bool = True) -> list[dict]:
    sent: list[dict] = []

    async def receive() -> dict:
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(message: dict) -> None:
        sent.append(message)

    if respond:

        async def inner(inner_scope, inner_receive, inner_send) -> None:
            await inner_send({"type": "http.response.start", "status": 200, "headers": []})
            await inner_send({"type": "http.response.body", "body": b"ok"})

    else:

        async def inner(inner_scope, inner_receive, inner_send) -> None:
            raise RuntimeError("boom")

    await app(inner)(scope, receive, send)
    return sent


@pytest.fixture()
def gateway_middleware(monkeypatch):
    import mcp_gateway.middleware.metrics as middleware_module
    from mcp_gateway.middleware.metrics import MetricsMiddleware

    registry = CollectorRegistry()
    pair = HttpMetrics("gateway", registry, route_label="endpoint")
    monkeypatch.setattr(middleware_module, "http_metrics", pair)
    return MetricsMiddleware, registry, pair


@pytest.mark.asyncio
async def test_route_template_is_the_label_and_raw_path_never_is(gateway_middleware) -> None:
    Middleware, registry, _pair = gateway_middleware
    await _run(Middleware, _scope("/api/admin/mcps/42", route="/api/admin/mcps/{id}"))
    assert (
        registry.get_sample_value(
            "gateway_http_requests_total",
            {"method": "GET", "endpoint": "/api/admin/mcps/{id}", "status": "200"},
        )
        == 1
    )
    await _run(Middleware, _scope("/api/admin/mcps/42", route=None))
    assert (
        registry.get_sample_value(
            "gateway_http_requests_total",
            {"method": "GET", "endpoint": "unmatched", "status": "200"},
        )
        == 1
    )
    assert (
        registry.get_sample_value(
            "gateway_http_requests_total",
            {"method": "GET", "endpoint": "/api/admin/mcps/42", "status": "200"},
        )
        is None
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("path", ["/metrics", "/assets/app.js", "/favicon.ico", "/static/x.css"])
async def test_skip_prefixes_are_not_recorded(gateway_middleware, path: str) -> None:
    Middleware, registry, _pair = gateway_middleware
    sent = await _run(Middleware, _scope(path, route=None))
    assert sent  # the request still served
    assert _sample_names(registry) == []


@pytest.mark.asyncio
async def test_exception_before_response_records_500_and_reraises(gateway_middleware) -> None:
    Middleware, registry, _pair = gateway_middleware
    with pytest.raises(RuntimeError, match="boom"):
        await _run(Middleware, _scope(route=None), respond=False)
    assert (
        registry.get_sample_value(
            "gateway_http_requests_total",
            {"method": "GET", "endpoint": "unmatched", "status": "500"},
        )
        == 1
    )


@pytest.mark.asyncio
async def test_recording_is_fail_open(monkeypatch) -> None:
    import mcp_gateway.middleware.metrics as middleware_module
    from mcp_gateway.middleware.metrics import MetricsMiddleware

    class _Boom:
        def record(self, *args, **kwargs) -> None:
            raise RuntimeError("metrics down")

    monkeypatch.setattr(middleware_module, "http_metrics", _Boom())
    sent = await _run(MetricsMiddleware, _scope())
    assert sent[0]["type"] == "http.response.start"


@pytest.mark.asyncio
async def test_latency_stops_at_response_start(monkeypatch) -> None:
    import mcp_gateway.middleware.metrics as middleware_module
    from mcp_gateway.middleware.metrics import MetricsMiddleware

    class _Capture:
        def __init__(self) -> None:
            self.durations: list[float] = []

        def record(self, _method, _route, _status, duration) -> None:
            self.durations.append(duration)

    capture = _Capture()
    monkeypatch.setattr(middleware_module, "http_metrics", capture)

    async def slow_body(scope, receive, send) -> None:
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await asyncio.sleep(0.05)
        await send({"type": "http.response.body", "body": b"streamed"})

    async def receive() -> dict:
        return {"type": "http.request", "body": b"", "more_body": False}

    sent: list[dict] = []

    async def send(message: dict) -> None:
        sent.append(message)

    await MetricsMiddleware(slow_body)(_scope(), receive, send)
    assert len(capture.durations) == 1
    assert capture.durations[0] < 0.05
    assert len(sent) == 2


@pytest.mark.asyncio
async def test_non_http_scopes_pass_through(gateway_middleware) -> None:
    Middleware, registry, _pair = gateway_middleware
    seen: list[str] = []

    async def app(scope, receive, send) -> None:
        seen.append(scope["type"])

    async def receive() -> dict:
        return {"type": "lifespan.startup"}

    async def send(message: dict) -> None:
        return None

    await Middleware(app)({"type": "lifespan"}, receive, send)
    assert seen == ["lifespan"]
    assert _sample_names(registry) == []


# --- OTel / Prometheus ownership inventory ---------------------------------


def test_otel_exporter_and_quoin_metrics_own_disjoint_series() -> None:
    from opentelemetry.exporter.prometheus import PrometheusMetricReader
    from opentelemetry.sdk.metrics import MeterProvider

    registry = CollectorRegistry()
    reader = PrometheusMetricReader(registry=registry)
    provider = MeterProvider(metric_readers=[reader])
    try:
        meter = provider.get_meter("overlap-test")
        meter.create_counter("gateway_test_otel_counter").add(1)
        otel_families = {family.name for family in registry.collect()}
        pair = HttpMetrics("gateway", registry, route_label="endpoint")
        pair.record("GET", "/x", 200, 0.001)
        combined = {family.name for family in registry.collect()}
    finally:
        provider.shutdown()

    quoin_owned = {"gateway_http_requests", "gateway_http_request_duration_seconds"}
    # The OTel Prometheus exporter owns its instrument-derived series and
    # target_info ("target"); quoin-metrics owns only the gateway RED pair.
    assert "target" in otel_families
    assert "gateway_test_otel_counter" in otel_families
    assert not otel_families & quoin_owned
    assert combined == otel_families | quoin_owned


def test_app_registry_has_one_owner_per_series_name() -> None:
    from mcp_gateway.metrics import registry

    names = [family.name for family in registry.collect()]
    assert len(names) == len(set(names))
    assert "gateway_http_requests" in names
    assert "gateway_http_request_duration_seconds" in names
