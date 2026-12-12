"""Service-free audit guardrails: operation registry, actor identity, promotion.

These are the pytest-side equivalents of ``scripts.architecture.audit``
(check_audit): they scan application source and exercise ``normalize_event``
without Postgres, ClickHouse, or Docker.
"""

from __future__ import annotations

import pytest

from mcp_gateway.audit.schema import DATASETS, normalize_event
from scripts.architecture.audit import (
    SOURCE_ROOT,
    load_audit_source_guard,
    recorded_operations,
)


def test_audit_operation_registry_covers_all_recorded_operations() -> None:
    missing = sorted(recorded_operations(SOURCE_ROOT) - DATASETS.keys())
    assert not missing, f"unregistered audit operations: {', '.join(missing)}"


def test_implicit_audit_calls_are_bound_to_a_request_actor() -> None:
    guard = load_audit_source_guard(SOURCE_ROOT)
    calls = ", ".join(str(call) for call in guard.unbound_identity_calls)
    assert not guard.unbound_identity_calls, (
        "audit calls without explicit actor_* overrides must be reachable from an "
        "authenticated route or MCP entry point: " + calls
    )


def test_explicit_audit_identity_overrides_are_reviewed() -> None:
    guard = load_audit_source_guard(SOURCE_ROOT)
    calls = ", ".join(str(call) for call in guard.unreviewed_override_calls)
    assert not guard.unreviewed_override_calls, (
        "explicit audit actor overrides are only allowed for login/logout, public "
        "approval/catalog, and system bootstrap entry points: " + calls
    )


@pytest.mark.parametrize(
    ("event_kwargs", "expected_identity"),
    [
        pytest.param(
            {
                "operation": "trusted_ca_created",
                "status": "ok",
                "reason": None,
                "details": {"ca_id": 7, "ca_name": "corp-root", "fingerprint": "abc"},
                "workspace_id": None,
                "actor_type": "admin",
                "actor_id": "1",
            },
            ("7", "corp-root"),
            id="trusted-ca",
        ),
        pytest.param(
            {
                "operation": "group_member_added",
                "status": "ok",
                "reason": None,
                "details": {
                    "group_id": 3,
                    "group_name": "eng",
                    "user_id": 9,
                    "username": "alice",
                },
                "workspace_id": None,
                "actor_type": "admin",
                "actor_id": "1",
            },
            ("3", "eng"),
            id="group-member",
        ),
        pytest.param(
            {
                "operation": "skill_catalog_file_served",
                "status": "ok",
                "reason": None,
                "details": {
                    "skill_catalog_id": 11,
                    "skill_name": "git-release",
                    "file_path": "SKILL.md",
                },
                "workspace_id": 4,
                "actor_type": "skill_catalog",
                "actor_id": None,
            },
            ("11", "git-release"),
            id="skill-catalog",
        ),
    ],
)
def test_normalize_event_promotes_object_identity(event_kwargs, expected_identity) -> None:
    event = normalize_event(**event_kwargs)
    assert (event["object_id"], event["object_name"]) == expected_identity
