"""Search logic for rag-search-mcp.

Supports keyword (FTS5), semantic (ChromaDB + Ollama), and hybrid (RRF) modes.
All logging goes to stderr; stdout is reserved for MCP JSON-RPC.
"""

from __future__ import annotations

import logging
import re
import sqlite3
import sys
from typing import Any

import requests

from src.mcp_servers.rag_search_mcp.models import SearchResult

logger = logging.getLogger("smart-desk.rag-search-mcp.searcher")

_OLLAMA_URL = "http://localhost:11434/api/embeddings"
_OLLAMA_MODEL = "nomic-embed-text"

# Regex patterns for query routing
_FILE_EXTENSION_RE = re.compile(r"\.\w{1,6}(?:\b|$)")
_BOOLEAN_OPERATORS_RE = re.compile(r"\b(AND|OR|NOT)\b")

# Reciprocal rank fusion constant
_RRF_K = 60


def _detect_mode(query: str) -> str:
    """Determine the best search mode for a query.

    Routes to 'keyword' if the query contains file extensions or boolean operators.
    Otherwise routes to 'hybrid'.

    Args:
        query: The raw search query string.

    Returns:
        One of "keyword" or "hybrid".
    """
    if _FILE_EXTENSION_RE.search(query) or _BOOLEAN_OPERATORS_RE.search(query):
        return "keyword"
    return "hybrid"


def _get_ollama_embedding(text: str) -> list[float] | None:
    """Call the Ollama HTTP API to embed a query string.

    Args:
        text: Query text to embed.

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
        logger.warning("Ollama not running at %s — falling back to keyword search", _OLLAMA_URL)
        return None
    except Exception as exc:  # noqa: BLE001
        logger.warning("Ollama embedding failed: %s — falling back to keyword search", exc)
        return None


def _keyword_search(
    query: str,
    db_conn: sqlite3.Connection,
    top_k: int,
) -> list[SearchResult]:
    """Execute a BM25 keyword search against the FTS5 index.

    Args:
        query: The search query string.
        db_conn: Open SQLite connection to the FTS5 database.
        top_k: Maximum number of results to return.

    Returns:
        List of SearchResult objects ordered by BM25 score (ascending = more relevant).
    """
    try:
        rows = db_conn.execute(
            """
            SELECT path,
                   snippet(file_index, 2, '<b>', '</b>', '...', 20) AS excerpt,
                   bm25(file_index) AS score
            FROM file_index
            WHERE file_index MATCH ?
            ORDER BY bm25(file_index)
            LIMIT ?
            """,
            (query, top_k),
        ).fetchall()
    except sqlite3.OperationalError as exc:
        logger.warning("FTS5 query failed: %s", exc)
        return []

    results: list[SearchResult] = []
    for row_path, excerpt, score in rows:
        results.append(
            SearchResult(
                path=str(row_path),
                score=float(score),
                excerpt=str(excerpt),
                match_type="keyword",
            )
        )
    return results


def _semantic_search(
    query: str,
    chroma_collection: Any,
    top_k: int,
) -> list[SearchResult] | None:
    """Execute a semantic search using ChromaDB and Ollama embeddings.

    Args:
        query: The search query string.
        chroma_collection: ChromaDB Collection object.
        top_k: Maximum number of results to return.

    Returns:
        List of SearchResult objects, or None if Ollama is unavailable.
    """
    embedding = _get_ollama_embedding(query)
    if embedding is None:
        return None

    try:
        results = chroma_collection.query(
            query_embeddings=[embedding],
            n_results=top_k,
            include=["documents", "metadatas", "distances"],
        )
    except Exception as exc:  # noqa: BLE001
        logger.warning("ChromaDB query failed: %s", exc)
        return None

    search_results: list[SearchResult] = []
    if not results or not results.get("ids"):
        return search_results

    ids = results["ids"][0] if results["ids"] else []
    documents = results["documents"][0] if results.get("documents") else []
    metadatas = results["metadatas"][0] if results.get("metadatas") else []
    distances = results["distances"][0] if results.get("distances") else []

    for i, doc_id in enumerate(ids):
        path = str(metadatas[i].get("path", doc_id)) if i < len(metadatas) else str(doc_id)
        excerpt = str(documents[i])[:300] if i < len(documents) else ""
        # Convert distance to a score (lower distance = higher score)
        distance = float(distances[i]) if i < len(distances) else 1.0
        score = 1.0 / (1.0 + distance)

        search_results.append(
            SearchResult(
                path=path,
                score=score,
                excerpt=excerpt,
                match_type="semantic",
            )
        )

    return search_results


def _reciprocal_rank_fusion(
    keyword_results: list[SearchResult],
    semantic_results: list[SearchResult],
) -> list[SearchResult]:
    """Merge keyword and semantic results using Reciprocal Rank Fusion.

    RRF score = sum(1 / (k + rank)) for each result list where k=60.
    Deduplicates by path, keeping the merged RRF score and highest-scoring excerpt.

    Args:
        keyword_results: Results from FTS5 keyword search.
        semantic_results: Results from ChromaDB semantic search.

    Returns:
        Merged and re-ranked list of SearchResult objects.
    """
    rrf_scores: dict[str, float] = {}
    excerpts: dict[str, str] = {}

    for rank, result in enumerate(keyword_results, start=1):
        rrf_scores[result.path] = rrf_scores.get(result.path, 0.0) + 1.0 / (_RRF_K + rank)
        if result.path not in excerpts:
            excerpts[result.path] = result.excerpt

    for rank, result in enumerate(semantic_results, start=1):
        rrf_scores[result.path] = rrf_scores.get(result.path, 0.0) + 1.0 / (_RRF_K + rank)
        if result.path not in excerpts:
            excerpts[result.path] = result.excerpt

    merged = sorted(rrf_scores.items(), key=lambda x: x[1], reverse=True)

    return [
        SearchResult(
            path=path,
            score=score,
            excerpt=excerpts.get(path, ""),
            match_type="hybrid",
        )
        for path, score in merged
    ]


def search(
    query: str,
    db_conn: sqlite3.Connection,
    chroma_collection: Any | None = None,
    mode: str = "hybrid",
    top_k: int = 10,
) -> list[SearchResult]:
    """Search the index for documents matching the query.

    Query routing:
    - If query contains file extensions or boolean operators, routes to 'keyword'.
    - Otherwise, uses the explicit mode parameter (default: 'hybrid').

    Fallback: if Ollama is unavailable and mode is 'semantic' or 'hybrid',
    falls back to keyword-only with a warning logged.

    Args:
        query: The search query string.
        db_conn: Open SQLite connection to the FTS5 database.
        chroma_collection: Optional ChromaDB Collection for semantic search.
        mode: Explicit search mode — "keyword", "semantic", or "hybrid".
        top_k: Maximum number of results to return.

    Returns:
        List of SearchResult objects, most relevant first.
    """
    # Auto-detect mode based on query content
    detected_mode = _detect_mode(query)
    effective_mode = "keyword" if detected_mode == "keyword" else mode

    if effective_mode == "keyword":
        return _keyword_search(query, db_conn, top_k)

    if effective_mode == "semantic":
        if chroma_collection is None:
            logger.warning(
                "Semantic search requested but no ChromaDB collection — falling back to keyword"
            )
            return _keyword_search(query, db_conn, top_k)
        results = _semantic_search(query, chroma_collection, top_k)
        if results is None:
            logger.warning("Semantic search unavailable — falling back to keyword")
            return _keyword_search(query, db_conn, top_k)
        return results

    # hybrid mode
    keyword_results = _keyword_search(query, db_conn, top_k)

    if chroma_collection is None:
        logger.warning("Hybrid search requested but no ChromaDB collection — using keyword only")
        return keyword_results

    semantic_results = _semantic_search(query, chroma_collection, top_k)
    if semantic_results is None:
        logger.warning("Hybrid search: semantic unavailable — using keyword only")
        return keyword_results

    merged = _reciprocal_rank_fusion(keyword_results, semantic_results)
    return merged[:top_k]


# Ensure all logging goes to stderr when this module is used standalone
if not logger.handlers:
    _handler = logging.StreamHandler(sys.stderr)
    _handler.setFormatter(logging.Formatter("%(asctime)s | %(levelname)s | %(name)s | %(message)s"))
    logger.addHandler(_handler)
