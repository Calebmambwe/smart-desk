"""File indexing logic for rag-search-mcp.

Handles chunking, FTS5 insertion, and optional ChromaDB/Ollama embedding.
All logging goes to stderr; stdout is reserved for MCP JSON-RPC.
"""

from __future__ import annotations

import logging
import mimetypes
import os
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

import requests

from src.mcp_servers.rag_search_mcp.extractors import extract_text

if TYPE_CHECKING:
    import sqlite3

logger = logging.getLogger("smart-desk.rag-search-mcp.indexer")

_OLLAMA_URL = "http://localhost:11434/api/embeddings"
_OLLAMA_MODEL = "nomic-embed-text"

# Approximate character counts for chunk boundaries
_CHUNK_SIZE_CHARS = 2048
_OVERLAP_CHARS = 256


def chunk_text(
    text: str,
    chunk_size: int = _CHUNK_SIZE_CHARS,
    overlap: int = _OVERLAP_CHARS,
) -> list[str]:
    """Split text into overlapping chunks.

    Args:
        text: The source text to split.
        chunk_size: Maximum characters per chunk.
        overlap: Number of characters of overlap between consecutive chunks.

    Returns:
        List of text chunks. Returns a list with one empty string if text is empty.
    """
    if not text:
        return [""]

    if len(text) <= chunk_size:
        return [text]

    chunks: list[str] = []
    start = 0
    while start < len(text):
        end = start + chunk_size
        chunks.append(text[start:end])
        if end >= len(text):
            break
        start = end - overlap

    return chunks


def _get_ollama_embedding(text: str) -> list[float] | None:
    """Call the Ollama HTTP API to embed a text snippet.

    Args:
        text: Text to embed.

    Returns:
        Embedding vector as a list of floats, or None if Ollama is unavailable.
    """
    try:
        resp = requests.post(
            _OLLAMA_URL,
            json={"model": _OLLAMA_MODEL, "prompt": text},
            timeout=10,
        )
        resp.raise_for_status()
        data: dict[str, Any] = resp.json()
        embedding = data.get("embedding")
        if isinstance(embedding, list):
            return [float(v) for v in embedding]
        return None
    except requests.exceptions.ConnectionError:
        logger.warning("Ollama not running at %s — skipping semantic embedding", _OLLAMA_URL)
        return None
    except Exception as exc:  # noqa: BLE001
        logger.warning("Ollama embedding failed: %s", exc)
        return None


def _upsert_to_chroma(
    chroma_collection: Any,
    path: str,
    chunks: list[str],
    embeddings: list[list[float]],
) -> None:
    """Upsert chunks and embeddings to a ChromaDB collection.

    Args:
        chroma_collection: ChromaDB Collection object.
        path: Source file path (used as part of the document ID).
        chunks: Text chunks to store.
        embeddings: Corresponding embedding vectors.
    """
    ids = [f"{path}::{i}" for i in range(len(chunks))]
    metadatas = [{"path": path, "chunk_index": i} for i in range(len(chunks))]
    chroma_collection.upsert(
        ids=ids,
        documents=chunks,
        embeddings=embeddings,
        metadatas=metadatas,
    )


def _delete_from_fts(db_conn: sqlite3.Connection, path: str) -> None:
    """Remove all FTS5 entries for a given path.

    Args:
        db_conn: Open SQLite connection.
        path: File path to remove from the index.
    """
    db_conn.execute("DELETE FROM file_index WHERE path = ?", (path,))
    db_conn.execute("DELETE FROM file_meta WHERE path = ?", (path,))
    db_conn.commit()


def index_file(
    path: str,
    db_conn: sqlite3.Connection,
    chroma_collection: Any | None = None,
) -> dict[str, object]:
    """Index a single file into FTS5 and optionally ChromaDB.

    Steps:
      1. Extract text from the file using the appropriate extractor.
      2. Chunk the text with overlap.
      3. Insert/replace into FTS5.
      4. Optionally embed via Ollama and upsert into ChromaDB.

    Args:
        path: Absolute path to the file.
        db_conn: Open SQLite connection to the FTS5 database.
        chroma_collection: Optional ChromaDB Collection for semantic indexing.

    Returns:
        Dict with keys: success (bool), path (str), chunks (int),
        method (str), semantic (bool), error (str | None).
    """
    resolved = str(Path(path).resolve())

    try:
        text, method = extract_text(resolved)
    except Exception as exc:  # noqa: BLE001
        logger.error("Extraction error for %s: %s", resolved, exc)
        return {
            "success": False,
            "path": resolved,
            "chunks": 0,
            "method": "error",
            "semantic": False,
            "error": str(exc),
        }

    filename = Path(resolved).name
    chunks = chunk_text(text)

    # Determine mtime and file type
    try:
        stat = os.stat(resolved)
        mtime = datetime.fromtimestamp(stat.st_mtime, tz=UTC).isoformat()
    except OSError as exc:
        logger.warning("Cannot stat %s: %s", resolved, exc)
        mtime = datetime.now(UTC).isoformat()

    mime_type = mimetypes.guess_type(resolved)[0] or "application/octet-stream"
    indexed_at = datetime.now(UTC).isoformat()

    # Replace existing FTS5 entries by deleting and re-inserting
    db_conn.execute("DELETE FROM file_index WHERE path = ?", (resolved,))

    # Concatenate all chunks into a single FTS5 row for simple keyword matching
    combined_content = " ".join(chunks)
    db_conn.execute(
        "INSERT INTO file_index(path, filename, content) VALUES (?, ?, ?)",
        (resolved, filename, combined_content),
    )
    # Update metadata table
    db_conn.execute(
        """
        INSERT INTO file_meta(path, file_modified_at, indexed_at, file_type)
        VALUES (?, ?, ?, ?)
        ON CONFLICT(path) DO UPDATE SET
            file_modified_at=excluded.file_modified_at,
            indexed_at=excluded.indexed_at,
            file_type=excluded.file_type
        """,
        (resolved, mtime, indexed_at, mime_type),
    )
    db_conn.commit()

    # Semantic embedding (optional — fails gracefully)
    semantic = False
    if chroma_collection is not None:
        embeddings: list[list[float]] = []
        for chunk in chunks:
            if chunk.strip():
                vec = _get_ollama_embedding(chunk)
                if vec is not None:
                    embeddings.append(vec)

        if embeddings and len(embeddings) == len([c for c in chunks if c.strip()]):
            try:
                _upsert_to_chroma(chroma_collection, resolved, chunks, embeddings)
                semantic = True
            except Exception as exc:  # noqa: BLE001
                logger.warning("ChromaDB upsert failed for %s: %s", resolved, exc)

    logger.info(
        "Indexed path=%s chunks=%d method=%s semantic=%s",
        resolved,
        len(chunks),
        method,
        semantic,
    )
    return {
        "success": True,
        "path": resolved,
        "chunks": len(chunks),
        "method": method,
        "semantic": semantic,
        "error": None,
    }


def reindex_changed(
    db_conn: sqlite3.Connection,
    chroma_collection: Any | None = None,
    root_dirs: list[str] | None = None,
) -> dict[str, object]:
    """Re-index files that have changed since last indexing and remove deleted files.

    Reads all indexed paths from FTS5, compares mtime against the stored value,
    and re-indexes changed files. Removes entries for deleted files.

    Args:
        db_conn: Open SQLite connection to the FTS5 database.
        chroma_collection: Optional ChromaDB Collection for semantic re-indexing.
        root_dirs: Optional list of root directories to constrain re-indexing to.
                   If None, all indexed paths are checked.

    Returns:
        Dict with keys: success (bool), reindexed (int), removed (int),
        errors (list[str]), error (str | None).
    """
    reindexed = 0
    removed = 0
    errors: list[str] = []

    try:
        rows = db_conn.execute("SELECT path, file_modified_at FROM file_meta").fetchall()
    except Exception as exc:  # noqa: BLE001
        logger.error("Failed to read file_meta: %s", exc)
        return {
            "success": False,
            "reindexed": 0,
            "removed": 0,
            "errors": [str(exc)],
            "error": str(exc),
        }

    for row_path, stored_mtime in rows:
        # Filter by root_dirs if provided
        if root_dirs is not None and not any(row_path.startswith(d) for d in root_dirs):
            continue

        file_path = Path(row_path)

        if not file_path.exists():
            logger.info("Removing deleted file from index: %s", row_path)
            _delete_from_fts(db_conn, row_path)
            if chroma_collection is not None:
                try:
                    # Remove all chunk IDs for this path
                    results = chroma_collection.get(where={"path": row_path}, include=[])
                    if results and results.get("ids"):
                        chroma_collection.delete(ids=results["ids"])
                except Exception as exc:  # noqa: BLE001
                    logger.warning("ChromaDB delete failed for %s: %s", row_path, exc)
            removed += 1
            continue

        try:
            stat = file_path.stat()
            actual_mtime = datetime.fromtimestamp(stat.st_mtime, tz=UTC).isoformat()
        except OSError as exc:
            errors.append(f"{row_path}: stat error: {exc}")
            continue

        # Re-index if mtime differs
        if actual_mtime != stored_mtime:
            result = index_file(row_path, db_conn, chroma_collection)
            if result.get("success"):
                reindexed += 1
            else:
                errors.append(f"{row_path}: {result.get('error', 'unknown error')}")

    logger.info(
        "Reindex complete: reindexed=%d removed=%d errors=%d",
        reindexed,
        removed,
        len(errors),
    )
    return {
        "success": True,
        "reindexed": reindexed,
        "removed": removed,
        "errors": errors,
        "error": None,
    }


# Ensure all logging goes to stderr when this module is used standalone
if not logger.handlers:
    _handler = logging.StreamHandler(sys.stderr)
    _handler.setFormatter(logging.Formatter("%(asctime)s | %(levelname)s | %(name)s | %(message)s"))
    logger.addHandler(_handler)
