"""Tests for filesystem-mcp: scanner, classifier, dedup, and mover."""

from __future__ import annotations

import time
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from src.mcp_servers.filesystem_mcp.classifier import classify_file
from src.mcp_servers.filesystem_mcp.dedup import find_duplicates
from src.mcp_servers.filesystem_mcp.models import (
    ClassificationResult,
    DuplicateGroup,
    FileEntry,
)
from src.mcp_servers.filesystem_mcp.mover import move_file
from src.mcp_servers.filesystem_mcp.scanner import scan_directory

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _make_file(path: Path, content: bytes = b"hello") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)
    return path


# ===========================================================================
# Scanner tests
# ===========================================================================


class TestScanDirectory:
    def test_basic_scan_returns_files(self, tmp_path: Path) -> None:
        _make_file(tmp_path / "a.txt", b"aaa")
        _make_file(tmp_path / "b.pdf", b"bbb")
        result = scan_directory(str(tmp_path))
        assert result["error"] is None
        files = result["files"]
        assert isinstance(files, list)
        assert len(files) == 2
        names = {f["name"] for f in files}
        assert names == {"a.txt", "b.pdf"}

    def test_file_entry_fields(self, tmp_path: Path) -> None:
        _make_file(tmp_path / "test.pdf", b"content")
        result = scan_directory(str(tmp_path))
        entry = result["files"][0]
        # Validate against FileEntry model
        fe = FileEntry.model_validate(entry)
        assert fe.extension == ".pdf"
        assert fe.size_bytes == 7
        assert fe.mime_type == "application/pdf"
        assert fe.is_hidden is False

    def test_hidden_file_detection(self, tmp_path: Path) -> None:
        _make_file(tmp_path / ".hidden_file")
        result = scan_directory(str(tmp_path))
        assert len(result["files"]) == 1
        assert result["files"][0]["is_hidden"] is True

    def test_non_recursive_does_not_descend(self, tmp_path: Path) -> None:
        _make_file(tmp_path / "top.txt")
        sub = tmp_path / "subdir"
        _make_file(sub / "nested.txt")
        result = scan_directory(str(tmp_path), recursive=False)
        names = {f["name"] for f in result["files"]}
        assert "top.txt" in names
        assert "nested.txt" not in names

    def test_recursive_descends(self, tmp_path: Path) -> None:
        _make_file(tmp_path / "top.txt")
        _make_file(tmp_path / "sub" / "nested.txt")
        result = scan_directory(str(tmp_path), recursive=True, max_depth=5)
        names = {f["name"] for f in result["files"]}
        assert "top.txt" in names
        assert "nested.txt" in names

    def test_max_depth_respected(self, tmp_path: Path) -> None:
        _make_file(tmp_path / "level1" / "level2" / "level3" / "deep.txt")
        # depth=1 means only immediate children of tmp_path
        result = scan_directory(str(tmp_path), recursive=True, max_depth=1)
        names = {f["name"] for f in result["files"]}
        assert "deep.txt" not in names

    def test_pagination(self, tmp_path: Path) -> None:
        for i in range(10):
            _make_file(tmp_path / f"file{i}.txt")
        page1 = scan_directory(str(tmp_path), page_size=4, page=1)
        page2 = scan_directory(str(tmp_path), page_size=4, page=2)
        page3 = scan_directory(str(tmp_path), page_size=4, page=3)
        assert len(page1["files"]) == 4
        assert len(page2["files"]) == 4
        assert len(page3["files"]) == 2
        assert page1["total"] == 10
        assert page1["pages"] == 3

    def test_skip_system_directories(self, tmp_path: Path) -> None:
        system_dir = tmp_path / ".Trash"
        system_dir.mkdir()
        _make_file(system_dir / "trash_file.txt")
        _make_file(tmp_path / "real_file.txt")
        result = scan_directory(str(tmp_path), recursive=True)
        names = {f["name"] for f in result["files"]}
        assert "trash_file.txt" not in names
        assert "real_file.txt" in names

    def test_symlink_loop_detection(self, tmp_path: Path) -> None:
        """Scanner should not recurse infinitely into symlink loops."""
        real_dir = tmp_path / "real"
        real_dir.mkdir()
        _make_file(real_dir / "file.txt")
        loop = real_dir / "loop"
        loop.symlink_to(real_dir)
        # Should not raise or hang
        result = scan_directory(str(tmp_path), recursive=True)
        files = result["files"]
        assert any(f["name"] == "file.txt" for f in files)

    def test_invalid_path_returns_error(self) -> None:
        result = scan_directory("/nonexistent/path/that/does/not/exist")
        assert result["error"] is not None

    def test_sorted_newest_first(self, tmp_path: Path) -> None:
        older = tmp_path / "older.txt"
        _make_file(older, b"x")
        time.sleep(0.05)
        newer = tmp_path / "newer.txt"
        _make_file(newer, b"y")
        result = scan_directory(str(tmp_path))
        assert result["files"][0]["name"] == "newer.txt"


# ===========================================================================
# Classifier tests
# ===========================================================================


class TestClassifyFile:
    def _mock_stat(self, path: str) -> MagicMock:
        stat = MagicMock()
        stat.st_birthtime = 1_700_000_000.0
        stat.st_ctime = 1_700_000_000.0
        return stat

    @patch("src.mcp_servers.filesystem_mcp.classifier._get_source_domain", return_value=None)
    @patch("os.stat")
    def test_tax_pdf_rule(self, mock_stat: MagicMock, mock_xattr: MagicMock) -> None:
        mock_stat.return_value = self._mock_stat("/test/tax_2023.pdf")
        result = classify_file("/test/tax_2023.pdf")
        assert isinstance(result, ClassificationResult)
        assert result.rule_matched == "Tax documents"
        assert result.method == "rule"
        assert result.confidence == pytest.approx(0.9)
        assert "Finance/Tax" in result.suggested_destination

    @patch("src.mcp_servers.filesystem_mcp.classifier._get_source_domain", return_value=None)
    @patch("os.stat")
    def test_screenshot_rule(self, mock_stat: MagicMock, mock_xattr: MagicMock) -> None:
        mock_stat.return_value = self._mock_stat("/test/Screenshot 2024-01-01.png")
        result = classify_file("/test/Screenshot 2024-01-01.png")
        assert result.rule_matched == "Screenshots"
        assert "Pictures/Screenshots" in result.suggested_destination

    @patch("src.mcp_servers.filesystem_mcp.classifier._get_source_domain", return_value=None)
    @patch("os.stat")
    def test_dmg_installer_rule(self, mock_stat: MagicMock, mock_xattr: MagicMock) -> None:
        mock_stat.return_value = self._mock_stat("/test/MyApp.dmg")
        result = classify_file("/test/MyApp.dmg")
        assert result.rule_matched == "Installer packages"
        assert result.file_type == "archive"

    @patch(
        "src.mcp_servers.filesystem_mcp.classifier._get_source_domain",
        return_value="github.com",
    )
    @patch("os.stat")
    def test_code_archive_from_github(self, mock_stat: MagicMock, mock_xattr: MagicMock) -> None:
        mock_stat.return_value = self._mock_stat("/test/repo-main.zip")
        result = classify_file("/test/repo-main.zip")
        assert result.rule_matched == "Code archives"
        assert "Developer/Downloads" in result.suggested_destination

    @patch("src.mcp_servers.filesystem_mcp.classifier._get_source_domain", return_value=None)
    @patch("os.stat")
    def test_image_mime_prefix_rule(self, mock_stat: MagicMock, mock_xattr: MagicMock) -> None:
        mock_stat.return_value = self._mock_stat("/test/photo.webp")
        result = classify_file("/test/photo.webp")
        assert result.rule_matched == "Images (general)"
        assert "Pictures/Unsorted" in result.suggested_destination

    @patch("src.mcp_servers.filesystem_mcp.classifier._get_source_domain", return_value=None)
    @patch("os.stat")
    def test_catch_all_llm(self, mock_stat: MagicMock, mock_xattr: MagicMock) -> None:
        mock_stat.return_value = self._mock_stat("/test/mystery.xyz123")
        result = classify_file("/test/mystery.xyz123")
        assert result.method == "llm"
        assert result.confidence == pytest.approx(0.5)

    @patch("src.mcp_servers.filesystem_mcp.classifier._get_source_domain", return_value=None)
    @patch("os.stat")
    def test_priority_order_tax_before_document(
        self, mock_stat: MagicMock, mock_xattr: MagicMock
    ) -> None:
        """Tax rule (priority 20) should beat Documents rule (priority 60) for PDFs."""
        mock_stat.return_value = self._mock_stat("/test/1099_form.pdf")
        result = classify_file("/test/1099_form.pdf")
        assert result.rule_matched == "Tax documents"

    @patch("src.mcp_servers.filesystem_mcp.classifier._get_source_domain", return_value=None)
    @patch("os.stat")
    def test_template_year_resolved(self, mock_stat: MagicMock, mock_xattr: MagicMock) -> None:
        mock_stat.return_value = self._mock_stat("/test/1099_form.pdf")
        result = classify_file("/test/1099_form.pdf")
        # Should contain 4-digit year
        assert any(c.isdigit() for c in result.suggested_destination)
        assert "2023" in result.suggested_destination

    @patch("src.mcp_servers.filesystem_mcp.classifier._get_source_domain", return_value=None)
    @patch("os.stat")
    def test_bank_statement_requires_source_domain(
        self, mock_stat: MagicMock, mock_xattr: MagicMock
    ) -> None:
        """A plain PDF without a matching source domain should not hit the Bank rule."""
        mock_stat.return_value = self._mock_stat("/test/statement.pdf")
        result = classify_file("/test/statement.pdf")
        assert result.rule_matched != "Bank statements"

    @patch(
        "src.mcp_servers.filesystem_mcp.classifier._get_source_domain",
        return_value="chase.com",
    )
    @patch("os.stat")
    def test_bank_statement_with_source_domain(
        self, mock_stat: MagicMock, mock_xattr: MagicMock
    ) -> None:
        mock_stat.return_value = self._mock_stat("/test/statement.pdf")
        result = classify_file("/test/statement.pdf")
        assert result.rule_matched == "Bank statements"
        assert "Finance/Bank Statements" in result.suggested_destination


# ===========================================================================
# Dedup tests
# ===========================================================================


class TestFindDuplicates:
    def test_identical_files_detected(self, tmp_path: Path) -> None:
        content = b"identical content " * 100  # > 1024 bytes
        _make_file(tmp_path / "a.txt", content)
        _make_file(tmp_path / "b.txt", content)
        groups = find_duplicates(str(tmp_path))
        assert len(groups) == 1
        g = groups[0]
        assert isinstance(g, DuplicateGroup)
        assert g.count == 2
        names = {Path(f.path).name for f in g.files}
        assert names == {"a.txt", "b.txt"}

    def test_different_files_not_grouped(self, tmp_path: Path) -> None:
        _make_file(tmp_path / "a.txt", b"x" * 2000)
        _make_file(tmp_path / "b.txt", b"y" * 2000)
        groups = find_duplicates(str(tmp_path))
        assert len(groups) == 0

    def test_min_size_skips_small_files(self, tmp_path: Path) -> None:
        content = b"tiny"
        _make_file(tmp_path / "a.txt", content)
        _make_file(tmp_path / "b.txt", content)
        groups = find_duplicates(str(tmp_path), min_size_bytes=1024)
        assert len(groups) == 0

    def test_three_duplicates_in_one_group(self, tmp_path: Path) -> None:
        content = b"same content " * 200
        for name in ("x.bin", "y.bin", "z.bin"):
            _make_file(tmp_path / name, content)
        groups = find_duplicates(str(tmp_path))
        assert len(groups) == 1
        assert groups[0].count == 3

    def test_recursive_finds_nested_duplicates(self, tmp_path: Path) -> None:
        content = b"nested duplicate " * 100
        _make_file(tmp_path / "top.txt", content)
        _make_file(tmp_path / "sub" / "nested.txt", content)
        groups = find_duplicates(str(tmp_path), recursive=True)
        assert len(groups) == 1

    def test_non_recursive_misses_nested_duplicates(self, tmp_path: Path) -> None:
        content = b"nested duplicate " * 100
        _make_file(tmp_path / "top.txt", content)
        _make_file(tmp_path / "sub" / "nested.txt", content)
        groups = find_duplicates(str(tmp_path), recursive=False)
        assert len(groups) == 0

    def test_sorted_by_wasted_space_descending(self, tmp_path: Path) -> None:
        small = b"s" * 2000
        large = b"l" * 20000
        _make_file(tmp_path / "s1.bin", small)
        _make_file(tmp_path / "s2.bin", small)
        _make_file(tmp_path / "l1.bin", large)
        _make_file(tmp_path / "l2.bin", large)
        groups = find_duplicates(str(tmp_path))
        assert len(groups) == 2
        # largest wasted space first
        assert groups[0].size_bytes >= groups[1].size_bytes

    def test_original_is_oldest(self, tmp_path: Path) -> None:
        content = b"original check " * 100
        older = tmp_path / "older.bin"
        _make_file(older, content)
        time.sleep(0.05)
        _make_file(tmp_path / "newer.bin", content)
        groups = find_duplicates(str(tmp_path))
        assert len(groups) == 1
        originals = [f for f in groups[0].files if f.is_original]
        assert len(originals) == 1
        assert Path(originals[0].path).name == "older.bin"

    def test_group_sha256_field_present(self, tmp_path: Path) -> None:
        content = b"sha256 test " * 100
        _make_file(tmp_path / "a.bin", content)
        _make_file(tmp_path / "b.bin", content)
        groups = find_duplicates(str(tmp_path))
        assert len(groups[0].sha256) == 64  # hex SHA-256


# ===========================================================================
# Mover tests
# ===========================================================================


class TestMoveFile:
    @patch("src.mcp_servers.filesystem_mcp.mover._is_file_in_use", return_value=False)
    def test_dry_run_does_not_move(self, mock_lsof: MagicMock, tmp_path: Path) -> None:
        src = _make_file(tmp_path / "source.txt")
        dest = str(tmp_path / "dest" / "moved.txt")
        result = move_file(str(src), dest, dry_run=True)
        assert result["success"] is True
        assert result["dry_run"] is True
        assert src.exists()  # file still in place
        assert not Path(dest).exists()

    @patch("src.mcp_servers.filesystem_mcp.mover._is_file_in_use", return_value=False)
    def test_actual_move(self, mock_lsof: MagicMock, tmp_path: Path) -> None:
        src = _make_file(tmp_path / "source.txt", b"move me")
        dest = str(tmp_path / "dest" / "moved.txt")
        result = move_file(str(src), dest, dry_run=False)
        assert result["success"] is True
        assert result["dry_run"] is False
        assert not src.exists()
        assert Path(dest).read_bytes() == b"move me"

    @patch("src.mcp_servers.filesystem_mcp.mover._is_file_in_use", return_value=False)
    def test_move_into_directory(self, mock_lsof: MagicMock, tmp_path: Path) -> None:
        src = _make_file(tmp_path / "source.txt", b"data")
        dest_dir = tmp_path / "destdir"
        dest_dir.mkdir()
        result = move_file(str(src), str(dest_dir), dry_run=False)
        assert result["success"] is True
        assert Path(result["destination"]).name == "source.txt"  # type: ignore[arg-type]

    @patch("src.mcp_servers.filesystem_mcp.mover._is_file_in_use", return_value=False)
    def test_collision_gets_counter_suffix(self, mock_lsof: MagicMock, tmp_path: Path) -> None:
        src = _make_file(tmp_path / "file.txt", b"new")
        existing = tmp_path / "dest" / "file.txt"
        _make_file(existing, b"existing")
        result = move_file(str(src), str(existing), dry_run=False)
        assert result["success"] is True
        assert result["destination"] == str(tmp_path / "dest" / "file (1).txt")

    @patch("src.mcp_servers.filesystem_mcp.mover._is_file_in_use", return_value=True)
    def test_in_use_file_refused(self, mock_lsof: MagicMock, tmp_path: Path) -> None:
        src = _make_file(tmp_path / "locked.txt")
        result = move_file(str(src), str(tmp_path / "dest.txt"), dry_run=False)
        assert result["success"] is False
        assert "in use" in (result["error"] or "")

    def test_missing_source_returns_error(self, tmp_path: Path) -> None:
        result = move_file(
            str(tmp_path / "nonexistent.txt"),
            str(tmp_path / "dest.txt"),
        )
        assert result["success"] is False
        assert result["error"] is not None

    @patch("src.mcp_servers.filesystem_mcp.mover._is_file_in_use", return_value=False)
    def test_audit_store_called_on_move(self, mock_lsof: MagicMock, tmp_path: Path) -> None:
        from src.mcp_servers.audit_mcp.store import AuditStore

        src = _make_file(tmp_path / "source.txt", b"audit me")
        dest = str(tmp_path / "dest" / "moved.txt")
        audit_path = tmp_path / "audit.jsonl"
        audit_store = AuditStore(log_path=audit_path)

        result = move_file(str(src), dest, dry_run=False, audit_store=audit_store)
        assert result["success"] is True

        entries = audit_store.read_all()
        assert len(entries) == 1
        assert entries[0].action == "move"
        assert entries[0].source == str(src)

    @patch("src.mcp_servers.filesystem_mcp.mover._is_file_in_use", return_value=False)
    def test_audit_store_not_called_on_dry_run(self, mock_lsof: MagicMock, tmp_path: Path) -> None:
        from src.mcp_servers.audit_mcp.store import AuditStore

        src = _make_file(tmp_path / "source.txt", b"dry run")
        dest = str(tmp_path / "dest" / "moved.txt")
        audit_path = tmp_path / "audit.jsonl"
        audit_store = AuditStore(log_path=audit_path)

        move_file(str(src), dest, dry_run=True, audit_store=audit_store)
        assert not audit_path.exists()

    @patch("src.mcp_servers.filesystem_mcp.mover._is_file_in_use", return_value=False)
    def test_multiple_collisions(self, mock_lsof: MagicMock, tmp_path: Path) -> None:
        content = b"collision"
        dest_dir = tmp_path / "dest"
        dest_dir.mkdir()
        # Pre-create file.txt and file (1).txt
        _make_file(dest_dir / "file.txt", content)
        _make_file(dest_dir / "file (1).txt", content)
        src = _make_file(tmp_path / "file.txt", b"new version")
        result = move_file(str(src), str(dest_dir / "file.txt"), dry_run=False)
        assert result["success"] is True
        assert result["destination"] == str(dest_dir / "file (2).txt")

    def test_source_is_directory_refused(self, tmp_path: Path) -> None:
        dir_path = tmp_path / "adir"
        dir_path.mkdir()
        result = move_file(str(dir_path), str(tmp_path / "dest"), dry_run=False)
        assert result["success"] is False
