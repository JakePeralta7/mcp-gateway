"""Local JSONL spool for audit rows that failed to reach ClickHouse.

When a ClickHouse insert fails (network blip, CH restarting) the row is
appended to a plain JSONL file. A background relay loop calls ``drain()``
periodically and replays the buffered rows; anything that still fails is
kept for the next attempt.
"""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from mcp_gateway.audit.clickhouse import ClickHouseAuditWriter

logger = logging.getLogger(__name__)


class SpoolRelay:
    """Writes failed audit inserts to a JSONL file; replays them in the background."""

    def __init__(self, path: Path) -> None:
        self._path = path
        self._path.parent.mkdir(parents=True, exist_ok=True)

    def write(self, row: dict) -> None:
        """Append one row to the spool file (called on insert failure)."""
        try:
            with self._path.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(row, default=str) + "\n")
        except Exception:
            logger.exception("audit_spool_write_failed")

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

    def _read_and_clear(self) -> list[dict]:
        """Read all spooled rows and atomically clear the file."""
        if not self._path.exists():
            return []
        try:
            lines = self._path.read_text(encoding="utf-8").splitlines()
            rows: list[dict] = []
            for line in lines:
                stripped = line.strip()
                if stripped:
                    try:
                        rows.append(json.loads(stripped))
                    except json.JSONDecodeError:
                        logger.warning("audit_spool_bad_line", extra={"line": stripped[:80]})
            if rows:
                self._path.write_text("", encoding="utf-8")
            return rows
        except Exception:
            logger.exception("audit_spool_read_failed")
            return []

    async def drain(self, writer: ClickHouseAuditWriter) -> bool:
        """Replay spooled rows to ClickHouse. Called from the relay loop.

        Stops at the first row that still fails (e.g. ClickHouse went down
        again mid-drain) and re-spools the remainder for the next attempt —
        one unreachable server must not cost a timeout per buffered row.
        Returns True only if every buffered row was written.
        """
        rows = self._read_and_clear()
        if not rows:
            return True
        logger.info("audit_spool_draining", extra={"count": len(rows)})
        for i, row in enumerate(rows):
            try:
                await writer._do_insert(row)
            except Exception:
                logger.warning(
                    "audit_spool_replay_failed",
                    extra={"row_id": row.get("id"), "remaining": len(rows) - i},
                )
                for r in rows[i:]:
                    self.write(r)
                return False
        logger.info("audit_spool_drained", extra={"count": len(rows)})
        return True
