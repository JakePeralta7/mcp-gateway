"""Test doubles for consumers of mcp-gateway-client.

No network, no sleeps: a fake transport records every prepared request and
returns scripted raw responses, so tests can assert exactly what the client
would have sent.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Any

from quoin_client.testing import AsyncFakeTransport as _QuoinAsyncFakeTransport
from quoin_client.testing import FakeTransport as _QuoinFakeTransport
from quoin_client.testing import RecordedTransport as _QuoinRecordedTransport
from quoin_client.testing import make_problem as _quoin_make_problem
from quoin_client.testing import make_response as _quoin_make_response

from .transport import RawResponse, SyncTransport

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
    return _quoin_make_response(status, json=json, headers=headers)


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
    return _quoin_make_problem(
        status,
        code=code,
        detail=detail,
        title=title or code.replace("_", " ").capitalize(),
        problem_type="about:blank",
        errors=errors,
        blockers=blockers,
        request_id=request_id,
        headers=headers,
    )


class FakeTransport(_QuoinFakeTransport):
    """Records requests and returns scripted responses in order."""

    def __init__(self, responses: Iterable[RawResponse | BaseException] = ()) -> None:
        super().__init__(responses)


class AsyncFakeTransport(_QuoinAsyncFakeTransport):
    """Awaitable variant of :class:`FakeTransport` for the async executor."""

    def __init__(self, responses: Iterable[RawResponse | BaseException] = ()) -> None:
        super().__init__(responses)


class RecordedTransport(_QuoinRecordedTransport):
    """Wraps a transport and records every request and response."""

    def __init__(self, inner: SyncTransport) -> None:
        super().__init__(inner)
