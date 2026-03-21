"""Tests for the resource_monitor daemon."""

from __future__ import annotations

from collections import deque
from typing import TYPE_CHECKING
from unittest.mock import MagicMock, patch

import psutil

from src.daemons.resource_monitor import (
    _IDLE_THRESHOLD_POLLS,
    ResourceMonitor,
)
from src.mcp_servers.audit_mcp.store import AuditStore

if TYPE_CHECKING:
    from pathlib import Path

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _make_mock_proc(
    pid: int,
    name: str,
    cpu_percent: float = 0.0,
    create_time: float = 1000.0,
) -> MagicMock:
    """Build a mock psutil process object."""
    mock = MagicMock()
    mock.info = {
        "pid": pid,
        "name": name,
        "cpu_percent": cpu_percent,
        "create_time": create_time,
    }
    return mock


def _fill_history(monitor: ResourceMonitor, pid: int, readings: list[float]) -> None:
    """Pre-populate the CPU history for a given PID."""
    monitor._cpu_history[pid] = deque(readings, maxlen=_IDLE_THRESHOLD_POLLS)


# ---------------------------------------------------------------------------
# Idle detection
# ---------------------------------------------------------------------------


class TestIdleDetection:
    def test_idle_process_logged_after_threshold_polls(self, audit_log_path: Path) -> None:
        """A process with CPU < threshold for all 5 polls gets a recommendation."""
        store = AuditStore(log_path=audit_log_path)
        monitor = ResourceMonitor(audit_store=store)

        # Pre-fill 4 idle readings so next poll completes the window
        _fill_history(monitor, pid=42, readings=[0.0, 0.0, 0.0, 0.0])

        proc = _make_mock_proc(pid=42, name="IdleApp", cpu_percent=0.0)

        with patch(
            "src.daemons.resource_monitor.psutil.process_iter",
            return_value=[proc],
        ):
            monitor._poll_once()

        entries = store.read_all()
        assert len(entries) == 1
        assert entries[0].action == "suspend"
        assert entries[0].source == "42"
        assert entries[0].metadata["process_name"] == "IdleApp"
        assert entries[0].metadata["recommendation"] is True

    def test_no_recommendation_before_threshold_reached(self, audit_log_path: Path) -> None:
        """Process with only 4 idle readings should NOT be flagged yet."""
        store = AuditStore(log_path=audit_log_path)
        monitor = ResourceMonitor(audit_store=store)

        # Pre-fill only 3 readings — one short of the threshold
        _fill_history(monitor, pid=99, readings=[0.0, 0.0, 0.0])

        proc = _make_mock_proc(pid=99, name="AlmostIdleApp", cpu_percent=0.0)

        with patch(
            "src.daemons.resource_monitor.psutil.process_iter",
            return_value=[proc],
        ):
            monitor._poll_once()

        # Four readings now but still one short
        assert len(store.read_all()) == 0

    def test_active_process_not_flagged(self, audit_log_path: Path) -> None:
        """Process with CPU above threshold is never recommended for suspension."""
        store = AuditStore(log_path=audit_log_path)
        monitor = ResourceMonitor(audit_store=store)

        # 4 idle readings, but the 5th is high CPU — window is not all-idle
        _fill_history(monitor, pid=7, readings=[0.0, 0.0, 0.0, 0.0])

        proc = _make_mock_proc(pid=7, name="ActiveApp", cpu_percent=50.0)

        with patch(
            "src.daemons.resource_monitor.psutil.process_iter",
            return_value=[proc],
        ):
            monitor._poll_once()

        assert len(store.read_all()) == 0

    def test_history_cleared_after_recommendation(self, audit_log_path: Path) -> None:
        """After logging a recommendation, history is cleared to avoid duplicates."""
        store = AuditStore(log_path=audit_log_path)
        monitor = ResourceMonitor(audit_store=store)

        _fill_history(monitor, pid=55, readings=[0.0, 0.0, 0.0, 0.0])

        proc = _make_mock_proc(pid=55, name="IdleApp", cpu_percent=0.0)

        with patch(
            "src.daemons.resource_monitor.psutil.process_iter",
            return_value=[proc],
        ):
            monitor._poll_once()
            # Second poll — history was cleared, so window is incomplete again
            monitor._poll_once()

        # Only one recommendation, not two
        assert len(store.read_all()) == 1


# ---------------------------------------------------------------------------
# Protected process handling
# ---------------------------------------------------------------------------


class TestProtectedProcesses:
    def test_protected_process_never_flagged(self, audit_log_path: Path) -> None:
        """Finder is in the allowlist and must never receive a recommendation."""
        store = AuditStore(log_path=audit_log_path)
        monitor = ResourceMonitor(audit_store=store)

        # Pre-fill full idle window
        _fill_history(monitor, pid=1, readings=[0.0, 0.0, 0.0, 0.0])

        proc = _make_mock_proc(pid=1, name="Finder", cpu_percent=0.0)

        with patch(
            "src.daemons.resource_monitor.psutil.process_iter",
            return_value=[proc],
        ):
            monitor._poll_once()

        assert len(store.read_all()) == 0

    def test_dock_not_flagged(self, audit_log_path: Path) -> None:
        store = AuditStore(log_path=audit_log_path)
        monitor = ResourceMonitor(audit_store=store)
        _fill_history(monitor, pid=2, readings=[0.0, 0.0, 0.0, 0.0])

        proc = _make_mock_proc(pid=2, name="Dock", cpu_percent=0.0)

        with patch(
            "src.daemons.resource_monitor.psutil.process_iter",
            return_value=[proc],
        ):
            monitor._poll_once()

        assert len(store.read_all()) == 0

    def test_unprotected_process_is_flagged(self, audit_log_path: Path) -> None:
        """An unprotected process with sustained idle CPU is flagged."""
        store = AuditStore(log_path=audit_log_path)
        monitor = ResourceMonitor(audit_store=store)
        _fill_history(monitor, pid=300, readings=[0.0, 0.0, 0.0, 0.0])

        proc = _make_mock_proc(pid=300, name="Slack", cpu_percent=0.0)

        with patch(
            "src.daemons.resource_monitor.psutil.process_iter",
            return_value=[proc],
        ):
            monitor._poll_once()

        entries = store.read_all()
        assert len(entries) == 1
        assert entries[0].metadata["process_name"] == "Slack"


# ---------------------------------------------------------------------------
# Graceful error handling
# ---------------------------------------------------------------------------


class TestGracefulErrorHandling:
    def test_no_such_process_during_poll(self, audit_log_path: Path) -> None:
        """Process disappearing mid-poll is silently skipped."""
        store = AuditStore(log_path=audit_log_path)
        monitor = ResourceMonitor(audit_store=store)

        bad_proc = MagicMock()
        type(bad_proc).info = property(
            lambda self: (_ for _ in ()).throw(psutil.NoSuchProcess(pid=888))
        )

        good_proc = _make_mock_proc(pid=5, name="StillAlive", cpu_percent=10.0)

        with patch(
            "src.daemons.resource_monitor.psutil.process_iter",
            return_value=[bad_proc, good_proc],
        ):
            # Should not raise
            monitor._poll_once()

        # StillAlive has only one reading (10% CPU) — no recommendation
        assert len(store.read_all()) == 0
        assert 5 in monitor._cpu_history

    def test_access_denied_during_poll(self, audit_log_path: Path) -> None:
        """AccessDenied processes are skipped silently."""
        store = AuditStore(log_path=audit_log_path)
        monitor = ResourceMonitor(audit_store=store)

        restricted = MagicMock()
        type(restricted).info = property(
            lambda self: (_ for _ in ()).throw(psutil.AccessDenied(pid=999))
        )

        with patch(
            "src.daemons.resource_monitor.psutil.process_iter",
            return_value=[restricted],
        ):
            monitor._poll_once()

        assert len(store.read_all()) == 0

    def test_stale_pids_pruned_after_process_exits(self, audit_log_path: Path) -> None:
        """PIDs that no longer appear in process_iter are removed from history."""
        store = AuditStore(log_path=audit_log_path)
        monitor = ResourceMonitor(audit_store=store)

        # Seed history for a PID that won't appear in the next poll
        _fill_history(monitor, pid=777, readings=[0.0, 0.5])

        # Poll with an empty process list (PID 777 has exited)
        with patch(
            "src.daemons.resource_monitor.psutil.process_iter",
            return_value=[],
        ):
            monitor._poll_once()

        assert 777 not in monitor._cpu_history

    def test_process_iter_failure_does_not_crash(self, audit_log_path: Path) -> None:
        """If psutil.process_iter itself raises, the poll is skipped gracefully."""
        store = AuditStore(log_path=audit_log_path)
        monitor = ResourceMonitor(audit_store=store)

        with patch(
            "src.daemons.resource_monitor.psutil.process_iter",
            side_effect=RuntimeError("psutil internal error"),
        ):
            monitor._poll_once()

        assert len(store.read_all()) == 0


# ---------------------------------------------------------------------------
# Audit store write failures
# ---------------------------------------------------------------------------


class TestAuditStoreFailure:
    def test_recommendation_write_failure_does_not_crash(self, audit_log_path: Path) -> None:
        """If the audit store raises, the daemon logs the error and continues."""
        store = AuditStore(log_path=audit_log_path)
        monitor = ResourceMonitor(audit_store=store)

        _fill_history(monitor, pid=42, readings=[0.0, 0.0, 0.0, 0.0])

        proc = _make_mock_proc(pid=42, name="IdleApp", cpu_percent=0.0)

        with (
            patch(
                "src.daemons.resource_monitor.psutil.process_iter",
                return_value=[proc],
            ),
            patch.object(
                store,
                "append_entry",
                side_effect=OSError("disk full"),
            ),
        ):
            # Should not raise
            monitor._poll_once()


# ---------------------------------------------------------------------------
# CPU history tracking
# ---------------------------------------------------------------------------


class TestCpuHistoryTracking:
    def test_history_grows_per_poll(self, audit_log_path: Path) -> None:
        """After each poll, the CPU reading is appended to the history."""
        store = AuditStore(log_path=audit_log_path)
        monitor = ResourceMonitor(audit_store=store)

        proc = _make_mock_proc(pid=10, name="MyApp", cpu_percent=5.0)

        with patch(
            "src.daemons.resource_monitor.psutil.process_iter",
            return_value=[proc],
        ):
            monitor._poll_once()

        assert 10 in monitor._cpu_history
        assert list(monitor._cpu_history[10]) == [5.0]

    def test_history_capped_at_max_size(self, audit_log_path: Path) -> None:
        """History deque does not grow beyond _IDLE_THRESHOLD_POLLS entries."""
        store = AuditStore(log_path=audit_log_path)
        monitor = ResourceMonitor(audit_store=store)

        # Fill beyond max with active CPU so no recommendation fires
        for reading in range(_IDLE_THRESHOLD_POLLS + 3):
            _fill_history(monitor, pid=20, readings=[float(reading + 10)])
            proc = _make_mock_proc(pid=20, name="MyApp", cpu_percent=float(reading + 10))
            with patch(
                "src.daemons.resource_monitor.psutil.process_iter",
                return_value=[proc],
            ):
                monitor._poll_once()

        assert len(monitor._cpu_history[20]) <= _IDLE_THRESHOLD_POLLS

    def test_new_pid_starts_empty_history(self, audit_log_path: Path) -> None:
        """A PID seen for the first time starts with one reading."""
        store = AuditStore(log_path=audit_log_path)
        monitor = ResourceMonitor(audit_store=store)

        assert 123 not in monitor._cpu_history

        proc = _make_mock_proc(pid=123, name="NewApp", cpu_percent=30.0)

        with patch(
            "src.daemons.resource_monitor.psutil.process_iter",
            return_value=[proc],
        ):
            monitor._poll_once()

        assert 123 in monitor._cpu_history
        assert len(monitor._cpu_history[123]) == 1
