"""OpenTelemetry instrumentation for mcp-gateway.

Provides auto-instrumentation for FastAPI, SQLAlchemy, httpx, asyncio, and logging.
Exports traces via OTLP (gRPC/HTTP) and metrics via Prometheus.
"""

from __future__ import annotations

import logging
from contextlib import asynccontextmanager
from typing import TYPE_CHECKING

from opentelemetry import trace
from opentelemetry.exporter.otlp.proto.grpc.trace_exporter import OTLPSpanExporter
from opentelemetry.exporter.otlp.proto.http.trace_exporter import (
    OTLPSpanExporter as OTLPSpanExporterHTTP,
)
from opentelemetry.exporter.prometheus import PrometheusMetricReader
from opentelemetry.instrumentation.asyncio import AsyncioInstrumentor
from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor
from opentelemetry.instrumentation.httpx import HTTPXClientInstrumentor
from opentelemetry.instrumentation.logging import LoggingInstrumentor
from opentelemetry.instrumentation.sqlalchemy import SQLAlchemyInstrumentor
from opentelemetry.metrics import set_meter_provider
from opentelemetry.sdk.metrics import MeterProvider
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor
from opentelemetry.trace import SpanKind
from prometheus_client.core import CollectorRegistry

from mcp_gateway.config import settings
from mcp_gateway.metrics import registry as app_registry

if TYPE_CHECKING:
    pass

logger = logging.getLogger(__name__)

# Module-level state
_tracer_provider: TracerProvider | None = None
_meter_provider: MeterProvider | None = None
_initialized = False


def _get_resource() -> Resource:
    """Create the OpenTelemetry resource with service metadata."""
    return Resource.create(
        {
            "service.name": settings.app_name,
            "service.version": "0.1.0",
            "deployment.environment": settings.environment,
        }
    )


def _create_span_exporter():
    """Create the appropriate span exporter based on configuration.

    Returns ``None`` when no OTLP endpoint is configured: tracing stays
    instrumented (spans are created and metrics collected) but nothing is
    exported. Console export is intentionally avoided — it serialises every
    span to stdout, which under HTTPX/SQLAlchemy/asyncio auto-instrumentation
    is enough to saturate a CPU core in a busy gateway.
    """
    otlp_endpoint = settings.otel_exporter_otlp_endpoint
    otlp_protocol = settings.otel_exporter_otlp_protocol.lower()

    if not otlp_endpoint:
        logger.info("No OTLP endpoint configured, trace export disabled")
        return None

    if otlp_protocol == "http":
        logger.info("Using OTLP HTTP exporter to %s", otlp_endpoint)
        return OTLPSpanExporterHTTP(endpoint=otlp_endpoint)
    logger.info("Using OTLP gRPC exporter to %s", otlp_endpoint)
    return OTLPSpanExporter(endpoint=otlp_endpoint)


def init_telemetry(
    *, registry: CollectorRegistry | None = None
) -> tuple[TracerProvider, MeterProvider]:
    """Initialize OpenTelemetry tracing and metrics.

    Must run before ``FastAPI(...)`` is constructed so auto-instrumentation can
    hook the framework. The Prometheus reader uses the app's registry so OTel
    instruments appear on the same ``/metrics`` endpoint as gateway metrics.

    Returns:
        Tuple of (TracerProvider, MeterProvider)
    """
    global _tracer_provider, _meter_provider, _initialized

    if _initialized:
        if _tracer_provider is None or _meter_provider is None:
            raise RuntimeError("telemetry providers are not initialized")
        return _tracer_provider, _meter_provider

    resource = _get_resource()

    # Initialize TracerProvider
    _tracer_provider = TracerProvider(resource=resource)
    trace.set_tracer_provider(_tracer_provider)

    # Add span processor only when an exporter is configured. With no exporter
    # there is no BatchSpanProcessor worker thread and spans are simply dropped.
    exporter = _create_span_exporter()
    if exporter is not None:
        _tracer_provider.add_span_processor(BatchSpanProcessor(exporter))

    # Initialize MeterProvider with Prometheus reader
    prometheus_reader = PrometheusMetricReader(registry=registry or app_registry)
    _meter_provider = MeterProvider(resource=resource, metric_readers=[prometheus_reader])
    set_meter_provider(_meter_provider)

    # Auto-instrument libraries
    _instrument_libraries()

    _initialized = True
    logger.info("OpenTelemetry initialized successfully")
    return _tracer_provider, _meter_provider


def _instrument_libraries() -> None:
    """Enable auto-instrumentation for supported libraries.

    Each instrumentor is isolated: a missing/incompatible instrumentation
    package must never stop the gateway from booting, so failures are logged
    and skipped (tracing is best-effort, the request path is not).
    """
    for name, instrument in (
        ("FastAPI", lambda: FastAPIInstrumentor().instrument()),
        ("SQLAlchemy", _instrument_sqlalchemy),
        ("HTTPX", lambda: HTTPXClientInstrumentor().instrument()),
        ("asyncio", lambda: AsyncioInstrumentor().instrument()),
        (
            "logging",
            lambda: LoggingInstrumentor().instrument(set_logging_format=True),
        ),
    ):
        try:
            instrument()
            logger.debug("Instrumented %s", name)
        except Exception:  # noqa: BLE001 - observability is fail-open
            logger.warning("Could not instrument %s", name, exc_info=True)


def _instrument_sqlalchemy() -> None:
    """Instrument SQLAlchemy, including the 2.1+ line this project uses.

    Older OTel instrumentation releases cap their dependency at ``<2.1`` and
    silently no-op on newer SQLAlchemy. ``skip_dep_check=True`` keeps the event
    hooks active on those versions too (verified upstream to produce the same
    spans), while the generic try/except in :func:`_instrument_libraries` keeps
    this fail-open if a future combination genuinely breaks.
    """
    SQLAlchemyInstrumentor().instrument(enable_commenter=True, skip_dep_check=True)


def get_tracer(name: str | None = None) -> trace.Tracer:
    """Get a tracer for the given name."""
    return trace.get_tracer(name or "mcp-gateway")


def get_meter(name: str | None = None):
    """Get a meter for the given name."""
    from opentelemetry.metrics import get_meter_provider

    return get_meter_provider().get_meter(name or "mcp-gateway")


@asynccontextmanager
async def traced_span(
    name: str,
    kind: SpanKind = SpanKind.INTERNAL,
    attributes: dict | None = None,
):
    """Context manager for creating a traced span with attributes.

    Usage:
        async with traced_span("mcp.connection", attributes={"workspace": "ws-1"}) as span:
            # do work
            span.set_attribute("mcp.status", "connected")
    """
    tracer = get_tracer()
    with tracer.start_as_current_span(name, kind=kind) as span:
        if attributes:
            for key, value in attributes.items():
                span.set_attribute(key, value)
        try:
            yield span
        except Exception as e:
            span.record_exception(e)
            span.set_attribute("error", True)
            span.set_attribute("error.message", str(e))
            raise


def record_mcp_phase_span(
    workspace: str,
    mcp: str,
    phase: str,
    status: str,
    duration_ms: float,
    attributes: dict | None = None,
) -> None:
    """Record an MCP connection phase as a span event with timing.

    This creates a span for the phase with timing information,
    suitable for distributed tracing visualization.
    """
    tracer = get_tracer()
    with tracer.start_as_current_span(
        f"mcp.phase.{phase}",
        kind=SpanKind.CLIENT,
        attributes={
            "workspace": workspace,
            "mcp": mcp,
            "phase": phase,
            "status": status,
            "duration_ms": duration_ms,
            **(attributes or {}),
        },
    ):
        # Phase is recorded as a span with duration, not just an event
        # This allows querying by phase in trace UIs
        pass


def record_tool_call_span(
    workspace: str,
    mcp: str,
    tool: str,
    status: str,
    duration_ms: float,
    attributes: dict | None = None,
) -> None:
    """Record a tool call as a span."""
    tracer = get_tracer()
    with tracer.start_as_current_span(
        f"tool.call.{tool}",
        kind=SpanKind.CLIENT,
        attributes={
            "workspace": workspace,
            "mcp": mcp,
            "tool": tool,
            "status": status,
            "duration_ms": duration_ms,
            **(attributes or {}),
        },
    ) as span:
        if status == "error":
            span.set_attribute("error", True)


def shutdown_telemetry() -> None:
    """Shutdown OpenTelemetry providers gracefully."""
    global _tracer_provider, _meter_provider, _initialized

    if _tracer_provider:
        _tracer_provider.shutdown()
        _tracer_provider = None

    if _meter_provider:
        _meter_provider.shutdown()
        _meter_provider = None

    _initialized = False
    logger.info("OpenTelemetry shutdown complete")
