"""Pydantic models for the audit-mcp server."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Literal

from pydantic import BaseModel, Field

ActionType = Literal[
    "move",
    "delete",
    "suspend",
    "resume",
    "sync",
    "clear_cache",
    "index",
]


class AuditEntry(BaseModel):
    """A single entry in the append-only audit log."""

    id: str = Field(default_factory=lambda: str(uuid.uuid4()))
    timestamp: str = Field(default_factory=lambda: datetime.now(UTC).isoformat())
    action: ActionType
    source: str | None = None
    destination: str | None = None
    metadata: dict[str, object] = Field(default_factory=dict)
    reversible: bool = True
    reversed: bool = False
    reversed_by: str | None = None
