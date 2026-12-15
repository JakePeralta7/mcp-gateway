"""Service-free tests for the human OIDC groups gate (T71).

The gate is a membership test only: the claim named by ``oidc_role_claim``
must intersect ``oidc_allowed_groups``. Everything else — other claims,
malformed shapes, an unconfigured gate — rejects.
"""

from __future__ import annotations

import pytest

from mcp_gateway.auth.oidc_auth import (
    _claim_group_values,
    _configured_allowed_groups,
    _oidc_groups_gate_reject_reason,
)
from mcp_gateway.config import settings

_ALLOWED = "operators"


def _configure(monkeypatch: pytest.MonkeyPatch, allowed, claim_name: object = "groups") -> None:
    monkeypatch.setattr(settings, "oidc_allowed_groups", allowed)
    monkeypatch.setattr(settings, "oidc_role_claim", claim_name)


def _reason(monkeypatch, claims, allowed=(_ALLOWED,), claim_name: object = "groups"):
    _configure(monkeypatch, list(allowed), claim_name)
    return _oidc_groups_gate_reject_reason(claims)


def test_list_member_passes(monkeypatch: pytest.MonkeyPatch) -> None:
    assert _reason(monkeypatch, {"groups": ["observers", _ALLOWED]}) is None


def test_list_non_member_rejected(monkeypatch: pytest.MonkeyPatch) -> None:
    assert _reason(monkeypatch, {"groups": ["observers"]}) == "not_a_member"


def test_empty_list_rejected(monkeypatch: pytest.MonkeyPatch) -> None:
    assert _reason(monkeypatch, {"groups": []}) == "not_a_member"


def test_space_delimited_string_member_passes(monkeypatch: pytest.MonkeyPatch) -> None:
    assert _reason(monkeypatch, {"groups": f"observers {_ALLOWED}"}) is None


def test_bare_string_member_passes(monkeypatch: pytest.MonkeyPatch) -> None:
    assert _reason(monkeypatch, {"groups": _ALLOWED}) is None


def test_missing_claim_rejected(monkeypatch: pytest.MonkeyPatch) -> None:
    assert _reason(monkeypatch, {"sub": "user-1"}) == "claim_missing"


@pytest.mark.parametrize("value", [123, 1.5, True, {"name": _ALLOWED}, [_ALLOWED, 7], [None]])
def test_malformed_claim_rejected(monkeypatch: pytest.MonkeyPatch, value: object) -> None:
    assert _reason(monkeypatch, {"groups": value}) == "claim_malformed"


def test_other_claims_cannot_substitute(monkeypatch: pytest.MonkeyPatch) -> None:
    claims = {
        "email": _ALLOWED,
        "name": _ALLOWED,
        "preferred_username": _ALLOWED,
        "role": _ALLOWED,
        "roles": [_ALLOWED],
        "realm_access": {"roles": [_ALLOWED]},
        "groups_count": 1,
    }
    assert _reason(monkeypatch, claims) == "claim_missing"


def test_unconfigured_gate_rejects_even_members(monkeypatch: pytest.MonkeyPatch) -> None:
    assert _reason(monkeypatch, {"groups": [_ALLOWED]}, allowed=()) == (
        "allowed_groups_unconfigured"
    )


def test_blank_claim_name_rejects(monkeypatch: pytest.MonkeyPatch) -> None:
    assert _reason(monkeypatch, {"groups": [_ALLOWED]}, claim_name="  ") == (
        "claim_name_unconfigured"
    )


def test_custom_claim_name_is_the_only_one_read(monkeypatch: pytest.MonkeyPatch) -> None:
    claims = {"department": [_ALLOWED], "groups": ["observers"]}
    assert _reason(monkeypatch, claims, claim_name="department") is None
    claims = {"department": ["observers"], "groups": [_ALLOWED]}
    assert _reason(monkeypatch, claims, claim_name="department") == "not_a_member"


def test_matching_is_case_sensitive(monkeypatch: pytest.MonkeyPatch) -> None:
    assert _reason(monkeypatch, {"groups": ["Operators"]}) == "not_a_member"


def test_configured_groups_are_normalized(monkeypatch: pytest.MonkeyPatch) -> None:
    _configure(monkeypatch, [" operators ", "", "observers"])
    assert _configured_allowed_groups() == frozenset({"operators", "observers"})
    _configure(monkeypatch, "operators, observers")
    assert _configured_allowed_groups() == frozenset({"operators", "observers"})


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (["a", "b"], frozenset({"a", "b"})),
        ("a b", frozenset({"a", "b"})),
        ("a", frozenset({"a"})),
        ("", frozenset()),
        ([" a ", ""], frozenset({"a"})),
        (123, None),
        ({"a": 1}, None),
        (["a", 2], None),
    ],
)
def test_claim_group_values(value: object, expected) -> None:
    assert _claim_group_values(value) == expected
