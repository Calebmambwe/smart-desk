"""Pydantic models for the sync-mcp server."""

from __future__ import annotations

from pydantic import BaseModel


class SyncResult(BaseModel):
    """Result of a sync operation (rclone or git)."""

    target: str  # "gcs" | "git"
    local_path: str
    remote_path: str  # Bucket path or remote/branch
    files_transferred: int
    bytes_transferred: int
    files_deleted: int  # Only meaningful for rclone sync mode (not copy)
    errors: list[str]
    dry_run: bool
    started_at: str  # ISO 8601
    completed_at: str  # ISO 8601
    status: str  # "success" | "partial" | "failed"
