"""audit-mcp: Cross-cutting audit log MCP server.

All logging goes to stderr — stdout is reserved for MCP JSON-RPC.
"""

from __future__ import annotations

import logging
import sys

from mcp.server.fastmcp import FastMCP

from src.mcp_servers.audit_mcp.models import ActionType, AuditEntry
from src.mcp_servers.audit_mcp.store import AuditStore

# Configure logging to stderr (stdout is MCP JSON-RPC)
logging.basicConfig(
    stream=sys.stderr,
    level=logging.INFO,
    format="%(asctime)s | %(levelname)s | %(name)s | %(message)s",
)
logger = logging.getLogger("smart-desk.audit-mcp")

mcp = FastMCP("audit-mcp")
store = AuditStore()


@mcp.tool()
def log_action(
    action: ActionType,
    source: str | None = None,
    destination: str | None = None,
    metadata: dict[str, object] | None = None,
    reversible: bool = True,
) -> dict[str, object]:
    """Record an action to the append-only audit trail."""
    try:
        entry = AuditEntry(
            action=action,
            source=source,
            destination=destination,
            metadata=metadata or {},
            reversible=reversible,
        )
        result = store.append_entry(entry)
        return {"success": True, "entry": result.model_dump(), "error": None}
    except Exception as e:
        logger.exception("Failed to log action")
        return {"success": False, "error": str(e)}


@mcp.tool()
def recent_actions(
    n: int = 20,
    action_filter: str | None = None,
) -> dict[str, object]:
    """View recent actions from the audit log."""
    try:
        entries = store.read_recent(n=n, action_filter=action_filter)
        return {
            "success": True,
            "entries": [e.model_dump() for e in entries],
            "count": len(entries),
            "error": None,
        }
    except Exception as e:
        logger.exception("Failed to read recent actions")
        return {"success": False, "entries": [], "count": 0, "error": str(e)}


@mcp.tool()
def undo_last() -> dict[str, object]:
    """Reverse the most recent reversible action."""
    try:
        undoable = store.find_undoable()
        if undoable is None:
            return {"success": False, "error": "No reversible actions found"}

        # Create the undo entry
        undo_entry = AuditEntry(
            action=undoable.action,
            source=undoable.destination,
            destination=undoable.source,
            metadata={"undo_of": undoable.id, **undoable.metadata},
            reversible=False,
        )
        store.append_entry(undo_entry)
        store.mark_reversed(undoable.id, undo_entry.id)

        return {
            "success": True,
            "undone": undoable.model_dump(),
            "undo_entry": undo_entry.model_dump(),
            "error": None,
        }
    except Exception as e:
        logger.exception("Failed to undo last action")
        return {"success": False, "error": str(e)}


if __name__ == "__main__":
    mcp.run(transport="stdio")
