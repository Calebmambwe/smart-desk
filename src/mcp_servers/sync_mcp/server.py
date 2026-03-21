"""sync-mcp: GCS sync and git auto-snapshot MCP server.

All logging goes to stderr — stdout is reserved for MCP JSON-RPC.
"""

from __future__ import annotations

import logging
import sys

from mcp.server.fastmcp import FastMCP

from src.mcp_servers.sync_mcp.git_sync import commit_and_push as _commit_and_push
from src.mcp_servers.sync_mcp.git_sync import sync_status as _sync_status
from src.mcp_servers.sync_mcp.rclone import sync_from_gcs as _sync_from_gcs
from src.mcp_servers.sync_mcp.rclone import sync_to_gcs as _sync_to_gcs

# Configure logging to stderr (stdout is MCP JSON-RPC)
logging.basicConfig(
    stream=sys.stderr,
    level=logging.INFO,
    format="%(asctime)s | %(levelname)s | %(name)s | %(message)s",
)
logger = logging.getLogger("smart-desk.sync-mcp")

mcp = FastMCP("sync-mcp")


@mcp.tool()
def sync_to_gcs(
    local_path: str,
    bucket: str,
    dry_run: bool = True,
    mode: str = "copy",
    bandwidth_limit: str | None = None,
) -> dict[str, object]:
    """Upload a local directory to a GCS bucket using rclone.

    Args:
        local_path: Absolute path to the local directory to upload.
        bucket: rclone remote path, e.g. ``gs://my-bucket/subdir``.
        dry_run: When True (the default), simulate the transfer without
            moving any files.  Set to False to perform a real transfer.
        mode: ``"copy"`` (default) never deletes remote files.
            ``"sync"`` mirrors local→remote and deletes remote-only files.
        bandwidth_limit: Optional rclone ``--bwlimit`` value, e.g. ``"5M"``.

    Returns:
        Standard MCP envelope with a ``SyncResult`` under ``"result"``.
    """
    try:
        return _sync_to_gcs(
            local_path,
            bucket,
            dry_run=dry_run,
            mode=mode,
            bandwidth_limit=bandwidth_limit,
        )
    except Exception as exc:
        logger.exception("sync_to_gcs tool error")
        return {"success": False, "error": str(exc)}


@mcp.tool()
def sync_from_gcs(
    bucket: str,
    local_path: str,
    dry_run: bool = True,
) -> dict[str, object]:
    """Download files from a GCS bucket to a local directory using rclone copy.

    Never deletes local files — always uses ``rclone copy`` direction GCS→local.

    Args:
        bucket: rclone remote path, e.g. ``gs://my-bucket/subdir``.
        local_path: Absolute path to the local destination directory.
        dry_run: When True (the default), simulate the transfer without
            moving any files.

    Returns:
        Standard MCP envelope with a ``SyncResult`` under ``"result"``.
    """
    try:
        return _sync_from_gcs(bucket, local_path, dry_run=dry_run)
    except Exception as exc:
        logger.exception("sync_from_gcs tool error")
        return {"success": False, "error": str(exc)}


@mcp.tool()
def commit_and_push(
    repo_path: str,
    branch: str = "wip/auto-snapshot",
    message: str | None = None,
) -> dict[str, object]:
    """Stage all changes in a git repo, commit, and push to a wip/ branch.

    Only ``wip/*`` branch names are accepted — pushes to ``main`` or ``master``
    are refused.  Uses ``--force-with-lease`` for safe force-pushing.

    Args:
        repo_path: Absolute path to a git repository root.
        branch: Target branch name.  Must start with ``wip/``.
        message: Commit message.  Defaults to
            ``"chore: auto-snapshot <ISO timestamp>"``.

    Returns:
        ``{"success": bool, "committed": bool, "pushed": bool,
        "sha": str, "branch": str, "error": str | None}``
    """
    try:
        return _commit_and_push(repo_path, branch=branch, message=message)
    except Exception as exc:
        logger.exception("commit_and_push tool error")
        return {
            "success": False,
            "committed": False,
            "pushed": False,
            "sha": "",
            "branch": branch,
            "error": str(exc),
        }


@mcp.tool()
def sync_status() -> dict[str, object]:
    """Report the configured sync targets from sync_targets.yaml.

    Returns the list of GCS and git targets that have been configured.
    Last-sync-time tracking is deferred to a future implementation (v1).

    Returns:
        ``{"success": bool, "targets": {"gcs": [...], "git": [...]},
        "config_path": str, "note": str, "error": str | None}``
    """
    try:
        return _sync_status()
    except Exception as exc:
        logger.exception("sync_status tool error")
        return {"success": False, "targets": {}, "error": str(exc)}


if __name__ == "__main__":
    mcp.run(transport="stdio")
