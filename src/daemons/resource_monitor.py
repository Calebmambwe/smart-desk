"""Resource monitor daemon.

Polls system processes every 60 seconds using psutil. Tracks per-PID CPU
history and flags processes that have been idle (CPU < 1%) for 5 consecutive
polls (approximately 5 minutes). Idle recommendations are written to the audit
store — the daemon does NOT auto-suspend processes.

Runs as a long-lived process via launchd.

Usage:
    uv run python -m src.daemons.resource_monitor
"""

from __future__ import annotations

import logging
import sys
import time
from collections import deque

import psutil

from src.mcp_servers.audit_mcp.models import AuditEntry
from src.mcp_servers.audit_mcp.store import AuditStore
from src.mcp_servers.process_mcp.models import is_protected

# ---------------------------------------------------------------------------
# Logging — stderr so this does not interfere with any pipe-based tooling
# ---------------------------------------------------------------------------

logging.basicConfig(
    stream=sys.stderr,
    level=logging.INFO,
    format="%(asctime)s | %(levelname)s | resource-monitor | %(message)s",
)
logger = logging.getLogger("smart-desk.resource-monitor")

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

_POLL_INTERVAL_SECONDS: int = 60

# How many consecutive idle readings before a recommendation is emitted
_IDLE_THRESHOLD_POLLS: int = 5

# CPU percentage below which a reading is considered "idle"
_IDLE_CPU_THRESHOLD: float = 1.0

# Max CPU history to keep per PID (ring buffer)
_HISTORY_SIZE: int = _IDLE_THRESHOLD_POLLS


# ---------------------------------------------------------------------------
# Core polling logic
# ---------------------------------------------------------------------------


class ResourceMonitor:
    """Polls processes and recommends suspending persistently idle ones.

    Attributes:
        _audit_store: The AuditStore to write recommendations to.
        _cpu_history: Per-PID ring buffer of recent CPU% readings.
    """

    def __init__(self, audit_store: AuditStore | None = None) -> None:
        self._audit_store = audit_store or AuditStore()
        # Maps pid → deque of recent cpu_percent readings (most recent last)
        self._cpu_history: dict[int, deque[float]] = {}

    def _record_recommendation(self, pid: int, name: str, create_time: float) -> None:
        """Write a suspend recommendation to the audit store.

        The entry uses action="suspend" and metadata indicating this is a
        recommendation only — the actual suspend must be triggered by the agent.

        Args:
            pid: Process ID.
            name: Process name at time of recommendation.
            create_time: Process create_time for identity verification.
        """
        entry = AuditEntry(
            action="suspend",
            source=str(pid),
            metadata={
                "process_name": name,
                "create_time": create_time,
                "recommendation": True,
                "reason": f"Idle (CPU < {_IDLE_CPU_THRESHOLD}%) for "
                f"{_IDLE_THRESHOLD_POLLS} consecutive polls",
            },
            reversible=False,
        )
        try:
            self._audit_store.append_entry(entry)
            logger.info(
                "Recommendation logged: suspend pid=%d name=%s (idle for %d polls)",
                pid,
                name,
                _IDLE_THRESHOLD_POLLS,
            )
        except Exception as exc:  # noqa: BLE001
            logger.error("Failed to write recommendation to audit store: %s", exc)

    def _poll_once(self) -> None:
        """Run a single poll cycle over all visible processes."""
        # Collect current PIDs so we can prune stale history entries
        current_pids: set[int] = set()

        try:
            proc_iter = psutil.process_iter(attrs=["pid", "name", "cpu_percent", "create_time"])
        except Exception as exc:  # noqa: BLE001
            logger.error("psutil.process_iter failed: %s", exc)
            return

        for proc in proc_iter:
            try:
                info = proc.info
                pid: int = info["pid"]
                name: str = info["name"] or ""
                cpu_pct: float = info["cpu_percent"] or 0.0
                create_time: float = info["create_time"] or 0.0
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                continue
            except Exception as exc:  # noqa: BLE001
                logger.debug("Skipping process due to error: %s", exc)
                continue

            if not pid or not name:
                continue

            current_pids.add(pid)

            # Protected processes are never flagged
            if is_protected(name):
                continue

            # Append CPU reading to ring buffer
            if pid not in self._cpu_history:
                self._cpu_history[pid] = deque(maxlen=_HISTORY_SIZE)
            self._cpu_history[pid].append(cpu_pct)

            history = self._cpu_history[pid]

            # Only flag once we have a full window of readings
            if len(history) < _IDLE_THRESHOLD_POLLS:
                continue

            all_idle = all(reading < _IDLE_CPU_THRESHOLD for reading in history)
            if all_idle:
                self._record_recommendation(pid, name, create_time)
                # Clear history to avoid repeated recommendations for the same stretch
                history.clear()

        # Prune PIDs that have disappeared
        stale_pids = set(self._cpu_history.keys()) - current_pids
        for stale_pid in stale_pids:
            del self._cpu_history[stale_pid]

    def run(self) -> None:
        """Enter the polling loop. Blocks until KeyboardInterrupt."""
        logger.info(
            "Resource monitor started — poll_interval=%ds, idle_threshold=%d polls, "
            "idle_cpu_threshold=%.1f%%",
            _POLL_INTERVAL_SECONDS,
            _IDLE_THRESHOLD_POLLS,
            _IDLE_CPU_THRESHOLD,
        )

        try:
            while True:
                self._poll_once()
                time.sleep(_POLL_INTERVAL_SECONDS)
        except KeyboardInterrupt:
            logger.info("Resource monitor stopped")


# ---------------------------------------------------------------------------
# Daemon entry point
# ---------------------------------------------------------------------------


def run() -> None:
    """Create a ResourceMonitor and start the polling loop."""
    monitor = ResourceMonitor()
    monitor.run()


if __name__ == "__main__":
    run()
