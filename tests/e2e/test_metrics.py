"""E2E: Prometheus metrics endpoint and instrumentation wiring."""

from __future__ import annotations

from fastapi.testclient import TestClient

from tests.e2e.conftest import bootstrap_and_login, create_workspace


def _scrape(client: TestClient) -> str:
    resp = client.get("/metrics")
    assert resp.status_code == 200, resp.text
    assert resp.headers["content-type"].startswith("text/plain")
    assert "# HELP" in resp.text
    return resp.text


def test_metrics_endpoint_is_public_and_well_formed(client: TestClient) -> None:
    # No login required: Prometheus scrapers do not authenticate.
    body = _scrape(client)
    assert "gateway_tool_call_total" in body
    assert "gateway_mcp_phase_duration_seconds" in body


def test_http_and_admin_requests_are_counted(client: TestClient) -> None:
    bootstrap_and_login(client)
    create_workspace(client, "metrics-ws")
    body = _scrape(client)
    # The bootstrap/login/workspace requests above must be visible with a
    # route-template label rather than the raw path.
    assert 'endpoint="/api/admin/workspaces"' in body
    assert "gateway_http_requests_total" in body


def test_metrics_not_counted_when_scraping(client: TestClient) -> None:
    _scrape(client)
    body = _scrape(client)
    assert 'endpoint="/metrics"' not in body
