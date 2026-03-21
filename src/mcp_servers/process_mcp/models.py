"""Pydantic models and allowlist loader for process-mcp server."""

from __future__ import annotations

import functools
import logging
from pathlib import Path

import yaml
from pydantic import BaseModel

logger = logging.getLogger("smart-desk.process-mcp")

_ALLOWLIST_PATH = Path(__file__).parent.parent.parent / "config" / "allowlist.yaml"


class ProcessInfo(BaseModel):
    """Snapshot of a running process."""

    pid: int
    name: str
    cpu_percent: float
    memory_mb: float
    status: str
    create_time: float
    username: str
    is_protected: bool


class SuspendedProcess(BaseModel):
    """Record of a process that has been suspended via SIGSTOP."""

    pid: int
    name: str
    create_time: float
    stopped_at: str  # ISO 8601


class SystemResources(BaseModel):
    """Point-in-time snapshot of system-wide resource usage."""

    cpu_percent: float
    cpu_count: int
    memory_total_gb: float
    memory_used_gb: float
    memory_percent: float
    disk_total_gb: float
    disk_used_gb: float
    disk_percent: float
    top_cpu_processes: list[ProcessInfo]
    top_memory_processes: list[ProcessInfo]


@functools.lru_cache(maxsize=1)
def _load_allowlist() -> list[str]:
    """Load and cache the protected process names from allowlist.yaml."""
    try:
        with open(_ALLOWLIST_PATH) as f:
            data = yaml.safe_load(f)
        names: list[str] = data.get("protected_processes", [])
        return names
    except FileNotFoundError:
        logger.warning("allowlist.yaml not found at %s; no processes protected", _ALLOWLIST_PATH)
        return []
    except yaml.YAMLError as e:
        logger.error("Failed to parse allowlist.yaml: %s", e)
        return []


def is_protected(process_name: str) -> bool:
    """Return True if the process name matches any entry in the allowlist.

    Matching rules (case-insensitive):
    - Entries ending with ``*`` are prefix-matched (wildcard).
    - All other entries are substring-matched.
    """
    name_lower = process_name.lower()
    for entry in _load_allowlist():
        entry_str = str(entry)
        if entry_str.endswith("*"):
            prefix = entry_str[:-1].lower()
            if name_lower.startswith(prefix):
                return True
        else:
            if entry_str.lower() in name_lower:
                return True
    return False
