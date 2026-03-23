"""Directory scanner for the filesystem-mcp server."""

from __future__ import annotations

import logging
import mimetypes
import os
from datetime import UTC, datetime

from src.mcp_servers.filesystem_mcp.models import FileEntry

logger = logging.getLogger("smart-desk.filesystem-mcp.scanner")

# Directories to skip unconditionally
_SKIP_DIRS: frozenset[str] = frozenset(
    [
        ".Trash",
        ".Spotlight-V100",
        ".fseventsd",
        ".DocumentRevisions-V100",
    ]
)


def _ts(seconds: float) -> str:
    """Convert a POSIX timestamp to an ISO 8601 string."""
    return datetime.fromtimestamp(seconds, tz=UTC).isoformat()


def _entry_to_file_entry(entry: os.DirEntry[str]) -> FileEntry | None:
    """Convert a DirEntry to a FileEntry.  Returns None on stat errors."""
    try:
        stat = entry.stat(follow_symlinks=False)
    except OSError as exc:
        logger.warning("Cannot stat %s: %s", entry.path, exc)
        return None

    name = entry.name
    extension = os.path.splitext(name)[1].lower()
    mime_type, _ = mimetypes.guess_type(name)

    return FileEntry(
        path=entry.path,
        name=name,
        extension=extension,
        size_bytes=stat.st_size,
        created_at=_ts(stat.st_birthtime if hasattr(stat, "st_birthtime") else stat.st_ctime),
        modified_at=_ts(stat.st_mtime),
        mime_type=mime_type or "application/octet-stream",
        is_symlink=entry.is_symlink(),
        is_hidden=name.startswith("."),
    )


def _collect(
    path: str,
    recursive: bool,
    max_depth: int,
    current_depth: int,
    visited_real: set[str],
    results: list[FileEntry],
) -> None:
    """Recursively collect FileEntry objects into *results*."""
    try:
        entries = list(os.scandir(path))
    except PermissionError as exc:
        logger.warning("Permission denied scanning %s: %s", path, exc)
        return

    for entry in entries:
        # Symlink loop detection
        try:
            real = os.path.realpath(entry.path)
        except OSError:
            real = entry.path

        if entry.is_symlink():
            if real in visited_real:
                logger.debug("Skipping symlink loop at %s", entry.path)
                continue
            visited_real.add(real)

        if entry.is_dir(follow_symlinks=False):
            if entry.name in _SKIP_DIRS:
                logger.debug("Skipping system directory %s", entry.path)
                continue
            if recursive and current_depth < max_depth:
                _collect(
                    entry.path,
                    recursive=recursive,
                    max_depth=max_depth,
                    current_depth=current_depth + 1,
                    visited_real=visited_real,
                    results=results,
                )
        elif entry.is_file(follow_symlinks=False):
            file_entry = _entry_to_file_entry(entry)
            if file_entry is not None:
                results.append(file_entry)


def scan_directory(
    path: str,
    recursive: bool = False,
    max_depth: int = 5,
    page_size: int = 100,
    page: int = 1,
) -> dict[str, object]:
    """Scan a directory and return paginated FileEntry results.

    Args:
        path: Absolute path to the directory to scan.
        recursive: Whether to recurse into subdirectories.
        max_depth: Maximum recursion depth (1 = immediate children only).
        page_size: Number of results per page.
        page: 1-based page number.

    Returns:
        A dict with keys: files, total, page, page_size, pages.
    """
    results: list[FileEntry] = []
    visited_real: set[str] = set()

    try:
        real_root = os.path.realpath(path)
        visited_real.add(real_root)
        _collect(
            path,
            recursive=recursive,
            max_depth=max_depth,
            current_depth=1,
            visited_real=visited_real,
            results=results,
        )
    except OSError as exc:
        logger.error("Failed to scan %s: %s", path, exc)
        return {
            "files": [],
            "total": 0,
            "page": page,
            "page_size": page_size,
            "pages": 0,
            "error": str(exc),
        }

    # Sort newest-first by modification time
    results.sort(key=lambda f: f.modified_at, reverse=True)

    total = len(results)
    pages = max(1, (total + page_size - 1) // page_size)
    start = (page - 1) * page_size
    end = start + page_size
    page_results = results[start:end]

    return {
        "files": [f.model_dump() for f in page_results],
        "total": total,
        "page": page,
        "page_size": page_size,
        "pages": pages,
        "error": None,
    }
