"""Timeouts, base-URL normalization and request repr redaction."""

from __future__ import annotations

import pytest
from pydantic import SecretStr  # noqa: F401 - documents that tokens never enter transport

from mcp_gateway_client.errors import ConfigurationError
from mcp_gateway_client.transport import (
    MAX_TIMEOUT_SECONDS,
    PreparedRequest,
    RawResponse,
    Timeout,
    normalize_base_url,
)


def test_timeout_defaults_are_bounded() -> None:
    timeout = Timeout()
    assert timeout.connect > 0
    assert timeout.read > 0
    assert timeout.as_httpx().read == timeout.read


@pytest.mark.parametrize("value", [0, -1, float("inf"), float("nan"), True, "5"])
def test_timeout_rejects_invalid_values(value: object) -> None:
    with pytest.raises(ConfigurationError):
        Timeout(read=value)  # type: ignore[arg-type]


def test_timeout_rejects_values_over_the_ceiling() -> None:
    with pytest.raises(ConfigurationError):
        Timeout(read=MAX_TIMEOUT_SECONDS + 0.1)


def test_timeout_accepts_the_ceiling() -> None:
    assert Timeout(read=MAX_TIMEOUT_SECONDS).read == MAX_TIMEOUT_SECONDS


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        ("https://gateway.example", "https://gateway.example/api/v1"),
        ("https://gateway.example/", "https://gateway.example/api/v1"),
        ("https://gateway.example/api/v1", "https://gateway.example/api/v1"),
        ("https://gateway.example/api/v1/", "https://gateway.example/api/v1"),
        ("https://gateway.example/prefix", "https://gateway.example/prefix/api/v1"),
        ("https://gateway.example/prefix/api/v1", "https://gateway.example/prefix/api/v1"),
    ],
)
def test_normalize_base_url_appends_the_public_version(url: str, expected: str) -> None:
    assert normalize_base_url(url) == expected


@pytest.mark.parametrize(
    "url",
    [
        "gateway.example",
        "ftp://gateway.example",
        "https://user:pass@gateway.example",
        "https://gateway.example?x=1",
        "https://gateway.example#fragment",
        "https://gateway.example/api",
        "https://gateway.example/api/v2",
        "https://gateway.example/api/v1/policies",
        "  https://gateway.example  ",
    ],
)
def test_normalize_base_url_rejects_ambiguous_or_wrong_targets(url: str) -> None:
    with pytest.raises(ConfigurationError):
        normalize_base_url(url)


def test_plain_http_requires_an_explicit_opt_in() -> None:
    with pytest.raises(ConfigurationError):
        normalize_base_url("http://127.0.0.1:8000")
    assert (
        normalize_base_url("http://127.0.0.1:8000", allow_insecure_http=True)
        == "http://127.0.0.1:8000/api/v1"
    )


def test_prepared_request_repr_redacts_credentials() -> None:
    request = PreparedRequest(
        method="GET",
        url="https://gateway.example/api/v1/me",
        headers={"Authorization": "Bearer mcpapi_secret", "Accept": "application/json"},
        content=None,
        timeout=Timeout(),
    )
    rendered = repr(request)
    assert "mcpapi_secret" not in rendered
    assert "Bearer" not in rendered
    assert "REDACTED" in rendered
    assert "application/json" in rendered
    assert request.redacted_headers()["Authorization"] == "[REDACTED]"


def test_raw_response_repr_redacts_credentials() -> None:
    response = RawResponse(
        status_code=200,
        headers={"set-cookie": "session=secret", "content-type": "application/json"},
        content=b"{}",
        request_id="req-1",
    )
    rendered = repr(response)
    assert "session=secret" not in rendered
    assert "REDACTED" in rendered
    assert "req-1" in rendered
