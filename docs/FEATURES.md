# Smart Desk — Feature Registry

## Overview
Smart Desk is a personal computer management agent built as a Claude Code extension with custom MCP tool servers.

## Features

| ID | Feature | Pillar | MCP Server | Status | Phase |
|----|---------|--------|------------|--------|-------|
| SD-001 | Directory scanning with metadata | File Organization | `filesystem-mcp` | Planned | 1 |
| SD-002 | File classification (rules + LLM) | File Organization | `filesystem-mcp` | Planned | 1 |
| SD-003 | File move with audit trail | File Organization | `filesystem-mcp` | Planned | 1 |
| SD-004 | SHA-256 duplicate detection | File Organization | `filesystem-mcp` | Planned | 1 |
| SD-005 | Fuzzy filename near-dupe detection | File Organization | `filesystem-mcp` | Planned | 1 |
| SD-006 | Append-only audit log (JSONL) | Cross-cutting | `audit-mcp` | Planned | 1 |
| SD-007 | Undo last action | Cross-cutting | `audit-mcp` | Planned | 1 |
| SD-008 | SQLite FTS5 keyword search | RAG Search | `rag-search-mcp` | Planned | 2 |
| SD-009 | ChromaDB semantic search | RAG Search | `rag-search-mcp` | Planned | 2 |
| SD-010 | Hybrid query routing | RAG Search | `rag-search-mcp` | Planned | 2 |
| SD-011 | PDF/DOCX/image text extraction | RAG Search | `rag-search-mcp` | Planned | 2 |◊
| SD-012 | Incremental re-indexing (FSEvents) | RAG Search | `rag-search-mcp` | Planned | 2 |
| SD-013 | Downloads watcher daemon | Auto-Allocate | `downloads-watcher` | Planned | 2 |
| SD-014 | xattr source URL routing | Auto-Allocate | `downloads-watcher` | Planned | 2 |
| SD-015 | YAML routing rules engine | Auto-Allocate | `downloads-watcher` | Planned | 2 |
| SD-016 | macOS notification + undo | Auto-Allocate | `downloads-watcher` | Planned | 2 |
| SD-017 | Process listing and monitoring | Resource Mgmt | `process-mcp` | Planned | 3 |
| SD-018 | SIGSTOP/SIGCONT idle suspension | Resource Mgmt | `process-mcp` | Planned | 3 |
| SD-019 | Protected process allowlist | Resource Mgmt | `process-mcp` | Planned | 3 |
| SD-020 | System resource reporting | Resource Mgmt | `process-mcp` | Planned | 3 |
| SD-021 | Cache clearing (app + browser + Xcode) | Resource Mgmt | `process-mcp` | Planned | 3 |
| SD-022 | GCS sync via rclone | Cloud Sync | `sync-mcp` | Planned | 4 |
| SD-023 | Git auto-snapshot (wip branches) | Cloud Sync | `sync-mcp` | Planned | 4 |
| SD-024 | Sync status and diff reporting | Cloud Sync | `sync-mcp` | Planned | 4 |
| SD-025 | launchd scheduled sync | Cloud Sync | `sync-mcp` | Planned | 4 |
| SD-026 | Autonomous scheduled runs via claude -p | Polish | Agent | Planned | 5 |
| SD-027 | macOS notifications for actions | Polish | Agent | Planned | 5 |

## Status Key
- **Planned** — designed, not yet implemented
- **In Progress** — actively being built
- **Done** — implemented and tested
- **Deferred** — deprioritized for later
