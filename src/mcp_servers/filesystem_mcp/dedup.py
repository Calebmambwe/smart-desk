"""Duplicate file detector using two-phase SHA-256 hashing."""

from __future__ import annotations

import hashlib
import logging
import os
from collections import defaultdict
from datetime import UTC, datetime

from src.mcp_servers.filesystem_mcp.models import DuplicateFile, DuplicateGroup

logger = logging.getLogger("smart-desk.filesystem-mcp.dedup")

_PARTIAL_READ_BYTES = 64 * 1024  # 64 KB for first-pass partial hash
_CHUNK_SIZE = 8192  # read chunk for full hash


def _ts(seconds: float) -> str:
    return datetime.fromtimestamp(seconds, tz=UTC).isoformat()


def _partial_hash(path: str) -> str | None:
    """Return the SHA-256 of the first 64 KB of a file."""
    try:
        h = hashlib.sha256()
        with open(path, "rb") as f:
            chunk = f.read(_PARTIAL_READ_BYTES)
            h.update(chunk)
        return h.hexdigest()
    except OSError as exc:
        logger.warning("Cannot read %s for partial hash: %s", path, exc)
        return None


def _full_hash(path: str) -> str | None:
    """Return the full SHA-256 of a file, reading in chunks."""
    try:
        h = hashlib.sha256()
        with open(path, "rb") as f:
            while True:
                chunk = f.read(_CHUNK_SIZE)
                if not chunk:
                    break
                h.update(chunk)
        return h.hexdigest()
    except OSError as exc:
        logger.warning("Cannot read %s for full hash: %s", path, exc)
        return None


def _collect_files(path: str, recursive: bool, min_size_bytes: int) -> list[tuple[str, int, float]]:
    """Return list of (abs_path, size_bytes, mtime) for eligible files."""
    results: list[tuple[str, int, float]] = []
    visited: set[str] = set()

    def _scan(dir_path: str) -> None:
        try:
            entries = list(os.scandir(dir_path))
        except PermissionError as exc:
            logger.warning("Permission denied scanning %s: %s", dir_path, exc)
            return

        for entry in entries:
            try:
                real = os.path.realpath(entry.path)
            except OSError:
                real = entry.path

            if entry.is_symlink():
                if real in visited:
                    continue
                visited.add(real)

            if entry.is_dir(follow_symlinks=False):
                if recursive:
                    _scan(entry.path)
            elif entry.is_file(follow_symlinks=False):
                try:
                    stat = entry.stat(follow_symlinks=False)
                except OSError:
                    continue
                if stat.st_size >= min_size_bytes:
                    results.append((entry.path, stat.st_size, stat.st_mtime))

    _scan(path)
    return results


def find_duplicates(
    path: str,
    recursive: bool = True,
    min_size_bytes: int = 1024,
) -> list[DuplicateGroup]:
    """Find duplicate files in a directory using two-phase SHA-256.

    Phase 1: Group by file size.
    Phase 2: Partial hash (first 64 KB) to filter candidates.
    Phase 3: Full hash to confirm duplicates.

    Results are sorted by wasted space descending.

    Args:
        path: Directory to scan.
        recursive: Whether to recurse into subdirectories.
        min_size_bytes: Skip files smaller than this.

    Returns:
        List of DuplicateGroup, each containing at least 2 files.
    """
    files = _collect_files(path, recursive=recursive, min_size_bytes=min_size_bytes)

    # Phase 1: group by size — store (path, mtime) per size bucket
    by_size: dict[int, list[tuple[str, float]]] = defaultdict(list)
    for abs_path, size, mtime in files:
        by_size[size].append((abs_path, mtime))

    # Phase 2: partial hash for size-groups with >1 file
    by_partial: dict[str, list[tuple[str, int, float]]] = defaultdict(list)
    for file_size, size_group in by_size.items():
        if len(size_group) < 2:
            continue
        for abs_path, mtime in size_group:
            phash = _partial_hash(abs_path)
            if phash is not None:
                by_partial[phash].append((abs_path, file_size, mtime))

    # Phase 3: full hash for partial-hash groups with >1 file
    by_full: dict[str, list[tuple[str, int, float]]] = defaultdict(list)
    for partial_group in by_partial.values():
        if len(partial_group) < 2:
            continue
        for abs_path, fsize, mtime in partial_group:
            fhash = _full_hash(abs_path)
            if fhash is not None:
                by_full[fhash].append((abs_path, fsize, mtime))

    # Build DuplicateGroup list
    groups: list[DuplicateGroup] = []
    for sha256, full_group in by_full.items():
        if len(full_group) < 2:
            continue
        # Oldest mtime = original; rest are duplicates
        full_group_sorted = sorted(full_group, key=lambda t: t[2])
        group_size = full_group_sorted[0][1]
        dup_files: list[DuplicateFile] = [
            DuplicateFile(
                path=abs_path,
                size_bytes=sz,
                modified_at=_ts(mtime),
                is_original=(i == 0),
            )
            for i, (abs_path, sz, mtime) in enumerate(full_group_sorted)
        ]
        groups.append(
            DuplicateGroup(
                sha256=sha256,
                size_bytes=group_size,
                count=len(dup_files),
                files=dup_files,
            )
        )

    # Sort by wasted space descending
    groups.sort(key=lambda g: g.size_bytes * (g.count - 1), reverse=True)
    return groups
