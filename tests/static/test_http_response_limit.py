"""Decoded-size cap for outbound HTTP responses (security/http_response_limit).

Service-free: exercises the capped transport against httpx MockTransport and
the webhook dispatcher's headers-only streaming with the pinned transport
monkeypatched to a mock. No sockets, no DNS (resolution is monkeypatched).
"""

from __future__ import annotations

import gzip

import httpx
import pytest

from mcp_gateway.proxy import webhook
from mcp_gateway.security.http_response_limit import (
    CappedAsyncTransport,
    ResponseTooLargeError,
)


class _ChunkStream(httpx.AsyncByteStream):
    def __init__(self, chunks: list[bytes]) -> None:
        self._chunks = chunks

    async def __aiter__(self):  # type: ignore[override]
        for chunk in self._chunks:
            yield chunk

    async def aclose(self) -> None:
        return None


def _client(handler, limit: int = 1000) -> httpx.AsyncClient:
    return httpx.AsyncClient(
        transport=CappedAsyncTransport(httpx.MockTransport(handler), limit=limit)
    )


def test_httpx_decoder_contract() -> None:
    """The wrapper relies on httpx's private content-decoder hook."""
    assert hasattr(httpx.Response, "_get_content_decoder")


@pytest.mark.asyncio
async def test_gzip_bomb_exceeding_cap_aborts() -> None:
    payload = gzip.compress(b"x" * 100_000)
    chunks = [payload[i : i + 100] for i in range(0, len(payload), 100)]

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200, stream=_ChunkStream(chunks), headers={"Content-Encoding": "gzip"}
        )

    async with _client(handler) as client:
        with pytest.raises(ResponseTooLargeError):
            await client.get("http://mcp.example/")


@pytest.mark.asyncio
async def test_gzip_under_cap_decodes_transparently() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            stream=_ChunkStream([gzip.compress(b"hello gateway")]),
            headers={"Content-Encoding": "gzip"},
        )

    async with _client(handler) as client:
        response = await client.get("http://mcp.example/")
    assert response.content == b"hello gateway"


@pytest.mark.asyncio
async def test_identity_over_cap_aborts_and_exact_cap_passes() -> None:
    def big(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, stream=_ChunkStream([b"y" * 1001]))

    async with _client(big) as client:
        with pytest.raises(ResponseTooLargeError):
            await client.get("http://mcp.example/")

    def exact(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, stream=_ChunkStream([b"y" * 1000]))

    async with _client(exact) as client:
        response = await client.get("http://mcp.example/")
    assert len(response.content) == 1000


@pytest.mark.asyncio
async def test_preloaded_body_over_cap_aborts() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        # content= pre-loads the body (ByteStream); the cap checks its size.
        return httpx.Response(200, content=b"z" * 2000)

    async with _client(handler) as client:
        with pytest.raises(ResponseTooLargeError):
            await client.get("http://mcp.example/")


@pytest.mark.asyncio
async def test_event_stream_exempt_from_cumulative_cap() -> None:
    """Long-lived SSE streams must not die at a lifetime byte total."""

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            stream=_ChunkStream([b"data: x\n\n" * 200]),  # 1800 decoded bytes > cap
            headers={"Content-Type": "text/event-stream"},
        )

    async with _client(handler) as client:
        response = await client.get("http://mcp.example/")
    assert len(response.content) == 1800


@pytest.mark.asyncio
async def test_response_too_large_is_an_httpx_error() -> None:
    assert issubclass(ResponseTooLargeError, httpx.DecodingError)
    assert issubclass(ResponseTooLargeError, httpx.HTTPError)


@pytest.mark.asyncio
async def test_webhook_post_once_never_reads_body(monkeypatch: pytest.MonkeyPatch) -> None:
    """Webhook dispatch needs only status/headers; a huge compressed body
    must not be decoded (or even read) on the way."""

    async def fake_resolve(host: str, port: int) -> str:
        return "127.0.0.1"

    bomb = gzip.compress(b"x" * 100_000)

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            307,
            stream=_ChunkStream([bomb]),
            headers={"Content-Encoding": "gzip", "Location": "https://hooks.example.com/next"},
        )

    monkeypatch.setattr(webhook, "resolve_webhook_host", fake_resolve)
    monkeypatch.setattr(
        webhook, "_PinnedAsyncTransport", lambda ip: httpx.MockTransport(handler)
    )

    status, headers = await webhook._post_once("https://hooks.example.com/x", b"{}", {})
    assert status == 307
    assert headers["location"] == "https://hooks.example.com/next"
