# Smart Desk

## Project
- **Name:** Smart Desk
- **Stack:** Python 3.12, MCP SDK, psutil, watchdog, LlamaIndex, ChromaDB
- **Description:** Personal computer management agent — Claude Code extension with 5 custom MCP tool servers, 2 background daemons, and launchd scheduling

## Commands
```bash
uv run pytest                    # Run all tests
uv run pytest tests/test_audit.py  # Run single test file
uv run ruff check src/           # Lint
uv run mypy src/                 # Type checking
uv run pytest --cov              # Test with coverage
```

## Architecture
```
src/
  mcp_servers/           # 5 independent MCP tool servers
    audit_mcp/           # Cross-cutting audit log + undo
    filesystem_mcp/      # File scan, classify, move, dedup
    process_mcp/         # Process monitor, suspend, cache clear
    sync_mcp/            # rclone GCS sync + git auto-snapshots
    rag_search_mcp/      # Hybrid FTS5 + ChromaDB search
  daemons/               # Long-running background processes
    downloads_watcher.py # watchdog on ~/Downloads
    resource_monitor.py  # psutil polling for idle processes
  config/                # YAML configuration files
    routing_rules.yaml   # File classification rules
    allowlist.yaml       # Protected processes (never SIGSTOP)
    sync_targets.yaml    # GCS buckets + git repos
  agent/
    smart-desk.md        # Claude Code agent definition
```

**Pattern:** Each MCP server is independent — can be used standalone or composed. All servers log to audit-mcp.

**Response format:** All MCP tools return `{"success": bool, ...data, "error": str | None}`

## Gotchas

### MCP servers use stdout for JSON-RPC
All logging MUST go to stderr. `print()` breaks the MCP protocol. Use `logging` with stderr handler.

### PIDs are reused on macOS
Always verify process identity via `create_time` before sending SIGCONT. A stale PID may now be a different process.

### Dry-run is the default
All destructive operations (move_file, clear_caches, sync_to_gcs) default to `dry_run=True`. The agent must explicitly pass `dry_run=False`.

### xattr requires macOS
The `xattr` module and `com.apple.metadata:kMDItemWhereFroms` are macOS-only. Tests must mock these on CI.

### ChromaDB embedded mode
ChromaDB runs in-process (no server). The database directory is `~/.smart-desk/chroma/`. Don't run multiple MCP servers writing to the same ChromaDB simultaneously.

## Testing
- Unit tests: pytest (mock filesystem, mock psutil)
- Integration tests: temp directories with real file operations
- Coverage target: 80% for new code

## Design Docs
- Feature brief: `docs/smart-desk/brief.md`
- Design document: `docs/smart-desk/design-doc.md`
- Feature registry: `docs/FEATURES.md`
