"""OpenTelemetry must instrument FastAPI before app construction and share /metrics."""

from __future__ import annotations

from uuid import uuid4

from fastapi.testclient import TestClient
from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor

from mcp_gateway.telemetry import get_meter


def test_otel_instruments_and_metrics_share_app_registry(client: TestClient) -> None:
    assert FastAPIInstrumentor().is_instrumented_by_opentelemetry

    name = f"gateway_test_otel_{uuid4().hex[:8]}"
    counter = get_meter("test-telemetry").create_counter(name)
    counter.add(1)

    body = client.get("/metrics").text
    assert f"{name}_total" in body
