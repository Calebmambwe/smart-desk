"""Pydantic models for the filesystem-mcp server."""

from __future__ import annotations

from pydantic import BaseModel


class FileEntry(BaseModel):
    """Metadata for a single file discovered by the scanner."""

    path: str
    name: str
    extension: str
    size_bytes: int
    created_at: str
    modified_at: str
    mime_type: str
    is_symlink: bool
    is_hidden: bool


class ClassificationResult(BaseModel):
    """Result of classifying a file against routing rules."""

    file_path: str
    file_type: str
    topic: str
    confidence: float
    method: str
    suggested_destination: str
    rule_matched: str | None = None


class DuplicateFile(BaseModel):
    """A single file within a duplicate group."""

    path: str
    size_bytes: int
    modified_at: str
    is_original: bool


class DuplicateGroup(BaseModel):
    """A group of files sharing the same SHA-256 hash."""

    sha256: str
    size_bytes: int
    count: int
    files: list[DuplicateFile]
