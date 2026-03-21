"""File mover with dry-run support, collision handling, and audit logging."""

from __future__ import annotations

import logging
import os
import shutil
import subprocess
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from src.mcp_servers.audit_mcp.store import AuditStore

logger = logging.getLogger("smart-desk.filesystem-mcp.mover")


def _is_file_in_use(path: str) -> bool:
    """Return True if any process has the file open (lsof check)."""
    try:
        result = subprocess.run(
            ["lsof", path],
            capture_output=True,
            check=False,
        )
        # lsof exits 0 and prints matches when the file is open
        return result.returncode == 0 and bool(result.stdout.strip())
    except FileNotFoundError:
        # lsof not available (e.g., non-macOS CI); assume not in use
        logger.debug("lsof not found — skipping in-use check for %s", path)
        return False


def _resolve_destination(source: str, destination: str) -> str:
    """Resolve final destination path, handling collisions with ` (N)` suffix."""
    dest_path = Path(destination)

    # If destination is a directory, put the file inside it
    if dest_path.is_dir():
        dest_path = dest_path / Path(source).name

    if not dest_path.exists():
        return str(dest_path)

    # Handle name collisions
    stem = dest_path.stem
    suffix = dest_path.suffix
    parent = dest_path.parent
    counter = 1
    while True:
        candidate = parent / f"{stem} ({counter}){suffix}"
        if not candidate.exists():
            return str(candidate)
        counter += 1


def move_file(
    source: str,
    destination: str,
    dry_run: bool = True,
    audit_store: AuditStore | None = None,
) -> dict[str, object]:
    """Move a file from *source* to *destination*.

    Args:
        source: Absolute path to the source file.
        destination: Absolute path or directory to move the file to.
        dry_run: If True, return what would happen without performing the move.
        audit_store: Optional AuditStore to record the move action.

    Returns:
        Dict with keys: success, source, destination, dry_run, error.
    """
    if not os.path.exists(source):
        return {
            "success": False,
            "source": source,
            "destination": destination,
            "dry_run": dry_run,
            "error": f"Source file not found: {source}",
        }

    if not os.path.isfile(source):
        return {
            "success": False,
            "source": source,
            "destination": destination,
            "dry_run": dry_run,
            "error": f"Source is not a regular file: {source}",
        }

    if _is_file_in_use(source):
        return {
            "success": False,
            "source": source,
            "destination": destination,
            "dry_run": dry_run,
            "error": f"File is currently in use: {source}",
        }

    resolved_destination = _resolve_destination(source, destination)

    if dry_run:
        logger.info("DRY RUN: would move %s → %s", source, resolved_destination)
        return {
            "success": True,
            "source": source,
            "destination": resolved_destination,
            "dry_run": True,
            "error": None,
        }

    try:
        dest_path = Path(resolved_destination)
        os.makedirs(dest_path.parent, exist_ok=True)
        shutil.move(source, resolved_destination)
        logger.info("Moved %s → %s", source, resolved_destination)
    except OSError as exc:
        logger.error("Failed to move %s → %s: %s", source, resolved_destination, exc)
        return {
            "success": False,
            "source": source,
            "destination": resolved_destination,
            "dry_run": False,
            "error": str(exc),
        }

    if audit_store is not None:
        try:
            from src.mcp_servers.audit_mcp.models import AuditEntry

            audit_store.append_entry(
                AuditEntry(
                    action="move",
                    source=source,
                    destination=resolved_destination,
                    reversible=True,
                )
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning("Failed to log move to audit store: %s", exc)

    return {
        "success": True,
        "source": source,
        "destination": resolved_destination,
        "dry_run": False,
        "error": None,
    }
