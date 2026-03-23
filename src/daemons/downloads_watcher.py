"""Downloads folder watcher daemon.

Watches ~/Downloads for new files and auto-routes them using the filesystem-mcp
classifier and mover. Runs as a long-lived process via launchd.

This daemon operates autonomously — it does NOT invoke Claude. It applies the
same routing rules as filesystem-mcp directly.

Usage:
    uv run python -m src.daemons.downloads_watcher
"""

from __future__ import annotations

import logging
import subprocess
import sys
import threading
import time
from pathlib import Path

from watchdog.events import FileCreatedEvent, FileSystemEventHandler
from watchdog.observers import Observer

from src.mcp_servers.filesystem_mcp.classifier import classify_file
from src.mcp_servers.filesystem_mcp.mover import move_file

# ---------------------------------------------------------------------------
# Logging — MUST go to stderr; stdout is reserved for JSON-RPC in MCP servers
# but this daemon uses it for general output. Still use stderr for consistency.
# ---------------------------------------------------------------------------

logging.basicConfig(
    stream=sys.stderr,
    level=logging.INFO,
    format="%(asctime)s | %(levelname)s | downloads-watcher | %(message)s",
)
logger = logging.getLogger("smart-desk.downloads-watcher")

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

WATCH_DIR = Path.home() / "Downloads"

# Extensions that indicate an in-progress download — skip until complete
_TEMP_EXTENSIONS: frozenset[str] = frozenset({".part", ".crdownload", ".download", ".tmp"})

# Debounce delay in seconds — wait for the file to finish writing
_DEBOUNCE_SECONDS: float = 2.0


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _is_temp_file(path: Path) -> bool:
    """Return True if the file has a temp/in-progress extension."""
    return path.suffix.lower() in _TEMP_EXTENSIONS


def _is_file_in_use(path: Path) -> bool:
    """Return True if any process currently has the file open (via lsof)."""
    try:
        result = subprocess.run(
            ["lsof", str(path)],
            capture_output=True,
            check=False,
        )
        return result.returncode == 0 and bool(result.stdout.strip())
    except FileNotFoundError:
        logger.debug("lsof not found — skipping in-use check for %s", path)
        return False


def _get_source_url(path: Path) -> str | None:
    """Try to read the download source URL from macOS xattr.

    Returns the first URL found in kMDItemWhereFroms, or None.
    Silently swallows all exceptions (xattr unavailable, attribute missing, etc.).
    """
    try:
        import plistlib

        import xattr  # type: ignore[import-untyped]

        raw: bytes = xattr.getxattr(str(path), "com.apple.metadata:kMDItemWhereFroms")
        urls: list[str] = plistlib.loads(raw)
        for url in urls:
            if "://" in url:
                return url
    except Exception:  # noqa: BLE001
        pass
    return None


def _send_notification(title: str, message: str) -> None:
    """Send a macOS notification via osascript. Failures are logged but not raised."""
    script = f'display notification "{message}" with title "{title}"'
    try:
        subprocess.run(
            ["osascript", "-e", script],
            capture_output=True,
            check=False,
        )
    except FileNotFoundError:
        logger.debug("osascript not available — skipping notification")
    except Exception as exc:  # noqa: BLE001
        logger.warning("Failed to send notification: %s", exc)


# ---------------------------------------------------------------------------
# Core routing logic
# ---------------------------------------------------------------------------


def _route_file(file_path: Path) -> None:
    """Classify and move a newly-created file.

    Called after the debounce timer fires. Performs all checks (existence,
    in-use, temp extension) before invoking classifier and mover.

    Args:
        file_path: Absolute path to the file to route.
    """
    if not file_path.exists():
        logger.debug("File no longer exists after debounce — skipping: %s", file_path)
        return

    if _is_temp_file(file_path):
        logger.debug("Skipping temp file: %s", file_path)
        return

    if _is_file_in_use(file_path):
        logger.info("File still in use — deferring: %s", file_path)
        return

    source_url = _get_source_url(file_path)
    if source_url:
        logger.info("Source URL for %s: %s", file_path.name, source_url)

    # Classify
    try:
        result = classify_file(str(file_path))
    except Exception as exc:  # noqa: BLE001
        logger.error("Classification failed for %s: %s", file_path, exc)
        return

    destination = result.suggested_destination
    if not destination:
        logger.info("No destination suggested for %s — leaving in place", file_path.name)
        return

    logger.info(
        "Routing %s → %s (rule=%s, confidence=%.2f)",
        file_path.name,
        destination,
        result.rule_matched,
        result.confidence,
    )

    # Move
    try:
        move_result = move_file(
            source=str(file_path),
            destination=destination,
            dry_run=False,
        )
    except Exception as exc:  # noqa: BLE001
        logger.error("Move failed for %s: %s", file_path, exc)
        return

    if move_result.get("success"):
        final_dest = move_result.get("destination", destination)
        logger.info("Moved %s → %s", file_path.name, final_dest)
        _send_notification(
            title="Smart Desk",
            message=f"Moved {file_path.name} → {final_dest}",
        )
    else:
        logger.warning(
            "Move was unsuccessful for %s: %s",
            file_path.name,
            move_result.get("error"),
        )


# ---------------------------------------------------------------------------
# Watchdog event handler
# ---------------------------------------------------------------------------


class DownloadsEventHandler(FileSystemEventHandler):
    """Watchdog event handler for ~/Downloads.

    Debounces FileCreatedEvents so that files which are still being written
    (e.g., large downloads) are only processed once they settle.
    """

    def __init__(self) -> None:
        super().__init__()
        # Maps path → active Timer
        self._timers: dict[str, threading.Timer] = {}
        self._lock = threading.Lock()

    def on_created(self, event: FileCreatedEvent) -> None:  # type: ignore[override]
        """Handle a file-created event with debouncing."""
        if event.is_directory:
            return

        path = str(event.src_path)
        logger.debug("FileCreated event: %s", path)

        with self._lock:
            # Cancel any existing timer for this path
            existing = self._timers.get(path)
            if existing is not None:
                existing.cancel()

            timer = threading.Timer(
                _DEBOUNCE_SECONDS,
                self._handle_file,
                args=(path,),
            )
            self._timers[path] = timer
            timer.start()

    def _handle_file(self, path: str) -> None:
        """Called by the timer after the debounce delay expires."""
        with self._lock:
            self._timers.pop(path, None)

        _route_file(Path(path))


# ---------------------------------------------------------------------------
# Daemon entry point
# ---------------------------------------------------------------------------


def run() -> None:
    """Start the downloads watcher and block until interrupted."""
    logger.info("Starting downloads watcher on %s", WATCH_DIR)
    WATCH_DIR.mkdir(parents=True, exist_ok=True)

    event_handler = DownloadsEventHandler()
    observer = Observer()
    observer.schedule(event_handler, str(WATCH_DIR), recursive=False)
    observer.start()

    logger.info("Observer started — watching %s", WATCH_DIR)

    try:
        while True:
            time.sleep(1)
    except KeyboardInterrupt:
        logger.info("Received interrupt — stopping observer")
    finally:
        observer.stop()
        observer.join()
        logger.info("Downloads watcher stopped")


if __name__ == "__main__":
    run()
