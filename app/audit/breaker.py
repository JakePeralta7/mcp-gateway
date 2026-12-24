"""Circuit breaker for the ClickHouse audit writer.

Half-open rule: a failed insert stamps the time of the failure and, for
``window_seconds`` afterwards, every insert fast-fails to the spool instead
of paying the ClickHouse timeout again. At the window boundary one caller
may become the single half-open probe: while that probe is in flight all
other callers keep fast-failing, so a still-dead store is not stampeded
with parallel attempts. A successful probe clears the stamp; a failed probe
re-stamps it and restarts the window.

Never lose an audit row: this breaker only decides whether an insert may be
attempted. It never owns, drops or resolves rows - callers spool whatever
they skip, so every row stays durable either in ClickHouse or in the local
spool, and is replayed once the store recovers.

Readiness (``has_failure``) is deliberately stricter than the fast-fail
gate: window expiry alone does not restore it, only a confirmed success
(``note_success``) does, so a sustained outage with no write traffic cannot
flap the readiness leg between window expiry and the next failed probe.

The unit is synchronous and dependency-free (standard library only) so it
can be exercised with an injected clock instead of sleeps.
"""

from __future__ import annotations

import time
from collections.abc import Callable

# How long after a failed insert the breaker fast-fails to the spool without
# attempting ClickHouse. The relay tick has the same cadence, so a spool
# drain is the natural half-open probe.
_BREAKER_WINDOW_SECONDS = 30


class AuditCircuitBreaker:
    """Half-open circuit breaker: fast-fail window, one probe, success reset.

    ``clock`` and ``window_seconds`` are public so tests can inject a fake
    clock or widen the window instead of sleeping.
    """

    def __init__(
        self,
        *,
        window_seconds: float = _BREAKER_WINDOW_SECONDS,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.clock = clock
        self.window_seconds = float(window_seconds)
        self._failure_at: float | None = None
        self._probe_in_flight = False

    @property
    def has_failure(self) -> bool:
        """True while a failure stamp is uncleared (readiness must be unavailable).

        Stays True after the window expires: only :meth:`note_success`
        clears it.
        """
        return self._failure_at is not None

    @property
    def probe_in_flight(self) -> bool:
        """True while the single half-open probe is being attempted."""
        return self._probe_in_flight

    def is_open(self) -> bool:
        """True while inserts must fast-fail to the spool (no CH attempt).

        Open while a probe is in flight, else only inside the window
        (strictly before its boundary: at exactly the window a probe is
        admitted).
        """
        if self._probe_in_flight:
            return True
        if self._failure_at is None:
            return False
        return (self.clock() - self._failure_at) < self.window_seconds

    def stamp_failure(self) -> None:
        """Record a ClickHouse failure at the current clock time."""
        self._failure_at = self.clock()

    def note_success(self) -> None:
        """Clear the failure stamp and any probe: the store is healthy again."""
        self._failure_at = None
        self._probe_in_flight = False

    def begin_probe(self) -> bool:
        """Become the half-open probe; True iff a failure stamp admitted it.

        Sets the in-flight flag with no intervening await, so concurrent
        callers keep seeing ``is_open()`` True.
        """
        if self._failure_at is None:
            return False
        self._probe_in_flight = True
        return True

    def end_probe(self) -> None:
        """Clear the in-flight flag (idempotent); the stamp is untouched.

        A failed probe keeps its (re-stamped) failure; a successful probe has
        already cleared everything through :meth:`note_success`.
        """
        self._probe_in_flight = False
