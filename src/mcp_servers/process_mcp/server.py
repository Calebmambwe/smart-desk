"""process-mcp: Process monitoring and management MCP server.

All logging goes to stderr — stdout is reserved for MCP JSON-RPC.
"""

from __future__ import annotations

import logging
import sys

from mcp.server.fastmcp import FastMCP

from src.mcp_servers.process_mcp.cache_cleaner import clear_caches as _clear_caches
from src.mcp_servers.process_mcp.monitor import get_system_resources, list_processes
from src.mcp_servers.process_mcp.suspender import resume_process as _resume_process
from src.mcp_servers.process_mcp.suspender import suspend_process as _suspend_process

# Configure logging to stderr (stdout is MCP JSON-RPC)
logging.basicConfig(
    stream=sys.stderr,
    level=logging.INFO,
    format="%(asctime)s | %(levelname)s | %(name)s | %(message)s",
)
logger = logging.getLogger("smart-desk.process-mcp")

mcp = FastMCP("process-mcp")


@mcp.tool()
def list_processes_tool(sort_by: str = "cpu", top_n: int = 20) -> dict[str, object]:
    """List running processes sorted by CPU or memory usage.

    Args:
        sort_by: Sort field — ``"cpu"`` (default) or ``"memory"``.
        top_n: Maximum number of results to return (default 20).
    """
    try:
        procs = list_processes(sort_by=sort_by, top_n=top_n)
        return {
            "success": True,
            "processes": [p.model_dump() for p in procs],
            "count": len(procs),
            "error": None,
        }
    except Exception as e:
        logger.exception("Failed to list processes")
        return {"success": False, "processes": [], "count": 0, "error": str(e)}


@mcp.tool()
def suspend_process(pid: int) -> dict[str, object]:
    """Suspend a process by sending SIGSTOP.

    Protected processes (system-critical, security, networking) are refused.
    The operation is recorded in the audit log and state file.

    Args:
        pid: Process ID to suspend.
    """
    try:
        return _suspend_process(pid)
    except Exception as e:
        logger.exception("Unexpected error suspending pid=%d", pid)
        return {"suspended": False, "pid": pid, "name": "", "reason": str(e), "error": str(e)}


@mcp.tool()
def resume_process(pid: int) -> dict[str, object]:
    """Resume a previously suspended process by sending SIGCONT.

    Verifies PID identity via create_time to guard against PID reuse.
    Stale entries are cleaned up automatically.

    Args:
        pid: Process ID to resume.
    """
    try:
        return _resume_process(pid)
    except Exception as e:
        logger.exception("Unexpected error resuming pid=%d", pid)
        return {"resumed": False, "pid": pid, "name": "", "reason": str(e), "error": str(e)}


@mcp.tool()
def get_system_resources_tool() -> dict[str, object]:
    """Get a point-in-time snapshot of system resource usage.

    Includes CPU, memory, disk statistics and top-5 processes by CPU and memory.
    Note: blocks for 1 second for accurate CPU measurement.
    """
    try:
        resources = get_system_resources()
        return {"success": True, "resources": resources.model_dump(), "error": None}
    except Exception as e:
        logger.exception("Failed to get system resources")
        return {"success": False, "resources": None, "error": str(e)}


@mcp.tool()
def clear_caches(targets: list[str], dry_run: bool = True) -> dict[str, object]:
    """Report and optionally clear development cache directories.

    Valid targets: ``app_caches``, ``browser``, ``xcode``, ``homebrew``,
    ``npm``, ``pip``.

    Args:
        targets: List of cache targets to process.
        dry_run: When ``True`` (default), only report sizes without deleting.
    """
    try:
        return _clear_caches(targets=targets, dry_run=dry_run)
    except Exception as e:
        logger.exception("Failed to clear caches")
        return {
            "success": False,
            "results": [],
            "total_size_mb": 0.0,
            "dry_run": dry_run,
            "error": str(e),
        }


if __name__ == "__main__":
    mcp.run(transport="stdio")
