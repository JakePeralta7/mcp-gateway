"""First-admin bootstrap service: DB-backed setup token and atomic claim.

The API handler (``POST /api/admin/bootstrap``) and the operator CLI
(``python -m mcp_gateway.cli create-admin``) share this module so the claim
semantics exist exactly once:

* minting (:func:`ensure_setup_token_minted`, called from the app lifespan)
  and claiming (:func:`create_first_admin`) run under the same
  transaction-scoped Postgres advisory lock, so mint and claim can never
  interleave across replicas;
* the token is a high-entropy CSPRNG value from the shared ``quoin-auth``
  package (EAB-1), stored only as its SHA-256 hash in the ``setup_state``
  singleton (fast hash is acceptable for a high-entropy secret) and verified
  in constant time;
* failed presentations increment ``setup_state.attempts`` to a global budget
  of :data:`SETUP_TOKEN_MAX_ATTEMPTS`; reaching the budget clears the hash.
  Every startup also rotates the token while bootstrap is pending (see
  :func:`ensure_setup_token_minted`), so a restart always mints fresh and
  resets the budget. The increment is committed in its own
  transaction *before* the caller fails the request — raising inside the
  claim transaction would roll the increment back and the budget would
  never spend down. Success clears hash and attempts atomically in the
  claim transaction.

The caller passes a session with no transaction already begun (the API
dependency session and fresh lifespan/CLI sessions qualify).
"""

from __future__ import annotations

import logging
from typing import cast

from quoin_auth import MAX_SETUP_ATTEMPTS, SetupTokenPolicy, SetupTokenState
from quoin_auth import hash_setup_token as _hash_setup_token
from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from mcp_gateway.auth.passwords import hash_password, validate_new_admin_password
from mcp_gateway.db.models import AdminUser, SetupState

logger = logging.getLogger(__name__)

# First-admin mint/claim must be atomic across replicas: concurrent
# attempts must never interleave a mint with a claim, or both create an
# admin. A transaction-scoped advisory lock serializes both without
# needing a row lock on a possibly-absent singleton. (Minting still
# rotates on every boot — see ensure_setup_token_minted.)
BOOTSTRAP_LOCK_KEY = 0x4D43505F424F4F54  # "MCP_BOOT" (fits in int64)

SETUP_TOKEN_MAX_ATTEMPTS = MAX_SETUP_ATTEMPTS
SETUP_STATE_ID = 1

# Host policy object: the shared state machine, but the DB adapter below owns
# persistence, the advisory lock, rotation and the committed attempt increment.
_SETUP_POLICY = SetupTokenPolicy(SETUP_TOKEN_MAX_ATTEMPTS)


class AlreadyBootstrappedError(RuntimeError):
    """An admin user already exists; first-admin creation is closed."""


class InvalidSetupTokenError(RuntimeError):
    """The presented setup token was missing, wrong, or already spent."""

    def __init__(self, *, attempts: int, exhausted: bool) -> None:
        super().__init__("invalid setup token")
        self.attempts = attempts
        self.exhausted = exhausted


def hash_setup_token(raw_token: str) -> str:
    """SHA-256 digest for a setup token (shared implementation)."""
    return _hash_setup_token(raw_token)


def _setup_state_view(state: SetupState) -> SetupTokenState:
    """The policy's view of a row; it only reads token_hash and attempts."""
    return cast(SetupTokenState, state)


def _token_matches(state: SetupState | None, raw_token: str | None) -> bool:
    if state is None or not raw_token:
        return False
    return _SETUP_POLICY.verify(_setup_state_view(state), raw_token)


async def _acquire_bootstrap_lock(db: AsyncSession) -> None:
    await db.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": BOOTSTRAP_LOCK_KEY})


async def ensure_setup_token_minted(db: AsyncSession) -> str | None:
    """Rotate-mint a fresh setup token on every startup while pending.

    Returns the plaintext token only when this call minted it (logged
    below, after commit); returns ``None`` when an admin already exists.
    While no admin exists every call generates a fresh token, replaces
    the stored hash, and resets ``attempts`` to 0 — so a token from a
    previous boot is dead after a restart and the ``setup_token=`` line
    from the *latest* boot is the authoritative one. Logs from earlier
    boots must not be reused.

    The session must not be in a transaction; this function owns it.
    """
    minted: str | None = None
    async with db.begin():
        await _acquire_bootstrap_lock(db)
        count = (await db.execute(select(func.count(AdminUser.id)))).scalar_one()
        if count > 0:
            return None
        # Multi-replica caveat: each replica boot rotates the token under
        # the advisory lock (no further cross-replica coordination), so
        # the last boot's log line wins and earlier replicas' tokens die.
        # Single-instance is the supported topology for first-admin
        # setup; operators must read the token from the newest boot.
        state = await db.get(SetupState, SETUP_STATE_ID)
        if state is None:
            state = SetupState(id=SETUP_STATE_ID, token_hash=None, attempts=0)
            db.add(state)
        if _SETUP_POLICY.should_mint(_setup_state_view(state), rotate=True):
            minted = _SETUP_POLICY.mint(_setup_state_view(state))
    # Log only after the mint transaction commits, and only here: the
    # plaintext token appears in logs exactly once (plus this return value
    # for direct in-process callers/tests).
    if minted is not None:
        logger.warning(
            "First-admin setup token minted (single-use); enter it in the "
            "setup wizard: setup_token=%s",
            minted,
        )
    return minted


async def create_first_admin(
    db: AsyncSession,
    *,
    username: str,
    password: str,
    setup_token: str | None,
    via_cli: bool = False,
) -> AdminUser:
    """Create the first admin under the bootstrap advisory lock.

    With ``via_cli=False`` (the HTTP path) a valid live setup token is
    required. ``via_cli=True`` is the operator-CLI recovery path: host-exec
    access is the authorization, so the token check is bypassed — but the
    claim is otherwise identical and success clears the token state,
    closing the HTTP setup path. Never expose the CLI path over HTTP.

    Raises ``AlreadyBootstrappedError`` (claim taken), ``ValueError``
    (username/password policy), or ``InvalidSetupTokenError`` (token
    rejected; the attempt increment is already committed).
    """
    validate_new_admin_password(password)
    cleaned = username.strip()
    if not cleaned or any(ch.isspace() for ch in cleaned):
        raise ValueError("username must not be empty or contain spaces")
    if len(cleaned) > 100:
        raise ValueError("username must be 100 characters or fewer")

    created: AdminUser | None = None
    rejection: InvalidSetupTokenError | None = None
    async with db.begin():
        await _acquire_bootstrap_lock(db)
        count = (await db.execute(select(func.count(AdminUser.id)))).scalar_one()
        if count > 0:
            raise AlreadyBootstrappedError("an admin user already exists")

        state = await db.get(SetupState, SETUP_STATE_ID)
        if not via_cli and not _token_matches(state, setup_token):
            # Spend one attempt and COMMIT it by exiting the transaction
            # normally; raising here would roll the increment back and the
            # budget would never deplete (the rollback trap). The caller
            # fails the request after this block.
            if state is None:
                state = SetupState(id=SETUP_STATE_ID, token_hash=None, attempts=0)
                db.add(state)
            if state.attempts >= _SETUP_POLICY.max_attempts:
                # The gateway's persisted counter keeps incrementing past the
                # budget (an existing e2e contract); the shared policy by
                # design stops at the budget, so only that boundary stays here.
                state.attempts += 1
                state.token_hash = None
            else:
                _SETUP_POLICY.record_failure(_setup_state_view(state))
            attempts = state.attempts
            exhausted = attempts >= _SETUP_POLICY.max_attempts
            logger.warning(
                "setup token rejected (attempt %d/%d, exhausted=%s)",
                attempts,
                SETUP_TOKEN_MAX_ATTEMPTS,
                exhausted,
            )
            rejection = InvalidSetupTokenError(attempts=attempts, exhausted=exhausted)
        else:
            user = AdminUser(username=cleaned, password_hash=hash_password(password))
            db.add(user)
            await db.flush()
            await db.refresh(user)
            # Success spends the token atomically with the claim: the same
            # transaction that creates the admin clears hash + attempts.
            if state is not None:
                state.token_hash = None
                state.attempts = 0
            # Detach so callers can read attributes after commit regardless
            # of the session factory's expire_on_commit setting.
            db.expunge(user)
            created = user

    if rejection is not None:
        raise rejection
    assert created is not None  # the claim branch always sets it
    return created
