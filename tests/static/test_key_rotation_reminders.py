"""Rotation-reminder computation, serializer surfacing, and the D9
regression proof that a due-for-rotation agent key still authenticates
(Task 22a: reminders never block auth).
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path

import pytest
from sqlalchemy import DateTime

from mcp_gateway.api.services import agent_out
from mcp_gateway.auth.key_reminders import rotation_reminder
from mcp_gateway.auth.keys import hash_token
from mcp_gateway.db.models import Agent
from mcp_gateway.proxy.auth_strategies import ApiKeyStrategy

NOW = datetime(2026, 12, 15, 12, 0, tzinfo=UTC)


def _days_ago(days: float) -> datetime:
    return NOW - timedelta(days=days)


def _days_ahead(days: float) -> datetime:
    return NOW + timedelta(days=days)


# -- pure reminder table -----------------------------------------------------


def test_young_key_without_expiry_is_not_due() -> None:
    reminder = rotation_reminder(_days_ago(10), None, NOW)
    assert reminder.age_days == 10
    assert reminder.days_until_expiry is None
    assert reminder.rotation_due is False
    assert reminder.reasons == ()


def test_age_91_days_is_due_age_exceeded() -> None:
    reminder = rotation_reminder(_days_ago(91), None, NOW)
    assert reminder.age_days == 91
    assert reminder.rotation_due is True
    assert reminder.reasons == ("age_exceeded",)


def test_age_exactly_90_days_is_due_and_89_is_not() -> None:
    assert rotation_reminder(_days_ago(90), None, NOW).rotation_due is True
    just_under = rotation_reminder(NOW - timedelta(days=89, hours=23), None, NOW)
    assert just_under.rotation_due is False


def test_old_key_without_expiry_is_due_with_null_days_until_expiry() -> None:
    reminder = rotation_reminder(_days_ago(365), None, NOW)
    assert reminder.rotation_due is True
    assert reminder.reasons == ("age_exceeded",)
    assert reminder.days_until_expiry is None


def test_expiry_within_30_days_is_due_expiring_soon() -> None:
    reminder = rotation_reminder(_days_ago(10), _days_ahead(10), NOW)
    assert reminder.days_until_expiry == 10
    assert reminder.rotation_due is True
    assert reminder.reasons == ("expiring_soon",)


def test_expiry_exactly_30_days_out_is_due_31_is_not() -> None:
    soon = rotation_reminder(_days_ago(10), _days_ahead(30), NOW)
    assert soon.rotation_due is True
    assert soon.reasons == ("expiring_soon",)
    later = rotation_reminder(_days_ago(10), _days_ahead(31), NOW)
    assert later.rotation_due is False
    assert later.reasons == ()


def test_expiry_90_days_out_is_not_due() -> None:
    reminder = rotation_reminder(_days_ago(10), _days_ahead(90), NOW)
    assert reminder.days_until_expiry == 90
    assert reminder.rotation_due is False
    assert reminder.reasons == ()


def test_expiry_exactly_now_and_past_report_expired() -> None:
    at_now = rotation_reminder(_days_ago(10), NOW, NOW)
    assert at_now.days_until_expiry == 0
    assert at_now.reasons == ("expired",)
    past = rotation_reminder(_days_ago(10), _days_ago(5), NOW)
    assert past.days_until_expiry == -5
    assert past.reasons == ("expired",)


def test_age_and_expiring_soon_combine_in_stable_order() -> None:
    reminder = rotation_reminder(_days_ago(120), _days_ahead(6), NOW)
    assert reminder.rotation_due is True
    assert reminder.reasons == ("age_exceeded", "expiring_soon")


def test_naive_datetimes_are_read_as_utc() -> None:
    naive_now = datetime(2026, 12, 15, 12, 0)
    old = rotation_reminder(naive_now - timedelta(days=100), None, NOW)
    assert old.rotation_due is True
    expiring = rotation_reminder(_days_ago(10), naive_now + timedelta(days=10), NOW)
    assert expiring.reasons == ("expiring_soon",)
    naive_clock = rotation_reminder(_days_ago(100), None, naive_now)
    assert naive_clock.rotation_due is True


def test_non_utc_aware_datetimes_compare_by_instant() -> None:
    plus_two = timezone(timedelta(hours=2))
    created = (NOW - timedelta(days=100)).astimezone(plus_two)
    reminder = rotation_reminder(created, None, NOW)
    assert reminder.age_days == 100
    assert reminder.rotation_due is True


def test_future_created_at_is_not_due() -> None:
    reminder = rotation_reminder(_days_ahead(1), None, NOW)
    assert reminder.age_days == -1
    assert reminder.rotation_due is False


# -- serializer surfacing -----------------------------------------------------


def _agent(created_at: datetime, *, key_issued_at: datetime | None = None) -> Agent:
    agent = Agent(
        id=7,
        name="old-agent",
        workspace_id=1,
        api_key_hash=hash_token("mcpk_test-secret"),
        key_prefix="mcpk_test-s",
        enabled=True,
        auth_type="api_key",
        created_at=created_at,
        key_issued_at=key_issued_at,
    )
    agent.policies = []
    return agent


def test_agent_out_surfaces_reminder_fields() -> None:
    out = agent_out(_agent(datetime.now(UTC) - timedelta(days=120)))
    assert out.age_days == 120
    assert out.days_until_expiry is None
    assert out.rotation_due is True
    assert out.rotation_reasons == ["age_exceeded"]


def test_agent_out_young_agent_is_not_due() -> None:
    out = agent_out(_agent(datetime.now(UTC) - timedelta(days=3)))
    assert out.age_days == 3
    assert out.days_until_expiry is None
    assert out.rotation_due is False
    assert out.rotation_reasons == []


# -- D9 regression: due tokens still authenticate -----------------------------


async def test_aged_due_token_still_authenticates() -> None:
    raw_key = "mcpk_aged-but-valid-secret"
    created_at = datetime.now(UTC) - timedelta(days=365)
    agent = _agent(created_at)
    agent.api_key_hash = hash_token(raw_key)
    reminder = rotation_reminder(agent.created_at, None, datetime.now(UTC))
    assert reminder.rotation_due is True
    assert (await ApiKeyStrategy().authenticate(agent, raw_key)).ok is True
    assert (await ApiKeyStrategy().authenticate(agent, "mcpk_wrong")).ok is False


@pytest.mark.parametrize("age_days", [0, 89, 90, 365])
async def test_auth_ignores_key_age(age_days: int) -> None:
    raw_key = "mcpk_age-independent-secret"
    agent = _agent(datetime.now(UTC) - timedelta(days=age_days))
    agent.api_key_hash = hash_token(raw_key)
    assert (await ApiKeyStrategy().authenticate(agent, raw_key)).ok is True


# -- key_issued_at: rotation resets the reminder clock (fix round 1) --------


def test_rotation_resets_key_age_in_serializer() -> None:
    now = datetime.now(UTC)
    created_at = now - timedelta(days=365)
    agent = _agent(created_at, key_issued_at=created_at)
    before = agent_out(agent)
    assert before.age_days == 365
    assert before.rotation_due is True
    assert before.rotation_reasons == ["age_exceeded"]
    # Simulate the rotate handlers: only the key (and its issue time) change.
    agent.key_issued_at = now
    after = agent_out(agent)
    assert after.age_days == 0
    assert after.rotation_due is False
    assert after.rotation_reasons == []
    assert after.days_until_expiry is None
    assert after.created_at == created_at


def test_null_key_issued_at_falls_back_to_created_at() -> None:
    # Post-backfill rows always carry key_issued_at; the fallback guards a
    # NULL and yields the same age the backfill would have produced.
    out = agent_out(_agent(datetime.now(UTC) - timedelta(days=120)))
    assert out.age_days == 120
    assert out.rotation_due is True


def test_create_and_rotate_paths_set_key_issued_at() -> None:
    src = Path(__file__).resolve().parents[2] / "src" / "mcp_gateway"
    service = (src / "api/agent_service.py").read_text(encoding="utf-8")
    # One issuance block serves both create and rotate.
    assert "agent.key_issued_at = datetime.now(UTC)" in service
    for name in ("api/agents.py", "api/user_agents.py"):
        assert "key_issued_at" not in (src / name).read_text(encoding="utf-8"), name


def test_agent_key_issued_at_column_shape() -> None:
    col = Agent.__table__.c.key_issued_at
    assert col.nullable is True
    assert isinstance(col.type, DateTime)
    assert col.type.timezone is True


def test_migration_0005_adds_and_backfills_key_issued_at() -> None:
    from alembic.config import Config
    from alembic.script import ScriptDirectory

    repo_root = Path(__file__).resolve().parents[2]
    cfg = Config()
    cfg.set_main_option("script_location", str(repo_root / "alembic"))
    script = ScriptDirectory.from_config(cfg)
    # 0006 (T25a catalog revisions) chains above 0005; this test pins 0005's
    # own shape, so assert the current head separately from 0005's revision.
    assert script.get_heads() == ["0009"]
    assert script.get_revision("0008").down_revision == "0007"
    assert script.get_revision("0007").down_revision == "0006"
    assert script.get_revision("0006").down_revision == "0005"
    revision = script.get_revision("0005")
    assert revision is not None
    assert revision.down_revision == "0004"
    source = (repo_root / "alembic" / "versions" / "0005_agent_key_issued_at.py").read_text(
        encoding="utf-8"
    )
    assert 'sa.Column("key_issued_at", sa.DateTime(timezone=True), nullable=True)' in source
    assert "UPDATE agents SET key_issued_at = created_at WHERE key_issued_at IS NULL" in source
    assert 'op.drop_column("agents", "key_issued_at")' in source
