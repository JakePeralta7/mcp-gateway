"""Crash-safe per-replica JSONL spool for audit rows that failed to reach ClickHouse.

When a ClickHouse insert fails the row is appended to this replica's spool file.
The background relay *renames* the file to ``.draining-<uuid>`` before replay,
so writes arriving during a drain go to a fresh active file. Each successful
insert is checkpointed by rewriting the draining file; a crash therefore
replays only the rows that were not confirmed. Leftover draining files are
recovered into the active spool at startup and on every drain tick.
"""

from __future__ import annotations

import json
import logging
import os
import threading
from pathlib import Path
from typing import TYPE_CHECKING
from uuid import uuid4

if TYPE_CHECKING:
    from mcp_gateway.audit.clickhouse import ClickHouseAuditWriter

logger = logging.getLogger(__name__)


def _open_private(path: Path, *, append: bool):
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
    return os.fdopen(fd, "a" if append else "w", encoding="utf-8")


class SpoolRelay:
    """Writes failed audit inserts to a JSONL file; replays them in the background."""

    def __init__(self, path: Path) -> None:
        self._path = path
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
        self.recover_inflight()

    # -- basic file operations --------------------------------------------

    def write(self, row: dict) -> bool:
        """Append one row to the spool file; return True only if it was persisted."""
        try:
            with self._lock:
                self._append_rows([row])
            return True
        except Exception:
            logger.exception("audit_spool_write_failed")
            return False

    def _append_rows(self, rows: list[dict]) -> None:
        if not rows:
            return
        with _open_private(self._path, append=True) as fh:
            for row in rows:
                fh.write(json.dumps(row, default=str) + "\n")
            fh.flush()
            os.fsync(fh.fileno())

    def size(self) -> int:
        """Number of buffered rows, for the spool-depth gauge."""
        try:
            if not self._path.exists():
                return 0
            return sum(
                1
                for line in self._path.read_text(encoding="utf-8").splitlines()
                if line.strip()
            )
        except Exception:
            return 0

    @staticmethod
    def _parse_rows(path: Path) -> list[dict]:
        rows: list[dict] = []
        for line in path.read_text(encoding="utf-8").splitlines():
            stripped = line.strip()
            if not stripped:
                continue
            try:
                rows.append(json.loads(stripped))
            except json.JSONDecodeError:
                logger.warning("audit_spool_bad_line", extra={"line": stripped[:80]})
        return rows

    @staticmethod
    def _write_rows(path: Path, rows: list[dict]) -> None:
        tmp = path.with_name(path.name + ".tmp")
        with _open_private(tmp, append=False) as fh:
            for row in rows:
                fh.write(json.dumps(row, default=str) + "\n")
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)

    # -- crash recovery ----------------------------------------------------

    def recover_inflight(self) -> None:
        """Fold any ``.draining-*`` file left by a crash back into the spool."""
        for draining in sorted(self._path.parent.glob(self._path.name + ".draining-*")):
            try:
                rows = self._parse_rows(draining)
                with self._lock:
                    self._append_rows(rows)
                draining.unlink(missing_ok=True)
                logger.warning(
                    "audit_spool_recovered_inflight",
                    extra={"file": draining.name, "count": len(rows)},
                )
            except Exception:
                logger.exception("audit_spool_recovery_failed", extra={"file": draining.name})

    def _begin_drain(self) -> tuple[list[dict], Path | None]:
        """Atomically move the active spool aside and return its rows."""
        with self._lock:
            if not self._path.exists():
                return [], None
            draining = self._path.with_name(f"{self._path.name}.draining-{uuid4().hex}")
            self._path.rename(draining)
            try:
                rows = self._parse_rows(draining)
            except Exception:
                logger.exception("audit_spool_read_failed")
                return [], draining
            if not rows:
                draining.unlink(missing_ok=True)
                return [], None
            return rows, draining

    def _discard_draining(self, draining: Path) -> None:
        try:
            draining.unlink(missing_ok=True)
        except Exception:
            logger.exception("audit_spool_cleanup_failed", extra={"file": draining.name})

    # -- relay -------------------------------------------------------------

    async def drain(self, writer: ClickHouseAuditWriter) -> bool:
        """Replay spooled rows to ClickHouse, checkpointing each success.

        Stops at the first row that still fails and leaves only the unwritten
        remainder in the active spool. Returns True only if every buffered row
        was written or confirmed to be a duplicate.
        """
        # A previous tick (or process) may have been interrupted mid-replay.
        # Recover on every tick, not just at construction, or those rows stay
        # stranded until the writer is restarted.
        self.recover_inflight()
        rows, draining = self._begin_drain()
        if draining is None:
            return True
        logger.info("audit_spool_draining", extra={"count": len(rows)})
        has_id = getattr(writer, "_has_id", None)
        try:
            for i, row in enumerate(rows):
                try:
                    # A timed-out insert may have reached ClickHouse before the
                    # client gave up. Skip/checkpoint such rows instead of
                    # inserting them twice. Writers without _has_id (e.g. test
                    # fakes) keep the original at-least-once behaviour.
                    row_id = row.get("id")
                    if has_id is not None and row_id and await has_id(str(row_id)):
                        logger.info(
                            "audit_spool_replay_duplicate_skipped",
                            extra={"row_id": row_id},
                        )
                    else:
                        await writer._do_insert(row)
                except Exception:
                    logger.warning(
                        "audit_spool_replay_failed",
                        extra={"row_id": row.get("id"), "remaining": len(rows) - i},
                    )
                    self._append_rows(rows[i:])
                    self._discard_draining(draining)
                    return False
                # Checkpoint: a crash after this point must not replay this row.
                self._write_rows(draining, rows[i + 1 :])
            self._discard_draining(draining)
            logger.info("audit_spool_drained", extra={"count": len(rows)})
            return True
        except Exception:
            # Leave the draining file in place; recover_inflight() handles it.
            logger.exception("audit_spool_drain_interrupted")
            return False
