# Smart Desk

Personal computer management agent — a Claude Code extension with custom MCP tool servers that manages your Mac: organizing files, finding anything instantly, taming runaway processes, and syncing to the cloud.

## Quick Start

```bash
# Prerequisites: Python 3.12+, uv
cp .env.example .env
uv sync
uv run pytest
```

## Architecture

5 MCP tool servers + 2 background daemons + launchd scheduling:

| Server | Purpose |
|--------|---------|
| `audit-mcp` | Append-only action log + undo |
| `filesystem-mcp` | File scan, classify, move, dedup |
| `rag-search-mcp` | Hybrid keyword + semantic search |
| `process-mcp` | Process monitor, suspend, cache clear |
| `sync-mcp` | GCS sync via rclone + git snapshots |

## Documentation

- [Feature Brief](docs/smart-desk/brief.md)
- [Design Document](docs/smart-desk/design-doc.md)
- [Feature Registry](docs/FEATURES.md)
