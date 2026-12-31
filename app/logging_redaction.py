"""Host redaction policy built on the shared ``quoin-web`` implementation.

The credential-shape rules, recursive value redactor, log-record filter and
one-time bootstrap exemption mechanics all come from the exact-pinned
``quoin-web`` package. This module keeps only the gateway's policy choices:

* the one scoped setup-token exemption for the first-admin emission
  (``setup_token=%s`` on logger ``app.auth.bootstrap``,
  ``auth/bootstrap.py``), expressed as a shared :class:`LogExemption` exact on
  logger name and message template. The operator retrieves the token by
  grepping the logs, and it rotates per boot and dies once setup completes;
  every other ``*_token=`` shape is redacted. Tests pin both directions;
* the host :class:`RedactionFilter` default policy so plain
  ``RedactionFilter()`` / dictConfig construction always applies that
  exemption;
* legacy credential-boundary restoration on top of the shared rules.

``logging_config`` re-exports the public names (``redact_text``,
``redact_value``, ``RedactionFilter``, ``RESERVED``, ``REDACTION_POLICY``) for
the JSON formatter, handler installation and uvicorn config.
"""

from __future__ import annotations

import logging
import re
from typing import Any

from quoin_web import RESERVED as RESERVED
from quoin_web import LogExemption, RedactionPolicy
from quoin_web import RedactionFilter as SharedRedactionFilter
from quoin_web import redact_text as _shared_redact_text
from quoin_web import redact_value as _shared_redact_value

__all__ = [
    "BOOTSTRAP_EXEMPTION",
    "REDACTION_POLICY",
    "RESERVED",
    "LogExemption",
    "RedactionFilter",
    "RedactionPolicy",
    "_is_bootstrap_emission",
    "redact_text",
    "redact_value",
]

# The ONE scoped redaction exemption: the first-run setup-token emission in
# auth/bootstrap.py ("setup_token=%s" on the app.auth.bootstrap logger).
# Matching is exact on logger name AND message template, so no other
# ``*_token=`` shape rides through.
_BOOTSTRAP_LOGGER = "app.auth.bootstrap"
_BOOTSTRAP_TEMPLATE = (
    "First-admin setup token minted (single-use); enter it in the setup wizard: setup_token=%s"
)

BOOTSTRAP_EXEMPTION = LogExemption(
    logger_name=_BOOTSTRAP_LOGGER,
    message_template=_BOOTSTRAP_TEMPLATE,
)

# Legacy host credential boundaries restored before the shared pass.
# quoin-web 0.1.0's unquoted key/value rule stops at comma/semicolon/quotes/&
# (leaving a suffix unredacted) and its URL-userinfo password excludes raw
# ``?``/``#`` (leaving the whole userinfo unredacted). Its public
# RedactionRule replacement is literal-only (no capture-group preservation), so
# the host policy extends the public ``redact_text`` hook with
# sensitive-key-scoped pre-rules; the value extends through ``&``/punctuation
# to the next whitespace (the legacy ``\S+`` boundary). Existing placeholders
# are masked across the shared pass so repeated redaction is idempotent while a
# leaked suffix after a placeholder is still redacted.
_HOST_SENSITIVE_KEY = (
    r"(?:token|secret|password|passwd|pwd|credential|authorization|"
    r"api[_-]?key|access[_-]?token|cookie|session|csrf|master[_-]?key|"
    r"database[_-]?url|private[_-]?key)"
)
_HOST_KEY_VALUE = re.compile(
    rf"(?i)(?P<prefix>"
    rf"(?<![A-Za-z0-9_.-])[A-Za-z0-9_.-]*?{_HOST_SENSITIVE_KEY}[A-Za-z0-9_.-]*"
    rf"\s*[:=]\s*)"
    rf"(?P<value>(?:\"(?:\\.|[^\"\\])*\"|'(?:\\.|[^'\\])*'|\S)\S*)"
)
_LEGACY_URL_USERINFO = re.compile(r"(?i)\b([a-z][a-z0-9+.-]*://[^/\s:@]+):([^@\s/]+)@")
#: Trailing punctuation that may safely follow an existing placeholder (for
#: example JSON closers/delimiters) without counting as leaked value text.
_SAFE_PLACEHOLDER_SUFFIX = frozenset(".,;:!?)]}\"'")


def _existing_placeholder(value: str, sentinel: str) -> bool:
    """Preserve only an exact placeholder plus optional safe punctuation."""
    if value == sentinel:
        return True
    if not value.startswith(sentinel):
        return False
    return all(char in _SAFE_PLACEHOLDER_SUFFIX for char in value[len(sentinel) :])


class _GatewayRedactionPolicy(RedactionPolicy):
    """Shared policy plus the gateway's legacy credential-shape boundaries.

    The shared pass still owns quoted-key, header/auth-line and expanded
    vocabulary rules; the host pre-rules restore the old sensitive-key value
    boundary (through ``&``/quotes/punctuation to the next whitespace) and raw
    ``?``/``#`` URL-userinfo coverage. Existing placeholders are masked across
    the shared pass only when nothing but safe trailing punctuation remains
    after them, so repeated redaction (record filter then JSON formatter, or
    repeated direct calls) is idempotent, JSON braces/brackets stay intact and
    a leaked ``[REDACTED]`` suffix is redacted. Regression tests pin both the
    restored boundaries and the package-default differences for bump-time
    review.
    """

    def redact_text(self, text: str) -> str:
        sentinel_prefix = ",__QOIN_PLACEHOLDER_"
        while sentinel_prefix in text:
            sentinel_prefix = "," + sentinel_prefix + "_"
        sentinel = sentinel_prefix + "0"
        masked = text.replace(self.placeholder, sentinel)

        def replace_key_value(match: re.Match[str]) -> str:
            if _existing_placeholder(match.group("value"), sentinel):
                return match.group(0)
            return match.group("prefix") + sentinel

        def replace_url_userinfo(match: re.Match[str]) -> str:
            if _existing_placeholder(match.group(2), sentinel):
                return match.group(0)
            return f"{match.group(1)}:{sentinel}@"

        masked = _HOST_KEY_VALUE.sub(replace_key_value, masked)
        masked = _LEGACY_URL_USERINFO.sub(replace_url_userinfo, masked)
        return super().redact_text(masked).replace(sentinel, self.placeholder)


#: Host policy: shared safe defaults, the restored legacy credential
#: boundaries and the exact setup-token exemption. The shared exemption
#: protects only the emitted token field; arguments, extras, exception and
#: stack text remain redacted.
REDACTION_POLICY = _GatewayRedactionPolicy(exemptions=(BOOTSTRAP_EXEMPTION,))

#: Trace/OTEL identifiers are correlation fields, not caller secrets; keep
#: their stamped values verbatim (the shared filter already exempts
#: ``request_id``).
_PROTECTED_RECORD_KEYS = (
    "trace_id",
    "otelTraceID",
    "otelSpanID",
    "otelTraceSampled",
    "otelServiceName",
)


def redact_text(text: str) -> str:
    """Strip credential-shaped values from one string of log text."""
    return _shared_redact_text(text, policy=REDACTION_POLICY)


def redact_value(value: Any, key: str | None = None) -> Any:
    """Redact one extra/arg value; a secret-shaped key redacts it wholesale."""
    return _shared_redact_value(value, key, policy=REDACTION_POLICY)


def _is_bootstrap_emission(record: logging.LogRecord) -> bool:
    """True only for the exact bootstrap logger + setup-token template pair."""
    return BOOTSTRAP_EXEMPTION.matches(record)


class RedactionFilter(SharedRedactionFilter):
    """Gateway filter defaulting to the host policy (with bootstrap exemption).

    The shared filter does the work: argument/extras/``exc_text``/message
    redaction at the source, with an exemption keeping only the protected
    message field. Trace/OTEL correlation fields are preserved verbatim.
    """

    def __init__(self, name: str = "", *, policy: RedactionPolicy = REDACTION_POLICY) -> None:
        super().__init__(name, policy=policy)

    def filter(self, record: logging.LogRecord) -> bool:
        preserved = {
            key: record.__dict__[key] for key in _PROTECTED_RECORD_KEYS if key in record.__dict__
        }
        result = super().filter(record)
        for key, value in preserved.items():
            record.__dict__[key] = value
        return result
