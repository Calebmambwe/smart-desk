"""Process suspend/resume via SIGSTOP/SIGCONT with identity verification."""

from __future__ import annotations

import json
import logging
import os
import signal
from datetime import UTC, datetime
from pathlib import Path

import psutil

from src.mcp_servers.process_mcp.models import SuspendedProcess, is_protected

logger = logging.getLogger("smart-desk.process-mcp")

_STATE_FILE = Path.home() / ".smart-desk" / "suspended.json"


def _load_state() -> dict[str, SuspendedProcess]:
    """Load suspended process state from disk.

    Returns:
        Mapping of PID string to :class:`SuspendedProcess`.
    """
    if not _STATE_FILE.exists():
        return {}
    try:
        raw: dict[str, object] = json.loads(_STATE_FILE.read_text())
        return {pid_str: SuspendedProcess.model_validate(entry) for pid_str, entry in raw.items()}
    except (json.JSONDecodeError, ValueError) as e:
        logger.error("Failed to load suspended state: %s", e)
        return {}


def _save_state(state: dict[str, SuspendedProcess]) -> None:
    """Persist suspended process state to disk."""
    _STATE_FILE.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    data = {pid_str: entry.model_dump() for pid_str, entry in state.items()}
    _STATE_FILE.write_text(json.dumps(data, indent=2))


def _log_to_audit(action: str, pid: int, name: str, metadata: dict[str, object]) -> None:
    """Best-effort log to audit-mcp store.

    Failure here is non-fatal — the primary operation has already succeeded.
    """
    try:
        from src.mcp_servers.audit_mcp.models import AuditEntry
        from src.mcp_servers.audit_mcp.store import AuditStore

        store = AuditStore()
        entry_action = "suspend" if action == "suspend" else "resume"
        store.append_entry(
            AuditEntry(
                action=entry_action,  # type: ignore[arg-type]
                source=str(pid),
                metadata={"name": name, **metadata},
            )
        )
    except Exception as e:
        logger.warning("Could not write to audit store: %s", e)


def suspend_process(pid: int) -> dict[str, object]:
    """Suspend a process by sending SIGSTOP.

    Checks the allowlist before acting. Records the suspension in the state
    file and the audit log.

    Args:
        pid: Target process identifier.

    Returns:
        ``{"suspended": bool, "pid": int, "name": str, "reason": str | None, "error": str | None}``
    """
    try:
        proc = psutil.Process(pid)
        name = proc.name()
        create_time = proc.create_time()
    except psutil.NoSuchProcess:
        return {
            "suspended": False,
            "pid": pid,
            "name": "",
            "reason": "Process not found",
            "error": "Process not found",
        }
    except psutil.AccessDenied:
        return {
            "suspended": False,
            "pid": pid,
            "name": "",
            "reason": "Access denied looking up process",
            "error": "Access denied looking up process",
        }

    if is_protected(name):
        logger.info("Refused to suspend protected process pid=%d name=%s", pid, name)
        return {
            "suspended": False,
            "pid": pid,
            "name": name,
            "reason": f"Protected: {name} is in allowlist",
            "error": None,
        }

    try:
        os.kill(pid, signal.SIGSTOP)
    except PermissionError:
        logger.warning("SIP prevented SIGSTOP on pid=%d name=%s", pid, name)
        return {
            "suspended": False,
            "pid": pid,
            "name": name,
            "reason": "SIP-protected process",
            "error": None,
        }
    except ProcessLookupError:
        return {
            "suspended": False,
            "pid": pid,
            "name": name,
            "reason": "Process not found",
            "error": None,
        }

    stopped_at = datetime.now(UTC).isoformat()
    state = _load_state()
    state[str(pid)] = SuspendedProcess(
        pid=pid,
        name=name,
        create_time=create_time,
        stopped_at=stopped_at,
    )
    _save_state(state)
    _log_to_audit("suspend", pid, name, {"stopped_at": stopped_at})

    logger.info("Suspended pid=%d name=%s", pid, name)
    return {
        "suspended": True,
        "pid": pid,
        "name": name,
        "stopped_at": stopped_at,
        "reason": None,
        "error": None,
    }


def resume_process(pid: int) -> dict[str, object]:
    """Resume a previously suspended process by sending SIGCONT.

    Verifies PID identity via ``create_time`` before sending the signal.
    Stale entries (PID reused by a different process) are cleaned up without
    sending SIGCONT.

    Args:
        pid: Target process identifier.

    Returns:
        ``{"resumed": bool, "pid": int, "name": str, "reason": str | None, "error": str | None}``
    """
    state = _load_state()
    pid_key = str(pid)

    if pid_key not in state:
        return {
            "resumed": False,
            "pid": pid,
            "name": "",
            "reason": "No suspended entry for this PID",
            "error": None,
        }

    record = state[pid_key]

    # Verify PID identity to guard against PID reuse.
    try:
        proc = psutil.Process(pid)
        current_create_time = proc.create_time()
    except (psutil.NoSuchProcess, psutil.AccessDenied):
        # Process is gone — clean up the stale entry.
        del state[pid_key]
        _save_state(state)
        return {
            "resumed": False,
            "pid": pid,
            "name": record.name,
            "reason": "Process no longer exists; stale entry removed",
            "error": None,
        }

    if abs(current_create_time - record.create_time) > 1.0:
        # PID was reused by a different process.
        logger.warning(
            "PID reuse detected for pid=%d: stored create_time=%.2f current=%.2f",
            pid,
            record.create_time,
            current_create_time,
        )
        del state[pid_key]
        _save_state(state)
        return {
            "resumed": False,
            "pid": pid,
            "name": record.name,
            "reason": (
                f"PID reused: expected create_time={record.create_time:.2f}, "
                f"got {current_create_time:.2f}; stale entry removed"
            ),
            "error": None,
        }

    try:
        os.kill(pid, signal.SIGCONT)
    except PermissionError:
        return {
            "resumed": False,
            "pid": pid,
            "name": record.name,
            "reason": "Permission denied sending SIGCONT",
            "error": None,
        }
    except ProcessLookupError:
        del state[pid_key]
        _save_state(state)
        return {
            "resumed": False,
            "pid": pid,
            "name": record.name,
            "reason": "Process not found",
            "error": None,
        }

    del state[pid_key]
    _save_state(state)
    _log_to_audit("resume", pid, record.name, {"stopped_at": record.stopped_at})

    logger.info("Resumed pid=%d name=%s", pid, record.name)
    return {
        "resumed": True,
        "pid": pid,
        "name": record.name,
        "reason": None,
        "error": None,
    }
