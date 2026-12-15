"""Crash-safe per-replica JSONL spool for audit rows that failed to reach ClickHouse.

When a ClickHouse insert fails the row is appended to this replica's spool
file. The background relay *renames* the file to ``.draining-<uuid>`` before
replay, so writes arriving during a drain go to a fresh active file.

Drain is streaming and batched:

* The draining file is read line-by-line in chunks of ``_CHUNK_ROWS``; chunk
  ids are dedup-checked against ClickHouse with one ``IN`` query per chunk
  (``_existing_ids``), so replay is O(chunks) queries instead of one full
  table scan per row. Ids inserted earlier in the same drain are tracked
  in-memory, so a chunk containing the same id twice still inserts once.
* Progress is checkpointed to a ``<draining>.checkpoint.json`` sidecar
  (byte ``offset`` plus the pending poison-row attempt state) every
  ``_CHECKPOINT_EVERY_ROWS`` processed rows, fsynced before proceeding. A
  crash therefore resumes from the last checkpoint; the dedup check is the
  safety net for rows inserted between the last checkpoint and the crash.
  On clean completion/failure-stop the draining file is removed; on failure
  the unprocessed remainder is folded back into the active spool as raw
  lines and the attempt state moves to the ``<spool>.attempts.json``
  sidecar, so poison counting survives both paths.
* Poison rows: a row whose insert keeps failing is retried across drains;
  after ``_POISON_MAX_ATTEMPTS`` failed attempts of the same row (keyed by a
  hash of its raw line, persisted as above) it is appended to
  ``<spool>.dead`` and the drain continues past it instead of blocking
  forever. Malformed JSON lines are counted and skipped immediately.
* Size tracking is incremental (rows/bytes counters updated on append,
  fold-back and compaction; seeded from the existing file at startup), so
  ``size()`` is O(1). A byte cap (``audit_spool_max_mb``, default 100 MiB,
  0 = unbounded) covers the active file plus the ``.dead`` quarantine
  file as one budget (active + draining + dead ≤ cap + one-row slack at
  every enforcement point) and drops the oldest rows when exceeded — see
  ``_enforce_cap_locked`` / ``_enforce_dead_cap_locked``. The .dead file
  is sacrificed first (its budget is what the active/draining segments
  leave unused), so a poison stream cannot grow the spool directory
  without bound.
* Pending-state metrics (events/bytes/oldest-age gauges) are published from
  the same incremental counters at mutation seams and on the relay tick via
  ``publish_pending()``; a ``/metrics`` scrape never scans the spool. The
  oldest-pending instant is tracked per segment (active file and in-flight
  draining file) from the row ``ts`` (falling back to append time / file
  mtime at seeding), so age is O(1) as well.

Leftover ``.draining-<uuid>`` files from a crash are recovered at startup
and on every drain tick: rows before the checkpoint offset are skipped,
the remainder is folded back into the active spool.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import threading
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any
from uuid import uuid4

try:  # POSIX only; Windows dev hosts have no fcntl (production is Linux).
    import fcntl as _fcntl_module
except ImportError:  # pragma: no cover - exercised on Windows dev machines
    _fcntl_module = None  # type: ignore[assignment]

from mcp_gateway.metrics import (
    record_audit_spool_bad_line,
    record_audit_spool_dead_dropped,
    record_audit_spool_dropped,
    record_audit_spool_quarantined,
    record_audit_spool_replay_failure,
    record_audit_spool_replay_success,
    record_audit_spool_write_failure,
    set_audit_spool_state,
)

if TYPE_CHECKING:
    from mcp_gateway.audit.clickhouse import ClickHouseAuditWriter

# Duck-type the POSIX-only module at this guard site: mypy's Windows typeshed
# has no ``fcntl.flock``/``LOCK_*`` attributes, while a platform-specific
# ``type: ignore`` would be unused (and rejected) on Linux. ``Any`` here is
# scoped to this one import; every use is behind the ``fcntl is None`` guard.
fcntl: Any = _fcntl_module

logger = logging.getLogger(__name__)

# Rows read per dedup-check batch (one IN query per chunk).
_CHUNK_ROWS = 500
# Fsync the byte-offset checkpoint after this many processed rows.
_CHECKPOINT_EVERY_ROWS = 100
# Failed drain attempts of the same row before it is quarantined to .dead.
_POISON_MAX_ATTEMPTS = 5
# After a cap-triggered compaction, keep at most this fraction of the cap so
# compaction does not run on every subsequent append.
_CAP_TARGET_FRACTION = 0.5

_CHECKPOINT_SUFFIX = ".checkpoint.json"


@dataclass(frozen=True)
class SpoolPending:
    """Cached spool-pending snapshot (events/bytes/oldest age), all cheap counters."""

    pending_events: int
    pending_bytes: int
    oldest_age_seconds: float


def _ts_epoch(value: object) -> float | None:
    """Epoch seconds for a spool row ``ts`` value, or None when unparsable."""
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    moment: datetime | None = None
    if isinstance(value, datetime):
        moment = value
    elif isinstance(value, str):
        text = value.strip()
        if not text:
            return None
        try:
            return float(text)
        except ValueError:
            pass
        try:
            moment = datetime.fromisoformat(text.replace("Z", "+00:00"))
        except ValueError:
            return None
    if moment is None:
        return None
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=UTC)
    return moment.timestamp()


def _safe_metrics(fn: Callable[..., None], *args: object) -> None:
    """Emit one spool metric; failures are swallowed so metrics never break writes."""
    try:
        fn(*args)
    except Exception:  # noqa: BLE001 - observability must not fail the write path
        logger.debug("audit_spool_metrics_failed", exc_info=True)


def canonical_uuid(value: object) -> str | None:
    """Canonical string form of *value* as a UUID, or None if it is not one.

    Spool ids and ClickHouse ids must be compared in canonical form: a
    non-canonical spelling (uppercase, braced) of an id already in
    ClickHouse would otherwise miss the dedup set and be re-inserted.
    """
    try:
        return str(uuid.UUID(str(value)))
    except TypeError, ValueError:
        return None


def _open_private(path: Path, *, append: bool, binary: bool = False):
    """Open a spool file owner-only (0600) where the platform supports modes.

    ``os.open`` applies the mode at creation; the best-effort chmod also
    tightens a pre-existing spool file left over from an older deployment.
    On Windows the mode bits are largely ignored and this degrades to a
    plain open.
    """
    flags = os.O_WRONLY | os.O_CREAT | (os.O_APPEND if append else os.O_TRUNC)
    fd = os.open(path, flags, 0o600)
    try:
        os.chmod(path, 0o600)
    except OSError:
        logger.debug("audit_spool_file_chmod_failed", exc_info=True)
    mode = "ab" if binary else ("a" if append else "w")
    return os.fdopen(fd, mode)


# -- cross-process spool lock ----------------------------------------------
#
# Two replicas accidentally sharing a REPLICA_ID would otherwise append to
# (and drain) the same spool file concurrently: the in-process threading
# lock cannot stop that, so SpoolRelay takes an exclusive non-blocking
# flock on a ``<spool>.lock`` sibling at startup and holds the fd for the
# relay's life. Contention fails fast and loud, surfacing the duplicate
# identity immediately. (A sibling lockfile is used rather than the spool
# file itself because drains rename the spool file aside.)
#
# Same-process relays on one path (tests, writer reopen) share the lock via
# a refcounted module registry — flock conflicts between separate open file
# descriptions even within one process, which would false-positive there.
_LOCK_REGISTRY: dict[str, tuple[int | None, int]] = {}
_LOCK_REGISTRY_LOCK = threading.Lock()


def _spool_lock_path(spool_path: Path) -> Path:
    return spool_path.with_name(spool_path.name + ".lock")


def _acquire_spool_lock(spool_path: Path) -> tuple[str, int | None]:
    """Take the cross-process lock for ``spool_path``; return (registry key, fd).

    Raises ``RuntimeError`` when another process holds the lock. On platforms
    without ``fcntl`` (Windows dev) this is a no-op with a debug log.
    """
    lock_path = _spool_lock_path(spool_path)
    key = str(lock_path.resolve())
    with _LOCK_REGISTRY_LOCK:
        existing = _LOCK_REGISTRY.get(key)
        if existing is not None:
            fd, refs = existing
            _LOCK_REGISTRY[key] = (fd, refs + 1)
            return key, fd
        if fcntl is None:
            logger.debug("audit_spool_flock_unavailable_no_fcntl", extra={"file": lock_path.name})
            _LOCK_REGISTRY[key] = (None, 1)
            return key, None
        fd = os.open(lock_path, os.O_CREAT | os.O_RDWR, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            os.close(fd)
            raise RuntimeError(
                f"audit spool lock {lock_path} is held by another process; "
                "a duplicate MCP_GATEWAY_REPLICA_ID (or a second gateway "
                "process sharing this spool) would corrupt the spool — "
                "shutting down fail-fast"
            ) from exc
        except OSError:
            # Filesystem without flock support etc.: degrade loudly to the
            # process-local lock rather than refusing to start at all.
            os.close(fd)
            logger.warning(
                "audit_spool_flock_unavailable_degraded",
                extra={"file": lock_path.name},
                exc_info=True,
            )
            _LOCK_REGISTRY[key] = (None, 1)
            return key, None
        _LOCK_REGISTRY[key] = (fd, 1)
        return key, fd


def _release_spool_lock(key: str) -> None:
    with _LOCK_REGISTRY_LOCK:
        entry = _LOCK_REGISTRY.get(key)
        if entry is None:
            return
        fd, refs = entry
        if refs > 1:
            _LOCK_REGISTRY[key] = (fd, refs - 1)
            return
        _LOCK_REGISTRY.pop(key, None)
        if fd is not None and fcntl is not None:
            try:
                fcntl.flock(fd, fcntl.LOCK_UN)
            except OSError:
                logger.debug("audit_spool_flock_unlock_failed", exc_info=True)
            os.close(fd)


def _fsync_dir(path: Path) -> None:
    """Best-effort fsync of a directory so a rename/replace inside it sticks."""
    try:
        fd = os.open(path, os.O_RDONLY)
    except OSError:
        return
    try:
        os.fsync(fd)
    except OSError:
        pass
    finally:
        os.close(fd)


class SpoolRelay:
    """Writes failed audit inserts to a JSONL file; replays them in the background."""

    def __init__(
        self, path: Path, *, max_bytes: int = 0, clock: Callable[[], float] | None = None
    ) -> None:
        self._path = path
        self._max_bytes = max(0, int(max_bytes))
        # Wall clock for oldest-pending age (injectable for tests).
        self._clock: Callable[[], float] = clock or time.time
        # Oldest-pending instants per segment; None when that segment is empty.
        self._active_since: float | None = None
        self._draining_path: Path | None = None
        self._draining_since: float | None = None
        self._draining_rows = 0
        self._draining_bytes = 0
        parent_existed = self._path.parent.exists()
        self._path.parent.mkdir(parents=True, exist_ok=True)
        if not parent_existed:
            # Spool rows can carry full tool arguments, so a spool directory
            # we create is private (0700). An existing directory (e.g. a
            # mounted volume, or the shared OS temp dir fallback in main) is
            # left alone — tightening it could break co-tenants.
            try:
                os.chmod(self._path.parent, 0o700)
            except OSError:
                logger.debug("audit_spool_dir_chmod_failed", exc_info=True)
        self._lock = threading.Lock()
        # Cross-process exclusivity (see _acquire_spool_lock): fail fast here,
        # before counting/recovery touches the file, if another replica
        # process already owns this spool.
        self._spool_lock_key, self._spool_lock_fd = _acquire_spool_lock(path)
        self._lock_released = False
        self._malformed_lines_total = 0
        self._active_rows, self._active_bytes, first_epoch = self._count_active()
        try:
            self._dead_bytes = self._dead_path().stat().st_size
        except OSError:
            self._dead_bytes = 0
        if self._active_rows > 0:
            self._active_since = first_epoch if first_epoch is not None else self._clock()
        self.recover_inflight()
        self.publish_pending()

    def close(self) -> None:
        """Release the cross-process spool lock (idempotent)."""
        if self._lock_released:
            return
        self._lock_released = True
        _release_spool_lock(self._spool_lock_key)

    @property
    def malformed_lines_total(self) -> int:
        """Malformed JSON lines skipped during drains of this relay."""
        return self._malformed_lines_total

    # -- basic file operations --------------------------------------------

    def write(self, row: dict) -> bool:
        """Append one row to the spool file; return True only if it was persisted."""
        try:
            with self._lock:
                self._append_rows_locked([row])
        except Exception:
            logger.exception("audit_spool_write_failed")
            _safe_metrics(record_audit_spool_write_failure)
            self.publish_pending()
            return False
        self.publish_pending()
        return True

    def _append_rows_locked(self, rows: list[dict]) -> None:
        """Append rows to the active spool. Caller must hold ``self._lock``."""
        if not rows:
            return
        was_empty = self._active_rows == 0
        lines = [json.dumps(row, default=str) + "\n" for row in rows]
        with _open_private(self._path, append=True) as fh:
            for line in lines:
                fh.write(line)
            fh.flush()
            os.fsync(fh.fileno())
        self._active_rows += len(lines)
        self._active_bytes += sum(len(line.encode("utf-8")) for line in lines)
        if was_empty:
            first = _ts_epoch(rows[0].get("ts")) if isinstance(rows[0], dict) else None
            self._active_since = first if first is not None else self._clock()
        self._enforce_cap_locked()

    def size(self) -> int:
        """Number of buffered rows in the active file (O(1) counter).

        Rows currently being replayed live in a ``.draining-*`` file and are
        not counted here; ``pending_snapshot()`` is the total-pending view.
        """
        return max(0, self._active_rows)

    def pending_snapshot(self, *, now: float | None = None) -> SpoolPending:
        """Total pending state (active + draining remainder) from O(1) counters.

        Never scans the spool files and never raises: on any unexpected
        counter state it falls back to a zero snapshot. ``now`` overrides
        the clock for age computation (tests).
        """
        try:
            events = max(0, self._active_rows + self._draining_rows)
            total_bytes = max(0, self._active_bytes + self._draining_bytes)
            candidates = [
                stamp for stamp in (self._active_since, self._draining_since) if stamp is not None
            ]
            oldest_age = 0.0
            if events > 0 and candidates:
                moment = self._clock() if now is None else now
                oldest_age = max(0.0, moment - min(candidates))
            return SpoolPending(
                pending_events=events,
                pending_bytes=total_bytes,
                oldest_age_seconds=oldest_age,
            )
        except Exception:  # noqa: BLE001 - a snapshot must never break its caller
            logger.debug("audit_spool_snapshot_failed", exc_info=True)
            return SpoolPending(pending_events=0, pending_bytes=0, oldest_age_seconds=0.0)

    def publish_pending(self) -> SpoolPending:
        """Publish the pending snapshot to the spool gauges; return the snapshot.

        Called at spool mutation seams and on every relay tick (bounded
        periodic recompute, O(1) from counters), so ``/metrics`` scrapes
        stay a registry read. Never raises.
        """
        snapshot = self.pending_snapshot()
        _safe_metrics(
            set_audit_spool_state,
            snapshot.pending_events,
            snapshot.pending_bytes,
            snapshot.oldest_age_seconds,
        )
        return snapshot

    def _note_draining_handled(self, raw: bytes, *, counted_row: bool) -> None:
        """Drop one handled draining line from the pending counters."""
        self._draining_bytes = max(0, self._draining_bytes - len(raw))
        if counted_row:
            self._draining_rows = max(0, self._draining_rows - 1)

    def _first_epoch(self, path: Path, offset: int = 0) -> float | None:
        """Oldest-row epoch in *path* from its first non-blank line at *offset*.

        Reads one line only (bounded); falls back to the file mtime when the
        line carries no parsable ``ts``. Seeding/cap/recovery seams only.
        """
        try:
            with path.open("rb") as fh:
                fh.seek(offset)
                for _ in range(1000):
                    line = fh.readline()
                    if not line:
                        break
                    if not line.strip():
                        continue
                    try:
                        parsed = json.loads(line)
                    except ValueError, UnicodeDecodeError:
                        parsed = None
                    if isinstance(parsed, dict):
                        epoch = _ts_epoch(parsed.get("ts"))
                        if epoch is not None:
                            return epoch
                    break
            return path.stat().st_mtime
        except Exception:  # noqa: BLE001 - seeding falls back to append time
            logger.debug("audit_spool_first_epoch_failed", exc_info=True)
            return None

    def _count_active(self) -> tuple[int, int, float | None]:
        """Seed (rows, bytes, first-row epoch) counters from the active spool."""
        try:
            if not self._path.exists():
                return 0, 0, None
            rows = 0
            first_epoch: float | None = None
            with self._path.open("rb") as fh:
                for line in fh:
                    if line.strip():
                        rows += 1
                        if first_epoch is None:
                            try:
                                parsed = json.loads(line)
                            except ValueError, UnicodeDecodeError:
                                parsed = None
                            if isinstance(parsed, dict):
                                first_epoch = _ts_epoch(parsed.get("ts"))
            if first_epoch is None and rows > 0:
                first_epoch = self._path.stat().st_mtime
            return rows, self._path.stat().st_size, first_epoch
        except Exception:
            logger.debug("audit_spool_count_failed", exc_info=True)
            return 0, 0, None

    # -- byte cap ----------------------------------------------------------

    def _enforce_cap_locked(self) -> None:
        """Drop oldest spooled rows when the active spool exceeds the cap.

        Caller must hold ``self._lock``. Runs only when over cap; compaction
        rewrites the spool keeping the newest rows up to half the cap, so
        appends do not re-trigger it until the spool grows past the cap
        again. Dropping is data loss by design (a long ClickHouse outage
        must not fill the disk): it is logged loudly and counted in
        ``gateway_audit_spool_dropped_total``. Disabled when the cap is 0.
        The ``.dead`` budget is re-enforced after active compaction and
        also when the active file is within cap, because active growth
        shrinks the .dead budget (see ``_enforce_dead_cap_locked``).
        """
        if self._max_bytes <= 0:
            return
        if self._active_bytes <= self._max_bytes:
            self._enforce_dead_cap_locked()
            return
        target = int(self._max_bytes * _CAP_TARGET_FRACTION)
        try:
            with self._path.open("rb") as fh:
                lines = fh.readlines()
        except FileNotFoundError:
            self._active_rows = 0
            self._active_bytes = 0
            self._active_since = None
            self._enforce_dead_cap_locked()
            return
        kept: list[bytes] = []
        kept_bytes = 0
        for line in reversed(lines):
            if kept_bytes + len(line) > target and kept:
                break
            kept.append(line)
            kept_bytes += len(line)
        # Rows dropped = every non-blank line not kept (kept is a suffix).
        dropped_rows = sum(1 for line in lines[: len(lines) - len(kept)] if line.strip())
        tmp = self._path.with_name(self._path.name + ".tmp")
        with _open_private(tmp, append=False, binary=True) as fh:
            for line in reversed(kept):
                fh.write(line if line.endswith(b"\n") else line + b"\n")
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, self._path)
        _fsync_dir(self._path.parent)
        self._active_rows = sum(1 for line in kept if line.strip())
        self._active_bytes = sum(len(line) for line in kept)
        if self._active_rows > 0:
            # The oldest kept row is now the active segment's oldest pending.
            refreshed = self._first_epoch(self._path)
            if refreshed is not None:
                self._active_since = refreshed
        else:
            self._active_since = None
        if dropped_rows:
            _safe_metrics(record_audit_spool_dropped, dropped_rows)
            logger.warning(
                "audit_spool_cap_dropped_oldest",
                extra={"dropped": dropped_rows, "cap_bytes": self._max_bytes},
            )
        self._enforce_dead_cap_locked()

    def _enforce_dead_cap_locked(self) -> None:
        """Drop oldest ``.dead`` rows when the quarantine file exceeds its budget.

        Caller must hold ``self._lock``. The cap is one combined budget for
        the spool directory segments: the .dead budget is what the active
        and draining segments leave unused (``cap - active - draining``,
        floored at 0), so poison rows are sacrificed before real pending
        audit rows. Compaction rewrites .dead keeping the newest rows up
        to half the budget (always at least the newest row), mirroring the
        active compaction. Precise bound after enforcement: active +
        draining + dead <= cap + one row (the newest-line slack a segment
        can exceed its target by). Dropping is logged loudly and counted
        in ``gateway_audit_spool_dead_dropped_total``. Disabled at cap 0.
        """
        if self._max_bytes <= 0:
            return
        reserved = self._active_bytes + self._draining_bytes
        budget = max(0, self._max_bytes - reserved)
        if self._dead_bytes <= budget:
            return
        dead_path = self._dead_path()
        try:
            with dead_path.open("rb") as fh:
                lines = fh.readlines()
        except FileNotFoundError:
            self._dead_bytes = 0
            return
        target = int(budget * _CAP_TARGET_FRACTION)
        kept: list[bytes] = []
        kept_bytes = 0
        for line in reversed(lines):
            if kept_bytes + len(line) > target and kept:
                break
            kept.append(line)
            kept_bytes += len(line)
        dropped_rows = sum(1 for line in lines[: len(lines) - len(kept)] if line.strip())
        tmp = dead_path.with_name(dead_path.name + ".tmp")
        with _open_private(tmp, append=False, binary=True) as fh:
            for line in reversed(kept):
                fh.write(line if line.endswith(b"\n") else line + b"\n")
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, dead_path)
        _fsync_dir(dead_path.parent)
        self._dead_bytes = sum(len(line) for line in kept)
        if dropped_rows:
            _safe_metrics(record_audit_spool_dead_dropped, dropped_rows)
            logger.warning(
                "audit_spool_dead_cap_dropped_oldest",
                extra={
                    "dropped": dropped_rows,
                    "cap_bytes": self._max_bytes,
                    "reserved_bytes": reserved,
                },
            )

    # -- checkpoint / attempts sidecars ------------------------------------

    @staticmethod
    def _checkpoint_path(draining: Path) -> Path:
        return draining.with_name(draining.name + _CHECKPOINT_SUFFIX)

    def _attempts_path(self) -> Path:
        return self._path.with_name(self._path.name + ".attempts.json")

    def _dead_path(self) -> Path:
        return self._path.with_name(self._path.name + ".dead")

    def _write_checkpoint(
        self, draining: Path, *, offset: int, row_key: str | None, attempts: int
    ) -> None:
        """Persist drain progress (byte offset + poison state), fsynced."""
        path = self._checkpoint_path(draining)
        tmp = path.with_name(path.name + ".tmp")
        payload = json.dumps({"offset": offset, "row_key": row_key, "attempts": attempts})
        with _open_private(tmp, append=False) as fh:
            fh.write(payload)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)
        _fsync_dir(draining.parent)

    def _read_checkpoint(self, draining: Path) -> tuple[int, str | None, int]:
        """Return (offset, row_key, attempts) from the checkpoint, or defaults."""
        try:
            data = json.loads(self._checkpoint_path(draining).read_text(encoding="utf-8"))
            offset = int(data.get("offset") or 0)
            attempts = int(data.get("attempts") or 0)
            row_key = data.get("row_key")
            return max(0, offset), (str(row_key) if row_key else None), max(0, attempts)
        except Exception:  # noqa: BLE001 - unreadable checkpoint falls back to defaults
            return 0, None, 0

    def _read_attempts(self) -> tuple[str | None, int]:
        """Pending poison state carried over from a previous drain."""
        try:
            data = json.loads(self._attempts_path().read_text(encoding="utf-8"))
            row_key = data.get("row_key")
            return (str(row_key) if row_key else None), max(0, int(data.get("attempts") or 0))
        except Exception:  # noqa: BLE001 - unreadable attempts file falls back to defaults
            return None, 0

    def _write_attempts(self, row_key: str, attempts: int) -> None:
        try:
            payload = json.dumps({"row_key": row_key, "attempts": attempts})
            with _open_private(self._attempts_path(), append=False) as fh:
                fh.write(payload)
                fh.flush()
                os.fsync(fh.fileno())
        except Exception:
            logger.exception("audit_spool_attempts_write_failed")

    def _clear_attempts(self) -> None:
        try:
            self._attempts_path().unlink(missing_ok=True)
        except Exception:
            logger.debug("audit_spool_attempts_clear_failed", exc_info=True)

    def _remove_draining(self, draining: Path) -> None:
        """Delete a draining file and its checkpoint sidecar."""
        try:
            self._checkpoint_path(draining).unlink(missing_ok=True)
            draining.unlink(missing_ok=True)
        except Exception:
            logger.exception("audit_spool_cleanup_failed", extra={"file": draining.name})
        if self._draining_path == draining:
            self._draining_path = None
            self._draining_since = None
            self._draining_rows = 0
            self._draining_bytes = 0

    @staticmethod
    def _row_key(raw_line: bytes) -> str:
        return hashlib.sha256(raw_line.strip()).hexdigest()

    # -- crash recovery ----------------------------------------------------

    def recover_inflight(self) -> None:
        """Fold any ``.draining-*`` file left by a crash back into the spool.

        Rows before the checkpoint offset were already inserted (or
        quarantined) before the crash and are skipped; the remainder is
        copied raw into the active spool. The checkpoint's poison-attempt
        state is transferred to the attempts sidecar so counting survives.
        """
        for draining in sorted(self._path.parent.glob(self._path.name + ".draining-*")):
            if draining.name.endswith(".tmp"):
                # Orphaned checkpoint temp from a crash mid-write.
                draining.unlink(missing_ok=True)
                continue
            if draining.name.endswith(_CHECKPOINT_SUFFIX):
                continue
            try:
                offset, row_key, attempts = self._read_checkpoint(draining)
                # Track this segment so the fold merges its oldest-pending
                # instant into the active segment (see _fold_remainder_locked).
                candidate = self._first_epoch(draining, offset)
                if self._draining_path != draining:
                    self._draining_path = draining
                    self._draining_since = candidate
                    self._draining_rows = 0
                    self._draining_bytes = 0
                elif candidate is not None:
                    self._draining_since = candidate
                with self._lock:
                    folded = self._fold_remainder_locked(draining, offset)
                if attempts > 0 and row_key:
                    self._write_attempts(row_key, attempts)
                self._remove_draining(draining)
                logger.warning(
                    "audit_spool_recovered_inflight",
                    extra={"file": draining.name, "count": folded, "offset": offset},
                )
            except Exception:
                logger.exception("audit_spool_recovery_failed", extra={"file": draining.name})
        self.publish_pending()

    def _fold_remainder_locked(self, draining: Path, offset: int) -> int:
        """Copy raw lines from ``offset`` to EOF of *draining* into the active spool.

        Caller must hold ``self._lock``. Returns the number of non-blank
        lines folded back and updates the size counters (and cap).
        """
        folded = 0
        folded_bytes = 0
        with draining.open("rb") as src:
            src.seek(offset)
            with _open_private(self._path, append=True, binary=True) as dst:
                for line in src:
                    dst.write(line if line.endswith(b"\n") else line + b"\n")
                    if line.strip():
                        folded += 1
                    folded_bytes += len(line) + (0 if line.endswith(b"\n") else 1)
                dst.flush()
                os.fsync(dst.fileno())
        self._active_rows += folded
        self._active_bytes += folded_bytes
        if self._draining_path == draining:
            # Folded rows are now part of the active segment: the active
            # oldest instant becomes the earlier of the surviving segments.
            # The draining segment's instant must be recomputed at the fold
            # offset (first not-yet-handled row, as in recover_inflight):
            # _draining_since still names the first row of the whole drain,
            # which a partial drain may already have handled (inserted,
            # duplicate-skipped, quarantined, or bad-line) — merging that
            # stale instant would perpetuate a replayed row's age on the
            # surviving remainder, tick after tick.
            effective_since = self._draining_since
            if folded > 0:
                candidate = self._first_epoch(draining, offset)
                if candidate is not None:
                    effective_since = candidate
            merged = [stamp for stamp in (self._active_since, effective_since) if stamp is not None]
            self._active_since = min(merged) if merged else None
            self._draining_path = None
            self._draining_since = None
            self._draining_rows = 0
            self._draining_bytes = 0
        elif folded > 0 and self._active_since is None:
            self._active_since = self._clock()
        self._enforce_cap_locked()
        return folded

    def _begin_drain(self) -> Path | None:
        """Atomically move the active spool aside for streaming replay."""
        with self._lock:
            if not self._path.exists():
                return None
            draining = self._path.with_name(f"{self._path.name}.draining-{uuid4().hex}")
            self._path.rename(draining)
            _fsync_dir(self._path.parent)
            self._draining_path = draining
            self._draining_since = self._active_since
            self._draining_rows = self._active_rows
            self._draining_bytes = self._active_bytes
            self._active_rows = 0
            self._active_bytes = 0
            self._active_since = None
            self.publish_pending()
            return draining

    # -- quarantine ---------------------------------------------------------

    def _quarantine(self, raw_line: bytes, row: dict) -> None:
        """Append a poison row to ``<spool>.dead`` for forensics.

        Called *before* the drain offset advances past the row; a crash in
        between replays it once more, which can duplicate the dead entry —
        the dead file is a forensic record, not an exactly-once stream.
        """
        dead = self._dead_path()
        written = raw_line if raw_line.endswith(b"\n") else raw_line + b"\n"
        with self._lock:
            with _open_private(dead, append=True, binary=True) as fh:
                fh.write(written)
                fh.flush()
                os.fsync(fh.fileno())
            self._dead_bytes += len(written)
            self._enforce_dead_cap_locked()
        _safe_metrics(record_audit_spool_quarantined)
        logger.error(
            "audit_spool_row_quarantined",
            extra={"row_id": row.get("id"), "attempts": _POISON_MAX_ATTEMPTS},
        )

    # -- relay -------------------------------------------------------------

    async def drain(self, writer: ClickHouseAuditWriter) -> bool:
        """Replay spooled rows to ClickHouse in chunks, checkpointing progress.

        Each chunk is dedup-checked with one batched ``IN`` query when the
        writer provides ``_existing_ids`` (ids inserted earlier in this
        drain are also skipped, preserving exactly-once-visible semantics).
        Stops at the first row that still fails (unless it is quarantined
        after ``_POISON_MAX_ATTEMPTS`` failed attempts) and folds the
        unprocessed remainder back into the active spool. Returns True only
        if every buffered row was written, confirmed duplicate, or
        quarantined.

        Ids are compared in canonical UUID form on both sides (spool rows
        and the writer's dedup result), so a non-canonical spelling
        (uppercase, braced) of an existing id still dedups. When the writer
        provides a dedup hook, a row whose present id is not a valid UUID
        at all is treated like a malformed line — counted and skipped —
        because it can never land in ClickHouse's UUID ``id`` column;
        writers without a dedup hook keep the old format-agnostic behaviour.
        Rows with no id are unaffected (the writer's row upgrader assigns
        a fresh UUID at insert time).
        """
        # A previous tick (or process) may have been interrupted mid-replay.
        # Recover on every tick, not just at construction, or those rows stay
        # stranded until the writer is restarted.
        self.recover_inflight()
        draining = self._begin_drain()
        if draining is None:
            return True
        existing_fn = getattr(writer, "_existing_ids", None)
        has_id_fn = getattr(writer, "_has_id", None) if existing_fn is None else None
        pending_key, pending_attempts = self._read_attempts()
        offset = 0  # committed byte offset: lines before it are fully handled
        inserted = duplicates = quarantined = 0
        since_checkpoint = 0
        result = True
        try:
            with draining.open("rb") as fh:
                while True:
                    # Read one chunk of raw lines with their end offsets.
                    chunk: list[tuple[bytes, int]] = []
                    while len(chunk) < _CHUNK_ROWS:
                        line = fh.readline()
                        if not line:
                            break
                        chunk.append((line, fh.tell()))
                    if not chunk:
                        break
                    # Parse the chunk, preserving line order. Malformed and
                    # non-object lines are skipped (counted) when reached.
                    dedup_enabled = existing_fn is not None or has_id_fn is not None
                    items: list[tuple[dict | None, bytes, int]] = []
                    for raw, end in chunk:
                        if not raw.strip():
                            items.append((None, raw, end))
                            continue
                        try:
                            parsed = json.loads(raw)
                        except ValueError, UnicodeDecodeError:
                            parsed = None
                        if (
                            isinstance(parsed, dict)
                            and parsed.get("id")
                            and dedup_enabled
                            and canonical_uuid(parsed["id"]) is None
                        ):
                            # Present-but-invalid UUID id cannot be inserted
                            # (see drain docstring): treat as a bad line.
                            parsed = None
                        items.append((parsed if isinstance(parsed, dict) else None, raw, end))
                    # One batched dedup query for the whole chunk, with ids
                    # canonicalized so non-canonical spellings still match.
                    ids = [
                        canon
                        for row, _raw, _end in items
                        if row is not None
                        and row.get("id")
                        and (canon := canonical_uuid(row["id"])) is not None
                    ]
                    try:
                        if existing_fn is not None:
                            found = await existing_fn(ids) if ids else set()
                            existing = {
                                canon
                                for found_id in found
                                if (canon := canonical_uuid(found_id)) is not None
                            }
                        elif has_id_fn is not None:
                            existing = {i for i in ids if await has_id_fn(i)}
                        else:
                            existing = set()
                    except Exception:
                        logger.warning("audit_spool_dedup_failed", exc_info=True)
                        _safe_metrics(record_audit_spool_replay_failure)
                        result = False
                        break
                    seen_ids: set[str] = set()
                    stop = False
                    for row, raw, end in items:
                        if row is None:
                            if raw.strip():
                                self._malformed_lines_total += 1
                                _safe_metrics(record_audit_spool_bad_line)
                                logger.warning(
                                    "audit_spool_bad_line",
                                    extra={"line": raw.strip()[:80].decode("utf-8", "replace")},
                                )
                            self._note_draining_handled(raw, counted_row=bool(raw.strip()))
                            offset = end
                            since_checkpoint += 1
                            continue
                        raw_id = row.get("id")
                        row_id = canonical_uuid(raw_id) if raw_id else None
                        if raw_id and row_id is None:
                            # Only reachable without a dedup hook (invalid
                            # ids are filtered as bad lines above when one
                            # exists): keep the raw string as identity for
                            # within-drain seen_ids, as before.
                            row_id = str(raw_id)
                        # A timed-out insert may have reached ClickHouse before
                        # the client gave up; skip such rows (and rows already
                        # handled earlier in this drain) instead of inserting
                        # them twice. Writers without a dedup hook (e.g. test
                        # fakes) keep the original at-least-once behaviour.
                        if row_id and (row_id in existing or row_id in seen_ids):
                            duplicates += 1
                            logger.info(
                                "audit_spool_replay_duplicate_skipped",
                                extra={"row_id": row_id},
                            )
                            if pending_key is not None and pending_key == self._row_key(raw):
                                pending_key, pending_attempts = None, 0
                                self._clear_attempts()
                            self._note_draining_handled(raw, counted_row=True)
                            offset = end
                            since_checkpoint += 1
                        else:
                            try:
                                await writer._do_insert(row)
                            except Exception:  # noqa: BLE001 - failure drives retry/poison handling
                                _safe_metrics(record_audit_spool_replay_failure)
                                key = self._row_key(raw)
                                attempts = pending_attempts + 1 if pending_key == key else 1
                                if attempts >= _POISON_MAX_ATTEMPTS:
                                    self._quarantine(raw, row)
                                    quarantined += 1
                                    self._note_draining_handled(raw, counted_row=True)
                                    if pending_key == key:
                                        pending_key, pending_attempts = None, 0
                                        self._clear_attempts()
                                    offset = end
                                    since_checkpoint += 1
                                    continue
                                self._write_attempts(key, attempts)
                                logger.warning(
                                    "audit_spool_replay_failed",
                                    extra={
                                        "row_id": row.get("id"),
                                        "attempts": attempts,
                                    },
                                )
                                result = False
                                stop = True
                                break
                            inserted += 1
                            _safe_metrics(record_audit_spool_replay_success)
                            self._note_draining_handled(raw, counted_row=True)
                            if row_id:
                                seen_ids.add(row_id)
                            if pending_key is not None and pending_key == self._row_key(raw):
                                pending_key, pending_attempts = None, 0
                                self._clear_attempts()
                            offset = end
                            since_checkpoint += 1
                        if since_checkpoint >= _CHECKPOINT_EVERY_ROWS:
                            self._write_checkpoint(
                                draining,
                                offset=offset,
                                row_key=pending_key,
                                attempts=pending_attempts,
                            )
                            since_checkpoint = 0
                    if stop or not result:
                        break
            if not result:
                # Fold the unprocessed remainder back to the active spool;
                # the attempts sidecar (written above) keeps the poison
                # count for the failing row. A crash before this completes
                # leaves both copies — dedup makes replay idempotent.
                with self._lock:
                    self._fold_remainder_locked(draining, offset)
                self._remove_draining(draining)
                self.publish_pending()
                return False
            self._remove_draining(draining)
            if pending_key is None:
                self._clear_attempts()
            logger.info(
                "audit_spool_drained",
                extra={
                    "inserted": inserted,
                    "duplicates": duplicates,
                    "quarantined": quarantined,
                    "malformed": self._malformed_lines_total,
                },
            )
            self.publish_pending()
            return True
        except Exception:
            # Leave the draining file and its checkpoint in place;
            # recover_inflight() resumes from the checkpoint on the next tick.
            logger.exception("audit_spool_drain_interrupted")
            if self._draining_path is not None:
                # Re-anchor the draining segment at the first unhandled row
                # (rows before offset were handled) before publishing, so
                # the gauge does not keep a handled row's instant until the
                # next tick's recovery fold.
                candidate = self._first_epoch(self._draining_path, offset)
                if candidate is not None:
                    self._draining_since = candidate
            self.publish_pending()
            return False
