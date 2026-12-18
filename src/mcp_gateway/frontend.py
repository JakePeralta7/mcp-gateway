"""Frontend serving: built static files (prod) or reverse-proxy to Vite (dev).

The backend is the single entry point. `/api/*`, `/mcp`, `/healthz`, and
`/readyz` are handled by their own routers; unknown API-space and
probe-shaped paths reaching this catch-all get a JSON 404 (never the SPA
shell, which a prober would read as false-healthy); every other path is
served here, SPA deep links included.
"""

from __future__ import annotations

import asyncio
from pathlib import Path

import httpx
import websockets
from fastapi import APIRouter, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import HTMLResponse, Response

from mcp_gateway.config import settings
from mcp_gateway.error_handlers import error_response
from mcp_gateway.middleware.trace_id import get_request_id

router = APIRouter(tags=["web"])

# Paths that must never be answered with the SPA shell: unknown paths in
# the API space and probe-shaped paths are machine endpoints, so a 200
# HTML deep-link fallback would read as false-healthy to a prober. The
# canonical probe routes (/healthz, /readyz) are registered by the health
# router ahead of this catch-all, so anything probe-shaped that reaches
# serve_web is unregistered by definition.
_PROBE_SEGMENTS = frozenset({"health", "healthz", "ready", "readyz", "livez", "healthcheck"})


def _is_machine_path(path: str) -> bool:
    """True for unknown API-space or probe-shaped paths (JSON 404, never SPA)."""
    if path == "api" or path.startswith("api/"):
        return True
    return path.split("/", 1)[0] in _PROBE_SEGMENTS


_MISSING_FRONTEND = """<!doctype html><html><body style="font-family:system-ui;margin:3rem">
<h1>Frontend not built</h1>
<p>Run <code>pnpm dev</code> (Vite dev server on :5173) or build once with
<code>pnpm build</code> so the backend can serve <code>web/dist</code>.</p>
</body></html>"""


def _dist_dir() -> Path | None:
    if settings.web_dist.is_dir():
        return settings.web_dist
    return None


def _use_vite() -> bool:
    if settings.frontend_mode == "vite":
        return True
    if settings.frontend_mode == "dist":
        return False
    return _dist_dir() is None


async def _proxy_http(request: Request, path: str) -> Response:
    base = settings.vite_dev_url.rstrip("/")
    url = f"{base}/{path}" if path else f"{base}/"
    if request.url.query:
        url = f"{url}?{request.url.query}"
    headers = {
        k: v for k, v in request.headers.items() if k.lower() not in {"host", "content-length"}
    }
    body = await request.body()
    async with httpx.AsyncClient(timeout=None) as client:
        resp = await client.request(request.method, url, headers=headers, content=body or None)
    response_headers = {
        k: v
        for k, v in resp.headers.items()
        if k.lower() not in {"content-length", "content-encoding", "transfer-encoding"}
    }
    return Response(content=resp.content, status_code=resp.status_code, headers=response_headers)


async def _serve_static(request: Request, path: str) -> Response:
    dist = _dist_dir()
    if dist is None:
        raise RuntimeError("frontend dist directory is not available")
    target = (dist / path).resolve()
    if not target.is_relative_to(dist.resolve()):
        return Response("Not found", status_code=404)
    if target.is_file():
        return Response(
            target.read_bytes(),
            media_type=_media_type(target.suffix),
        )
    # SPA fallback
    index = dist / "index.html"
    if index.is_file():
        return HTMLResponse(index.read_text())
    return HTMLResponse(_MISSING_FRONTEND, status_code=503)


def _media_type(suffix: str) -> str:
    return {
        ".html": "text/html; charset=utf-8",
        ".js": "application/javascript",
        ".mjs": "application/javascript",
        ".css": "text/css; charset=utf-8",
        ".json": "application/json",
        ".svg": "image/svg+xml",
        ".png": "image/png",
        ".ico": "image/x-icon",
        ".woff2": "font/woff2",
        ".map": "application/json",
    }.get(suffix.lower(), "application/octet-stream")


@router.api_route(
    "/{path:path}", methods=["GET", "POST", "PUT", "DELETE", "PATCH", "OPTIONS", "HEAD"]
)
async def serve_web(path: str, request: Request) -> Response:
    if path.startswith(".well-known/"):
        return Response("Not found", status_code=404)
    if _is_machine_path(path):
        return error_response(
            404,
            "Not Found",
            request_id=get_request_id(request) or None,
            instance=request.url.path,
        )
    if _use_vite():
        return await _proxy_http(request, path)
    if _dist_dir() is not None:
        return await _serve_static(request, path)
    return HTMLResponse(_MISSING_FRONTEND, status_code=503)


async def ws_proxy(websocket: WebSocket, path: str) -> None:
    base = (
        settings.vite_dev_url.replace("http://", "ws://").replace("https://", "wss://").rstrip("/")
    )
    target = f"{base}/{path}" if path else f"{base}/"
    subprotocols = (
        [websocket.headers["sec-websocket-protocol"]]
        if websocket.headers.get("sec-websocket-protocol")
        else []
    )
    await websocket.accept(subprotocol=subprotocols[0] if subprotocols else None)
    try:
        async with websockets.connect(target, subprotocols=subprotocols or None) as upstream:  # type: ignore[arg-type]

            async def pump_to_upstream() -> None:
                try:
                    while True:
                        message = await websocket.receive_text()
                        await upstream.send(message)
                except WebSocketDisconnect:
                    await upstream.close()
                except RuntimeError:
                    pass

            sender = asyncio.create_task(pump_to_upstream())
            try:
                async for message in upstream:
                    if isinstance(message, bytes):
                        await websocket.send_bytes(message)
                    else:
                        await websocket.send_text(message)
            finally:
                sender.cancel()
                try:
                    await sender
                except asyncio.CancelledError, Exception:  # noqa: BLE001 - client disconnect mid-stream
                    pass
    except WebSocketDisconnect:
        pass
    except Exception:  # noqa: BLE001  (upstream Vite not running)
        await websocket.close()


# Registered only in Vite dev mode, mirroring serve_web's request-time
# `_use_vite()` gate: dist/production builds get no WebSocket route at
# all (the proxy would otherwise be reachable unauthenticated there).
if _use_vite():
    router.websocket("/{path:path}")(ws_proxy)
