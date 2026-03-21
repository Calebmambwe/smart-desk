"""rag-search-mcp: Hybrid FTS5 + ChromaDB search MCP server.

All logging goes to stderr — stdout is reserved for MCP JSON-RPC.
ChromaDB and Ollama are optional — the server works with FTS5 alone.
"""

from __future__ import annotations

import logging
import sys
from pathlib import Path
from typing import Any

from mcp.server.fastmcp import FastMCP

from src.mcp_servers.rag_search_mcp.indexer import index_file as _index_file
from src.mcp_servers.rag_search_mcp.indexer import reindex_changed as _reindex_changed
from src.mcp_servers.rag_search_mcp.models import init_fts_db
from src.mcp_servers.rag_search_mcp.searcher import search as _search

# Configure logging to stderr (stdout is MCP JSON-RPC)
logging.basicConfig(
    stream=sys.stderr,
    level=logging.INFO,
    format="%(asctime)s | %(levelname)s | %(name)s | %(message)s",
)
logger = logging.getLogger("smart-desk.rag-search-mcp")

mcp = FastMCP("rag-search-mcp")

# ---------------------------------------------------------------------------
# Startup: initialize FTS5 database and optional ChromaDB collection
# ---------------------------------------------------------------------------

_SMART_DESK_DIR = Path.home() / ".smart-desk"
_FTS_DB_PATH = _SMART_DESK_DIR / "fts.db"
_CHROMA_PATH = _SMART_DESK_DIR / "chroma"

db_conn = init_fts_db(_FTS_DB_PATH)

chroma_collection: Any | None = None
try:
    import chromadb  # noqa: PLC0415

    _chroma_client = chromadb.PersistentClient(path=str(_CHROMA_PATH))
    chroma_collection = _chroma_client.get_or_create_collection("smart_desk_files")
    logger.info("ChromaDB initialized at %s", _CHROMA_PATH)
except Exception as _chroma_exc:  # noqa: BLE001
    logger.warning(
        "ChromaDB unavailable — semantic search disabled. Reason: %s",
        _chroma_exc,
    )
    chroma_collection = None


# ---------------------------------------------------------------------------
# MCP Tools
# ---------------------------------------------------------------------------


@mcp.tool()
def index_file(path: str) -> dict[str, object]:
    """Index a single file into the FTS5 index (and ChromaDB if available).

    Args:
        path: Absolute path to the file to index.

    Returns:
        Dict with keys: success, path, chunks, method, semantic, error.
    """
    try:
        return _index_file(path, db_conn, chroma_collection)
    except Exception as exc:  # noqa: BLE001
        logger.exception("Unexpected error indexing %s", path)
        return {
            "success": False,
            "path": path,
            "chunks": 0,
            "method": "error",
            "semantic": False,
            "error": str(exc),
        }


@mcp.tool()
def search(
    query: str,
    mode: str = "hybrid",
    top_k: int = 10,
) -> dict[str, object]:
    """Search indexed files using keyword, semantic, or hybrid mode.

    Query routing:
    - Queries with file extensions (e.g. '.py', '.pdf') or boolean operators
      (AND/OR/NOT) are automatically routed to keyword mode.
    - All other queries use the specified mode (default: hybrid).

    Fallback: if Ollama is unavailable, semantic and hybrid modes fall back
    to keyword-only search.

    Args:
        query: The search query string.
        mode: Search mode — "keyword", "semantic", or "hybrid".
        top_k: Maximum number of results to return (default: 10).

    Returns:
        Dict with keys: success, results (list of result dicts), count, error.
    """
    try:
        results = _search(
            query=query,
            db_conn=db_conn,
            chroma_collection=chroma_collection,
            mode=mode,
            top_k=top_k,
        )
        return {
            "success": True,
            "results": [r.model_dump() for r in results],
            "count": len(results),
            "error": None,
        }
    except Exception as exc:  # noqa: BLE001
        logger.exception("Unexpected error during search query=%r", query)
        return {"success": False, "results": [], "count": 0, "error": str(exc)}


@mcp.tool()
def reindex_changed(root_dirs: list[str] | None = None) -> dict[str, object]:
    """Re-index files that have changed on disk and remove deleted file entries.

    Reads all indexed paths from FTS5, compares mtime against the stored value,
    re-indexes changed files, and removes entries for deleted files.

    Args:
        root_dirs: Optional list of root directories to restrict re-indexing to.
                   If omitted, all indexed paths are checked.

    Returns:
        Dict with keys: success, reindexed (int), removed (int), errors (list), error.
    """
    try:
        return _reindex_changed(
            db_conn=db_conn,
            chroma_collection=chroma_collection,
            root_dirs=root_dirs,
        )
    except Exception as exc:  # noqa: BLE001
        logger.exception("Unexpected error during reindex_changed")
        return {
            "success": False,
            "reindexed": 0,
            "removed": 0,
            "errors": [str(exc)],
            "error": str(exc),
        }


if __name__ == "__main__":
    mcp.run(transport="stdio")
