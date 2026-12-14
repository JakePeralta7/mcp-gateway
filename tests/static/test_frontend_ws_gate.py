"""D6 fix round 1 (Important 2): the Vite WS dev proxy is only
registered when `_use_vite()` holds, mirroring `serve_web`.

Behavioral check via module reload under each `frontend_mode` so the
registration-time gate is exercised, not just grepped.
"""

from __future__ import annotations

import importlib

from starlette.routing import WebSocketRoute

from mcp_gateway import frontend
from mcp_gateway.config import settings


def _ws_route_paths() -> list[str]:
    return [route.path for route in frontend.router.routes if isinstance(route, WebSocketRoute)]


def _http_catchall_present() -> bool:
    return any(
        route.path == "/{path:path}" and not isinstance(route, WebSocketRoute)
        for route in frontend.router.routes
    )


def test_ws_proxy_registered_only_in_vite_mode() -> None:
    original = settings.frontend_mode
    try:
        settings.frontend_mode = "vite"
        importlib.reload(frontend)
        assert _ws_route_paths() == ["/{path:path}"]
        assert _http_catchall_present()

        settings.frontend_mode = "dist"
        importlib.reload(frontend)
        assert _ws_route_paths() == []
        assert _http_catchall_present()
    finally:
        settings.frontend_mode = original
        importlib.reload(frontend)
