"""API key / token generation and hashing.

Agent API keys and admin session tokens are high-entropy random strings; we
store only their SHA-256 digest in the database. The raw value is shown to the
operator exactly once (agents) or issued as a cookie (admins).
"""

import base64
import secrets

from quoin_auth import hash_session_token


def _b64url(bytes_len: int) -> str:
    return base64.urlsafe_b64encode(secrets.token_bytes(bytes_len)).rstrip(b"=").decode()


def generate_agent_api_key(prefix: str) -> str:
    """New agent API key; ``prefix`` is the configured key prefix."""
    return f"{prefix}{_b64url(32)}"


def hash_token(raw: str) -> str:
    """The SHA-256 hex digest stored in place of a raw token."""
    return hash_session_token(raw)


def key_prefix(raw: str) -> str:
    """Short human-readable prefix for display (e.g. mcpk_Ab3Xq9)."""
    return raw[:12]
