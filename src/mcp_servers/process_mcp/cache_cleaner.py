"""Cache clearing utilities for macOS development environments."""

from __future__ import annotations

import logging
import shutil
import subprocess
from pathlib import Path

logger = logging.getLogger("smart-desk.process-mcp")

_HOME = Path.home()

# Cache target definitions: name -> list of candidate paths
_CACHE_TARGETS: dict[str, list[Path]] = {
    "app_caches": [_HOME / "Library" / "Caches"],
    "browser": [
        _HOME / "Library" / "Caches" / "Google" / "Chrome",
        _HOME / "Library" / "Caches" / "Firefox",
        _HOME / "Library" / "Caches" / "com.apple.Safari",
    ],
    "xcode": [_HOME / "Library" / "Developer" / "Xcode" / "DerivedData"],
    "homebrew": [],  # handled via subprocess
    "npm": [_HOME / ".npm" / "_cacache"],
    "pip": [],  # handled via subprocess
}


def _dir_size_mb(path: Path) -> float:
    """Return the total size of a directory tree in megabytes."""
    total = 0
    try:
        for child in path.rglob("*"):
            try:
                if child.is_file():
                    total += child.stat().st_size
            except OSError:
                continue
    except OSError:
        pass
    return total / (1024**2)


def _is_path_open(path: Path) -> bool:
    """Check whether any file under *path* is currently open via lsof.

    Returns True if any open file handle exists beneath the path.
    """
    try:
        result = subprocess.run(
            ["lsof", str(path)],
            capture_output=True,
            text=True,
            timeout=5,
        )
        return bool(result.stdout.strip())
    except (subprocess.TimeoutExpired, FileNotFoundError, OSError):
        return False


def _clear_directory(path: Path, dry_run: bool) -> dict[str, object]:
    """Attempt to remove all children of *path* (not the directory itself).

    For ``app_caches``, each immediate child is treated as a separate app
    cache and skipped if currently open.
    """
    if not path.exists():
        return {"path": str(path), "size_mb": 0.0, "cleared": False, "note": "path does not exist"}

    size_mb = _dir_size_mb(path)
    if dry_run:
        return {"path": str(path), "size_mb": round(size_mb, 2), "cleared": False, "dry_run": True}

    try:
        shutil.rmtree(str(path))
        path.mkdir(parents=True, exist_ok=True)
        return {"path": str(path), "size_mb": round(size_mb, 2), "cleared": True, "error": None}
    except OSError as e:
        logger.warning("Failed to clear %s: %s", path, e)
        return {"path": str(path), "size_mb": round(size_mb, 2), "cleared": False, "error": str(e)}


def _handle_app_caches(dry_run: bool) -> list[dict[str, object]]:
    """Clear ~/Library/Caches entries that are not currently open."""
    caches_root = _HOME / "Library" / "Caches"
    if not caches_root.exists():
        return [{"target": "app_caches", "path": str(caches_root), "size_mb": 0.0}]

    results: list[dict[str, object]] = []
    for child in sorted(caches_root.iterdir()):
        if not child.is_dir():
            continue
        size_mb = _dir_size_mb(child)
        if _is_path_open(child):
            results.append(
                {
                    "target": "app_caches",
                    "path": str(child),
                    "size_mb": round(size_mb, 2),
                    "cleared": False,
                    "note": "skipped: active open file handles",
                }
            )
            continue
        result = _clear_directory(child, dry_run=dry_run)
        result["target"] = "app_caches"
        results.append(result)

    return results


def _handle_homebrew(dry_run: bool) -> list[dict[str, object]]:
    """Run brew cleanup (dry-run or real)."""
    cmd = ["brew", "cleanup"] + (["--dry-run"] if dry_run else [])
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
        return [
            {
                "target": "homebrew",
                "path": "brew cleanup",
                "size_mb": 0.0,
                "cleared": not dry_run and proc.returncode == 0,
                "dry_run": dry_run,
                "output": proc.stdout.strip() or proc.stderr.strip() or None,
                "error": None if proc.returncode == 0 else proc.stderr.strip(),
            }
        ]
    except FileNotFoundError:
        return [
            {
                "target": "homebrew",
                "path": "brew",
                "size_mb": 0.0,
                "cleared": False,
                "error": "brew not found",
            }
        ]
    except subprocess.TimeoutExpired:
        return [
            {
                "target": "homebrew",
                "path": "brew",
                "size_mb": 0.0,
                "cleared": False,
                "error": "brew cleanup timed out",
            }
        ]


def _handle_pip(dry_run: bool) -> list[dict[str, object]]:
    """Run pip cache purge (skipped on dry_run)."""
    if dry_run:
        try:
            proc = subprocess.run(
                ["pip", "cache", "info"],
                capture_output=True,
                text=True,
                timeout=15,
            )
            return [
                {
                    "target": "pip",
                    "path": "pip cache",
                    "size_mb": 0.0,
                    "cleared": False,
                    "dry_run": True,
                    "output": proc.stdout.strip() or None,
                }
            ]
        except (FileNotFoundError, subprocess.TimeoutExpired):
            return [
                {
                    "target": "pip",
                    "path": "pip cache",
                    "size_mb": 0.0,
                    "cleared": False,
                    "dry_run": True,
                }
            ]

    try:
        proc = subprocess.run(["pip", "cache", "purge"], capture_output=True, text=True, timeout=30)
        return [
            {
                "target": "pip",
                "path": "pip cache",
                "size_mb": 0.0,
                "cleared": proc.returncode == 0,
                "error": None if proc.returncode == 0 else proc.stderr.strip(),
            }
        ]
    except FileNotFoundError:
        return [
            {
                "target": "pip",
                "path": "pip cache",
                "size_mb": 0.0,
                "cleared": False,
                "error": "pip not found",
            }
        ]
    except subprocess.TimeoutExpired:
        return [
            {
                "target": "pip",
                "path": "pip cache",
                "size_mb": 0.0,
                "cleared": False,
                "error": "pip cache purge timed out",
            }
        ]


def clear_caches(targets: list[str], dry_run: bool = True) -> dict[str, object]:
    """Report and optionally clear the specified cache targets.

    Args:
        targets: One or more of ``app_caches``, ``browser``, ``xcode``,
            ``homebrew``, ``npm``, ``pip``.
        dry_run: When ``True`` (default), only report sizes without deleting.

    Returns:
        ``{"success": bool, "results": list[dict], "total_size_mb": float,
           "dry_run": bool, "error": str | None}``
    """
    valid_targets = set(_CACHE_TARGETS.keys())
    unknown = [t for t in targets if t not in valid_targets]
    if unknown:
        return {
            "success": False,
            "results": [],
            "total_size_mb": 0.0,
            "dry_run": dry_run,
            "error": f"Unknown target(s): {unknown}. Valid: {sorted(valid_targets)}",
        }

    all_results: list[dict[str, object]] = []

    for target in targets:
        if target == "app_caches":
            all_results.extend(_handle_app_caches(dry_run=dry_run))
        elif target == "homebrew":
            all_results.extend(_handle_homebrew(dry_run=dry_run))
        elif target == "pip":
            all_results.extend(_handle_pip(dry_run=dry_run))
        else:
            paths = _CACHE_TARGETS[target]
            for path in paths:
                result = _clear_directory(path, dry_run=dry_run)
                result["target"] = target
                all_results.append(result)

    total_size_mb = 0.0
    for r in all_results:
        size_val = r.get("size_mb")
        if isinstance(size_val, (int, float)):
            total_size_mb += size_val

    return {
        "success": True,
        "results": all_results,
        "total_size_mb": round(total_size_mb, 2),
        "dry_run": dry_run,
        "error": None,
    }
