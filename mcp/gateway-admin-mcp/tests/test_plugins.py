"""Client-seam plugins: the read-only guard is present and cannot be dropped."""

from __future__ import annotations

from mcp_gateway_client.plugins.base import PluginChain

from gateway_admin_mcp.plugins import READ_ONLY_GUARD_ID, ReadOnlyGuard, consumer_plugins


def test_consumer_plugins_include_the_read_only_guard() -> None:
    ids = [plugin.id for plugin in consumer_plugins()]
    assert READ_ONLY_GUARD_ID in ids
    assert len(ids) == len(set(ids))


def test_guard_is_required() -> None:
    with_guard = PluginChain.build([ReadOnlyGuard()], required=frozenset({READ_ONLY_GUARD_ID}))
    assert [plugin.id for plugin in with_guard.plugins] == [READ_ONLY_GUARD_ID]
    try:
        PluginChain.build([], required=frozenset({READ_ONLY_GUARD_ID}))
    except Exception as error:  # noqa: BLE001 - the configuration error is the contract
        assert READ_ONLY_GUARD_ID in str(error)
    else:
        raise AssertionError("a chain without the guard was accepted")


def test_guard_ignores_safe_methods() -> None:
    guard = ReadOnlyGuard()
    from mcp_gateway_client.operations import default_registry
    from mcp_gateway_client.plugins.base import RequestContext

    operation = default_registry().get("getMe")
    context = RequestContext(
        operation=operation, base_url="https://gateway.invalid/api/v1", path="/me"
    )
    guard.before_request(context)
