"""rclone-based GCS sync operations for sync-mcp.

All destructive operations (mode="sync" with --delete-during) default to dry_run=True.
The agent must explicitly pass dry_run=False to perform real transfers.
"""

from __future__ import annotations

import logging
import re
import shutil
import subprocess
from datetime import UTC, datetime

from src.mcp_servers.audit_mcp.models import AuditEntry
from src.mcp_servers.audit_mcp.store import AuditStore
from src.mcp_servers.sync_mcp.models import SyncResult

logger = logging.getLogger("smart-desk.sync-mcp.rclone")

_AUDIT_STORE = AuditStore()

# Patterns for parsing rclone --stats-one-line -v output.
# Example line: "Transferred:   1.234 GiB in 123 Transfers, 0 Errors, 0 Checks"
_TRANSFERRED_COUNT_RE = re.compile(r"Transferred:\s+[\d.]+\s+\w+\s+in\s+(\d+)\s+Transfers")
_BYTES_RE = re.compile(r"Transferred:\s+([\d.]+)\s+(\w+)\s+in")
_DELETED_RE = re.compile(r"Deleted:\s+(\d+)")
_ERROR_LINE_RE = re.compile(r"ERROR\s*:(.+)")

_UNIT_MULTIPLIERS: dict[str, int] = {
    "B": 1,
    "KiB": 1024,
    "MiB": 1024**2,
    "GiB": 1024**3,
    "TiB": 1024**4,
    "kB": 1000,
    "MB": 1000**2,
    "GB": 1000**3,
    "TB": 1000**4,
}


def _parse_bytes(value: str, unit: str) -> int:
    """Convert a numeric string and unit label into bytes."""
    multiplier = _UNIT_MULTIPLIERS.get(unit, 1)
    try:
        return int(float(value) * multiplier)
    except ValueError:
        return 0


def _parse_rclone_output(output: str) -> tuple[int, int, int, list[str]]:
    """Best-effort parse of rclone --stats-one-line -v output.

    Returns:
        (files_transferred, bytes_transferred, files_deleted, errors)
    """
    files_transferred = 0
    bytes_transferred = 0
    files_deleted = 0
    errors: list[str] = []

    for line in output.splitlines():
        m = _TRANSFERRED_COUNT_RE.search(line)
        if m:
            files_transferred = int(m.group(1))

        m2 = _BYTES_RE.search(line)
        if m2:
            bytes_transferred = _parse_bytes(m2.group(1), m2.group(2))

        m3 = _DELETED_RE.search(line)
        if m3:
            files_deleted = int(m3.group(1))

        m4 = _ERROR_LINE_RE.search(line)
        if m4:
            errors.append(m4.group(1).strip())

    return files_transferred, bytes_transferred, files_deleted, errors


def sync_to_gcs(
    local_path: str,
    bucket: str,
    *,
    dry_run: bool = True,
    mode: str = "copy",
    bandwidth_limit: str | None = None,
) -> dict[str, object]:
    """Copy or sync a local directory to a GCS bucket using rclone.

    Args:
        local_path: Absolute path to the local directory to upload.
        bucket: rclone remote path, e.g. ``gs://my-bucket/subdir`` or
            ``gcs-remote:bucket/subdir``.
        dry_run: When True (the default), pass ``--dry-run`` to rclone so no
            files are actually transferred.  Set to False for real transfers.
        mode: Either ``"copy"`` (default, never deletes remote files) or
            ``"sync"`` (mirrors local→remote, deleting remote-only files).
        bandwidth_limit: Optional rclone ``--bwlimit`` value, e.g. ``"5M"``.

    Returns:
        A dict conforming to the standard MCP response envelope with a nested
        ``SyncResult`` under the ``"result"`` key.
    """
    if shutil.which("rclone") is None:
        return {
            "success": False,
            "error": "rclone not installed. Install via: brew install rclone",
        }

    started_at = datetime.now(UTC).isoformat()
    cmd = ["rclone", mode, local_path, bucket, "--stats-one-line", "-v"]

    if dry_run:
        cmd.append("--dry-run")
    if bandwidth_limit:
        cmd.extend(["--bwlimit", bandwidth_limit])
    if mode == "sync":
        cmd.append("--delete-during")

    logger.info(
        "Running rclone sync_to_gcs local=%s bucket=%s mode=%s dry_run=%s",
        local_path,
        bucket,
        mode,
        dry_run,
    )

    proc = subprocess.run(cmd, capture_output=True, text=True)
    completed_at = datetime.now(UTC).isoformat()

    combined_output = proc.stdout + proc.stderr
    files_transferred, bytes_transferred, files_deleted, parse_errors = _parse_rclone_output(
        combined_output
    )

    # rclone exits 0 on success, non-zero on errors.
    if proc.returncode != 0:
        status = "failed" if not files_transferred else "partial"
        parse_errors.append(f"rclone exited with code {proc.returncode}: {proc.stderr.strip()}")
    else:
        status = "success"

    warnings: list[str] = []
    if mode == "sync":
        warnings.append(
            "mode=sync will delete files in the remote that are not present locally. "
            "Use mode=copy to avoid deletions."
        )

    result = SyncResult(
        target="gcs",
        local_path=local_path,
        remote_path=bucket,
        files_transferred=files_transferred,
        bytes_transferred=bytes_transferred,
        files_deleted=files_deleted,
        errors=parse_errors,
        dry_run=dry_run,
        started_at=started_at,
        completed_at=completed_at,
        status=status,
    )

    _AUDIT_STORE.append_entry(
        AuditEntry(
            action="sync",
            source=local_path,
            destination=bucket,
            metadata={
                "target": "gcs",
                "mode": mode,
                "dry_run": dry_run,
                "status": status,
                "files_transferred": files_transferred,
            },
            reversible=False,
        )
    )

    response: dict[str, object] = {
        "success": status in ("success", "partial") or dry_run,
        "result": result.model_dump(),
        "error": None,
    }
    if warnings:
        response["warnings"] = warnings
    return response


def sync_from_gcs(
    bucket: str,
    local_path: str,
    *,
    dry_run: bool = True,
) -> dict[str, object]:
    """Copy files from a GCS bucket to a local directory using rclone copy.

    Always uses ``rclone copy`` — never deletes local files.

    Args:
        bucket: rclone remote path, e.g. ``gs://my-bucket/subdir``.
        local_path: Absolute path to the local destination directory.
        dry_run: When True (the default), pass ``--dry-run`` — no files are
            actually transferred.

    Returns:
        A dict conforming to the standard MCP response envelope.
    """
    if shutil.which("rclone") is None:
        return {
            "success": False,
            "error": "rclone not installed. Install via: brew install rclone",
        }

    started_at = datetime.now(UTC).isoformat()
    # Always "copy" direction GCS → local, never delete local files
    cmd = ["rclone", "copy", bucket, local_path, "--stats-one-line", "-v"]
    if dry_run:
        cmd.append("--dry-run")

    logger.info(
        "Running rclone sync_from_gcs bucket=%s local=%s dry_run=%s",
        bucket,
        local_path,
        dry_run,
    )

    proc = subprocess.run(cmd, capture_output=True, text=True)
    completed_at = datetime.now(UTC).isoformat()

    combined_output = proc.stdout + proc.stderr
    files_transferred, bytes_transferred, files_deleted, parse_errors = _parse_rclone_output(
        combined_output
    )

    if proc.returncode != 0:
        status = "failed" if not files_transferred else "partial"
        parse_errors.append(f"rclone exited with code {proc.returncode}: {proc.stderr.strip()}")
    else:
        status = "success"

    result = SyncResult(
        target="gcs",
        local_path=local_path,
        remote_path=bucket,
        files_transferred=files_transferred,
        bytes_transferred=bytes_transferred,
        files_deleted=files_deleted,
        errors=parse_errors,
        dry_run=dry_run,
        started_at=started_at,
        completed_at=completed_at,
        status=status,
    )

    _AUDIT_STORE.append_entry(
        AuditEntry(
            action="sync",
            source=bucket,
            destination=local_path,
            metadata={
                "target": "gcs",
                "direction": "from_gcs",
                "dry_run": dry_run,
                "status": status,
                "files_transferred": files_transferred,
            },
            reversible=False,
        )
    )

    return {
        "success": status in ("success", "partial") or dry_run,
        "result": result.model_dump(),
        "error": None,
    }
