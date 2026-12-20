"""Redaction: credentials never leave the process in tool errors or logs."""

from __future__ import annotations

import pytest

from gateway_admin_mcp import runtime

SECRET = "mcpapi_supersecretvalue"


def test_configured_secret_is_scrubbed() -> None:
    runtime.configure_secrets([SECRET])
    text = runtime.safe_message(RuntimeError(f"request failed for {SECRET}"))
    assert SECRET not in text
    assert "[REDACTED]" in text


@pytest.mark.parametrize(
    "raw",
    [
        "failed with mcpapi_unconfiguredtoken123",
        "failed with mcpk_agentkey123",
        "Authorization: Bearer abc.def.ghi",
        "password=hunter2",
        "token: abc123",
        "postgres://user:secretpw@db.example/gateway",
        "credential='a-very-long-quoted-credential-value'",
    ],
)
def test_credential_shapes_are_scrubbed(raw: str) -> None:
    text = runtime.safe_message(RuntimeError(raw))
    for marker in (
        "mcpapi_unconfiguredtoken123",
        "mcpk_agentkey123",
        "abc.def.ghi",
        "hunter2",
        "abc123",
        "secretpw",
        "a-very-long-quoted-credential-value",
    ):
        assert marker not in text
    assert "[REDACTED]" in text


def test_safe_message_is_bounded() -> None:
    assert len(runtime.safe_message(RuntimeError("x" * 5000))) <= 300


def test_gateway_error_renders_redacted_fields() -> None:
    error = runtime.GatewayAdminMcpError(
        "FORBIDDEN",
        f"denied for {SECRET}",
        problem_code="scope_forbidden",
        blockers=[f"token {SECRET}"],
    )
    assert SECRET not in str(error)
    assert "scope_forbidden" in str(error)


def test_safe_args_hides_sensitive_and_bulk_values() -> None:
    def sample(token: str, password: str, policy: dict, note: str) -> None: ...

    safe = runtime._safe_args(
        sample,
        (),
        {
            "token": "mcpapi_x",
            "password": "hunter2",
            "policy": {"name": "ops", "permissions": [1, 2, 3]},
            "note": "hello",
        },
    )
    assert safe["token"] == "[REDACTED]"
    assert safe["password"] == "[REDACTED]"
    assert safe["policy"].startswith("<dict len=")
    assert safe["note"] == "hello"


def test_safe_args_hides_model_field_values() -> None:
    from mcp_gateway_client.models import PolicyIn

    def sample(policy: PolicyIn) -> None: ...

    safe = runtime._safe_args(
        sample,
        (),
        {
            "policy": PolicyIn(
                name="ops",
                workspace_id=1,
                hitl_webhook_url="https://user:webhook-secret@example.invalid/hook",
            )
        },
    )
    assert safe["policy"] == "<PolicyIn>"
    assert "webhook-secret" not in str(safe)
