"""Tests for sync-mcp: keychain, rclone, git_sync, and sync_status."""

from __future__ import annotations

from typing import TYPE_CHECKING
from unittest.mock import MagicMock, patch

import pytest

if TYPE_CHECKING:
    from pathlib import Path

# ---------------------------------------------------------------------------
# keychain tests
# ---------------------------------------------------------------------------


class TestGetGcsCredentials:
    """Tests for keychain.get_gcs_credentials."""

    def test_returns_credential_on_success(self) -> None:
        """Should return stripped stdout when the security command succeeds."""
        from src.mcp_servers.sync_mcp.keychain import get_gcs_credentials

        mock_result = MagicMock()
        mock_result.returncode = 0
        mock_result.stdout = "  my-secret-token\n"
        mock_result.stderr = ""

        with patch("subprocess.run", return_value=mock_result) as mock_run:
            result = get_gcs_credentials("my-gcs-service")

        assert result == "my-secret-token"
        mock_run.assert_called_once_with(
            ["security", "find-generic-password", "-s", "my-gcs-service", "-w"],
            capture_output=True,
            text=True,
        )

    def test_raises_runtime_error_on_failure(self) -> None:
        """Should raise RuntimeError when the security command exits non-zero."""
        from src.mcp_servers.sync_mcp.keychain import get_gcs_credentials

        mock_result = MagicMock()
        mock_result.returncode = 44
        mock_result.stdout = ""
        mock_result.stderr = "SecKeychainSearchCopyNext: The specified item could not be found."

        with (
            patch("subprocess.run", return_value=mock_result),
            pytest.raises(RuntimeError, match="Failed to retrieve credential"),
        ):
            get_gcs_credentials("nonexistent-service")

    def test_error_message_includes_exit_code(self) -> None:
        """RuntimeError message should include the exit code for diagnostics."""
        from src.mcp_servers.sync_mcp.keychain import get_gcs_credentials

        mock_result = MagicMock()
        mock_result.returncode = 128
        mock_result.stdout = ""
        mock_result.stderr = "access denied"

        with (
            patch("subprocess.run", return_value=mock_result),
            pytest.raises(RuntimeError, match="128"),
        ):
            get_gcs_credentials("locked-service")

    def test_does_not_log_credential_content(self) -> None:
        """The credential value must never appear in log output."""
        from src.mcp_servers.sync_mcp import keychain

        secret_value = "SUPER_SECRET_TOKEN_XYZ"
        mock_result = MagicMock()
        mock_result.returncode = 0
        mock_result.stdout = secret_value
        mock_result.stderr = ""

        with (
            patch("subprocess.run", return_value=mock_result),
            patch.object(keychain.logger, "info") as mock_log,
        ):
            keychain.get_gcs_credentials("my-service")

        for call in mock_log.call_args_list:
            log_message = " ".join(str(a) for a in call.args)
            assert secret_value not in log_message, "Credential leaked into log!"


# ---------------------------------------------------------------------------
# rclone tests
# ---------------------------------------------------------------------------


class TestSyncToGcs:
    """Tests for rclone.sync_to_gcs."""

    def _make_proc(self, returncode: int = 0, stdout: str = "", stderr: str = "") -> MagicMock:
        m = MagicMock()
        m.returncode = returncode
        m.stdout = stdout
        m.stderr = stderr
        return m

    def test_returns_error_when_rclone_not_installed(self) -> None:
        from src.mcp_servers.sync_mcp.rclone import sync_to_gcs

        with patch("shutil.which", return_value=None):
            result = sync_to_gcs("/tmp/local", "gs://bucket")

        assert result["success"] is False
        assert "rclone not installed" in str(result["error"])
        assert "brew install rclone" in str(result["error"])

    def test_builds_copy_command_by_default(self) -> None:
        from src.mcp_servers.sync_mcp.rclone import sync_to_gcs

        with (
            patch("shutil.which", return_value="/usr/local/bin/rclone"),
            patch("subprocess.run", return_value=self._make_proc()) as mock_run,
            patch("src.mcp_servers.sync_mcp.rclone._AUDIT_STORE"),
        ):
            sync_to_gcs("/tmp/local", "gs://bucket")

        cmd = mock_run.call_args.args[0]
        assert cmd[0] == "rclone"
        assert cmd[1] == "copy"
        assert "/tmp/local" in cmd
        assert "gs://bucket" in cmd

    def test_dry_run_flag_added_when_true(self) -> None:
        from src.mcp_servers.sync_mcp.rclone import sync_to_gcs

        with (
            patch("shutil.which", return_value="/usr/local/bin/rclone"),
            patch("subprocess.run", return_value=self._make_proc()) as mock_run,
            patch("src.mcp_servers.sync_mcp.rclone._AUDIT_STORE"),
        ):
            sync_to_gcs("/tmp/local", "gs://bucket", dry_run=True)

        cmd = mock_run.call_args.args[0]
        assert "--dry-run" in cmd

    def test_dry_run_flag_absent_when_false(self) -> None:
        from src.mcp_servers.sync_mcp.rclone import sync_to_gcs

        with (
            patch("shutil.which", return_value="/usr/local/bin/rclone"),
            patch("subprocess.run", return_value=self._make_proc()) as mock_run,
            patch("src.mcp_servers.sync_mcp.rclone._AUDIT_STORE"),
        ):
            sync_to_gcs("/tmp/local", "gs://bucket", dry_run=False)

        cmd = mock_run.call_args.args[0]
        assert "--dry-run" not in cmd

    def test_bandwidth_limit_added_when_provided(self) -> None:
        from src.mcp_servers.sync_mcp.rclone import sync_to_gcs

        with (
            patch("shutil.which", return_value="/usr/local/bin/rclone"),
            patch("subprocess.run", return_value=self._make_proc()) as mock_run,
            patch("src.mcp_servers.sync_mcp.rclone._AUDIT_STORE"),
        ):
            sync_to_gcs("/tmp/local", "gs://bucket", bandwidth_limit="5M")

        cmd = mock_run.call_args.args[0]
        assert "--bwlimit" in cmd
        bwlimit_idx = cmd.index("--bwlimit")
        assert cmd[bwlimit_idx + 1] == "5M"

    def test_sync_mode_includes_delete_during_flag(self) -> None:
        from src.mcp_servers.sync_mcp.rclone import sync_to_gcs

        with (
            patch("shutil.which", return_value="/usr/local/bin/rclone"),
            patch("subprocess.run", return_value=self._make_proc()) as mock_run,
            patch("src.mcp_servers.sync_mcp.rclone._AUDIT_STORE"),
        ):
            result = sync_to_gcs("/tmp/local", "gs://bucket", mode="sync", dry_run=False)

        cmd = mock_run.call_args.args[0]
        assert cmd[1] == "sync"
        assert "--delete-during" in cmd
        assert "warnings" in result
        assert any("delete" in str(w).lower() for w in result["warnings"])  # type: ignore[union-attr]

    def test_success_result_structure(self) -> None:
        from src.mcp_servers.sync_mcp.rclone import sync_to_gcs

        with (
            patch("shutil.which", return_value="/usr/local/bin/rclone"),
            patch("subprocess.run", return_value=self._make_proc()),
            patch("src.mcp_servers.sync_mcp.rclone._AUDIT_STORE"),
        ):
            result = sync_to_gcs("/tmp/local", "gs://bucket")

        assert result["success"] is True
        assert "result" in result
        r = result["result"]
        assert isinstance(r, dict)
        assert r["target"] == "gcs"  # type: ignore[index]
        assert r["local_path"] == "/tmp/local"  # type: ignore[index]
        assert r["remote_path"] == "gs://bucket"  # type: ignore[index]

    def test_failed_rclone_exit_code(self) -> None:
        from src.mcp_servers.sync_mcp.rclone import sync_to_gcs

        with (
            patch("shutil.which", return_value="/usr/local/bin/rclone"),
            patch(
                "subprocess.run",
                return_value=self._make_proc(returncode=1, stderr="fatal error"),
            ),
            patch("src.mcp_servers.sync_mcp.rclone._AUDIT_STORE"),
        ):
            result = sync_to_gcs("/tmp/local", "gs://bucket", dry_run=False)

        r = result["result"]
        assert isinstance(r, dict)
        assert r["status"] == "failed"  # type: ignore[index]


class TestSyncFromGcs:
    """Tests for rclone.sync_from_gcs."""

    def _make_proc(self, returncode: int = 0, stdout: str = "", stderr: str = "") -> MagicMock:
        m = MagicMock()
        m.returncode = returncode
        m.stdout = stdout
        m.stderr = stderr
        return m

    def test_returns_error_when_rclone_not_installed(self) -> None:
        from src.mcp_servers.sync_mcp.rclone import sync_from_gcs

        with patch("shutil.which", return_value=None):
            result = sync_from_gcs("gs://bucket", "/tmp/local")

        assert result["success"] is False
        assert "rclone not installed" in str(result["error"])

    def test_always_uses_copy_mode(self) -> None:
        from src.mcp_servers.sync_mcp.rclone import sync_from_gcs

        with (
            patch("shutil.which", return_value="/usr/local/bin/rclone"),
            patch("subprocess.run", return_value=self._make_proc()) as mock_run,
            patch("src.mcp_servers.sync_mcp.rclone._AUDIT_STORE"),
        ):
            sync_from_gcs("gs://bucket", "/tmp/local")

        cmd = mock_run.call_args.args[0]
        # First positional arg after "rclone" must be "copy"
        assert cmd[1] == "copy"
        # Must NOT use "sync" (which could delete local files)
        assert "sync" not in cmd

    def test_dry_run_flag_added_when_true(self) -> None:
        from src.mcp_servers.sync_mcp.rclone import sync_from_gcs

        with (
            patch("shutil.which", return_value="/usr/local/bin/rclone"),
            patch("subprocess.run", return_value=self._make_proc()) as mock_run,
            patch("src.mcp_servers.sync_mcp.rclone._AUDIT_STORE"),
        ):
            sync_from_gcs("gs://bucket", "/tmp/local", dry_run=True)

        cmd = mock_run.call_args.args[0]
        assert "--dry-run" in cmd

    def test_bucket_comes_before_local_path_in_command(self) -> None:
        from src.mcp_servers.sync_mcp.rclone import sync_from_gcs

        with (
            patch("shutil.which", return_value="/usr/local/bin/rclone"),
            patch("subprocess.run", return_value=self._make_proc()) as mock_run,
            patch("src.mcp_servers.sync_mcp.rclone._AUDIT_STORE"),
        ):
            sync_from_gcs("gs://my-bucket/data", "/tmp/destination")

        cmd = mock_run.call_args.args[0]
        bucket_idx = cmd.index("gs://my-bucket/data")
        local_idx = cmd.index("/tmp/destination")
        assert bucket_idx < local_idx, "bucket must come before local_path for GCS→local copy"


# ---------------------------------------------------------------------------
# git_sync tests
# ---------------------------------------------------------------------------


class TestCommitAndPush:
    """Tests for git_sync.commit_and_push."""

    def _make_proc(self, returncode: int = 0, stdout: str = "", stderr: str = "") -> MagicMock:
        m = MagicMock()
        m.returncode = returncode
        m.stdout = stdout
        m.stderr = stderr
        return m

    def test_refuses_main_branch(self) -> None:
        from src.mcp_servers.sync_mcp.git_sync import commit_and_push

        result = commit_and_push("/tmp/repo", branch="main")

        assert result["success"] is False
        assert result["committed"] is False
        assert result["pushed"] is False
        assert "main" in str(result["error"]).lower() or "wip/" in str(result["error"])

    def test_refuses_master_branch(self) -> None:
        from src.mcp_servers.sync_mcp.git_sync import commit_and_push

        result = commit_and_push("/tmp/repo", branch="master")

        assert result["success"] is False
        assert "wip/" in str(result["error"])

    def test_refuses_branch_without_wip_prefix(self) -> None:
        from src.mcp_servers.sync_mcp.git_sync import commit_and_push

        result = commit_and_push("/tmp/repo", branch="feature/my-feature")

        assert result["success"] is False
        assert "wip/" in str(result["error"])

    def test_accepts_wip_branch(self) -> None:
        from src.mcp_servers.sync_mcp.git_sync import commit_and_push

        procs = [
            self._make_proc(stdout="main"),  # branch --show-current
            self._make_proc(),  # checkout -B wip/snap
            self._make_proc(),  # add -A
            self._make_proc(),  # commit -m ...
            self._make_proc(),  # push --force-with-lease
            self._make_proc(stdout="abc123\n"),  # rev-parse HEAD
            self._make_proc(),  # checkout main (restore)
        ]
        with patch("subprocess.run", side_effect=procs):
            result = commit_and_push("/tmp/repo", branch="wip/auto-snapshot")

        assert result["success"] is True
        assert result["branch"] == "wip/auto-snapshot"

    def test_uses_force_with_lease(self) -> None:
        from src.mcp_servers.sync_mcp.git_sync import commit_and_push

        captured_calls: list[list[str]] = []

        def capture(args: list[str], **kwargs: object) -> MagicMock:
            captured_calls.append(list(args))
            m = MagicMock()
            m.returncode = 0
            m.stdout = "main\n" if "branch" in args else "abc123\n"
            m.stderr = ""
            return m

        with patch("subprocess.run", side_effect=capture):
            commit_and_push("/tmp/repo", branch="wip/snap")

        push_cmds = [c for c in captured_calls if "push" in c]
        assert push_cmds, "No git push call found"
        push_cmd = push_cmds[0]
        assert "--force-with-lease" in push_cmd

    def test_restores_original_branch_after_success(self) -> None:
        from src.mcp_servers.sync_mcp.git_sync import commit_and_push

        captured_calls: list[list[str]] = []

        def capture(args: list[str], **kwargs: object) -> MagicMock:
            captured_calls.append(list(args))
            m = MagicMock()
            m.returncode = 0
            m.stdout = "original-branch\n" if "branch" in args else "abc123\n"
            m.stderr = ""
            return m

        with patch("subprocess.run", side_effect=capture):
            commit_and_push("/tmp/repo", branch="wip/snap")

        # The last checkout call should restore the original branch
        checkout_cmds = [c for c in captured_calls if "checkout" in c]
        assert len(checkout_cmds) >= 2, "Expected at least 2 checkout calls"
        last_checkout = checkout_cmds[-1]
        assert "original-branch" in last_checkout

    def test_restores_original_branch_after_push_failure(self) -> None:
        from src.mcp_servers.sync_mcp.git_sync import commit_and_push

        captured_calls: list[list[str]] = []
        call_index = 0

        def capture(args: list[str], **kwargs: object) -> MagicMock:
            nonlocal call_index
            m = MagicMock()
            m.stderr = ""

            if "branch" in args and "--show-current" in args:
                m.returncode = 0
                m.stdout = "develop\n"
            elif ("checkout" in args and "-B" in args) or "add" in args or "commit" in args:
                m.returncode = 0
                m.stdout = ""
            elif "push" in args:
                m.returncode = 1
                m.stderr = "push rejected"
                m.stdout = ""
            elif "rev-parse" in args:
                m.returncode = 0
                m.stdout = "deadbeef\n"
            elif "checkout" in args:
                # restore call
                m.returncode = 0
                m.stdout = ""

            captured_calls.append(list(args))
            call_index += 1
            return m

        with patch("subprocess.run", side_effect=capture):
            result = commit_and_push("/tmp/repo", branch="wip/snap")

        # Despite push failure, original branch should be restored
        checkout_cmds = [c for c in captured_calls if "checkout" in c and "-B" not in c]
        assert any("develop" in c for c in checkout_cmds), "Original branch not restored"
        assert result["pushed"] is False

    def test_handles_nothing_to_commit_gracefully(self) -> None:
        from src.mcp_servers.sync_mcp.git_sync import commit_and_push

        def capture(args: list[str], **kwargs: object) -> MagicMock:
            m = MagicMock()
            m.stderr = ""
            if "branch" in args and "--show-current" in args:
                m.returncode = 0
                m.stdout = "main\n"
            elif ("checkout" in args and "-B" in args) or "add" in args:
                m.returncode = 0
                m.stdout = ""
            elif "commit" in args:
                m.returncode = 1
                m.stdout = "nothing to commit, working tree clean"
            elif "push" in args:
                m.returncode = 0
                m.stdout = ""
            elif "rev-parse" in args:
                m.returncode = 0
                m.stdout = "abc123\n"
            else:
                m.returncode = 0
                m.stdout = ""
            return m

        with patch("subprocess.run", side_effect=capture):
            result = commit_and_push("/tmp/repo", branch="wip/snap")

        assert result["committed"] is False
        assert result["error"] is None or result["error"] == ""

    def test_uses_auto_message_when_none_provided(self) -> None:
        from src.mcp_servers.sync_mcp.git_sync import commit_and_push

        captured_calls: list[list[str]] = []

        def capture(args: list[str], **kwargs: object) -> MagicMock:
            captured_calls.append(list(args))
            m = MagicMock()
            m.returncode = 0
            m.stdout = "main\n" if "branch" in args else "abc123\n"
            m.stderr = ""
            return m

        with patch("subprocess.run", side_effect=capture):
            commit_and_push("/tmp/repo", branch="wip/snap")

        commit_cmds = [c for c in captured_calls if "commit" in c]
        assert commit_cmds, "No git commit call found"
        commit_cmd = commit_cmds[0]
        assert any("auto-snapshot" in part for part in commit_cmd)

    def test_uses_custom_message_when_provided(self) -> None:
        from src.mcp_servers.sync_mcp.git_sync import commit_and_push

        captured_calls: list[list[str]] = []

        def capture(args: list[str], **kwargs: object) -> MagicMock:
            captured_calls.append(list(args))
            m = MagicMock()
            m.returncode = 0
            m.stdout = "main\n" if "branch" in args else "abc123\n"
            m.stderr = ""
            return m

        with patch("subprocess.run", side_effect=capture):
            commit_and_push("/tmp/repo", branch="wip/snap", message="custom: my message")

        commit_cmds = [c for c in captured_calls if "commit" in c]
        assert commit_cmds
        assert any("custom: my message" in part for part in commit_cmds[0])

    def test_sha_captured_after_commit(self) -> None:
        from src.mcp_servers.sync_mcp.git_sync import commit_and_push

        def capture(args: list[str], **kwargs: object) -> MagicMock:
            m = MagicMock()
            m.stderr = ""
            if "rev-parse" in args:
                m.returncode = 0
                m.stdout = "deadbeef1234\n"
            elif "branch" in args and "--show-current" in args:
                m.returncode = 0
                m.stdout = "main\n"
            else:
                m.returncode = 0
                m.stdout = ""
            return m

        with patch("subprocess.run", side_effect=capture):
            result = commit_and_push("/tmp/repo", branch="wip/snap")

        assert result["sha"] == "deadbeef1234"


# ---------------------------------------------------------------------------
# sync_status tests
# ---------------------------------------------------------------------------


class TestSyncStatus:
    """Tests for git_sync.sync_status."""

    def test_returns_empty_targets_when_config_not_found(self, tmp_path: Path) -> None:
        from src.mcp_servers.sync_mcp import git_sync

        non_existent = tmp_path / "no_such_file.yaml"
        with patch.object(git_sync, "_CONFIG_PATH", non_existent):
            result = git_sync.sync_status()

        assert result["success"] is True
        targets = result["targets"]
        assert isinstance(targets, dict)
        assert targets["gcs"] == []  # type: ignore[index]
        assert targets["git"] == []  # type: ignore[index]

    def test_loads_gcs_and_git_targets_from_yaml(self, tmp_path: Path) -> None:
        from src.mcp_servers.sync_mcp import git_sync

        config_file = tmp_path / "sync_targets.yaml"
        config_file.write_text(
            "gcs:\n"
            "  - name: docs-backup\n"
            "    local_path: ~/Documents\n"
            "    bucket: gs://my-bucket/docs\n"
            "git:\n"
            "  - name: my-project\n"
            "    repo_path: ~/my-project\n"
            "    branch: wip/auto-snapshot\n"
        )

        with patch.object(git_sync, "_CONFIG_PATH", config_file):
            result = git_sync.sync_status()

        assert result["success"] is True
        targets = result["targets"]
        assert isinstance(targets, dict)
        gcs = targets["gcs"]  # type: ignore[index]
        git_targets = targets["git"]  # type: ignore[index]
        assert isinstance(gcs, list) and len(gcs) == 1
        assert gcs[0]["name"] == "docs-backup"  # type: ignore[index]
        assert isinstance(git_targets, list) and len(git_targets) == 1
        assert git_targets[0]["branch"] == "wip/auto-snapshot"  # type: ignore[index]

    def test_handles_empty_yaml_gracefully(self, tmp_path: Path) -> None:
        from src.mcp_servers.sync_mcp import git_sync

        config_file = tmp_path / "sync_targets.yaml"
        config_file.write_text("gcs:\ngit:\n")

        with patch.object(git_sync, "_CONFIG_PATH", config_file):
            result = git_sync.sync_status()

        assert result["success"] is True
        targets = result["targets"]
        assert isinstance(targets, dict)
        assert targets["gcs"] == []  # type: ignore[index]
        assert targets["git"] == []  # type: ignore[index]

    def test_real_sync_targets_yaml_loads_without_error(self) -> None:
        """The checked-in sync_targets.yaml (all commented out) must load cleanly."""
        from src.mcp_servers.sync_mcp.git_sync import sync_status

        result = sync_status()

        assert result["success"] is True
        targets = result["targets"]
        assert isinstance(targets, dict)
        assert "gcs" in targets
        assert "git" in targets

    def test_reports_config_path(self, tmp_path: Path) -> None:
        from src.mcp_servers.sync_mcp import git_sync

        config_file = tmp_path / "sync_targets.yaml"
        config_file.write_text("gcs:\ngit:\n")

        with patch.object(git_sync, "_CONFIG_PATH", config_file):
            result = git_sync.sync_status()

        assert "config_path" in result
        assert str(config_file) == result["config_path"]
