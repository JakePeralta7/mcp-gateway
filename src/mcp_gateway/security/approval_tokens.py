"""One-time HMAC-signed decision tokens for HITL approval callbacks.

The approve/reject endpoints have no session and no API key: the caller is an
external approval system acting on URLs from a webhook payload.  Every link
therefore carries a token bound to ``(approval id, action, expiry, nonce)``,
signed with a server-held key. The key is an encrypted, write-only
``approval_secret`` row in ``app_secrets`` and was generated on first boot when
no value was configured.

Properties:

- *Authentic*: without the key a token cannot be forged, so sequential approval
  ids are no longer enough to approve tool calls.
- *Action-bound*: an approve link cannot be replayed against the reject
  endpoint (or vice versa).
- *Expiring*: the token expires with the approval itself.
- *Single-use*: enforced by the approval's own ``pending`` status transition —
  a second decision on the same approval gets a 409.
- Constant-time signature comparison throughout.
"""

from __future__ import annotations

import hashlib
import hmac
import secrets
import time
from base64 import urlsafe_b64encode
from datetime import datetime

from sqlalchemy.ext.asyncio import AsyncSession

_MAX_TOKEN_LEN = 256


class ApprovalTokenError(Exception):
    """Decision token is invalid.

    ``kind`` maps onto HTTP status: ``expired`` -> 410, everything else 403.
    """

    def __init__(self, kind: str, detail: str) -> None:
        super().__init__(detail)
        self.kind = kind
        self.detail = detail


def _b64url(data: bytes) -> str:
    return urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _sign(key: str, payload: str) -> str:
    mac = hmac.new(key.encode("utf-8"), payload.encode("ascii"), hashlib.sha256)
    return _b64url(mac.digest())


def _signing_key(secret: str) -> str:
    """Return the explicitly injected approval signing key.

    Callers resolve it from their runtime config (request snapshot or
    composition-injected provider); this module never reads a global. Never
    log the value.
    """
    if not secret:
        raise ApprovalTokenError("server", "approval signing key unavailable")
    return secret


async def sign_approval_token(
    db: AsyncSession,
    *,
    secret: str,
    approval_id: int,
    action: str,
    expires_at: datetime,
) -> str:
    """Sign a decision token for one approval link.

    ``expires_at`` should be the approval's own expiry, so the link never
    outlives the pending approval. ``db`` stays for call-site compatibility;
    ``secret`` is the injected signing key.
    """
    key = _signing_key(secret)
    expiry = int(expires_at.timestamp())
    nonce = _b64url(secrets.token_bytes(16))
    payload = f"{approval_id}.{action}.{expiry}.{nonce}"
    return f"{payload}.{_sign(key, payload)}"


async def verify_approval_token(
    db: AsyncSession,
    *,
    secret: str,
    approval_id: int,
    action: str,
    token: str,
) -> None:
    """Validate a decision token. Raises ``ApprovalTokenError`` on failure."""
    if not token or len(token) > _MAX_TOKEN_LEN or not token.isascii():
        raise ApprovalTokenError("malformed", "invalid approval token")

    parts = token.split(".")
    if len(parts) != 5:
        raise ApprovalTokenError("malformed", "invalid approval token")
    raw_id, raw_action, raw_expiry, nonce, sig = parts

    try:
        token_id = int(raw_id)
        expiry = int(raw_expiry)
    except ValueError:
        raise ApprovalTokenError("malformed", "invalid approval token") from None

    if token_id != approval_id or not hmac.compare_digest(
        raw_action.encode("utf-8"), action.encode("utf-8")
    ):
        raise ApprovalTokenError("mismatch", "approval token does not match this action")

    if expiry < int(time.time()):
        raise ApprovalTokenError("expired", "approval token expired")

    payload = f"{token_id}.{raw_action}.{expiry}.{nonce}"
    expected = _sign(_signing_key(secret), payload).encode("ascii")
    supplied = sig.encode("ascii")

    if not hmac.compare_digest(expected, supplied):
        raise ApprovalTokenError("signature", "invalid approval token")
