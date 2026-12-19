"""Service-free tests for the human OIDC groups gate (T71).

The gate is a membership test only: the claim named by ``oidc_role_claim``
must intersect ``oidc_allowed_groups``. Everything else - other claims,
malformed shapes, an unconfigured gate - rejects.

Policy values are passed as an explicit ``AuthRuntime``; no test patches the
process settings singleton.
"""

from __future__ import annotations

import pytest

from mcp_gateway.auth.oidc_auth import (
    _claim_group_values,
    _configured_allowed_groups,
    _oidc_groups_gate_reject_reason,
)
from mcp_gateway.auth.runtime import AuthRuntime

_ALLOWED = "operators"


def _runtime(allowed: object = (_ALLOWED,), claim_name: object = "groups") -> AuthRuntime:
    groups: object = allowed
    if isinstance(groups, list):
        groups = tuple(groups)
    return AuthRuntime(oidc_allowed_groups=groups, oidc_role_claim=claim_name)  # type: ignore[arg-type]


def _reason(claims, allowed=(_ALLOWED,), claim_name: object = "groups"):
    return _oidc_groups_gate_reject_reason(claims, _runtime(allowed, claim_name))


def test_list_member_passes() -> None:
    assert _reason({"groups": ["observers", _ALLOWED]}) is None


def test_list_non_member_rejected() -> None:
    assert _reason({"groups": ["observers"]}) == "not_a_member"


def test_empty_list_rejected() -> None:
    assert _reason({"groups": []}) == "not_a_member"


def test_space_delimited_string_member_passes() -> None:
    assert _reason({"groups": f"observers {_ALLOWED}"}) is None


def test_bare_string_member_passes() -> None:
    assert _reason({"groups": _ALLOWED}) is None


def test_missing_claim_rejected() -> None:
    assert _reason({"sub": "user-1"}) == "claim_missing"


@pytest.mark.parametrize("value", [123, 1.5, True, {"name": _ALLOWED}, [_ALLOWED, 7], [None]])
def test_malformed_claim_rejected(value: object) -> None:
    assert _reason({"groups": value}) == "claim_malformed"


def test_other_claims_cannot_substitute() -> None:
    claims = {
        "email": _ALLOWED,
        "name": _ALLOWED,
        "preferred_username": _ALLOWED,
        "role": _ALLOWED,
        "roles": [_ALLOWED],
        "realm_access": {"roles": [_ALLOWED]},
        "groups_count": 1,
    }
    assert _reason(claims) == "claim_missing"


def test_unconfigured_gate_rejects_even_members() -> None:
    assert _reason({"groups": [_ALLOWED]}, allowed=()) == "allowed_groups_unconfigured"


def test_blank_claim_name_rejects() -> None:
    assert _reason({"groups": [_ALLOWED]}, claim_name="  ") == "claim_name_unconfigured"


def test_custom_claim_name_is_the_only_one_read() -> None:
    claims = {"department": [_ALLOWED], "groups": ["observers"]}
    assert _reason(claims, claim_name="department") is None
    claims = {"department": ["observers"], "groups": [_ALLOWED]}
    assert _reason(claims, claim_name="department") == "not_a_member"


def test_matching_is_case_sensitive() -> None:
    assert _reason({"groups": ["Operators"]}) == "not_a_member"


def test_configured_groups_are_normalized() -> None:
    assert _configured_allowed_groups(_runtime([" operators ", "", "observers"])) == frozenset(
        {"operators", "observers"}
    )
    assert _configured_allowed_groups(_runtime("operators, observers")) == frozenset(
        {"operators", "observers"}
    )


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
