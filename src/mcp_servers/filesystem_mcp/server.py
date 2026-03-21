"""filesystem-mcp: File scan, classify, move, and dedup MCP server.

All logging goes to stderr — stdout is reserved for MCP JSON-RPC.
"""

from __future__ import annotations

import logging
import sys

from mcp.server.fastmcp import FastMCP

from src.mcp_servers.filesystem_mcp.classifier import classify_file
from src.mcp_servers.filesystem_mcp.dedup import find_duplicates
from src.mcp_servers.filesystem_mcp.mover import move_file
from src.mcp_servers.filesystem_mcp.scanner import scan_directory

# Configure logging to stderr (stdout is MCP JSON-RPC)
logging.basicConfig(
    stream=sys.stderr,
    level=logging.INFO,
    format="%(asctime)s | %(levelname)s | %(name)s | %(message)s",
)
logger = logging.getLogger("smart-desk.filesystem-mcp")

mcp = FastMCP("filesystem-mcp")


@mcp.tool()
def scan_directory_tool(
    path: str,
    recursive: bool = False,
    max_depth: int = 5,
    page_size: int = 100,
    page: int = 1,
) -> dict[str, object]:
    """Scan a directory and return paginated file metadata.

    Args:
        path: Absolute path to the directory to scan.
        recursive: Whether to recurse into subdirectories.
        max_depth: Maximum recursion depth (applies when recursive=True).
        page_size: Number of results per page.
        page: 1-based page number.
    """
    try:
        result = scan_directory(
            path=path,
            recursive=recursive,
            max_depth=max_depth,
            page_size=page_size,
            page=page,
        )
        return {"success": True, **result}
    except Exception as e:
        logger.exception("scan_directory failed for path=%s", path)
        return {"success": False, "error": str(e)}


@mcp.tool()
def classify_file_tool(path: str) -> dict[str, object]:
    """Classify a file against routing rules to determine its type and destination.

    Args:
        path: Absolute path to the file to classify.
    """
    try:
        result = classify_file(path=path)
        return {"success": True, "classification": result.model_dump(), "error": None}
    except Exception as e:
        logger.exception("classify_file failed for path=%s", path)
        return {"success": False, "classification": None, "error": str(e)}


@mcp.tool()
def move_file_tool(
    source: str,
    destination: str,
    dry_run: bool = True,
) -> dict[str, object]:
    """Move a file from source to destination.

    Defaults to dry_run=True — pass dry_run=False to perform the actual move.
    The move is logged to the audit trail when dry_run=False.

    Args:
        source: Absolute path to the source file.
        destination: Absolute path or directory to move the file to.
        dry_run: If True, return what would happen without moving.
    """
    try:
        from src.mcp_servers.audit_mcp.store import AuditStore

        audit = AuditStore() if not dry_run else None
        result = move_file(
            source=source,
            destination=destination,
            dry_run=dry_run,
            audit_store=audit,
        )
        return {"success": result.get("success", False), **result}
    except Exception as e:
        logger.exception("move_file failed: %s → %s", source, destination)
        return {"success": False, "source": source, "destination": destination, "error": str(e)}


@mcp.tool()
def find_duplicates_tool(
    path: str,
    recursive: bool = True,
    min_size_bytes: int = 1024,
) -> dict[str, object]:
    """Find duplicate files in a directory using SHA-256 hashing.

    Args:
        path: Directory to scan for duplicates.
        recursive: Whether to recurse into subdirectories.
        min_size_bytes: Skip files smaller than this size.
    """
    try:
        groups = find_duplicates(
            path=path,
            recursive=recursive,
            min_size_bytes=min_size_bytes,
        )
        return {
            "success": True,
            "duplicate_groups": [g.model_dump() for g in groups],
            "group_count": len(groups),
            "error": None,
        }
    except Exception as e:
        logger.exception("find_duplicates failed for path=%s", path)
        return {"success": False, "duplicate_groups": [], "group_count": 0, "error": str(e)}


if __name__ == "__main__":
    mcp.run(transport="stdio")
