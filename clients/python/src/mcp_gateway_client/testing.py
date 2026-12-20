"""Test doubles for consumers of mcp-gateway-client.

No network, no sleeps: a fake transport records every prepared request and
returns scripted raw responses, so tests can assert exactly what the client
would have sent.
"""

from __future__ import annotations

from collections import deque
from collections.abc import Iterable, Mapping
from json import dumps
from typing import Any

from .transport import PreparedRequest, RawResponse, SyncTransport

__all__ = [
    "AsyncFakeTransport",
    "FakeTransport",
    "RecordedTransport",
    "make_problem",
    "make_response",
]


def make_response(
    status: int,
    json: Any = None,
    headers: Mapping[str, str] | None = None,
) -> RawResponse:
    """Build a :class:`RawResponse` with a JSON body and sensible headers.

    ``json`` is serialized as UTF-8; ``None`` produces an empty body. A
    ``x-request-id`` header is echoed into ``request_id`` like the real
    transports do.
    """
    response_headers: dict[str, str] = {"content-type": "application/json"}
    if headers:
        response_headers.update(headers)
    content = b"" if json is None else dumps(json).encode("utf-8")
    request_id = next(
        (value for key, value in response_headers.items() if key.lower() == "x-request-id"),
        None,
    )
    return RawResponse(
        status_code=status,
        headers=response_headers,
        content=content,
        request_id=request_id,
    )


def make_problem(
    status: int,
    *,
    code: str,
    detail: str | None = None,
    errors: Iterable[Mapping[str, str]] | None = None,
    blockers: Iterable[str] | None = None,
    request_id: str | None = None,
    title: str | None = None,
    headers: Mapping[str, str] | None = None,
) -> RawResponse:
    """Build the canonical mcp-gateway RFC 9457 problem response.

    The committed contract's ``ErrorEnvelope`` requires ``type``, ``title``,
    ``status``, ``detail`` and ``code``; ``errors``, ``blockers`` and
    ``request_id`` are optional extensions.
    """
    payload: dict[str, Any] = {
        "type": "about:blank",
        "title": title or code.replace("_", " ").capitalize(),
        "status": status,
        "detail": detail if detail is not None else f"HTTP {status}",
        "code": code,
    }
    if errors is not None:
        payload["errors"] = list(errors)
    if blockers is not None:
        payload["blockers"] = list(blockers)
    if request_id is not None:
        payload["request_id"] = request_id
    response_headers = {"content-type": "application/problem+json"}
    if headers:
        response_headers.update(headers)
    return RawResponse(
        status_code=status,
        headers=response_headers,
        content=dumps(payload).encode("utf-8"),
        request_id=request_id,
    )


class FakeTransport:
    """Records requests and returns scripted responses in order.

    Items may be :class:`RawResponse` instances or exceptions; an exception is
    raised to simulate a transport failure. Running out of scripted responses
    is an assertion failure, not a silent empty response.
    """

    def __init__(self, responses: Iterable[RawResponse | BaseException] = ()) -> None:
        self.requests: list[PreparedRequest] = []
        self.closed = False
        self._responses: deque[RawResponse | BaseException] = deque(responses)

    def queue(self, *responses: RawResponse | BaseException) -> None:
        """Append more scripted outcomes."""
        self._responses.extend(responses)

    def send(self, request: PreparedRequest) -> RawResponse:
        self.requests.append(request)
        if not self._responses:
            raise AssertionError("FakeTransport has no scripted response left")
        outcome = self._responses.popleft()
        if isinstance(outcome, BaseException):
            raise outcome
        return outcome

    def close(self) -> None:
        self.closed = True


class AsyncFakeTransport:
    """Awaitable variant of :class:`FakeTransport` for the async executor."""

    def __init__(self, responses: Iterable[RawResponse | BaseException] = ()) -> None:
        self._inner = FakeTransport(responses)

    @property
    def requests(self) -> list[PreparedRequest]:
        return self._inner.requests

    @property
    def closed(self) -> bool:
        return self._inner.closed

    def queue(self, *responses: RawResponse | BaseException) -> None:
        self._inner.queue(*responses)

    async def send(self, request: PreparedRequest) -> RawResponse:
        return self._inner.send(request)

    async def aclose(self) -> None:
        self._inner.close()


class RecordedTransport:
    """Wraps a transport and records every request and response."""

    def __init__(self, inner: SyncTransport) -> None:
        self._inner = inner
        self.requests: list[PreparedRequest] = []
        self.responses: list[RawResponse] = []

    def send(self, request: PreparedRequest) -> RawResponse:
        self.requests.append(request)
        response = self._inner.send(request)
        self.responses.append(response)
        return response

    def close(self) -> None:
        self._inner.close()
