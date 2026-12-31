"""Adoption, ownership and golden-fixture tests for the redaction hook.

The credential-shape rules, recursive value redactor, record filter mechanics
and exemption matching come from the exact-pinned ``quoin-web`` package.
``app.logging_redaction`` keeps only the gateway policy choices: the one
scoped setup-token exemption (exact logger + message template), the host
``RedactionFilter`` default policy and the legacy credential-boundary
restoration (full sensitive-key values to whitespace/``&`` and raw ``?``/``#``
URL userinfo). The golden fixtures pin the host outcomes, including the
intentional shared formatting differences (for example preserving a colon
separator).
"""

from __future__ import annotations

import ast
import json
import logging
import sys
from pathlib import Path

import pytest
import quoin_web

from app import logging_redaction
from app.logging_redaction import (
    BOOTSTRAP_EXEMPTION,
    REDACTION_POLICY,
    RedactionFilter,
    _is_bootstrap_emission,
    redact_text,
    redact_value,
)

SOURCE_ROOT = Path(__file__).resolve().parents[2] / "app"
REDACTION_OWNER = "logging_redaction.py"

#: Package-owned shared rule internals that must never be reimplemented here.
FORBIDDEN_REDACTION_RULES = {
    "_SENSITIVE_KEY",
    "_SENSITIVE_VALUE",
    "_URL_USERINFO",
    "_BEARER",
    "_QUOTED",
    "_QUOTED_SECRET",
    "_AUTH_SCHEME_LINE",
    "_HEADER_KEY_VALUE",
    "_KEY_VALUE",
    "_redact_quoted",
}

_BOOTSTRAP_LOGGER = "app.auth.bootstrap"
_BOOTSTRAP_TEMPLATE = (
    "First-admin setup token minted (single-use); enter it in the setup wizard: setup_token=%s"
)


def _defined_names(tree: ast.Module) -> set[str]:
    """Names bound at module scope by def/class/assignment nodes."""
    names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            names.add(node.name)
        elif isinstance(node, ast.Assign):
            for target in node.targets:
                if isinstance(target, ast.Name):
                    names.add(target.id)
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            names.add(node.target.id)
    return names


def _resolved_imports(path: Path) -> set[str]:
    """Every import target in one file, `module.name` for from-imports."""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    resolved: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            resolved.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            module = "." * node.level + (node.module or "")
            if module:
                resolved.add(module)
            for alias in node.names:
                resolved.add(f"{module}.{alias.name}" if module else alias.name)
    return resolved


def test_redaction_rules_live_only_in_shared_quoin_web() -> None:
    owners: dict[str, set[str]] = {}
    for path in sorted(SOURCE_ROOT.rglob("*.py")):
        defined = _defined_names(ast.parse(path.read_text(encoding="utf-8")))
        owned = defined & FORBIDDEN_REDACTION_RULES
        if owned:
            owners.setdefault(path.name, set()).update(owned)

    assert owners == {}


def test_logging_redaction_uses_shared_quoin_web_primitives() -> None:
    assert logging_redaction.RESERVED is quoin_web.RESERVED
    assert issubclass(RedactionFilter, quoin_web.RedactionFilter)
    assert issubclass(quoin_web.RedactionFilter, logging.Filter)
    assert isinstance(REDACTION_POLICY, quoin_web.RedactionPolicy)
    assert type(REDACTION_POLICY).__name__ == "_GatewayRedactionPolicy"
    assert REDACTION_POLICY.placeholder == quoin_web.DEFAULT_PLACEHOLDER == "[REDACTED]"
    assert isinstance(BOOTSTRAP_EXEMPTION, quoin_web.LogExemption)
    assert REDACTION_POLICY.exemptions == (BOOTSTRAP_EXEMPTION,)
    # Host wrappers delegate to the shared policy with the host policy object.
    source = (SOURCE_ROOT / REDACTION_OWNER).read_text(encoding="utf-8")
    assert "from quoin_web import redact_text as _shared_redact_text" in source
    assert "from quoin_web import redact_value as _shared_redact_value" in source
    assert "def _redact_quoted" not in source


def test_logging_redaction_has_no_local_rules_and_no_app_imports() -> None:
    imports = _resolved_imports(SOURCE_ROOT / REDACTION_OWNER)

    assert not {name for name in imports if name == "app" or name.startswith("app.")}, imports
    assert any(name == "quoin_web" or name.startswith("quoin_web.") for name in imports)
    roots = {name.split(".")[0] for name in imports}
    assert roots <= set(sys.stdlib_module_names) | {"quoin_web"}, roots


def test_logging_config_reexports_the_public_hook() -> None:
    from app import logging_config

    assert logging_config.redact_text is logging_redaction.redact_text
    assert logging_config.redact_value is logging_redaction.redact_value
    assert logging_config.RedactionFilter is logging_redaction.RedactionFilter
    assert logging_config.RESERVED is logging_redaction.RESERVED
    assert logging_config.REDACTION_POLICY is logging_redaction.REDACTION_POLICY


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        (
            "connect postgres://user:hunter2@db/app",
            "connect postgres://user:[REDACTED]@db/app",
        ),
        ("Bearer sk-live-abc.DEF_123", "Bearer [REDACTED]"),
        ("password=hunter2 user=alice", "password=[REDACTED] user=alice"),
        # Shared quoin-web preserves the key separator (previously normalized
        # to "=" by the local implementation); the value is still redacted.
        ("api_key: abc123", "api_key: [REDACTED]"),
        ("short 'identifier' stays", "short 'identifier' stays"),
        ("request handled in 12ms", "request handled in 12ms"),
        ("Authorization: Bearer sk-live-abc.DEF_123", "Authorization: [REDACTED]"),
        ("Cookie: session=abc123", "Cookie: [REDACTED]"),
    ],
)
def test_redact_text_golden(raw: str, expected: str) -> None:
    assert redact_text(raw) == expected


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        # Host boundary: complete sensitive-key value until whitespace or "&"
        # (quoin-web 0.1.0 stops at comma/semicolon/quotes).
        ("token=abc,def", "token=[REDACTED]"),
        ("password=o'brien", "password=[REDACTED]"),
        ("secret=a;b", "secret=[REDACTED]"),
        ("token=a&b", "token=[REDACTED]"),
        ("password=tr0ub4dor&3", "password=[REDACTED]"),
        ("password=hunter2&user=alice", "password=[REDACTED]"),
        ("password=hunter2,xyz;more", "password=[REDACTED]"),
        ("api_key: abc,def", "api_key: [REDACTED]"),
        ('password="two words" trailing', "password=[REDACTED] trailing"),
        ('password="abc"def', "password=[REDACTED]"),
        ("password='abc'def", "password=[REDACTED]"),
        # Raw URL userinfo: "?"/"#" in the password still redacts.
        (
            "postgres://user:pass?word@host/db",
            "postgres://user:[REDACTED]@host/db",
        ),
        (
            "connect postgres://user:p#w@db/app?sslmode=require",
            "connect postgres://user:[REDACTED]@db/app?sslmode=require",
        ),
        # Non-sensitive keys/prose are not over-redacted by the host pre-rule.
        ('note="my token is hunter2",foo', "note=[REDACTED],foo"),
        ('note=hello"world', 'note=hello"world'),
    ],
)
def test_host_policy_restores_legacy_credential_boundaries(raw: str, expected: str) -> None:
    assert redact_text(raw) == expected


def test_host_boundary_restoration_vs_shared_default() -> None:
    # Bump-time ratchet against the quoin-web 0.1.0 default boundaries.
    assert quoin_web.redact_text("token=abc,def") == "token=[REDACTED],def"
    assert quoin_web.redact_text("password=o'brien") == "password=[REDACTED]'brien"
    assert quoin_web.redact_text("secret=a;b") == "secret=[REDACTED];b"
    assert quoin_web.redact_text("token=a&b") == "token=[REDACTED]&b"
    assert redact_text("token=a&b") == "token=[REDACTED]"
    assert quoin_web.redact_text("password=tr0ub4dor&3") == "password=[REDACTED]&3"
    assert redact_text("password=tr0ub4dor&3") == "password=[REDACTED]"
    raw_url = "postgres://user:pass?word@host/db"
    assert "pass?word" in quoin_web.redact_text(raw_url)
    assert redact_text(raw_url) == "postgres://user:[REDACTED]@host/db"
    # Shared 0.1.0 is not idempotent on JSON-like existing placeholders; the
    # host placeholder mask keeps braces intact.
    assert quoin_web.redact_text('{"password":[REDACTED]}') == '{"password":[REDACTED]'
    assert redact_text('{"password":[REDACTED]}') == '{"password":[REDACTED]}'


@pytest.mark.parametrize(
    "raw",
    [
        "token=abc,def",
        "password=o'brien",
        "secret=a;b",
        "token=a&b",
        'password="abc"def',
        'note="my token is hunter2",foo',
        '{"password":"hunter2"}',
        '{"password": "hunter2"}',
        '{"nested":{"api_key":"abc"}}',
        '{"password":[REDACTED]}',
        "password=[REDACTED]",
        "password=[REDACTED]leak",
        "password=[REDACTED],",
        "connect postgres://user:pass?word@host/db",
        "connect postgres://user:[REDACTED]leak@host/db",
        "Authorization: Digest username=x, response=y",
    ],
)
def test_redact_text_is_idempotent_and_filter_formatter_keep_json_braces(raw: str) -> None:
    from app.logging_config import JsonFormatter

    expected = redact_text(raw)
    assert redact_text(expected) == expected

    record = _record("app.test", raw)
    assert RedactionFilter().filter(record) is True
    first = JsonFormatter().format(record)
    assert json.loads(first)["message"] == expected
    assert RedactionFilter().filter(record) is True
    second = JsonFormatter().format(record)
    assert json.loads(second)["message"] == expected


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        # Existing placeholders are preserved only when exact (or followed by
        # safe trailing punctuation); any leaked suffix is re-redacted.
        ("password=[REDACTED]", "password=[REDACTED]"),
        ("password=[REDACTED]leak", "password=[REDACTED]"),
        ("token=[REDACTED]leak", "token=[REDACTED]"),
        ("password=[REDACTED],", "password=[REDACTED],"),
        ("password=[REDACTED],foo", "password=[REDACTED]"),
        ('{"password":[REDACTED]}', '{"password":[REDACTED]}'),
        (
            "connect postgres://user:[REDACTED]@host/db",
            "connect postgres://user:[REDACTED]@host/db",
        ),
        (
            "connect postgres://user:[REDACTED]leak@host/db",
            "connect postgres://user:[REDACTED]@host/db",
        ),
    ],
)
def test_existing_placeholder_guard_redacts_leaked_suffix(raw: str, expected: str) -> None:
    assert redact_text(raw) == expected
    assert redact_text(expected) == expected


def test_redact_text_redacts_quoted_secret() -> None:
    redacted = redact_text('value "my token is hunter2" end')

    assert "hunter2" not in redacted
    assert redacted == "value [REDACTED] end"


def test_redact_value_golden() -> None:
    value = {
        "api_key": "x",
        "note": "token=abc",
        "nested": {"password": "y"},
        "items": ["secret=z"],
        "ok": 3,
    }

    assert redact_value(value) == {
        "api_key": "[REDACTED]",
        "note": "token=[REDACTED]",
        "nested": {"password": "[REDACTED]"},
        "items": ["secret=[REDACTED]"],
        "ok": 3,
    }
    assert redact_value({"note": "password=tr0ub4dor&3"}) == {"note": "password=[REDACTED]"}


def test_redact_value_keeps_container_types_and_scalars() -> None:
    redacted = redact_value(("token=abc", 1, True, None))

    assert isinstance(redacted, tuple)
    assert redacted == ("token=[REDACTED]", 1, True, None)


def _record(name: str, msg: str, args: tuple[object, ...] = ()) -> logging.LogRecord:
    return logging.LogRecord(
        name=name,
        level=logging.WARNING,
        pathname=__file__,
        lineno=1,
        msg=msg,
        args=args,
        exc_info=None,
    )


def test_bootstrap_exemption_unit() -> None:
    assert _is_bootstrap_emission(_record(_BOOTSTRAP_LOGGER, _BOOTSTRAP_TEMPLATE, ("tok",)))
    assert not _is_bootstrap_emission(_record("app.test", _BOOTSTRAP_TEMPLATE, ("tok",)))
    assert not _is_bootstrap_emission(
        _record(_BOOTSTRAP_LOGGER, "setup_token=%s other_token=%s", ("a", "b"))
    )


def test_host_filter_defaults_to_the_bootstrap_policy() -> None:
    # Plain RedactionFilter() (used by tests and dictConfig-style wiring) must
    # keep the host setup-token exemption; an explicit policy can override it.
    exempt = _record(_BOOTSTRAP_LOGGER, _BOOTSTRAP_TEMPLATE, ("tok-bootstrap",))
    assert RedactionFilter().filter(exempt) is True
    assert exempt.getMessage() == (
        "First-admin setup token minted (single-use); enter it in the setup wizard: "
        "setup_token=tok-bootstrap"
    )

    custom = _record("app.test", "password=hunter2")
    assert RedactionFilter().filter(custom) is True
    assert "hunter2" not in custom.getMessage()
    assert custom.getMessage() == "password=[REDACTED]"


def test_host_filter_preserves_trace_and_otel_correlation_fields() -> None:
    record = _record("app.test", "probe token=planted-secret")
    record.trace_id = "token=planted-trace-secret"
    record.otelTraceID = "0af7651916cd43dd8448eb211c80319c"
    record.otelSpanID = "b9c7c989b97918e1"
    record.otelTraceSampled = True
    record.otelServiceName = "token=planted-service-secret"
    assert RedactionFilter().filter(record) is True
    assert record.trace_id == "token=planted-trace-secret"
    assert record.otelServiceName == "token=planted-service-secret"
    assert "planted-trace-secret" not in record.getMessage()
    assert "planted-secret" not in record.getMessage()
