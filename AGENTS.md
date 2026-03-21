# AGENTS.md — Project Learning Memory

## Stack
- Language: Python 3.12
- Package manager: uv
- MCP SDK: mcp (Python)
- Key libraries: psutil, watchdog, chromadb, llama-index, pydantic
- Testing: pytest + pytest-cov
- Linting: ruff
- Type checking: mypy (strict mode)

## Patterns Discovered
<!-- Claude populates this as it learns during sessions -->

## Gotchas
<!-- Populated by the Stop hook when non-trivial errors are resolved -->

## Key Files
- `pyproject.toml` — dependencies and tool config
- `CLAUDE.md` — project conventions for Claude Code
- `src/mcp_servers/audit_mcp/server.py` — audit MCP server entry point
- `src/mcp_servers/filesystem_mcp/server.py` — filesystem MCP server entry point
- `src/mcp_servers/process_mcp/server.py` — process MCP server entry point
- `src/mcp_servers/sync_mcp/server.py` — sync MCP server entry point
- `src/mcp_servers/rag_search_mcp/server.py` — RAG search MCP server entry point
- `src/config/routing_rules.yaml` — file classification rules
- `src/config/allowlist.yaml` — protected processes
- `src/config/sync_targets.yaml` — cloud sync targets
- `src/agent/smart-desk.md` — Claude Code agent definition
