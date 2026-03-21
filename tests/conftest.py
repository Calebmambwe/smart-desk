"""Shared test fixtures for Smart Desk."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from src.mcp_servers.audit_mcp.models import AuditEntry
from src.mcp_servers.audit_mcp.store import AuditStore

if TYPE_CHECKING:
    from pathlib import Path


@pytest.fixture()
def audit_log_path(tmp_path: Path) -> Path:
    """Temporary path for an audit log file."""
    return tmp_path / "audit_log.jsonl"


@pytest.fixture()
def audit_store(audit_log_path: Path) -> AuditStore:
    """AuditStore backed by a temporary file."""
    return AuditStore(log_path=audit_log_path)


@pytest.fixture()
def seeded_audit_store(audit_store: AuditStore) -> AuditStore:
    """AuditStore pre-populated with sample entries."""
    audit_store.append_entry(
        AuditEntry(action="move", source="/a/file.txt", destination="/b/file.txt")
    )
    audit_store.append_entry(AuditEntry(action="sync", source="/docs", reversible=False))
    audit_store.append_entry(
        AuditEntry(action="suspend", source="12345", metadata={"name": "Slack"})
    )
    audit_store.append_entry(
        AuditEntry(action="move", source="/c/img.png", destination="/d/img.png")
    )
    return audit_store
