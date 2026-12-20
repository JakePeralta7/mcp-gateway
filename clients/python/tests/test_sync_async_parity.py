"""The sync and async executors agree on results and errors."""

from __future__ import annotations

import pytest
from pydantic import SecretStr

from mcp_gateway_client.errors import AuthenticationError
from mcp_gateway_client.executor import AsyncExecutor, SyncExecutor
from mcp_gateway_client.operations import default_registry
from mcp_gateway_client.plugins.base import PluginChain
from mcp_gateway_client.plugins.builtin import AuthPlugin
from mcp_gateway_client.retry import RetryPolicy
from mcp_gateway_client.testing import (
    AsyncFakeTransport,
    FakeTransport,
    make_problem,
    make_response,
)

TOKEN = "mcpapi_0123456789abcdef0123456789abcdef"
BASE_URL = "https://gateway.example/api/v1"
GROUP = {
    "id": 1,
    "name": "platform",
    "slug": "platform",
    "created_at": "2026-01-01T00:00:00Z",
    "updated_at": "2026-01-01T00:00:00Z",
}


def _chain() -> PluginChain:
    return PluginChain.build([AuthPlugin(SecretStr(TOKEN))])


def _sync(responses) -> SyncExecutor:
    return SyncExecutor(
        FakeTransport(responses),
        registry=default_registry(),
        base_url=BASE_URL,
        chain=_chain(),
        retry=RetryPolicy(max_attempts=1),
        sleep=lambda _seconds: None,
    )


def _async(responses) -> AsyncExecutor:
    return AsyncExecutor(
        AsyncFakeTransport(responses),
        registry=default_registry(),
        base_url=BASE_URL,
        chain=_chain(),
        retry=RetryPolicy(max_attempts=1),
        sleep=_no_sleep,
    )


async def _no_sleep(_seconds: float) -> None:
    return None


async def test_success_parity() -> None:
    sync_result = _sync([make_response(200, GROUP)]).execute(
        "getAdminGroupsByGroupId", path_params={"group_id": 1}
    )
    async_result = await _async([make_response(200, GROUP)]).execute(
        "getAdminGroupsByGroupId", path_params={"group_id": 1}
    )
    assert sync_result.operation_id == async_result.operation_id
    assert sync_result.status == async_result.status
    assert sync_result.data == async_result.data
    assert sync_result.attempts == async_result.attempts


async def test_error_parity() -> None:
    response = make_problem(401, code="authentication_failed", request_id="req-1")
    with pytest.raises(AuthenticationError) as sync_error:
        _sync([response]).execute("getMe")
    with pytest.raises(AuthenticationError) as async_error:
        await _async([response]).execute("getMe")
    assert type(sync_error.value) is type(async_error.value)
    assert sync_error.value.code == async_error.value.code
    assert sync_error.value.request_id == async_error.value.request_id
