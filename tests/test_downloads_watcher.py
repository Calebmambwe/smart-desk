"""Tests for the downloads_watcher daemon."""

from __future__ import annotations

import time
from pathlib import Path
from unittest.mock import MagicMock, patch

from watchdog.events import FileCreatedEvent

from src.daemons.downloads_watcher import (
    DownloadsEventHandler,
    _get_source_url,
    _is_file_in_use,
    _is_temp_file,
    _route_file,
    _send_notification,
)

# ---------------------------------------------------------------------------
# _is_temp_file
# ---------------------------------------------------------------------------


class TestIsTempFile:
    def test_crdownload_is_temp(self) -> None:
        assert _is_temp_file(Path("file.crdownload")) is True

    def test_part_is_temp(self) -> None:
        assert _is_temp_file(Path("file.part")) is True

    def test_download_is_temp(self) -> None:
        assert _is_temp_file(Path("file.download")) is True

    def test_tmp_is_temp(self) -> None:
        assert _is_temp_file(Path("file.tmp")) is True

    def test_pdf_is_not_temp(self) -> None:
        assert _is_temp_file(Path("report.pdf")) is False

    def test_png_is_not_temp(self) -> None:
        assert _is_temp_file(Path("image.png")) is False

    def test_case_insensitive(self) -> None:
        assert _is_temp_file(Path("file.PART")) is True
        assert _is_temp_file(Path("file.CrDownload")) is True


# ---------------------------------------------------------------------------
# _is_file_in_use (via lsof)
# ---------------------------------------------------------------------------


class TestIsFileInUse:
    @patch("src.daemons.downloads_watcher.subprocess.run")
    def test_returns_true_when_lsof_finds_match(self, mock_run: MagicMock) -> None:
        mock_run.return_value = MagicMock(returncode=0, stdout=b"/path/to/file\n")
        assert _is_file_in_use(Path("/some/file.pdf")) is True

    @patch("src.daemons.downloads_watcher.subprocess.run")
    def test_returns_false_when_lsof_finds_nothing(self, mock_run: MagicMock) -> None:
        mock_run.return_value = MagicMock(returncode=1, stdout=b"")
        assert _is_file_in_use(Path("/some/file.pdf")) is False

    @patch("src.daemons.downloads_watcher.subprocess.run")
    def test_returns_false_when_lsof_not_found(self, mock_run: MagicMock) -> None:
        mock_run.side_effect = FileNotFoundError("lsof not found")
        assert _is_file_in_use(Path("/some/file.pdf")) is False

    @patch("src.daemons.downloads_watcher.subprocess.run")
    def test_returns_false_when_stdout_empty_but_rc_zero(self, mock_run: MagicMock) -> None:
        # lsof exits 0 but no output means nothing open
        mock_run.return_value = MagicMock(returncode=0, stdout=b"")
        assert _is_file_in_use(Path("/some/file.pdf")) is False


# ---------------------------------------------------------------------------
# _get_source_url
# ---------------------------------------------------------------------------


class TestGetSourceUrl:
    def test_returns_url_from_xattr(self) -> None:
        import plistlib
        import sys

        url = "https://example.com/file.pdf"
        raw = plistlib.dumps([url, "https://example.com/"])

        mock_xattr_module = MagicMock()
        mock_xattr_module.getxattr.return_value = raw

        with patch.dict(sys.modules, {"xattr": mock_xattr_module}):
            result = _get_source_url(Path("/Downloads/file.pdf"))

        assert result == url

    def test_returns_none_when_xattr_raises(self, tmp_path: Path) -> None:
        # xattr is unavailable or no attribute — should not raise
        result = _get_source_url(tmp_path / "nonexistent.pdf")
        assert result is None


# ---------------------------------------------------------------------------
# _send_notification
# ---------------------------------------------------------------------------


class TestSendNotification:
    @patch("src.daemons.downloads_watcher.subprocess.run")
    def test_calls_osascript(self, mock_run: MagicMock) -> None:
        mock_run.return_value = MagicMock(returncode=0)
        _send_notification("Smart Desk", "Moved file.pdf → ~/Documents/file.pdf")
        mock_run.assert_called_once()
        cmd = mock_run.call_args[0][0]
        assert "osascript" in cmd
        assert "Smart Desk" in cmd[2]

    @patch("src.daemons.downloads_watcher.subprocess.run")
    def test_does_not_raise_when_osascript_missing(self, mock_run: MagicMock) -> None:
        mock_run.side_effect = FileNotFoundError("osascript not found")
        # Should not raise
        _send_notification("Smart Desk", "Hello")

    @patch("src.daemons.downloads_watcher.subprocess.run")
    def test_does_not_raise_on_generic_error(self, mock_run: MagicMock) -> None:
        mock_run.side_effect = OSError("unexpected error")
        # Should not raise
        _send_notification("Smart Desk", "Hello")


# ---------------------------------------------------------------------------
# _route_file — the core routing function
# ---------------------------------------------------------------------------


class TestRouteFile:
    def test_skips_file_that_no_longer_exists(self, tmp_path: Path) -> None:
        nonexistent = tmp_path / "ghost.pdf"
        # Should complete silently without error
        _route_file(nonexistent)

    def test_skips_temp_extension(self, tmp_path: Path) -> None:
        temp_file = tmp_path / "downloading.crdownload"
        temp_file.write_bytes(b"partial content")

        with patch("src.daemons.downloads_watcher.classify_file") as mock_classify:
            _route_file(temp_file)
            mock_classify.assert_not_called()

    @patch("src.daemons.downloads_watcher._is_file_in_use", return_value=True)
    def test_defers_when_file_in_use(self, mock_in_use: MagicMock, tmp_path: Path) -> None:
        real_file = tmp_path / "in_progress.pdf"
        real_file.write_bytes(b"data")

        with patch("src.daemons.downloads_watcher.classify_file") as mock_classify:
            _route_file(real_file)
            mock_classify.assert_not_called()

    @patch("src.daemons.downloads_watcher._send_notification")
    @patch("src.daemons.downloads_watcher._is_file_in_use", return_value=False)
    @patch("src.daemons.downloads_watcher._get_source_url", return_value=None)
    def test_classifies_and_moves_completed_file(
        self,
        mock_url: MagicMock,
        mock_in_use: MagicMock,
        mock_notify: MagicMock,
        tmp_path: Path,
    ) -> None:
        real_file = tmp_path / "report.pdf"
        real_file.write_bytes(b"PDF content")

        dest_dir = tmp_path / "Documents"
        dest_dir.mkdir()

        mock_classification = MagicMock()
        mock_classification.suggested_destination = str(dest_dir)
        mock_classification.rule_matched = "pdf-rule"
        mock_classification.confidence = 0.9

        mock_move_result = {
            "success": True,
            "source": str(real_file),
            "destination": str(dest_dir / "report.pdf"),
            "dry_run": False,
            "error": None,
        }

        with (
            patch(
                "src.daemons.downloads_watcher.classify_file",
                return_value=mock_classification,
            ),
            patch(
                "src.daemons.downloads_watcher.move_file",
                return_value=mock_move_result,
            ) as mock_move,
        ):
            _route_file(real_file)

        mock_move.assert_called_once_with(
            source=str(real_file),
            destination=str(dest_dir),
            dry_run=False,
        )
        mock_notify.assert_called_once()
        # _send_notification is called with keyword args: title and message
        notify_call = mock_notify.call_args
        notify_message = notify_call[1].get("message", "") or (
            notify_call[0][1] if len(notify_call[0]) > 1 else ""
        )
        assert "report.pdf" in notify_message

    @patch("src.daemons.downloads_watcher._send_notification")
    @patch("src.daemons.downloads_watcher._is_file_in_use", return_value=False)
    @patch("src.daemons.downloads_watcher._get_source_url", return_value=None)
    def test_no_notification_when_move_fails(
        self,
        mock_url: MagicMock,
        mock_in_use: MagicMock,
        mock_notify: MagicMock,
        tmp_path: Path,
    ) -> None:
        real_file = tmp_path / "report.pdf"
        real_file.write_bytes(b"PDF content")

        mock_classification = MagicMock()
        mock_classification.suggested_destination = "/some/destination"
        mock_classification.rule_matched = "pdf-rule"
        mock_classification.confidence = 0.9

        mock_move_result = {
            "success": False,
            "source": str(real_file),
            "destination": "/some/destination",
            "dry_run": False,
            "error": "Permission denied",
        }

        with (
            patch(
                "src.daemons.downloads_watcher.classify_file",
                return_value=mock_classification,
            ),
            patch(
                "src.daemons.downloads_watcher.move_file",
                return_value=mock_move_result,
            ),
        ):
            _route_file(real_file)

        mock_notify.assert_not_called()

    @patch("src.daemons.downloads_watcher._is_file_in_use", return_value=False)
    @patch("src.daemons.downloads_watcher._get_source_url", return_value=None)
    def test_handles_classification_error_gracefully(
        self,
        mock_url: MagicMock,
        mock_in_use: MagicMock,
        tmp_path: Path,
    ) -> None:
        real_file = tmp_path / "report.pdf"
        real_file.write_bytes(b"PDF content")

        with patch(
            "src.daemons.downloads_watcher.classify_file",
            side_effect=RuntimeError("classify exploded"),
        ):
            # Should not raise
            _route_file(real_file)

    @patch("src.daemons.downloads_watcher._is_file_in_use", return_value=False)
    @patch("src.daemons.downloads_watcher._get_source_url", return_value=None)
    def test_skips_move_when_no_destination(
        self,
        mock_url: MagicMock,
        mock_in_use: MagicMock,
        tmp_path: Path,
    ) -> None:
        real_file = tmp_path / "unknown.xyz"
        real_file.write_bytes(b"data")

        mock_classification = MagicMock()
        mock_classification.suggested_destination = ""
        mock_classification.rule_matched = None
        mock_classification.confidence = 0.1

        with (
            patch(
                "src.daemons.downloads_watcher.classify_file",
                return_value=mock_classification,
            ),
            patch("src.daemons.downloads_watcher.move_file") as mock_move,
        ):
            _route_file(real_file)

        mock_move.assert_not_called()


# ---------------------------------------------------------------------------
# DownloadsEventHandler — debounce behaviour
# ---------------------------------------------------------------------------


class TestDownloadsEventHandler:
    def _make_event(self, path: str, is_directory: bool = False) -> FileCreatedEvent:
        event = FileCreatedEvent(src_path=path)
        # watchdog sets is_directory based on the event type;
        # override for directory tests
        object.__setattr__(event, "is_directory", is_directory)
        return event

    def test_temp_file_routed_but_skipped_internally(self, tmp_path: Path) -> None:
        """A .crdownload file triggers the timer but _route_file skips it internally."""
        import src.daemons.downloads_watcher as dw_mod

        original_debounce = dw_mod._DEBOUNCE_SECONDS
        dw_mod._DEBOUNCE_SECONDS = 0.05

        # Create an actual temp file so _route_file sees it as existing
        temp_file = tmp_path / "file.crdownload"
        temp_file.write_bytes(b"partial")

        routed: list[Path] = []

        original_route = dw_mod._route_file

        def capture_route(p: Path) -> None:
            routed.append(p)
            original_route(p)

        handler = DownloadsEventHandler()
        try:
            with patch("src.daemons.downloads_watcher._route_file", side_effect=capture_route):
                handler.on_created(self._make_event(str(temp_file)))
                time.sleep(0.2)
        finally:
            dw_mod._DEBOUNCE_SECONDS = original_debounce

        # The timer fired and called _route_file, but the file was not moved
        # (we verify the skip in TestRouteFile.test_skips_temp_extension)
        assert len(routed) == 1

    def test_debounce_cancels_previous_timer_for_same_path(self) -> None:
        """Two rapid events for the same path should result in only one active timer."""
        handler = DownloadsEventHandler()
        path = "/fake/downloads/bigfile.dmg"

        with patch("src.daemons.downloads_watcher._route_file"):
            # Fire two events in rapid succession
            handler.on_created(self._make_event(path))
            handler.on_created(self._make_event(path))

            # The first timer should have been cancelled; only one should be active
            with handler._lock:
                assert len(handler._timers) == 1

    def test_directory_event_is_ignored(self) -> None:
        handler = DownloadsEventHandler()

        dir_event = self._make_event("/fake/downloads/newdir", is_directory=True)

        with patch("src.daemons.downloads_watcher._route_file") as mock_route:
            handler.on_created(dir_event)
            # Give any timer a moment to fire
            time.sleep(0.05)
            mock_route.assert_not_called()

        # No timers should be active
        with handler._lock:
            assert len(handler._timers) == 0

    def test_separate_paths_have_independent_timers(self) -> None:
        """Two different file paths should each have their own timer."""
        handler = DownloadsEventHandler()

        path_a = "/fake/downloads/a.pdf"
        path_b = "/fake/downloads/b.pdf"

        with patch("src.daemons.downloads_watcher._route_file"):
            handler.on_created(self._make_event(path_a))
            handler.on_created(self._make_event(path_b))

            with handler._lock:
                assert path_a in handler._timers
                assert path_b in handler._timers
                assert len(handler._timers) == 2

    def test_timer_is_removed_after_firing(self) -> None:
        """After the debounce timer fires, the timer entry is cleaned up."""
        import src.daemons.downloads_watcher as dw_mod

        original_debounce = dw_mod._DEBOUNCE_SECONDS
        dw_mod._DEBOUNCE_SECONDS = 0.05  # very short for testing

        handler = DownloadsEventHandler()
        path = "/fake/downloads/quickfile.pdf"

        try:
            with patch("src.daemons.downloads_watcher._route_file"):
                handler.on_created(self._make_event(path))
                # Wait for timer to fire and cleanup to complete
                time.sleep(0.3)

            with handler._lock:
                assert path not in handler._timers
        finally:
            dw_mod._DEBOUNCE_SECONDS = original_debounce
