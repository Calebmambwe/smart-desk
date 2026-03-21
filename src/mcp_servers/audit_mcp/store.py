"""JSONL-based audit log store with file locking."""

from __future__ import annotations

import fcntl
import logging
import sys
from pathlib import Path

from src.mcp_servers.audit_mcp.models import AuditEntry

logger = logging.getLogger("smart-desk.audit-mcp")

DEFAULT_DATA_DIR = Path.home() / ".smart-desk"
DEFAULT_LOG_FILE = "audit_log.jsonl"


class AuditStore:
    """Append-only JSONL audit log with file locking and undo support."""

    def __init__(self, log_path: Path | None = None) -> None:
        if log_path is None:
            log_path = DEFAULT_DATA_DIR / DEFAULT_LOG_FILE
        self._log_path = log_path
        self._ensure_dir()

    def _ensure_dir(self) -> None:
        self._log_path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)

    def append_entry(self, entry: AuditEntry) -> AuditEntry:
        """Append an entry to the audit log. Returns the entry with its generated ID."""
        line = entry.model_dump_json() + "\n"
        with open(self._log_path, "a") as f:
            fcntl.flock(f.fileno(), fcntl.LOCK_EX)
            try:
                f.write(line)
            finally:
                fcntl.flock(f.fileno(), fcntl.LOCK_UN)
        logger.info("Logged action=%s id=%s", entry.action, entry.id)
        return entry

    def read_recent(self, n: int = 20, action_filter: str | None = None) -> list[AuditEntry]:
        """Read the last N entries, optionally filtered by action type."""
        if not self._log_path.exists():
            return []

        entries: list[AuditEntry] = []
        with open(self._log_path) as f:
            fcntl.flock(f.fileno(), fcntl.LOCK_SH)
            try:
                for raw_line in f:
                    line = raw_line.strip()
                    if not line:
                        continue
                    entry = AuditEntry.model_validate_json(line)
                    if action_filter is None or entry.action == action_filter:
                        entries.append(entry)
            finally:
                fcntl.flock(f.fileno(), fcntl.LOCK_UN)

        return entries[-n:]

    def find_undoable(self) -> AuditEntry | None:
        """Find the most recent reversible, non-reversed entry."""
        if not self._log_path.exists():
            return None

        candidate: AuditEntry | None = None
        with open(self._log_path) as f:
            fcntl.flock(f.fileno(), fcntl.LOCK_SH)
            try:
                for raw_line in f:
                    line = raw_line.strip()
                    if not line:
                        continue
                    entry = AuditEntry.model_validate_json(line)
                    if entry.reversible and not entry.reversed:
                        candidate = entry
            finally:
                fcntl.flock(f.fileno(), fcntl.LOCK_UN)

        return candidate

    def mark_reversed(self, entry_id: str, undo_entry_id: str) -> bool:
        """Mark an entry as reversed by rewriting the log file.

        Returns True if the entry was found and updated.
        """
        if not self._log_path.exists():
            return False

        lines: list[str] = []
        found = False

        with open(self._log_path, "r+") as f:
            fcntl.flock(f.fileno(), fcntl.LOCK_EX)
            try:
                for raw_line in f:
                    line = raw_line.strip()
                    if not line:
                        continue
                    entry = AuditEntry.model_validate_json(line)
                    if entry.id == entry_id:
                        entry.reversed = True
                        entry.reversed_by = undo_entry_id
                        found = True
                    lines.append(entry.model_dump_json())

                if found:
                    f.seek(0)
                    f.truncate()
                    for updated_line in lines:
                        f.write(updated_line + "\n")
            finally:
                fcntl.flock(f.fileno(), fcntl.LOCK_UN)

        return found

    def read_all(self) -> list[AuditEntry]:
        """Read all entries from the log."""
        return self.read_recent(n=sys.maxsize)
