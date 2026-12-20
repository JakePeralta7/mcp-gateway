"""List envelope normalization and capped iteration."""

from __future__ import annotations

import json

import pytest

from mcp_gateway_client.errors import ProtocolError
from mcp_gateway_client.pagination import Page, aiter_all, iter_all
from mcp_gateway_client.testing import make_response


def test_bare_array_is_one_page() -> None:
    page = Page.from_response(make_response(200, [1, 2, 3]))
    assert page.items == (1, 2, 3)
    assert page.total_count is None
    assert page.has_more is False
    assert page.next_offset == 3


def test_items_envelope_reads_total() -> None:
    page = Page.from_response(make_response(200, {"items": [1, 2], "total": 5}), offset=2)
    assert page.items == (1, 2)
    assert page.total_count == 5
    assert page.has_more is True
    assert page.next_offset == 4


def test_named_key_envelope() -> None:
    page = Page.from_response(make_response(200, {"sources": ["a"]}), items_key="sources")
    assert page.items == ("a",)


def test_limit_probe_trims_the_extra_row() -> None:
    page = Page.from_response(make_response(200, [1, 2, 3]), limit=2)
    assert page.items == (1, 2)
    assert page.has_more is True


def test_total_count_header_wins_over_the_body() -> None:
    page = Page.from_response(
        make_response(200, {"items": [], "total": 9}, headers={"x-total-count": "4"})
    )
    assert page.total_count == 4


def test_missing_items_key_is_a_protocol_error() -> None:
    with pytest.raises(ProtocolError):
        Page.from_response(make_response(200, {"entries": []}))


def test_non_integer_total_is_a_protocol_error() -> None:
    with pytest.raises(ProtocolError):
        Page.from_response(make_response(200, {"items": [], "total": "many"}))


def test_empty_and_invalid_bodies_are_protocol_errors() -> None:
    with pytest.raises(ProtocolError):
        Page.from_response(make_response(204))
    with pytest.raises(ProtocolError):
        Page.from_response(
            type(make_response(200))(
                status_code=200, headers={}, content=b"not json", request_id=None
            )
        )


def test_iter_all_stops_on_a_short_page_and_caps_rows() -> None:
    rows = [1, 2, 3]
    calls: list[tuple[int, int]] = []

    def fetch(offset: int, limit: int):
        calls.append((offset, limit))
        return make_response(200, rows[offset : offset + limit])

    assert list(iter_all(fetch, page_size=2)) == [1, 2, 3]
    assert calls == [(0, 3), (2, 3)]


def test_iter_all_hard_caps_at_max_rows() -> None:
    rows = list(range(10))

    def fetch(offset: int, limit: int):
        return make_response(200, rows[offset : offset + limit])

    assert list(iter_all(fetch, page_size=1, max_rows=2)) == [0, 1]


def test_iter_all_rejects_invalid_parameters() -> None:
    with pytest.raises(ValueError):
        list(iter_all(lambda offset, limit: make_response(200, []), page_size=0))
    with pytest.raises(ValueError):
        list(iter_all(lambda offset, limit: make_response(200, []), max_rows=-1))


async def test_aiter_all_matches_the_sync_iterator() -> None:
    rows = [1, 2, 3]

    async def fetch(offset: int, limit: int):
        return make_response(200, rows[offset : offset + limit])

    assert [row async for row in aiter_all(fetch, page_size=2)] == [1, 2, 3]


def test_envelope_json_is_not_reencoded() -> None:
    response = make_response(200, {"items": [{"id": 1}]})
    assert json.loads(response.content)["items"][0]["id"] == 1
