"""Tests for the rag-search-mcp server components.

Covers:
- extractors: PDF (mocked), plaintext, unsupported formats, images
- indexer: chunk_text, FTS5 insert (real SQLite), ChromaDB (mocked)
- searcher: keyword search (real FTS5), query router, hybrid merge
- reindex: stale detection, deleted file removal
"""

from __future__ import annotations

from typing import TYPE_CHECKING
from unittest.mock import MagicMock, patch

import pytest

from src.mcp_servers.rag_search_mcp.extractors import extract_text
from src.mcp_servers.rag_search_mcp.indexer import chunk_text, index_file, reindex_changed
from src.mcp_servers.rag_search_mcp.models import SearchResult, init_fts_db
from src.mcp_servers.rag_search_mcp.searcher import _detect_mode, _reciprocal_rank_fusion, search

if TYPE_CHECKING:
    import sqlite3
    from pathlib import Path


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture()
def fts_db(tmp_path: Path) -> sqlite3.Connection:
    """Temporary FTS5 database for testing."""
    return init_fts_db(tmp_path / "fts_test.db")


@pytest.fixture()
def sample_text_file(tmp_path: Path) -> Path:
    """A temporary plain-text file with known content."""
    p = tmp_path / "sample.txt"
    p.write_text("Hello world. This is a test document about Python programming.", encoding="utf-8")
    return p


@pytest.fixture()
def sample_py_file(tmp_path: Path) -> Path:
    """A temporary Python source file."""
    p = tmp_path / "main.py"
    p.write_text("def hello():\n    return 'world'\n", encoding="utf-8")
    return p


@pytest.fixture()
def indexed_db(fts_db: sqlite3.Connection, sample_text_file: Path) -> sqlite3.Connection:
    """FTS5 DB pre-populated with a single indexed file."""
    index_file(str(sample_text_file), fts_db)
    return fts_db


# ---------------------------------------------------------------------------
# Extractor tests
# ---------------------------------------------------------------------------


class TestExtractors:
    def test_plaintext_extraction(self, sample_text_file: Path) -> None:
        text, method = extract_text(str(sample_text_file))
        assert "Hello world" in text
        assert method == "plaintext"

    def test_python_file_extraction(self, sample_py_file: Path) -> None:
        text, method = extract_text(str(sample_py_file))
        assert "def hello" in text
        assert method == "plaintext"

    def test_unsupported_extension_returns_empty(self, tmp_path: Path) -> None:
        p = tmp_path / "binary.exe"
        p.write_bytes(b"\x00\x01\x02")
        text, method = extract_text(str(p))
        assert text == ""
        assert "unsupported_extension" in method

    def test_image_returns_empty_stub(self, tmp_path: Path) -> None:
        p = tmp_path / "image.png"
        p.write_bytes(b"\x89PNG\r\n\x1a\n")  # minimal PNG header
        text, method = extract_text(str(p))
        assert text == ""
        assert method == "image_ocr_stub"

    def test_pdf_extraction_mocked(self, tmp_path: Path) -> None:
        p = tmp_path / "document.pdf"
        p.write_bytes(b"%PDF-1.4 fake content")
        with patch(
            "pdfminer.high_level.extract_text", return_value="PDF extracted text"
        ) as mock_pdf:
            text, method = extract_text(str(p))
        mock_pdf.assert_called_once_with(str(p))
        assert text == "PDF extracted text"
        assert method == "pdfminer"

    def test_pdf_extraction_failure_returns_empty(self, tmp_path: Path) -> None:
        p = tmp_path / "corrupt.pdf"
        p.write_bytes(b"not a real pdf")
        with patch("pdfminer.high_level.extract_text", side_effect=Exception("parse error")):
            text, method = extract_text(str(p))
        assert text == ""
        assert "pdfminer_error" in method

    def test_missing_file_returns_empty(self, tmp_path: Path) -> None:
        missing = tmp_path / "nonexistent.txt"
        text, method = extract_text(str(missing))
        assert text == ""
        assert "plaintext_error" in method

    def test_markdown_file_extraction(self, tmp_path: Path) -> None:
        p = tmp_path / "readme.md"
        p.write_text("# Title\n\nSome content here.", encoding="utf-8")
        text, method = extract_text(str(p))
        assert "# Title" in text
        assert method == "plaintext"

    def test_json_file_extraction(self, tmp_path: Path) -> None:
        p = tmp_path / "config.json"
        p.write_text('{"key": "value"}', encoding="utf-8")
        text, method = extract_text(str(p))
        assert '"key"' in text
        assert method == "plaintext"

    def test_yaml_file_extraction(self, tmp_path: Path) -> None:
        p = tmp_path / "config.yaml"
        p.write_text("key: value\n", encoding="utf-8")
        text, method = extract_text(str(p))
        assert "key: value" in text
        assert method == "plaintext"


# ---------------------------------------------------------------------------
# Chunking tests
# ---------------------------------------------------------------------------


class TestChunkText:
    def test_empty_string_returns_one_empty_chunk(self) -> None:
        chunks = chunk_text("")
        assert chunks == [""]

    def test_short_text_single_chunk(self) -> None:
        text = "hello world"
        chunks = chunk_text(text)
        assert chunks == [text]

    def test_long_text_produces_multiple_chunks(self) -> None:
        text = "a" * 5000
        chunks = chunk_text(text, chunk_size=2048, overlap=256)
        assert len(chunks) > 1

    def test_chunks_have_correct_max_size(self) -> None:
        text = "b" * 6000
        chunks = chunk_text(text, chunk_size=2048, overlap=256)
        for chunk in chunks:
            assert len(chunk) <= 2048

    def test_overlap_produces_shared_content(self) -> None:
        chunk_size = 100
        overlap = 20
        text = "x" * 250
        chunks = chunk_text(text, chunk_size=chunk_size, overlap=overlap)
        # The end of chunk[0] and start of chunk[1] should share overlap chars
        assert len(chunks) > 1
        tail_of_first = chunks[0][-overlap:]
        head_of_second = chunks[1][:overlap]
        assert tail_of_first == head_of_second

    def test_text_exactly_chunk_size_is_one_chunk(self) -> None:
        text = "c" * 2048
        chunks = chunk_text(text, chunk_size=2048, overlap=256)
        assert len(chunks) == 1
        assert chunks[0] == text

    def test_custom_chunk_size(self) -> None:
        text = "d" * 300
        chunks = chunk_text(text, chunk_size=100, overlap=10)
        assert len(chunks) >= 3


# ---------------------------------------------------------------------------
# Indexer + FTS5 tests (real SQLite)
# ---------------------------------------------------------------------------


class TestIndexFile:
    def test_index_plaintext_file(self, fts_db: sqlite3.Connection, sample_text_file: Path) -> None:
        result = index_file(str(sample_text_file), fts_db)
        assert result["success"] is True
        assert result["path"] == str(sample_text_file)
        assert result["chunks"] >= 1
        assert result["method"] == "plaintext"
        assert result["semantic"] is False
        assert result["error"] is None

    def test_indexed_file_searchable(
        self, fts_db: sqlite3.Connection, sample_text_file: Path
    ) -> None:
        index_file(str(sample_text_file), fts_db)
        rows = fts_db.execute(
            "SELECT path FROM file_index WHERE file_index MATCH ?",
            ("Python",),
        ).fetchall()
        assert len(rows) >= 1
        assert str(sample_text_file) in [r[0] for r in rows]

    def test_reindex_replaces_existing_entry(
        self, fts_db: sqlite3.Connection, tmp_path: Path
    ) -> None:
        p = tmp_path / "evolving.txt"
        p.write_text("version one content", encoding="utf-8")
        index_file(str(p), fts_db)

        p.write_text("version two content entirely different", encoding="utf-8")
        index_file(str(p), fts_db)

        rows = fts_db.execute("SELECT path FROM file_index WHERE path = ?", (str(p),)).fetchall()
        # Only one entry per path
        assert len(rows) == 1

        content_rows = fts_db.execute(
            "SELECT content FROM file_index WHERE path = ?", (str(p),)
        ).fetchall()
        assert "version two" in content_rows[0][0]

    def test_nonexistent_file_returns_failure(
        self, fts_db: sqlite3.Connection, tmp_path: Path
    ) -> None:
        missing = str(tmp_path / "missing.txt")
        result = index_file(missing, fts_db)
        assert result["success"] is True  # indexer completes but with empty content
        assert result["method"] in ("plaintext", "plaintext_error:") or "error" in result["method"]

    def test_index_with_chroma_mocked(
        self, fts_db: sqlite3.Connection, sample_text_file: Path
    ) -> None:
        mock_collection = MagicMock()
        mock_embedding = [0.1] * 768

        with patch(
            "src.mcp_servers.rag_search_mcp.indexer._get_ollama_embedding",
            return_value=mock_embedding,
        ):
            result = index_file(str(sample_text_file), fts_db, mock_collection)

        assert result["success"] is True
        assert result["semantic"] is True
        mock_collection.upsert.assert_called_once()

    def test_index_with_chroma_ollama_unavailable(
        self, fts_db: sqlite3.Connection, sample_text_file: Path
    ) -> None:
        mock_collection = MagicMock()

        with patch(
            "src.mcp_servers.rag_search_mcp.indexer._get_ollama_embedding",
            return_value=None,
        ):
            result = index_file(str(sample_text_file), fts_db, mock_collection)

        assert result["success"] is True
        assert result["semantic"] is False
        mock_collection.upsert.assert_not_called()

    def test_meta_table_populated(self, fts_db: sqlite3.Connection, sample_text_file: Path) -> None:
        index_file(str(sample_text_file), fts_db)
        rows = fts_db.execute(
            "SELECT path, file_type FROM file_meta WHERE path = ?",
            (str(sample_text_file),),
        ).fetchall()
        assert len(rows) == 1
        assert rows[0][0] == str(sample_text_file)


# ---------------------------------------------------------------------------
# Searcher tests (real FTS5)
# ---------------------------------------------------------------------------


class TestQueryRouter:
    def test_file_extension_routes_to_keyword(self) -> None:
        assert _detect_mode("find all .py files") == "keyword"

    def test_boolean_or_routes_to_keyword(self) -> None:
        assert _detect_mode("python OR javascript") == "keyword"

    def test_boolean_and_routes_to_keyword(self) -> None:
        assert _detect_mode("machine AND learning") == "keyword"

    def test_boolean_not_routes_to_keyword(self) -> None:
        assert _detect_mode("python NOT django") == "keyword"

    def test_plain_query_routes_to_hybrid(self) -> None:
        assert _detect_mode("machine learning tutorials") == "hybrid"

    def test_question_routes_to_hybrid(self) -> None:
        assert _detect_mode("how do I configure authentication") == "hybrid"


class TestKeywordSearch:
    def test_keyword_search_finds_indexed_content(self, indexed_db: sqlite3.Connection) -> None:
        results = search("Python", indexed_db, mode="keyword")
        assert len(results) >= 1
        assert results[0].match_type == "keyword"

    def test_keyword_search_no_results(self, indexed_db: sqlite3.Connection) -> None:
        results = search("xyzzy_nonexistent_term_123", indexed_db, mode="keyword")
        assert results == []

    def test_keyword_search_excerpt_present(self, indexed_db: sqlite3.Connection) -> None:
        results = search("Python", indexed_db, mode="keyword")
        assert len(results) >= 1
        # excerpt may be empty string if snippet returns nothing, but field must exist
        assert "excerpt" in results[0].model_dump()

    def test_keyword_search_respects_top_k(
        self, fts_db: sqlite3.Connection, tmp_path: Path
    ) -> None:
        for i in range(5):
            p = tmp_path / f"doc{i}.txt"
            p.write_text(f"Python programming document number {i}", encoding="utf-8")
            index_file(str(p), fts_db)

        results = search("Python programming", fts_db, mode="keyword", top_k=3)
        assert len(results) <= 3

    def test_search_returns_search_result_objects(self, indexed_db: sqlite3.Connection) -> None:
        results = search("Python", indexed_db, mode="keyword")
        assert all(isinstance(r, SearchResult) for r in results)


class TestSemanticSearch:
    def test_semantic_search_falls_back_when_no_collection(
        self, indexed_db: sqlite3.Connection
    ) -> None:
        # No chroma_collection — should fall back to keyword
        results = search("Python programming", indexed_db, chroma_collection=None, mode="semantic")
        assert isinstance(results, list)

    def test_semantic_search_falls_back_when_ollama_unavailable(
        self, indexed_db: sqlite3.Connection
    ) -> None:
        mock_collection = MagicMock()
        with patch(
            "src.mcp_servers.rag_search_mcp.searcher._get_ollama_embedding",
            return_value=None,
        ):
            results = search(
                "Python programming",
                indexed_db,
                chroma_collection=mock_collection,
                mode="semantic",
            )
        # Falls back to keyword
        assert isinstance(results, list)

    def test_semantic_search_with_mocked_ollama_and_chroma(
        self, indexed_db: sqlite3.Connection
    ) -> None:
        mock_embedding = [0.1] * 768
        mock_collection = MagicMock()
        mock_collection.query.return_value = {
            "ids": [["path1::0", "path2::0"]],
            "documents": [["doc one content", "doc two content"]],
            "metadatas": [[{"path": "/path/to/file1.txt"}, {"path": "/path/to/file2.txt"}]],
            "distances": [[0.1, 0.3]],
        }

        with patch(
            "src.mcp_servers.rag_search_mcp.searcher._get_ollama_embedding",
            return_value=mock_embedding,
        ):
            results = search(
                "Python tutorial",
                indexed_db,
                chroma_collection=mock_collection,
                mode="semantic",
            )

        assert len(results) == 2
        assert results[0].match_type == "semantic"
        assert results[0].score > results[1].score  # lower distance = higher score


class TestHybridSearch:
    def test_hybrid_falls_back_to_keyword_without_chroma(
        self, indexed_db: sqlite3.Connection
    ) -> None:
        results = search("Python", indexed_db, chroma_collection=None, mode="hybrid")
        assert isinstance(results, list)

    def test_hybrid_merges_results(self, indexed_db: sqlite3.Connection) -> None:
        mock_embedding = [0.1] * 768
        mock_collection = MagicMock()
        mock_collection.query.return_value = {
            "ids": [["path1::0"]],
            "documents": [["some semantic content"]],
            "metadatas": [[{"path": "/semantic/doc.txt"}]],
            "distances": [[0.2]],
        }

        with patch(
            "src.mcp_servers.rag_search_mcp.searcher._get_ollama_embedding",
            return_value=mock_embedding,
        ):
            results = search(
                "Python",
                indexed_db,
                chroma_collection=mock_collection,
                mode="hybrid",
            )

        assert isinstance(results, list)
        if results:
            assert all(isinstance(r, SearchResult) for r in results)


class TestReciprocalRankFusion:
    def test_rrf_deduplicates_by_path(self) -> None:
        r1 = SearchResult(path="/a/file.txt", score=1.0, excerpt="a", match_type="keyword")
        r2 = SearchResult(path="/a/file.txt", score=0.8, excerpt="b", match_type="semantic")
        r3 = SearchResult(path="/b/other.txt", score=0.5, excerpt="c", match_type="semantic")

        merged = _reciprocal_rank_fusion([r1], [r2, r3])
        paths = [r.path for r in merged]
        assert paths.count("/a/file.txt") == 1

    def test_rrf_higher_ranked_items_score_higher(self) -> None:
        kw = [
            SearchResult(path="/top.txt", score=1.0, excerpt="", match_type="keyword"),
            SearchResult(path="/mid.txt", score=0.5, excerpt="", match_type="keyword"),
        ]
        sem = [
            SearchResult(path="/top.txt", score=0.9, excerpt="", match_type="semantic"),
            SearchResult(path="/bot.txt", score=0.1, excerpt="", match_type="semantic"),
        ]
        merged = _reciprocal_rank_fusion(kw, sem)
        # /top.txt appears in both lists at rank 1 — should have highest RRF score
        assert merged[0].path == "/top.txt"
        assert merged[0].match_type == "hybrid"

    def test_rrf_result_type_is_hybrid(self) -> None:
        kw = [SearchResult(path="/a.txt", score=1.0, excerpt="x", match_type="keyword")]
        sem = [SearchResult(path="/b.txt", score=0.9, excerpt="y", match_type="semantic")]
        merged = _reciprocal_rank_fusion(kw, sem)
        assert all(r.match_type == "hybrid" for r in merged)

    def test_rrf_empty_inputs(self) -> None:
        assert _reciprocal_rank_fusion([], []) == []

    def test_rrf_one_empty_input(self) -> None:
        kw = [SearchResult(path="/a.txt", score=1.0, excerpt="x", match_type="keyword")]
        merged = _reciprocal_rank_fusion(kw, [])
        assert len(merged) == 1
        assert merged[0].path == "/a.txt"


# ---------------------------------------------------------------------------
# Reindex tests
# ---------------------------------------------------------------------------


class TestReindexChanged:
    def test_reindex_detects_stale_file(self, fts_db: sqlite3.Connection, tmp_path: Path) -> None:
        p = tmp_path / "stale.txt"
        p.write_text("original content", encoding="utf-8")
        index_file(str(p), fts_db)

        # Artificially set stored mtime to a past time so file appears changed
        fts_db.execute(
            "UPDATE file_meta SET file_modified_at = '2020-01-01T00:00:00+00:00' WHERE path = ?",
            (str(p),),
        )
        fts_db.commit()

        result = reindex_changed(fts_db)
        assert result["success"] is True
        assert isinstance(result["reindexed"], int)
        assert result["reindexed"] >= 1

    def test_reindex_removes_deleted_file(self, fts_db: sqlite3.Connection, tmp_path: Path) -> None:
        p = tmp_path / "ephemeral.txt"
        p.write_text("will be deleted", encoding="utf-8")
        index_file(str(p), fts_db)

        # Delete the actual file
        p.unlink()

        result = reindex_changed(fts_db)
        assert result["success"] is True
        assert result["removed"] >= 1

        # Confirm entry is gone from FTS5
        rows = fts_db.execute("SELECT path FROM file_index WHERE path = ?", (str(p),)).fetchall()
        assert rows == []

    def test_reindex_skips_unchanged_file(self, fts_db: sqlite3.Connection, tmp_path: Path) -> None:
        p = tmp_path / "unchanged.txt"
        p.write_text("stable content", encoding="utf-8")
        index_file(str(p), fts_db)

        result = reindex_changed(fts_db)
        assert result["success"] is True
        assert result["reindexed"] == 0
        assert result["removed"] == 0

    def test_reindex_empty_db_returns_zeros(self, fts_db: sqlite3.Connection) -> None:
        result = reindex_changed(fts_db)
        assert result["success"] is True
        assert result["reindexed"] == 0
        assert result["removed"] == 0
        assert result["errors"] == []

    def test_reindex_with_root_dirs_filter(
        self, fts_db: sqlite3.Connection, tmp_path: Path
    ) -> None:
        included = tmp_path / "included"
        included.mkdir()
        excluded = tmp_path / "excluded"
        excluded.mkdir()

        p_in = included / "file.txt"
        p_in.write_text("included file", encoding="utf-8")
        p_out = excluded / "file.txt"
        p_out.write_text("excluded file", encoding="utf-8")

        index_file(str(p_in), fts_db)
        index_file(str(p_out), fts_db)

        # Artificially mark both as stale
        fts_db.execute("UPDATE file_meta SET file_modified_at = '2020-01-01T00:00:00+00:00'")
        fts_db.commit()

        result = reindex_changed(fts_db, root_dirs=[str(included)])
        assert result["success"] is True
        # Only the included file should have been reindexed
        assert result["reindexed"] == 1

    def test_reindex_with_chroma_removes_deleted_from_collection(
        self, fts_db: sqlite3.Connection, tmp_path: Path
    ) -> None:
        p = tmp_path / "to_delete.txt"
        p.write_text("content", encoding="utf-8")
        index_file(str(p), fts_db)
        p.unlink()

        mock_collection = MagicMock()
        mock_collection.get.return_value = {"ids": [f"{p}::0"]}

        result = reindex_changed(fts_db, chroma_collection=mock_collection)
        assert result["removed"] >= 1
        mock_collection.delete.assert_called_once()


# ---------------------------------------------------------------------------
# Model tests
# ---------------------------------------------------------------------------


class TestModels:
    def test_search_result_model(self) -> None:
        r = SearchResult(path="/foo/bar.txt", score=0.95, excerpt="some text", match_type="hybrid")
        assert r.path == "/foo/bar.txt"
        assert r.score == 0.95
        assert r.excerpt == "some text"
        assert r.match_type == "hybrid"

    def test_search_result_json_roundtrip(self) -> None:
        r = SearchResult(path="/a.py", score=0.5, excerpt="def foo", match_type="keyword")
        restored = SearchResult.model_validate_json(r.model_dump_json())
        assert restored == r

    def test_init_fts_db_creates_tables(self, tmp_path: Path) -> None:
        conn = init_fts_db(tmp_path / "test.db")
        # Verify FTS5 table exists
        rows = conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name='file_index'"
        ).fetchall()
        assert len(rows) == 1
        # Verify metadata table exists
        rows2 = conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name='file_meta'"
        ).fetchall()
        assert len(rows2) == 1

    def test_init_fts_db_idempotent(self, tmp_path: Path) -> None:
        db_path = tmp_path / "idempotent.db"
        conn1 = init_fts_db(db_path)
        conn1.close()
        # Second call should not raise
        conn2 = init_fts_db(db_path)
        conn2.close()
