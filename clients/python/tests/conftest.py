"""Shared fixtures: a fake token and a public-looking base URL."""

from __future__ import annotations

import pytest
from pydantic import SecretStr

#: Obvious fake fixture, never a real credential.
FAKE_TOKEN = "mcpapi_0123456789abcdef0123456789abcdef"


@pytest.fixture
def token() -> SecretStr:
    return SecretStr(FAKE_TOKEN)


@pytest.fixture
def base_url() -> str:
    return "https://gateway.example"
