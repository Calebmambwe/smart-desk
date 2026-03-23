"""Tests for audit-mcp models and store."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest
from pydantic import ValidationError

if TYPE_CHECKING:
    from pathlib import Path

from src.mcp_servers.audit_mcp import server as audit_server
from src.mcp_servers.audit_mcp.models import AuditEntry
from src.mcp_servers.audit_mcp.store import AuditStore

# --- Model tests ---


class TestAuditEntry:
    def test_create_with_defaults(self) -> None:
        entry = AuditEntry(action="move", source="/a", destination="/b")
        assert entry.action == "move"
        assert entry.source == "/a"
        assert entry.destination == "/b"
        assert entry.id  # auto-generated UUID
        assert entry.timestamp  # auto-generated ISO 8601
        assert entry.reversible is True
        assert entry.reversed is False
        assert entry.reversed_by is None

    def test_action_enum_validation(self) -> None:
        for action in ("move", "delete", "suspend", "resume", "sync", "clear_cache", "index"):
            entry = AuditEntry(action=action)  # type: ignore[arg-type]
            assert entry.action == action

    def test_invalid_action_rejected(self) -> None:
        with pytest.raises(ValidationError):
            AuditEntry(action="invalid_action")  # type: ignore[arg-type]

    def test_json_roundtrip(self) -> None:
        entry = AuditEntry(
            action="move",
            source="/src/file.txt",
            destination="/dst/file.txt",
            metadata={"size_bytes": 1024},
        )
        json_str = entry.model_dump_json()
        restored = AuditEntry.model_validate_json(json_str)
        assert restored.id == entry.id
        assert restored.action == entry.action
        assert restored.source == entry.source
        assert restored.destination == entry.destination
        assert restored.metadata == entry.metadata

    def test_unique_ids(self) -> None:
        entries = [AuditEntry(action="move") for _ in range(10)]
        ids = {e.id for e in entries}
        assert len(ids) == 10

    def test_metadata_default_empty(self) -> None:
        entry = AuditEntry(action="index")
        assert entry.metadata == {}


# --- Store tests ---


class TestAuditStore:
    @pytest.fixture()
    def store(self, tmp_path: Path) -> AuditStore:
        return AuditStore(log_path=tmp_path / "audit_log.jsonl")

    def test_append_and_read(self, store: AuditStore) -> None:
        entry = AuditEntry(action="move", source="/a", destination="/b")
        result = store.append_entry(entry)
        assert result.id == entry.id

        recent = store.read_recent()
        assert len(recent) == 1
        assert recent[0].id == entry.id

    def test_read_recent_ordering(self, store: AuditStore) -> None:
        for i in range(5):
            store.append_entry(AuditEntry(action="move", source=f"/file{i}"))

        recent = store.read_recent(n=3)
        assert len(recent) == 3
        assert recent[0].source == "/file2"
        assert recent[2].source == "/file4"

    def test_read_recent_with_filter(self, store: AuditStore) -> None:
        store.append_entry(AuditEntry(action="move", source="/a"))
        store.append_entry(AuditEntry(action="suspend", source="1234"))
        store.append_entry(AuditEntry(action="move", source="/b"))

        moves = store.read_recent(action_filter="move")
        assert len(moves) == 2
        assert all(e.action == "move" for e in moves)

    def test_read_empty_log(self, store: AuditStore) -> None:
        assert store.read_recent() == []

    def test_find_undoable(self, store: AuditStore) -> None:
        e1 = AuditEntry(action="move", source="/a", destination="/b")
        e2 = AuditEntry(action="sync", reversible=False)
        e3 = AuditEntry(action="move", source="/c", destination="/d")
        store.append_entry(e1)
        store.append_entry(e2)
        store.append_entry(e3)

        undoable = store.find_undoable()
        assert undoable is not None
        assert undoable.id == e3.id

    def test_find_undoable_skips_reversed(self, store: AuditStore) -> None:
        e1 = AuditEntry(action="move", source="/a", destination="/b")
        e2 = AuditEntry(action="move", source="/c", destination="/d")
        store.append_entry(e1)
        store.append_entry(e2)

        # Mark e2 as reversed
        store.mark_reversed(e2.id, "undo-id")

        undoable = store.find_undoable()
        assert undoable is not None
        assert undoable.id == e1.id

    def test_find_undoable_none_available(self, store: AuditStore) -> None:
        store.append_entry(AuditEntry(action="sync", reversible=False))
        assert store.find_undoable() is None

    def test_find_undoable_empty_log(self, store: AuditStore) -> None:
        assert store.find_undoable() is None

    def test_mark_reversed(self, store: AuditStore) -> None:
        entry = AuditEntry(action="move", source="/a", destination="/b")
        store.append_entry(entry)

        assert store.mark_reversed(entry.id, "undo-123") is True

        entries = store.read_all()
        assert len(entries) == 1
        assert entries[0].reversed is True
        assert entries[0].reversed_by == "undo-123"

    def test_mark_reversed_not_found(self, store: AuditStore) -> None:
        store.append_entry(AuditEntry(action="move"))
        assert store.mark_reversed("nonexistent-id", "undo-123") is False

    def test_read_all(self, store: AuditStore) -> None:
        for i in range(10):
            store.append_entry(AuditEntry(action="index", source=f"/file{i}"))
        assert len(store.read_all()) == 10


# --- Integration tests (server tool functions) ---


class TestAuditServerIntegration:
    """Integration tests calling the MCP tool functions directly."""

    @pytest.fixture(autouse=True)
    def _patch_store(self, audit_store: AuditStore) -> None:
        """Redirect the server's global store to a temp-backed store."""
        self._original_store = audit_server.store
        audit_server.store = audit_store

    def teardown_method(self) -> None:
        audit_server.store = self._original_store

    def test_log_action_returns_success(self) -> None:
        result = audit_server.log_action(action="move", source="/a", destination="/b")
        assert result["success"] is True
        assert result["error"] is None
        assert "entry" in result

    def test_log_action_with_metadata(self) -> None:
        result = audit_server.log_action(
            action="move",
            source="/a",
            destination="/b",
            metadata={"size_bytes": 2048},
        )
        assert result["success"] is True
        entry = result["entry"]
        assert isinstance(entry, dict)
        assert entry["metadata"]["size_bytes"] == 2048

    def test_recent_actions_returns_logged_entries(self) -> None:
        audit_server.log_action(action="move", source="/a", destination="/b")
        audit_server.log_action(action="suspend", source="1234")
        audit_server.log_action(action="move", source="/c", destination="/d")

        result = audit_server.recent_actions(n=10)
        assert result["success"] is True
        assert result["count"] == 3

    def test_recent_actions_with_filter(self) -> None:
        audit_server.log_action(action="move", source="/a", destination="/b")
        audit_server.log_action(action="suspend", source="1234")

        result = audit_server.recent_actions(action_filter="move")
        assert result["count"] == 1

    def test_undo_last_reverses_entry(self) -> None:
        audit_server.log_action(action="move", source="/a", destination="/b")

        result = audit_server.undo_last()
        assert result["success"] is True
        assert result["error"] is None

        undone = result["undone"]
        assert isinstance(undone, dict)
        assert undone["reversed"] is False  # snapshot before mark_reversed

        undo_entry = result["undo_entry"]
        assert isinstance(undo_entry, dict)
        assert undo_entry["source"] == "/b"
        assert undo_entry["destination"] == "/a"
        assert undo_entry["metadata"]["undo_of"] == undone["id"]

    def test_undo_last_no_reversible(self) -> None:
        audit_server.log_action(action="sync", reversible=False)
        result = audit_server.undo_last()
        assert result["success"] is False
        assert "No reversible" in str(result["error"])

    def test_undo_last_empty_log(self) -> None:
        result = audit_server.undo_last()
        assert result["success"] is False

    def test_full_lifecycle(self) -> None:
        """Log multiple actions, query, undo, verify state."""
        # Log actions
        audit_server.log_action(action="move", source="/a", destination="/b")
        audit_server.log_action(action="move", source="/c", destination="/d")
        audit_server.log_action(action="sync", source="/docs", reversible=False)

        # Query all
        result = audit_server.recent_actions(n=100)
        assert result["count"] == 3

        # Undo last reversible (should undo the second move, not the sync)
        undo_result = audit_server.undo_last()
        assert undo_result["success"] is True
        assert undo_result["undone"]["source"] == "/c"

        # Undo again (should undo the first move)
        undo_result2 = audit_server.undo_last()
        assert undo_result2["success"] is True
        assert undo_result2["undone"]["source"] == "/a"

        # No more undoable actions
        undo_result3 = audit_server.undo_last()
        assert undo_result3["success"] is False
