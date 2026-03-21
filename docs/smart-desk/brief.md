# Smart Desk — Feature Brief

## One-Liner
A conversational Claude Code agent with custom MCP tools that manages your Mac — organizing files, finding anything instantly, taming runaway processes, and syncing to the cloud — both interactively and autonomously.

## Problem Statement

Power users on macOS accumulate entropy:
- **File sprawl**: Downloads pile up, duplicates multiply across directories, project files scatter without structure.
- **Search friction**: Spotlight indexes filenames but can't answer "where's that PDF about tax deductions from last month?" — semantic search is missing.
- **Resource waste**: Idle apps (Slack, Figma, Xcode) consume CPU/RAM in the background. Manual cache clearing is tedious and easy to forget.
- **Sync gaps**: Important files aren't backed up. Code projects go days without a snapshot. Cloud sync is manual or nonexistent.
- **No unified interface**: Each problem has a separate tool (Hazel, Alfred, App Tamer, rclone CLI). Context-switching between them adds cognitive load.

## Target User
Developer / power user on macOS who:
- Has 500+ files in Downloads they haven't sorted
- Runs 15+ apps simultaneously
- Wants cloud backup but hasn't set it up
- Already uses Claude Code and wants to extend it

## Solution: Smart Desk Agent

A single conversational interface backed by 5 purpose-built MCP tool servers:

| Pillar | What It Does | MCP Server |
|--------|-------------|------------|
| File Organization | Classify, route, deduplicate files using rules + LLM | `filesystem-mcp` |
| RAG Search | Hybrid keyword + semantic search across all local files | `rag-search-mcp` |
| Auto-Allocate Downloads | Real-time watchdog daemon that sorts new downloads | `downloads-watcher` (daemon) |
| Resource Management | Suspend idle processes, clear caches, monitor system health | `process-mcp` |
| Cloud Sync | Scheduled backup to GCS via rclone + git auto-snapshots | `sync-mcp` |

All actions are logged to an append-only audit trail (`audit-mcp`) with undo support.

## Usage Modes

### Interactive (Conversational)
```
> "Organize my Downloads folder"
> "Find the tax document from January"
> "What's eating my CPU right now?"
> "Sync my projects to GCS"
```

### Autonomous (Scheduled via launchd)
- Downloads watcher runs at login — auto-routes new files
- Resource monitor polls every 60s — suspends idle hogs
- Cloud sync runs hourly (GCS) and every 4h (git snapshots)
- Weekly digest: "Here's what Smart Desk did this week" via `claude -p`

## Key Design Decisions

1. **Python-native**: All core libraries (psutil, watchdog, LlamaIndex, ChromaDB) are Python. No polyglot overhead.
2. **MCP architecture**: Each pillar is an independent MCP server — can be used standalone or composed.
3. **Audit-first**: Every file move, process signal, and sync action is logged. Users can always undo.
4. **Dry-run by default**: Destructive operations (file moves, cache clears, rclone sync) default to dry-run mode.
5. **Local-first AI**: Embeddings via Ollama (nomic-embed-text), OCR via Apple Vision framework. No API keys required for core search.
6. **Allowlist protection**: Critical macOS processes (Finder, Dock, WindowServer) can never be suspended.

## Success Criteria

- [ ] Organize 500+ files in Downloads with >90% correct classification
- [ ] Semantic search returns relevant results for natural-language queries within 2s
- [ ] New downloads are auto-routed within 5s of completion
- [ ] Idle process suspension frees >500MB RAM on a typical workstation
- [ ] GCS sync completes without data loss across 10 consecutive runs
- [ ] Zero incidents of SIGSTOP on protected processes

## Risks

| Risk | Severity | Mitigation |
|------|----------|------------|
| SIGSTOP on wrong process hangs macOS | HIGH | Mandatory allowlist + SIP check |
| File move during cloud sync corrupts copy | HIGH | Skip files with active sync xattr |
| LLM misclassifies file | MEDIUM | Audit log + undo + dry-run first |
| Ollama not running | LOW | Fallback to keyword-only search |
| rclone sync deletes remote files | HIGH | Default to copy, require explicit sync |

## Non-Goals (v1)
- iOS/mobile companion app
- Multi-user or shared-machine support
- Windows/Linux support (macOS-only for v1)
- Real-time collaboration features
- GUI dashboard (CLI-first, conversational interface)

## Implementation Phases

1. **Foundation**: audit-mcp + filesystem-mcp + agent definition
2. **Search + Auto-Allocate**: rag-search-mcp + downloads watcher daemon
3. **Resource Management**: process-mcp + resource monitor daemon
4. **Cloud Sync**: sync-mcp + rclone/git integration + launchd scheduling
5. **Polish**: autonomous mode, notifications, testing, documentation
