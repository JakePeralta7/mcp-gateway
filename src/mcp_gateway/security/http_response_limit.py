"""Decoded-size cap for outbound HTTP responses (httpx).

httpx has no built-in limit on *decoded* response bytes: a hostile or
compromised server can return a tiny gzip/brotli/zstd payload that expands
to gigabytes in memory (a decompression bomb) once the gateway reads the
body. OSV carries no advisory for this in httpx (checked at pin time: no
vulnerabilities for 0.28.1 or 0.29.0), so the cap lives here.

``CappedAsyncTransport`` wraps another transport, decodes the response with
httpx's own content decoder, counts the *decoded* bytes, and aborts the
stream with :class:`ResponseTooLargeError` once the cap is exceeded. The
wrapped response is then marked identity-decoded so httpx does not decode
a second time. MCP tool results legitimately reach a few MB, hence the
16 MiB default; tune only with evidence of larger legitimate payloads.

The wrapper relies on two httpx privates (``Response._get_content_decoder``
and the ``_decoder`` cache attribute); ``tests/static/
test_http_response_limit.py`` guards that contract.

``text/event-stream`` responses are exempt from the cumulative cap: an SSE
stream is long-lived, so a lifetime total would eventually kill healthy
connections. The SDK consumes SSE line-by-line, and the finite,
fully-buffered responses (the memory-bomb surface) remain capped.
"""

from __future__ import annotations

from collections.abc import AsyncIterator

import httpx
from httpx._decoders import ContentDecoder, IdentityDecoder

MAX_DECODED_RESPONSE_BYTES = 16 * 1024 * 1024


class ResponseTooLargeError(httpx.DecodingError):
    """Raised when a response exceeds the decoded-size cap mid-stream."""

    def __init__(self, limit: int, request: httpx.Request | None = None) -> None:
        super().__init__(
            f"response exceeded decoded-size cap of {limit} bytes", request=request
        )
        self.limit = limit


class _CappedDecodingStream(httpx.AsyncByteStream):
    def __init__(
        self,
        inner: httpx.AsyncByteStream,
        decoder: ContentDecoder,
        limit: int | None,
        request: httpx.Request,
    ) -> None:
        self._inner = inner
        self._decoder = decoder
        self._limit = limit
        self._request = request

    async def __aiter__(self) -> AsyncIterator[bytes]:
        total = 0
        try:
            async for raw in self._inner:
                decoded = self._decoder.decode(raw)
                total += len(decoded)
                if self._limit is not None and total > self._limit:
                    raise ResponseTooLargeError(self._limit, self._request)
                if decoded:
                    yield decoded
            tail = self._decoder.flush()
            total += len(tail)
            if self._limit is not None and total > self._limit:
                raise ResponseTooLargeError(self._limit, self._request)
            if tail:
                yield tail
        except BaseException:
            await self._inner.aclose()
            raise

    async def aclose(self) -> None:
        await self._inner.aclose()


class CappedAsyncTransport(httpx.AsyncBaseTransport):
    """Limits decoded (post-decompression), not wire, response bytes."""

    def __init__(
        self, inner: httpx.AsyncBaseTransport, limit: int = MAX_DECODED_RESPONSE_BYTES
    ) -> None:
        self._inner = inner
        self._limit = limit

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        response = await self._inner.handle_async_request(request)
        if hasattr(response, "_content"):
            # Pre-loaded body (e.g. a ByteStream response): the decoded bytes
            # are already materialised, so enforce the cap on them directly.
            if len(response._content) > self._limit:  # noqa: SLF001
                raise ResponseTooLargeError(self._limit, request)
            return response
        decoder = response._get_content_decoder()  # noqa: SLF001
        stream = response.stream
        if not isinstance(stream, httpx.AsyncByteStream):
            raise RuntimeError("response stream is not an AsyncByteStream")
        content_type = response.headers.get("content-type", "")
        limit: int | None = None
        if not content_type.lower().startswith("text/event-stream"):
            limit = self._limit
        response.stream = _CappedDecodingStream(stream, decoder, limit, request)
        # Our stream now yields decoded bytes; stop httpx decoding again.
        response._decoder = IdentityDecoder()  # noqa: SLF001
        return response

    async def aclose(self) -> None:
        await self._inner.aclose()
