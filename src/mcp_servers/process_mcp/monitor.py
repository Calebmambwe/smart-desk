"""Process monitoring functions using psutil."""

from __future__ import annotations

import logging

import psutil

from src.mcp_servers.process_mcp.models import ProcessInfo, SystemResources, is_protected

logger = logging.getLogger("smart-desk.process-mcp")

_BYTES_PER_GB = 1024**3
_BYTES_PER_MB = 1024**2


def list_processes(sort_by: str = "cpu", top_n: int = 20) -> list[ProcessInfo]:
    """Return the top N processes sorted by the requested field.

    Args:
        sort_by: Field to sort by — ``"cpu"`` or ``"memory"``.
        top_n: Maximum number of processes to return.

    Returns:
        List of :class:`ProcessInfo` sorted descending by the chosen field.
    """
    results: list[ProcessInfo] = []

    for proc in psutil.process_iter(
        ["pid", "name", "cpu_percent", "memory_info", "status", "create_time", "username"]
    ):
        try:
            info = proc.info
            name: str = info.get("name") or ""
            memory_info = info.get("memory_info")
            memory_mb: float = (memory_info.rss / _BYTES_PER_MB) if memory_info else 0.0
            results.append(
                ProcessInfo(
                    pid=info["pid"],
                    name=name,
                    cpu_percent=float(info.get("cpu_percent") or 0.0),
                    memory_mb=memory_mb,
                    status=info.get("status") or "unknown",
                    create_time=float(info.get("create_time") or 0.0),
                    username=info.get("username") or "",
                    is_protected=is_protected(name),
                )
            )
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            continue

    if sort_by == "memory":
        results.sort(key=lambda p: p.memory_mb, reverse=True)
    else:
        results.sort(key=lambda p: p.cpu_percent, reverse=True)

    return results[:top_n]


def get_system_resources() -> SystemResources:
    """Capture a point-in-time snapshot of system resource usage.

    Uses ``psutil.cpu_percent(interval=1)`` which blocks for one second to
    produce an accurate reading.

    Returns:
        :class:`SystemResources` with CPU, memory, and disk statistics plus
        the top 5 processes by CPU and by memory.
    """
    cpu_percent = psutil.cpu_percent(interval=1)
    cpu_count: int = psutil.cpu_count() or 0
    mem = psutil.virtual_memory()
    disk = psutil.disk_usage("/")

    top_cpu = list_processes(sort_by="cpu", top_n=5)
    top_mem = list_processes(sort_by="memory", top_n=5)

    return SystemResources(
        cpu_percent=cpu_percent,
        cpu_count=cpu_count,
        memory_total_gb=mem.total / _BYTES_PER_GB,
        memory_used_gb=mem.used / _BYTES_PER_GB,
        memory_percent=mem.percent,
        disk_total_gb=disk.total / _BYTES_PER_GB,
        disk_used_gb=disk.used / _BYTES_PER_GB,
        disk_percent=disk.percent,
        top_cpu_processes=top_cpu,
        top_memory_processes=top_mem,
    )
