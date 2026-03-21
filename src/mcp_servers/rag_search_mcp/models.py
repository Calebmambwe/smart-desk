"""Pydantic models and SQLite FTS5 database setup for rag-search-mcp."""

from __future__ import annotations

import sqlite3
from pathlib import Path

from pydantic import BaseModel

DEFAULT_DB_PATH = Path.home() / ".smart-desk" / "fts.db"


class ChunkMetadata(BaseModel):
    """Metadata stored alongside each indexed file chunk."""

    file_path: str
    chunk_index: int
    total_chunks: int
    file_type: str  # MIME type
    indexed_at: str  # ISO 8601
    file_modified_at: str  # ISO 8601


class SearchResult(BaseModel):
    """A single result returned from a search query."""

    path: str
    score: float
    excerpt: str
    match_type: str  # "keyword" | "semantic" | "hybrid"


def init_fts_db(db_path: Path = DEFAULT_DB_PATH) -> sqlite3.Connection:
    """Create or open the FTS5 database, ensuring the schema exists.

    Args:
        db_path: Path to the SQLite database file.

    Returns:
        An open sqlite3 connection with the FTS5 virtual table created.
    """
    db_path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    conn = sqlite3.connect(str(db_path))
    conn.execute("""
        CREATE VIRTUAL TABLE IF NOT EXISTS file_index USING fts5(
            path UNINDEXED,
            filename,
            content,
            tokenize='porter'
        )
    """)
    # Metadata table for tracking mtime per indexed path
    conn.execute("""
        CREATE TABLE IF NOT EXISTS file_meta (
            path TEXT PRIMARY KEY,
            file_modified_at TEXT NOT NULL,
            indexed_at TEXT NOT NULL,
            file_type TEXT NOT NULL
        )
    """)
    conn.commit()
    return conn
