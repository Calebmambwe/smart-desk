"""Tests for process-mcp: models, monitor, suspender, cache_cleaner, server."""

from __future__ import annotations

import json
import signal
from pathlib import Path
from unittest.mock import MagicMock, patch

import psutil
import pytest

from src.mcp_servers.process_mcp import server as process_server
from src.mcp_servers.process_mcp.models import (
    ProcessInfo,
    SuspendedProcess,
    SystemResources,
    is_protected,
)
from src.mcp_servers.process_mcp.monitor import list_processes
from src.mcp_servers.process_mcp.suspender import resume_process, suspend_process

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _make_proc_info(
    pid: int = 1234,
    name: str = "TestApp",
    cpu_percent: float = 10.0,
    memory_mb: float = 100.0,
    status: str = "running",
    create_time: float = 1000.0,
    username: str = "user",
    is_protected_flag: bool = False,
) -> ProcessInfo:
    return ProcessInfo(
        pid=pid,
        name=name,
        cpu_percent=cpu_percent,
        memory_mb=memory_mb,
        status=status,
        create_time=create_time,
        username=username,
        is_protected=is_protected_flag,
    )


def _mock_psutil_proc(
    pid: int,
    name: str = "TestApp",
    cpu_percent: float = 5.0,
    rss: int = 100 * 1024 * 1024,
    status: str = "running",
    create_time: float = 1000.0,
    username: str = "user",
) -> MagicMock:
    """Build a mock psutil Process object."""
    mock = MagicMock()
    mock.info = {
        "pid": pid,
        "name": name,
        "cpu_percent": cpu_percent,
        "memory_info": MagicMock(rss=rss),
        "status": status,
        "create_time": create_time,
        "username": username,
    }
    mock.name.return_value = name
    mock.create_time.return_value = create_time
    return mock


# ---------------------------------------------------------------------------
# Model tests
# ---------------------------------------------------------------------------


class TestModels:
    def test_process_info_fields(self) -> None:
        p = _make_proc_info()
        assert p.pid == 1234
        assert p.name == "TestApp"
        assert p.cpu_percent == 10.0
        assert p.memory_mb == 100.0
        assert p.status == "running"
        assert p.is_protected is False

    def test_suspended_process_fields(self) -> None:
        sp = SuspendedProcess(
            pid=1, name="App", create_time=500.0, stopped_at="2024-01-01T00:00:00+00:00"
        )
        assert sp.pid == 1
        assert sp.create_time == 500.0

    def test_system_resources_fields(self) -> None:
        sr = SystemResources(
            cpu_percent=25.0,
            cpu_count=8,
            memory_total_gb=16.0,
            memory_used_gb=8.0,
            memory_percent=50.0,
            disk_total_gb=500.0,
            disk_used_gb=200.0,
            disk_percent=40.0,
            top_cpu_processes=[],
            top_memory_processes=[],
        )
        assert sr.cpu_count == 8

    def test_json_roundtrip_process_info(self) -> None:
        p = _make_proc_info(pid=42, name="Safari")
        restored = ProcessInfo.model_validate_json(p.model_dump_json())
        assert restored.pid == 42
        assert restored.name == "Safari"


# ---------------------------------------------------------------------------
# Allowlist tests
# ---------------------------------------------------------------------------


class TestAllowlist:
    def test_finder_is_protected(self) -> None:
        assert is_protected("Finder") is True

    def test_case_insensitive(self) -> None:
        assert is_protected("finder") is True
        assert is_protected("FINDER") is True

    def test_vpn_wildcard(self) -> None:
        assert is_protected("VPNAgent") is True
        assert is_protected("VPN Client") is True

    def test_smart_desk_wildcard(self) -> None:
        assert is_protected("smart-desk-daemon") is True

    def test_unknown_process_not_protected(self) -> None:
        assert is_protected("Slack") is False
        assert is_protected("iTerm2") is False

    def test_substring_match(self) -> None:
        # "keychain" entry should match "Keychain Access"
        assert is_protected("Keychain Access") is True

    def test_dock_is_protected(self) -> None:
        assert is_protected("Dock") is True


# ---------------------------------------------------------------------------
# Monitor tests
# ---------------------------------------------------------------------------


class TestMonitor:
    def _build_iter_return(self, procs: list[MagicMock]) -> MagicMock:
        """Return a mock that iterates over the given mock processes."""
        mock_iter = MagicMock()
        mock_iter.__iter__ = MagicMock(return_value=iter(procs))
        return mock_iter

    @patch("src.mcp_servers.process_mcp.monitor.psutil.process_iter")
    def test_list_processes_sorts_by_cpu(self, mock_iter: MagicMock) -> None:
        p1 = _mock_psutil_proc(pid=1, name="Low", cpu_percent=5.0)
        p2 = _mock_psutil_proc(pid=2, name="High", cpu_percent=50.0)
        p3 = _mock_psutil_proc(pid=3, name="Mid", cpu_percent=20.0)
        mock_iter.return_value = [p1, p2, p3]

        results = list_processes(sort_by="cpu", top_n=10)
        assert results[0].name == "High"
        assert results[1].name == "Mid"
        assert results[2].name == "Low"

    @patch("src.mcp_servers.process_mcp.monitor.psutil.process_iter")
    def test_list_processes_sorts_by_memory(self, mock_iter: MagicMock) -> None:
        p1 = _mock_psutil_proc(pid=1, name="Small", rss=50 * 1024 * 1024)
        p2 = _mock_psutil_proc(pid=2, name="Large", rss=500 * 1024 * 1024)
        mock_iter.return_value = [p1, p2]

        results = list_processes(sort_by="memory", top_n=10)
        assert results[0].name == "Large"

    @patch("src.mcp_servers.process_mcp.monitor.psutil.process_iter")
    def test_list_processes_top_n_limits_results(self, mock_iter: MagicMock) -> None:
        procs = [_mock_psutil_proc(pid=i, name=f"App{i}", cpu_percent=float(i)) for i in range(10)]
        mock_iter.return_value = procs

        results = list_processes(sort_by="cpu", top_n=3)
        assert len(results) == 3

    @patch("src.mcp_servers.process_mcp.monitor.psutil.process_iter")
    def test_list_processes_skips_no_such_process(self, mock_iter: MagicMock) -> None:
        good = _mock_psutil_proc(pid=1, name="Good")
        bad = MagicMock()
        bad.info = None
        # Make accessing .info raise NoSuchProcess
        type(bad).info = property(lambda self: (_ for _ in ()).throw(psutil.NoSuchProcess(pid=999)))
        mock_iter.return_value = [bad, good]

        results = list_processes(sort_by="cpu", top_n=10)
        assert all(r.name != "" for r in results)

    @patch("src.mcp_servers.process_mcp.monitor.psutil.process_iter")
    def test_list_processes_marks_protected(self, mock_iter: MagicMock) -> None:
        finder = _mock_psutil_proc(pid=1, name="Finder")
        app = _mock_psutil_proc(pid=2, name="MyApp")
        mock_iter.return_value = [finder, app]

        results = list_processes(sort_by="cpu", top_n=10)
        finder_result = next(r for r in results if r.name == "Finder")
        app_result = next(r for r in results if r.name == "MyApp")
        assert finder_result.is_protected is True
        assert app_result.is_protected is False


# ---------------------------------------------------------------------------
# Suspender tests
# ---------------------------------------------------------------------------


class TestSuspender:
    @pytest.fixture(autouse=True)
    def _patch_state_file(self, tmp_path: Path) -> None:
        """Redirect state file to a temp location."""
        import src.mcp_servers.process_mcp.suspender as suspender_mod

        self._original_state = suspender_mod._STATE_FILE
        suspender_mod._STATE_FILE = tmp_path / "suspended.json"
        yield
        suspender_mod._STATE_FILE = self._original_state

    # --- Allowlist blocking ---

    @patch("src.mcp_servers.process_mcp.suspender.psutil.Process")
    def test_suspend_blocked_for_finder(self, mock_proc_cls: MagicMock) -> None:
        mock_proc = MagicMock()
        mock_proc.name.return_value = "Finder"
        mock_proc.create_time.return_value = 1000.0
        mock_proc_cls.return_value = mock_proc

        result = suspend_process(pid=100)
        assert result["suspended"] is False
        assert "Protected" in str(result["reason"])
        assert "Finder" in str(result["reason"])

    @patch("src.mcp_servers.process_mcp.suspender.psutil.Process")
    def test_suspend_blocked_for_vpn_wildcard(self, mock_proc_cls: MagicMock) -> None:
        mock_proc = MagicMock()
        mock_proc.name.return_value = "VPNClient"
        mock_proc.create_time.return_value = 1000.0
        mock_proc_cls.return_value = mock_proc

        result = suspend_process(pid=200)
        assert result["suspended"] is False
        assert "Protected" in str(result["reason"])

    # --- SIP protection ---

    @patch("src.mcp_servers.process_mcp.suspender.os.kill")
    @patch("src.mcp_servers.process_mcp.suspender.psutil.Process")
    def test_suspend_sip_protection(self, mock_proc_cls: MagicMock, mock_kill: MagicMock) -> None:
        mock_proc = MagicMock()
        mock_proc.name.return_value = "SomeSystemProc"
        mock_proc.create_time.return_value = 1000.0
        mock_proc_cls.return_value = mock_proc
        mock_kill.side_effect = PermissionError("SIP")

        result = suspend_process(pid=300)
        assert result["suspended"] is False
        assert result["reason"] == "SIP-protected process"
        assert result["error"] is None

    # --- Process not found ---

    @patch("src.mcp_servers.process_mcp.suspender.psutil.Process")
    def test_suspend_process_not_found(self, mock_proc_cls: MagicMock) -> None:
        mock_proc_cls.side_effect = psutil.NoSuchProcess(pid=999)

        result = suspend_process(pid=999)
        assert result["suspended"] is False
        assert "not found" in str(result["reason"]).lower()

    # --- Successful suspend ---

    @patch("src.mcp_servers.process_mcp.suspender._log_to_audit")
    @patch("src.mcp_servers.process_mcp.suspender.os.kill")
    @patch("src.mcp_servers.process_mcp.suspender.psutil.Process")
    def test_suspend_success(
        self, mock_proc_cls: MagicMock, mock_kill: MagicMock, mock_audit: MagicMock, tmp_path: Path
    ) -> None:
        mock_proc = MagicMock()
        mock_proc.name.return_value = "Slack"
        mock_proc.create_time.return_value = 1000.0
        mock_proc_cls.return_value = mock_proc
        mock_kill.return_value = None

        result = suspend_process(pid=500)
        assert result["suspended"] is True
        assert result["pid"] == 500
        assert result["name"] == "Slack"
        mock_kill.assert_called_once_with(500, signal.SIGSTOP)

    # --- PID reuse detection ---

    @patch("src.mcp_servers.process_mcp.suspender._log_to_audit")
    @patch("src.mcp_servers.process_mcp.suspender.os.kill")
    @patch("src.mcp_servers.process_mcp.suspender.psutil.Process")
    def test_resume_detects_pid_reuse(
        self,
        mock_proc_cls: MagicMock,
        mock_kill: MagicMock,
        mock_audit: MagicMock,
        tmp_path: Path,
    ) -> None:
        """Suspend with create_time=100.0, resume when create_time=200.0 — PID was reused."""
        import src.mcp_servers.process_mcp.suspender as suspender_mod

        # Write a fake suspended entry with create_time=100.0
        state = {
            "777": SuspendedProcess(
                pid=777,
                name="OldApp",
                create_time=100.0,
                stopped_at="2024-01-01T00:00:00+00:00",
            )
        }
        state_file = suspender_mod._STATE_FILE
        state_file.parent.mkdir(parents=True, exist_ok=True)
        state_file.write_text(
            json.dumps({pid_str: entry.model_dump() for pid_str, entry in state.items()})
        )

        # Current process has create_time=200.0 (different process)
        mock_proc = MagicMock()
        mock_proc.create_time.return_value = 200.0
        mock_proc_cls.return_value = mock_proc

        result = resume_process(pid=777)

        assert result["resumed"] is False
        assert "PID reuse" in str(result["reason"])
        # SIGCONT must NOT have been sent
        mock_kill.assert_not_called()
        # Stale entry must be cleaned up
        remaining = json.loads(state_file.read_text())
        assert "777" not in remaining

    @patch("src.mcp_servers.process_mcp.suspender._log_to_audit")
    @patch("src.mcp_servers.process_mcp.suspender.os.kill")
    @patch("src.mcp_servers.process_mcp.suspender.psutil.Process")
    def test_resume_success_when_create_time_matches(
        self,
        mock_proc_cls: MagicMock,
        mock_kill: MagicMock,
        mock_audit: MagicMock,
        tmp_path: Path,
    ) -> None:
        import src.mcp_servers.process_mcp.suspender as suspender_mod

        state = {
            "888": SuspendedProcess(
                pid=888,
                name="RealApp",
                create_time=500.0,
                stopped_at="2024-01-01T00:00:00+00:00",
            )
        }
        state_file = suspender_mod._STATE_FILE
        state_file.parent.mkdir(parents=True, exist_ok=True)
        state_file.write_text(
            json.dumps({pid_str: entry.model_dump() for pid_str, entry in state.items()})
        )

        mock_proc = MagicMock()
        mock_proc.create_time.return_value = 500.0
        mock_proc_cls.return_value = mock_proc
        mock_kill.return_value = None

        result = resume_process(pid=888)

        assert result["resumed"] is True
        mock_kill.assert_called_once_with(888, signal.SIGCONT)
        remaining = json.loads(state_file.read_text())
        assert "888" not in remaining

    def test_resume_no_suspended_entry(self) -> None:
        result = resume_process(pid=9999)
        assert result["resumed"] is False
        assert "No suspended entry" in str(result["reason"])

    @patch("src.mcp_servers.process_mcp.suspender.os.kill")
    @patch("src.mcp_servers.process_mcp.suspender.psutil.Process")
    def test_suspend_process_lookup_error(
        self, mock_proc_cls: MagicMock, mock_kill: MagicMock
    ) -> None:
        mock_proc = MagicMock()
        mock_proc.name.return_value = "AnyApp"
        mock_proc.create_time.return_value = 1000.0
        mock_proc_cls.return_value = mock_proc
        mock_kill.side_effect = ProcessLookupError

        result = suspend_process(pid=123)
        assert result["suspended"] is False
        assert "not found" in str(result["reason"]).lower()


# ---------------------------------------------------------------------------
# Cache cleaner tests
# ---------------------------------------------------------------------------


class TestCacheCleaner:
    @patch("src.mcp_servers.process_mcp.cache_cleaner.shutil.rmtree")
    def test_dry_run_does_not_call_rmtree(self, mock_rmtree: MagicMock, tmp_path: Path) -> None:
        from src.mcp_servers.process_mcp.cache_cleaner import clear_caches

        # patch _CACHE_TARGETS to use tmp_path
        target_dir = tmp_path / "npm_cache"
        target_dir.mkdir()
        (target_dir / "file.txt").write_text("data")

        import src.mcp_servers.process_mcp.cache_cleaner as cc_mod

        original = cc_mod._CACHE_TARGETS["npm"]
        cc_mod._CACHE_TARGETS["npm"] = [target_dir]
        try:
            result = clear_caches(targets=["npm"], dry_run=True)
            assert result["success"] is True
            assert result["dry_run"] is True
            mock_rmtree.assert_not_called()
        finally:
            cc_mod._CACHE_TARGETS["npm"] = original

    @patch("src.mcp_servers.process_mcp.cache_cleaner.shutil.rmtree")
    def test_real_run_calls_rmtree(self, mock_rmtree: MagicMock, tmp_path: Path) -> None:
        from src.mcp_servers.process_mcp.cache_cleaner import clear_caches

        target_dir = tmp_path / "npm_cache"
        target_dir.mkdir()
        (target_dir / "file.txt").write_text("data")

        import src.mcp_servers.process_mcp.cache_cleaner as cc_mod

        original = cc_mod._CACHE_TARGETS["npm"]
        cc_mod._CACHE_TARGETS["npm"] = [target_dir]
        try:
            result = clear_caches(targets=["npm"], dry_run=False)
            assert result["success"] is True
            mock_rmtree.assert_called_once()
        finally:
            cc_mod._CACHE_TARGETS["npm"] = original

    def test_unknown_target_returns_error(self) -> None:
        from src.mcp_servers.process_mcp.cache_cleaner import clear_caches

        result = clear_caches(targets=["totally_fake_target"])
        assert result["success"] is False
        assert "Unknown target" in str(result["error"])

    def test_nonexistent_path_handled_gracefully(self) -> None:
        import src.mcp_servers.process_mcp.cache_cleaner as cc_mod
        from src.mcp_servers.process_mcp.cache_cleaner import clear_caches

        original = cc_mod._CACHE_TARGETS["xcode"]
        cc_mod._CACHE_TARGETS["xcode"] = [Path("/nonexistent/path/that/does/not/exist")]
        try:
            result = clear_caches(targets=["xcode"], dry_run=True)
            assert result["success"] is True
            # Should report 0 size for nonexistent path
            assert result["total_size_mb"] == 0.0
        finally:
            cc_mod._CACHE_TARGETS["xcode"] = original

    def test_size_reported_in_dry_run(self, tmp_path: Path) -> None:
        from src.mcp_servers.process_mcp.cache_cleaner import clear_caches

        target_dir = tmp_path / "npm_data"
        target_dir.mkdir()
        # Write 100KB of data (must be large enough to not round to 0.00 MB)
        (target_dir / "data.bin").write_bytes(b"x" * 102400)

        import src.mcp_servers.process_mcp.cache_cleaner as cc_mod

        original = cc_mod._CACHE_TARGETS["npm"]
        cc_mod._CACHE_TARGETS["npm"] = [target_dir]
        try:
            result = clear_caches(targets=["npm"], dry_run=True)
            assert result["success"] is True
            assert result["total_size_mb"] > 0.0
        finally:
            cc_mod._CACHE_TARGETS["npm"] = original


# ---------------------------------------------------------------------------
# Server integration tests
# ---------------------------------------------------------------------------


class TestServerIntegration:
    """Call MCP tool functions directly — no HTTP, no subprocess."""

    @patch("src.mcp_servers.process_mcp.server.list_processes")
    def test_list_processes_tool_success(self, mock_list: MagicMock) -> None:
        mock_list.return_value = [_make_proc_info(pid=1, name="Finder")]

        result = process_server.list_processes_tool(sort_by="cpu", top_n=10)
        assert result["success"] is True
        assert result["count"] == 1
        assert result["error"] is None

    @patch("src.mcp_servers.process_mcp.server.list_processes")
    def test_list_processes_tool_error_handled(self, mock_list: MagicMock) -> None:
        mock_list.side_effect = RuntimeError("psutil broke")

        result = process_server.list_processes_tool(sort_by="cpu", top_n=10)
        assert result["success"] is False
        assert "psutil broke" in str(result["error"])

    @patch("src.mcp_servers.process_mcp.server._suspend_process")
    def test_suspend_process_tool_delegates(self, mock_suspend: MagicMock) -> None:
        mock_suspend.return_value = {"suspended": True, "pid": 1, "name": "App", "error": None}

        result = process_server.suspend_process(pid=1)
        assert result["suspended"] is True
        mock_suspend.assert_called_once_with(1)

    @patch("src.mcp_servers.process_mcp.server._resume_process")
    def test_resume_process_tool_delegates(self, mock_resume: MagicMock) -> None:
        mock_resume.return_value = {"resumed": True, "pid": 1, "name": "App", "error": None}

        result = process_server.resume_process(pid=1)
        assert result["resumed"] is True
        mock_resume.assert_called_once_with(1)

    @patch("src.mcp_servers.process_mcp.server.get_system_resources")
    def test_get_system_resources_tool_success(self, mock_resources: MagicMock) -> None:
        mock_resources.return_value = SystemResources(
            cpu_percent=10.0,
            cpu_count=4,
            memory_total_gb=16.0,
            memory_used_gb=8.0,
            memory_percent=50.0,
            disk_total_gb=500.0,
            disk_used_gb=100.0,
            disk_percent=20.0,
            top_cpu_processes=[],
            top_memory_processes=[],
        )

        result = process_server.get_system_resources_tool()
        assert result["success"] is True
        assert result["error"] is None
        assert result["resources"]["cpu_count"] == 4

    @patch("src.mcp_servers.process_mcp.server._clear_caches")
    def test_clear_caches_tool_dry_run(self, mock_clear: MagicMock) -> None:
        mock_clear.return_value = {
            "success": True,
            "results": [],
            "total_size_mb": 50.0,
            "dry_run": True,
            "error": None,
        }

        result = process_server.clear_caches(targets=["npm"], dry_run=True)
        assert result["success"] is True
        assert result["dry_run"] is True
        mock_clear.assert_called_once_with(targets=["npm"], dry_run=True)
