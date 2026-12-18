"""Fleet redaction reference: credential-shape rules and the record filter.

This module owns mcp-gateway's redaction policy: the credential-shape
regex constants, the recursive value redactor, the log-record filter and
the one scoped setup-token exemption. It is pure stdlib and imports
nothing from ``mcp_gateway``, so other apps can lift it as a reference
implementation.

``logging_config`` re-exports the public names (``redact_text``,
``redact_value``, ``RedactionFilter``, ``RESERVED``) for the JSON
formatter, handler installation and uvicorn config.
"""

from __future__ import annotations

import logging
import re
from typing import Any

RESERVED = {
    "name",
    "msg",
    "args",
    "levelname",
    "levelno",
    "pathname",
    "filename",
    "module",
    "exc_info",
    "exc_text",
    "stack_info",
    "lineno",
    "funcName",
    "created",
    "msecs",
    "relativeCreated",
    "thread",
    "threadName",
    "processName",
    "process",
    "taskName",
    "message",
    "asctime",
    # Uvicorn's DefaultFormatter rendering hint (extra={"color_message": ...}
    # on its startup lines); not log data.
    "color_message",
}
_OTEL_KEYS = ("otelTraceID", "otelSpanID", "otelTraceSampled", "otelServiceName")
# --- Secret redaction (adapted from dispatch-mcp runtime.safe_message) ---

_SENSITIVE_KEY = re.compile(
    r"(?:^|_)(token|secret|password|passwd|pwd|credential|authorization|api_key|"
    r"access_token|cookie|master_key|database_url)(?:$|_)",
    re.IGNORECASE,
)
_SENSITIVE_VALUE = re.compile(
    r"(?i)([A-Za-z0-9_-]*?(?:token|secret|password|passwd|pwd|credential|"
    r"api_key|access_token|authorization|cookie|session|csrf|master_key|database_url))"
    r"\s*[:=]\s*\S+"
)
_URL_USERINFO = re.compile(r"(?i)\b([a-z][a-z0-9+.-]*://[^/\s:@]+):([^@\s/]+)@")
_BEARER = re.compile(r"(?i)\bBearer\s+[A-Za-z0-9._~+/=-]+")
_QUOTED = re.compile(r"'([^'\\]|\\.)*'|\"([^\"\\]|\\.)*\"")
_QUOTED_SECRET = re.compile(r"(?i)(token|secret|password|passwd|pwd|credential|api_key|bearer)")


def _redact_quoted(match: re.Match[str]) -> str:
    """Redact secret-looking or long quoted literals, keep short identifiers."""
    token = match.group(0)
    inner = token[1:-1]
    if _QUOTED_SECRET.search(inner) or len(inner) > 64:
        return "[REDACTED]"
    return token


def redact_text(text: str) -> str:
    """Strip credential-shaped values from one string of log text."""
    text = _URL_USERINFO.sub(r"\1:[REDACTED]@", text)
    text = _BEARER.sub("Bearer [REDACTED]", text)
    text = _SENSITIVE_VALUE.sub(r"\1=[REDACTED]", text)
    text = _QUOTED.sub(_redact_quoted, text)
    return text


def redact_value(value: Any, key: str | None = None) -> Any:
    """Redact one extra/arg value; a secret-shaped key redacts it wholesale."""
    if key is not None and _SENSITIVE_KEY.search(key):
        return "[REDACTED]"
    if isinstance(value, str):
        return redact_text(value)
    if isinstance(value, dict):
        return {str(k): redact_value(v, str(k)) for k, v in value.items()}
    if isinstance(value, tuple):
        return tuple(redact_value(item) for item in value)
    if isinstance(value, list):
        return [redact_value(item) for item in value]
    if isinstance(value, set):
        return {redact_value(item) for item in value}
    return value


# The ONE scoped redaction exemption: the first-run setup-token emission in
# auth/bootstrap.py ("setup_token=%s" on the mcp_gateway.auth.bootstrap
# logger). Matching is exact on logger name AND message template, so no
# other ``*_token=`` shape rides through.
_BOOTSTRAP_LOGGER = "mcp_gateway.auth.bootstrap"
_BOOTSTRAP_TEMPLATE = (
    "First-admin setup token minted (single-use); enter it in the setup wizard: setup_token=%s"
)


def _is_bootstrap_emission(record: logging.LogRecord) -> bool:
    return record.name == _BOOTSTRAP_LOGGER and record.msg == _BOOTSTRAP_TEMPLATE


class RedactionFilter(logging.Filter):
    """Redact secret-shaped content from the record at the source.

    Covers the record's args plus every caller extra. The message itself
    is redacted by the formatter on the rendered text: redacting the
    template here could consume ``%s`` placeholders and break rendering
    for records that carry args. Exception/stack text is likewise
    redacted at format time.
    """

    def filter(self, record: logging.LogRecord) -> bool:
        if _is_bootstrap_emission(record):
            return True
        if isinstance(record.args, tuple):
            record.args = tuple(redact_value(arg) for arg in record.args)
        elif isinstance(record.args, dict):
            record.args = {str(k): redact_value(v, str(k)) for k, v in record.args.items()}
        if record.exc_text:
            record.exc_text = redact_text(record.exc_text)
        for key, value in list(record.__dict__.items()):
            if (
                key in ("trace_id", "request_id")
                or key in _OTEL_KEYS
                or key in RESERVED
                or key.startswith("_")
            ):
                continue
            record.__dict__[key] = redact_value(value, key)
        return True
