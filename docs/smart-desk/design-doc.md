# Smart Desk — Design Document

## 1. Introduction

### 1.1 Purpose
This document is the implementation blueprint for Smart Desk — a personal computer management agent built as a Claude Code extension with custom MCP tool servers. It covers system architecture, MCP tool contracts, data structures, daemon design, and development milestones. Intended audience: the developer(s) implementing and maintaining Smart Desk.

### 1.2 Problem Statement
Power users on macOS accumulate entropy across five dimensions: file sprawl (unsorted downloads, scattered duplicates), search friction (Spotlight can't do semantic search), resource waste (idle apps consuming CPU/RAM), sync gaps (no automated cloud backup), and tool fragmentation (each problem has a separate app with no unified interface).

### 1.3 Solution Overview
A single conversational Claude Code agent (`smart-desk`) backed by 5 independent MCP tool servers, 2 background daemons, and launchd scheduling. Users interact via natural language ("organize my Downloads") or let the system run autonomously on a schedule. Every action is logged to an append-only audit trail with undo support.

### 1.4 Scope

**In scope:**
- File organization, classification, and deduplication via MCP tools
- Hybrid keyword + semantic search across local files
- Real-time auto-routing of new downloads via watchdog daemon
- Process monitoring, idle suspension (SIGSTOP/SIGCONT), cache clearing
- Cloud sync to GCS via rclone + git auto-snapshots
- Append-only audit log with undo for all actions
- macOS launchd integration for autonomous operation
- Claude Code agent definition for conversational access

**Out of scope:**
- iOS/mobile companion app
- Multi-user or shared-machine support
- Windows/Linux support (macOS-only for v1)
- GUI dashboard (CLI-first, conversational interface)
- Real-time collaboration features

### 1.5 Key Constraints
- **macOS-only**: Relies on FSEvents, xattr, launchd, Apple Vision framework, SIP
- **Local-first AI**: Embeddings via Ollama (nomic-embed-text) — no cloud API keys for core search
- **Python-native**: All core libraries (psutil, watchdog, LlamaIndex, ChromaDB) are Python
- **Safety-first**: Dry-run by default for destructive operations; mandatory allowlist for process management
- **MCP protocol**: Each server must conform to the Model Context Protocol specification

---

## 2. System Architecture

### 2.1 System Overview

```mermaid
graph TB
    User["User (natural language)"] --> Claude["Claude Code CLI"]
    Claude --> Agent["smart-desk agent definition"]
    Agent --> FS["filesystem-mcp"]
    Agent --> PS["process-mcp"]
    Agent --> SY["sync-mcp"]
    Agent --> RS["rag-search-mcp"]
    Agent --> AU["audit-mcp"]

    FS --> Disk["Local Filesystem"]
    FS --> AU
    PS --> SysAPI["macOS Process API (psutil)"]
    PS --> AU
    SY --> Rclone["rclone (GCS)"]
    SY --> Git["git CLI"]
    SY --> AU
    RS --> Chroma["ChromaDB (embedded)"]
    RS --> FTS["SQLite FTS5"]
    RS --> Ollama["Ollama (nomic-embed-text)"]

    subgraph Daemons["Background Daemons (launchd)"]
        DW["downloads-watcher"] --> FS
        DW --> AU
        RM["resource-monitor"] --> PS
        RM --> AU
    end

    subgraph Scheduled["Scheduled Jobs (launchd)"]
        SyncJob["Hourly GCS sync"] --> SY
        GitJob["4h git snapshots"] --> SY
    end

    style Agent fill:#e1f5fe
    style AU fill:#fff3e0
    style Daemons fill:#f3e5f5
    style Scheduled fill:#e8f5e9
```

The system is composed of 5 independent MCP servers that Claude Code calls as tools, 2 long-running daemons managed by launchd, and scheduled cron-like jobs for cloud sync. The `audit-mcp` server is the shared safety net — every other component writes to it.

### 2.2 MCP Tool Call Flow

```mermaid
sequenceDiagram
    participant U as User
    participant C as Claude Code
    participant A as smart-desk Agent
    participant T as MCP Tool Server
    participant AL as audit-mcp
    participant D as Disk/System

    U->>C: "Organize my Downloads"
    C->>A: Route to smart-desk agent
    A->>T: scan_directory(~/Downloads, recursive=true)
    T->>D: os.walk + stat
    D-->>T: File tree + metadata
    T-->>A: [{path, size, mtime, type}...]

    loop For each file
        A->>T: classify_file(path)
        T-->>A: {type, topic, suggested_dest}
        A->>T: move_file(source, dest, dry_run=true)
        T-->>A: {would_move: source -> dest}
    end

    A-->>C: "Here's what I'd do (dry run). Proceed?"
    U->>C: "Yes, do it"

    loop For each approved move
        A->>T: move_file(source, dest, dry_run=false)
        T->>D: shutil.move
        T->>AL: log_action(move, source, dest)
        T-->>A: {moved: true}
    end

    A-->>C: "Moved 47 files. See audit log for details."
```

This illustrates the dry-run-first pattern: Claude proposes changes, the user confirms, then the agent executes with full audit logging.

### 2.3 Downloads Watcher Flow

```mermaid
flowchart LR
    FSE["FSEvents (watchdog)"] -->|FileCreatedEvent| Debounce["2s debounce +\nlsof check"]
    Debounce --> Filter{"Is .part or\n.crdownload?"}
    Filter -->|Yes| Ignore["Skip"]
    Filter -->|No| XAttr["Read xattr\nsource URL"]
    XAttr --> Classify["Classify:\next + MIME +\ndomain + rules"]
    Classify --> Lookup["YAML routing\ntable lookup"]
    Lookup --> Move["Move to\ntarget folder"]
    Move --> Audit["Append to\naudit_log.jsonl"]
    Audit --> Notify["macOS notification\nwith undo link"]

    style Ignore fill:#ffcdd2
    style Notify fill:#c8e6c9
```

The downloads watcher is a lightweight Python daemon — it does not invoke Claude. It uses the same classification rules as `filesystem-mcp` but operates autonomously via launchd.

### 2.4 Resource Monitor State Machine

```mermaid
stateDiagram-v2
    [*] --> Monitoring: daemon starts

    Monitoring --> Evaluating: 60s poll tick

    Evaluating --> Monitoring: all processes healthy
    Evaluating --> Suspending: idle process detected\n(CPU < 1% for 5min,\nnot in allowlist)

    Suspending --> Suspended: SIGSTOP sent\nstate recorded

    Suspended --> Resuming: user activity detected\nOR explicit resume

    Resuming --> Monitoring: SIGCONT sent\nstate cleared

    Suspended --> Monitoring: PID reused\n(stale entry cleaned)

    state Evaluating {
        [*] --> CheckAllowlist
        CheckAllowlist --> CheckSIP
        CheckSIP --> CheckCPU
        CheckCPU --> [*]
    }
```

### 2.5 RAG Search Architecture

```mermaid
graph LR
    Query["User Query"] --> Router{"Query Router"}

    Router -->|keyword-like\n(filenames, extensions)| FTS["SQLite FTS5\n(porter stemmer)"]
    Router -->|natural language| Embed["Ollama\nnomic-embed-text"]
    Router -->|hybrid mode| Both["Both paths"]

    Embed --> Chroma["ChromaDB\nsimilarity search"]
    Both --> FTS
    Both --> Chroma

    FTS --> Merge["Result Merger\n+ Dedup"]
    Chroma --> Merge

    Merge --> Rerank["LLM Rerank\n(optional)"]
    Rerank --> Results["[{path, score, excerpt}]"]

    subgraph Indexing["Indexing Pipeline"]
        File["File on disk"] --> Extract["Text Extraction\npdfminer / docx / OCR"]
        Extract --> Chunk["Chunking\n(512 tokens, 64 overlap)"]
        Chunk --> DualWrite["Dual Write"]
        DualWrite --> FTSIdx["FTS5 INSERT"]
        DualWrite --> ChromaIdx["ChromaDB upsert\n(with embedding)"]
    end

    style Router fill:#fff9c4
    style Indexing fill:#e8eaf6
```

The query router inspects the query: if it contains file extensions, exact filenames, or boolean operators, it routes to FTS5. Natural language queries go to ChromaDB. Hybrid mode queries both and merges results with deduplication.

---

## 3. Data Structures

### 3.1 Audit Log Entry

**Storage:** Append-only JSONL file at `~/.smart-desk/audit_log.jsonl`

```python
@dataclass
class AuditEntry:
    id: str              # UUID v4
    timestamp: str       # ISO 8601 (UTC)
    action: str          # "move" | "delete" | "suspend" | "resume" | "sync" | "clear_cache" | "index"
    source: str | None   # Source path or PID (depending on action)
    destination: str | None  # Destination path or None
    metadata: dict       # Action-specific details (size, hash, dry_run, etc.)
    reversible: bool     # Whether undo is possible
    reversed: bool       # Whether this action has been undone
    reversed_by: str | None  # ID of the undo entry, if reversed
```

**Example entry:**
```json
{
  "id": "a1b2c3d4-e5f6-7890-abcd-ef1234567890",
  "timestamp": "2026-03-21T14:30:00Z",
  "action": "move",
  "source": "/Users/caleb/Downloads/tax-2025.pdf",
  "destination": "/Users/caleb/Documents/Finance/Tax/tax-2025.pdf",
  "metadata": {
    "size_bytes": 245760,
    "sha256": "abc123...",
    "classification": "finance/tax",
    "dry_run": false,
    "rule_matched": "extension:pdf + content:tax"
  },
  "reversible": true,
  "reversed": false,
  "reversed_by": null
}
```

### 3.2 File Scan Result

```python
@dataclass
class FileEntry:
    path: str            # Absolute path
    name: str            # Filename with extension
    extension: str       # Lowercase extension (e.g., ".pdf")
    size_bytes: int      # File size
    created_at: str      # ISO 8601 (from stat)
    modified_at: str     # ISO 8601 (from stat)
    mime_type: str       # MIME type (from python-magic or mimetypes)
    is_symlink: bool     # Whether file is a symlink
    is_hidden: bool      # Whether filename starts with "."
```

### 3.3 Classification Result

```python
@dataclass
class ClassificationResult:
    file_path: str
    file_type: str       # "document" | "image" | "video" | "audio" | "code" | "archive" | "data" | "other"
    topic: str           # e.g., "finance/tax", "project/nvfa", "personal/photos"
    confidence: float    # 0.0 - 1.0
    method: str          # "rule" | "llm" | "extension" | "mime"
    suggested_destination: str  # Absolute path to suggested target directory
    rule_matched: str | None    # Which YAML rule matched, if any
```

### 3.4 Duplicate Group

```python
@dataclass
class DuplicateFile:
    path: str
    size_bytes: int
    modified_at: str
    is_original: bool    # Heuristic: oldest or in most "organized" location

@dataclass
class DuplicateGroup:
    sha256: str          # Shared hash
    size_bytes: int      # File size (all identical)
    count: int           # Number of duplicates
    files: list[DuplicateFile]
```

### 3.5 Process Info

```python
@dataclass
class ProcessInfo:
    pid: int
    name: str
    cpu_percent: float   # CPU usage (0-100 per core)
    memory_mb: float     # RSS in megabytes
    status: str          # "running" | "sleeping" | "stopped" | "zombie"
    create_time: float   # Process start timestamp (epoch)
    username: str        # Process owner
    is_protected: bool   # Whether in allowlist

@dataclass
class SuspendedProcess:
    pid: int
    name: str
    create_time: float   # Used to verify PID identity (PIDs are reused)
    stopped_at: str      # ISO 8601
```

### 3.6 System Resources

```python
@dataclass
class SystemResources:
    cpu_percent: float           # Overall CPU usage
    cpu_count: int               # Number of cores
    memory_total_gb: float
    memory_used_gb: float
    memory_percent: float
    disk_total_gb: float
    disk_used_gb: float
    disk_percent: float
    top_cpu_processes: list[ProcessInfo]     # Top 5 by CPU
    top_memory_processes: list[ProcessInfo]  # Top 5 by memory
```

### 3.7 Sync Status

```python
@dataclass
class SyncResult:
    target: str          # "gcs" | "git"
    local_path: str
    remote_path: str     # Bucket path or remote/branch
    files_transferred: int
    bytes_transferred: int
    files_deleted: int   # Only for rclone sync (not copy)
    errors: list[str]
    dry_run: bool
    started_at: str      # ISO 8601
    completed_at: str    # ISO 8601
    status: str          # "success" | "partial" | "failed"
```

### 3.8 RAG Index Entry

```python
# SQLite FTS5 schema
"""
CREATE VIRTUAL TABLE file_index USING fts5(
    path,           -- absolute file path (unindexed for retrieval)
    filename,       -- filename for keyword matching
    content,        -- extracted text content
    tokenize='porter'
);
"""

# ChromaDB collection schema
# Collection: "smart_desk_files"
# Document: chunked text content (512 tokens, 64 overlap)
# Metadata per chunk:
@dataclass
class ChunkMetadata:
    file_path: str       # Absolute path to source file
    chunk_index: int     # Position within document
    total_chunks: int    # Total chunks for this file
    file_type: str       # MIME type
    indexed_at: str      # ISO 8601
    file_modified_at: str  # ISO 8601 (to detect stale index)
```

### 3.9 Routing Rule (YAML Schema)

```yaml
# config/routing-rules.yaml
rules:
  - name: "Bank statements"
    match:
      extension: [".pdf"]
      source_domain: ["chase.com", "bankofamerica.com", "wellsfargo.com"]
    destination: "~/Documents/Finance/Bank Statements/{year}/"
    priority: 10

  - name: "Tax documents"
    match:
      extension: [".pdf"]
      filename_contains: ["tax", "w2", "1099", "1040"]
    destination: "~/Documents/Finance/Tax/{year}/"
    priority: 20

  - name: "Screenshots"
    match:
      extension: [".png", ".jpg"]
      filename_pattern: "Screenshot*"
    destination: "~/Pictures/Screenshots/{year}/{month}/"
    priority: 30

  - name: "Code archives"
    match:
      extension: [".zip", ".tar.gz", ".tgz"]
      source_domain: ["github.com", "gitlab.com"]
    destination: "~/Developer/Downloads/"
    priority: 40

  - name: "Images (general)"
    match:
      mime_prefix: "image/"
    destination: "~/Pictures/Unsorted/"
    priority: 100

  - name: "Catch-all"
    match:
      any: true
    action: "classify_with_llm"
    priority: 999

# Template variables:
#   {year}  — file creation year (e.g., 2026)
#   {month} — file creation month (e.g., 03)
#   {ext}   — file extension without dot
#   {date}  — ISO date (2026-03-21)
```

### 3.10 Allowlist (YAML Schema)

```yaml
# config/allowlist.yaml
#
# Processes in this list can NEVER be suspended via SIGSTOP.
# Matches are case-insensitive substring matches against process name.

protected_processes:
  # macOS system-critical
  - Finder
  - Dock
  - SystemUIServer
  - WindowServer
  - loginwindow
  - launchd
  - kernel_task
  - mds           # Spotlight indexer
  - mds_stores
  - fseventsd
  - coreaudiod
  - bluetoothd

  # Security / auth
  - keychain
  - SecurityAgent
  - authd
  - opendirectoryd

  # Networking
  - mDNSResponder
  - WiFiAgent
  - networkd
  - VPN*          # Wildcard: any VPN client

  # Active communication (never suspend mid-call)
  - zoom.us
  - FaceTime
  - Slack Helper (Renderer)  # Only the active call renderer
  - Microsoft Teams

  # Smart Desk's own processes
  - smart-desk-*

# Patterns support trailing wildcard (*) for prefix matching
```

### 3.11 Sync Targets (YAML Schema)

```yaml
# config/sync-targets.yaml
gcs:
  - name: "Documents backup"
    local_path: "~/Documents"
    bucket: "gs://my-backup/documents"
    mode: "copy"          # "copy" (additive) | "sync" (mirror)
    schedule: "hourly"
    exclude:
      - "*.tmp"
      - ".DS_Store"
      - "node_modules/"
    bandwidth_limit: "5M"  # rclone --bwlimit

  - name: "Photos backup"
    local_path: "~/Pictures"
    bucket: "gs://my-backup/photos"
    mode: "copy"
    schedule: "daily"
    bandwidth_limit: "10M"

git:
  - name: "nvfa project"
    repo_path: "~/nvfa-fresh-start"
    branch: "wip/auto-snapshot"
    schedule: "4h"
    auto_commit_message: "chore: auto-snapshot {timestamp}"
    exclude_uncommitted: false  # Include untracked files in snapshot

  - name: "smart-desk project"
    repo_path: "~/smart-desk"
    branch: "wip/auto-snapshot"
    schedule: "4h"
```

---

## 4. MCP Tool Contracts

Each MCP server exposes tools via the Model Context Protocol. Below are the exact tool signatures and behaviors.

### 4.1 audit-mcp

The cross-cutting audit layer. Every other MCP server calls into this for logging.

#### `log_action`
```python
def log_action(
    action: str,         # "move" | "delete" | "suspend" | "resume" | "sync" | "clear_cache" | "index"
    source: str | None,
    destination: str | None,
    metadata: dict,
    reversible: bool = True
) -> AuditEntry
```
**Behavior:** Appends a new entry to `~/.smart-desk/audit_log.jsonl`. Returns the created entry with its generated UUID.

#### `recent_actions`
```python
def recent_actions(
    n: int = 20,
    action_filter: str | None = None  # Filter by action type
) -> list[AuditEntry]
```
**Behavior:** Reads the last N entries from the audit log. Optionally filters by action type.

#### `undo_last`
```python
def undo_last() -> dict  # {undone: AuditEntry, undo_entry: AuditEntry}
```
**Behavior:** Finds the most recent reversible, non-reversed action and reverses it:
- `move` → moves the file back to its original location
- `suspend` → sends SIGCONT
- `clear_cache` → cannot undo (not reversible)
- `sync` → cannot undo (not reversible)

Marks the original entry as `reversed=true` and appends a new "undo" entry.

**Error cases:**
- No reversible actions found → returns error message
- File no longer exists at destination → returns error with details

### 4.2 filesystem-mcp

#### `scan_directory`
```python
def scan_directory(
    path: str,
    recursive: bool = False,
    max_depth: int = 5,       # Guard against deep trees
    page_size: int = 100,     # Paginate results
    page: int = 1
) -> dict  # {files: list[FileEntry], total: int, page: int, pages: int}
```
**Behavior:** Walks the directory using `os.scandir` (faster than `os.walk` for shallow scans). Skips symlink loops via `os.path.realpath` tracking. Returns paginated results sorted by modification time (newest first).

**Guards:**
- Resolves symlinks and tracks visited inodes to prevent loops
- Skips `.Trash`, `.Spotlight-V100`, `.fseventsd` system directories
- Respects `max_depth` to prevent runaway recursion

#### `classify_file`
```python
def classify_file(
    path: str
) -> ClassificationResult
```
**Behavior:**
1. Read file extension and MIME type
2. Check YAML routing rules (stop-on-first-match by priority)
3. If no rule matches and `action: classify_with_llm` is the catch-all, use Claude to classify based on filename + first 500 bytes of content
4. Return classification with confidence score and method used

**Guards:**
- Checks file exists and is readable before classifying
- Skips files with active cloud sync xattr (`com.apple.cloud-docs.syncing`)
- For LLM classification: sends only filename + first 500 bytes (never full file content)

#### `move_file`
```python
def move_file(
    source: str,
    destination: str,
    dry_run: bool = True     # Default: simulate only
) -> dict  # {moved: bool, source: str, destination: str, dry_run: bool}
```
**Behavior:**
- `dry_run=true`: Returns what would happen without touching the filesystem
- `dry_run=false`: Creates destination directory if needed, moves file via `shutil.move`, logs to audit-mcp

**Guards:**
- Checks `lsof` for open file handles — refuses to move files in use
- Checks for active iCloud/Dropbox sync xattr — refuses to move syncing files
- Creates parent directories as needed (`os.makedirs(exist_ok=True)`)
- On name collision at destination: appends ` (1)`, ` (2)`, etc.

#### `find_duplicates`
```python
def find_duplicates(
    path: str,
    recursive: bool = True,
    min_size_bytes: int = 1024  # Skip tiny files (< 1KB)
) -> list[DuplicateGroup]
```
**Behavior:**
1. Group files by size (fast pre-filter — different sizes can't be duplicates)
2. For same-size groups: compute SHA-256 of first 64KB (fast partial hash)
3. For partial-hash matches: compute full SHA-256
4. Return groups sorted by total wasted space (largest first)

**Performance:** Two-phase hashing avoids computing full SHA-256 on every file. For a typical ~/Downloads with 500 files, this completes in under 5 seconds.

### 4.3 rag-search-mcp

#### `index_file`
```python
def index_file(
    path: str
) -> dict  # {indexed: bool, chunks: int, method: str}
```
**Behavior:**
1. Extract text based on file type:
   - `.pdf` → pdfminer.six
   - `.docx` → python-docx
   - `.md`, `.txt`, `.py`, `.js`, etc. → direct read
   - `.png`, `.jpg` → Apple Vision framework OCR (via pyobjc)
2. Chunk text (512 tokens, 64-token overlap)
3. Dual write:
   - Insert into SQLite FTS5 (full text)
   - Upsert into ChromaDB (with nomic-embed-text embedding via Ollama)
4. Store `file_modified_at` in chunk metadata for staleness detection

**Fallback:** If Ollama is not running, skip ChromaDB write and log a warning. FTS5 indexing always succeeds.

#### `search`
```python
def search(
    query: str,
    mode: str = "hybrid",  # "keyword" | "semantic" | "hybrid"
    top_k: int = 10
) -> list[dict]  # [{path, score, excerpt, match_type}]
```
**Behavior:**
- `keyword`: SQLite FTS5 with BM25 ranking
- `semantic`: ChromaDB cosine similarity (requires Ollama)
- `hybrid`: Queries both, reciprocal rank fusion to merge, deduplicates by file path

**Fallback:** If mode is `semantic` or `hybrid` and Ollama is not running, silently falls back to `keyword` mode and includes a warning in the response.

#### `reindex_changed`
```python
def reindex_changed() -> dict  # {reindexed: int, removed: int, errors: list[str]}
```
**Behavior:** Compares `file_modified_at` in ChromaDB metadata against actual `mtime` on disk. Re-indexes files that have changed. Removes entries for files that no longer exist.

### 4.4 process-mcp

#### `list_processes`
```python
def list_processes(
    sort_by: str = "cpu",  # "cpu" | "memory" | "name"
    top_n: int = 20
) -> list[ProcessInfo]
```
**Behavior:** Uses `psutil.process_iter` to list running processes. Marks each as `is_protected` based on the allowlist. Sorts by requested field and returns top N.

#### `suspend_process`
```python
def suspend_process(
    pid: int
) -> dict  # {suspended: bool, process: str, reason: str | None}
```
**Behavior:**
1. Look up process by PID via psutil
2. Check allowlist — if protected, refuse with reason
3. Check SIP protection — if `EPERM`, refuse with explanation
4. Send `SIGSTOP`
5. Record in suspended process state file (`~/.smart-desk/suspended.json`)
6. Log to audit-mcp

**Error cases:**
- PID not found → error
- Process in allowlist → `{suspended: false, reason: "Protected: Finder is in allowlist"}`
- `EPERM` from SIP → `{suspended: false, reason: "SIP-protected process"}`

#### `resume_process`
```python
def resume_process(
    pid: int
) -> dict  # {resumed: bool, process: str}
```
**Behavior:**
1. Look up process in suspended state file
2. Verify PID identity (compare `create_time` — PIDs are reused by macOS)
3. If PID identity matches: send `SIGCONT`, remove from state file, log to audit
4. If PID was reused (different process): clean up stale entry, return warning

#### `get_system_resources`
```python
def get_system_resources() -> SystemResources
```
**Behavior:** Single call that returns CPU, memory, disk usage plus top 5 processes by CPU and memory. Uses `psutil.cpu_percent(interval=1)` for accurate CPU reading.

#### `clear_caches`
```python
def clear_caches(
    targets: list[str],  # ["app_caches", "browser", "xcode", "homebrew", "npm", "pip"]
    dry_run: bool = True
) -> dict  # {cleared_mb: float, details: list[{target, path, size_mb}]}
```
**Behavior per target:**
- `app_caches`: `~/Library/Caches/*` (skips active app caches via `lsof`)
- `browser`: Chrome/Firefox/Safari cache directories
- `xcode`: `~/Library/Developer/Xcode/DerivedData`
- `homebrew`: `brew cleanup --dry-run` / `brew cleanup`
- `npm`: `~/.npm/_cacache`
- `pip`: `pip cache purge`

**Guard:** `dry_run=true` by default — only reports what would be cleared.

### 4.5 sync-mcp

#### `sync_to_gcs`
```python
def sync_to_gcs(
    local_path: str,
    bucket: str,
    dry_run: bool = True,
    mode: str = "copy"  # "copy" (additive) | "sync" (destructive mirror)
) -> SyncResult
```
**Behavior:**
- Shells out to `rclone copy` (or `rclone sync` if explicitly requested)
- Applies `--bwlimit` from sync-targets.yaml config
- Parses rclone output for transfer stats
- Logs result to audit-mcp

**Guards:**
- `mode="sync"` requires explicit confirmation (the tool returns a warning and asks the agent to confirm with the user)
- GCS auth via service account JSON stored in macOS Keychain (retrieved at runtime via `security find-generic-password`)

#### `sync_from_gcs`
```python
def sync_from_gcs(
    bucket: str,
    local_path: str,
    dry_run: bool = True
) -> SyncResult
```
**Behavior:** `rclone copy` from GCS to local. Always additive (never deletes local files).

#### `commit_and_push`
```python
def commit_and_push(
    repo_path: str,
    branch: str = "wip/auto-snapshot",
    message: str | None = None  # Auto-generated if None
) -> dict  # {committed: bool, pushed: bool, sha: str, branch: str}
```
**Behavior:**
1. `git checkout -B {branch}` (create or reset wip branch)
2. `git add -A`
3. `git commit -m "{message}"` (auto-message: `chore: auto-snapshot {ISO timestamp}`)
4. `git push origin {branch} --force-with-lease`
5. Switch back to original branch

**Guards:**
- Only pushes to `wip/*` branches — refuses to push to main/master
- Uses `--force-with-lease` (safe force push for snapshot branches)

#### `sync_status`
```python
def sync_status() -> dict  # {gcs: list[dict], git: list[dict]}
```
**Behavior:** For each sync target in config, reports:
- Last sync time
- Files changed since last sync
- Any errors from last run

---

## 5. Conventions & Patterns

### 5.1 Project Structure
```
smart-desk/
  src/
    mcp_servers/
      audit_mcp/
        __init__.py
        server.py          # MCP server entry point
        models.py          # Pydantic models (AuditEntry, etc.)
        store.py           # JSONL read/write operations
      filesystem_mcp/
        __init__.py
        server.py
        scanner.py         # Directory scanning logic
        classifier.py      # Rule engine + LLM classification
        dedup.py           # Hash-based duplicate detection
        mover.py           # Safe file move with guards
      process_mcp/
        __init__.py
        server.py
        monitor.py         # psutil wrapper
        suspender.py       # SIGSTOP/SIGCONT logic + allowlist
        cache_cleaner.py   # Cache clearing targets
      sync_mcp/
        __init__.py
        server.py
        rclone.py          # rclone wrapper
        git_sync.py        # Git auto-snapshot logic
        keychain.py        # macOS Keychain credential retrieval
      rag_search_mcp/
        __init__.py
        server.py
        indexer.py         # Text extraction + chunking + dual write
        searcher.py        # FTS5 + ChromaDB query + merge
        extractors.py      # PDF, DOCX, OCR extraction functions
    daemons/
      downloads_watcher.py # watchdog-based daemon
      resource_monitor.py  # psutil polling daemon
    config/
      routing_rules.yaml
      allowlist.yaml
      sync_targets.yaml
    agent/
      smart-desk.md        # Claude Code agent definition
  launchd/
    com.smartdesk.downloads.plist
    com.smartdesk.resources.plist
    com.smartdesk.sync.plist
  tests/
    test_audit.py
    test_filesystem.py
    test_process.py
    test_sync.py
    test_rag_search.py
    test_downloads_watcher.py
    test_resource_monitor.py
  docs/
    smart-desk/
      brief.md
      design-doc.md        # This document
    FEATURES.md
  pyproject.toml
  CLAUDE.md
  .env.example
```

### 5.2 Naming Conventions
- **Modules:** `snake_case` (e.g., `cache_cleaner.py`)
- **Classes:** `PascalCase` (e.g., `AuditEntry`)
- **Functions:** `snake_case` (e.g., `scan_directory`)
- **Constants:** `UPPER_SNAKE_CASE` (e.g., `MAX_DEPTH`)
- **Config files:** `snake_case.yaml`
- **MCP server names:** `kebab-case` (e.g., `filesystem-mcp`)
- **Dataclasses/Pydantic models:** defined in `models.py` per server

### 5.3 Error Handling Pattern
```python
# MCP tools return structured results — never raise exceptions to the agent
def move_file(source: str, dest: str, dry_run: bool = True) -> dict:
    try:
        # ... logic ...
        return {"success": True, "moved": True, "source": source, "destination": dest}
    except FileNotFoundError:
        return {"success": False, "error": f"File not found: {source}"}
    except PermissionError:
        return {"success": False, "error": f"Permission denied: {source}"}
    except Exception as e:
        return {"success": False, "error": f"Unexpected error: {str(e)}"}
```

All MCP tool responses follow this pattern: `{"success": bool, ...data, "error": str | None}`.

### 5.4 Validation Pattern
- Input validation at MCP tool boundaries using Pydantic models
- Path validation: resolve to absolute, check existence, reject traversal (`..`)
- PID validation: verify process identity via `create_time` before acting

### 5.5 Configuration Pattern
- All YAML configs loaded once at server startup, cached in memory
- Config changes require MCP server restart (no hot-reload for v1)
- Sensitive values (GCS credentials) stored in macOS Keychain, never in config files

### 5.6 Logging Pattern
```python
import logging

logger = logging.getLogger("smart-desk.filesystem-mcp")
# Structured log format: timestamp | level | server | message
# Log to stderr (MCP protocol uses stdout for JSON-RPC)
```

All MCP servers log to stderr. Structured logging with server name prefix for filtering.

---

## 6. Development Milestones

### Milestone 1: Foundation
**Deliverable:** Project scaffolded, audit-mcp operational, agent definition working

**Definition of Done:**
- [ ] Python project initialized with `uv` + `pyproject.toml`
- [ ] `audit-mcp` server: `log_action`, `recent_actions`, `undo_last` working
- [ ] JSONL append/read operations with proper file locking
- [ ] CLAUDE.md with project conventions
- [ ] `.env.example` with placeholder values
- [ ] Unit tests for audit-mcp (100% coverage on core operations)
- [ ] Agent definition (`smart-desk.md`) loadable by Claude Code

**Depends on:** Nothing (start here)

---

### Milestone 2: File Organization
**Deliverable:** `filesystem-mcp` fully functional — scan, classify, move, dedup

**Definition of Done:**
- [ ] `scan_directory`: paginated results, symlink loop protection, system dir skip
- [ ] `classify_file`: YAML rule engine with priority ordering + LLM fallback
- [ ] `move_file`: dry-run default, lsof check, cloud sync xattr check, collision handling
- [ ] `find_duplicates`: two-phase SHA-256 hashing, sorted by wasted space
- [ ] `routing_rules.yaml` with 10+ default rules
- [ ] Integration test: scatter files in temp dir, organize, verify structure
- [ ] All actions logged to audit-mcp

**Depends on:** Milestone 1

---

### Milestone 3: RAG Search
**Deliverable:** Hybrid search working across local files

**Definition of Done:**
- [ ] Text extraction: PDF, DOCX, markdown, plaintext, images (OCR)
- [ ] SQLite FTS5 indexing with porter stemmer
- [ ] ChromaDB embedding via Ollama (nomic-embed-text)
- [ ] Query router: keyword vs semantic vs hybrid
- [ ] Result merger with reciprocal rank fusion
- [ ] `reindex_changed`: incremental re-indexing based on mtime
- [ ] Graceful fallback when Ollama is not running
- [ ] Unit tests + integration test with sample documents

**Depends on:** Milestone 1

---

### Milestone 4: Downloads Auto-Allocate
**Deliverable:** Downloads watcher daemon auto-routes new files

**Definition of Done:**
- [ ] watchdog observer on `~/Downloads`
- [ ] 2s debounce + lsof check for file handle release
- [ ] xattr source URL extraction for domain-based routing
- [ ] YAML routing rules integration (shared with filesystem-mcp)
- [ ] `.part` / `.crdownload` temp file filtering
- [ ] macOS notification via `osascript` with undo link
- [ ] launchd plist for auto-start at login + auto-restart
- [ ] Integration test: drop file in Downloads, verify routing

**Depends on:** Milestone 2

---

### Milestone 5: Resource Management
**Deliverable:** Process monitoring, suspension, and cache clearing

**Definition of Done:**
- [ ] `list_processes`: sorted by CPU/memory/name with allowlist marking
- [ ] `suspend_process`: SIGSTOP with allowlist + SIP guards
- [ ] `resume_process`: SIGCONT with PID identity verification
- [ ] `get_system_resources`: full system health snapshot
- [ ] `clear_caches`: 6 cache targets with dry-run default
- [ ] `allowlist.yaml` with macOS system processes + communication apps
- [ ] Resource monitor daemon with 60s polling + idle detection
- [ ] launchd plist for daemon lifecycle
- [ ] Safety test: attempt to suspend protected process, verify blocked

**Depends on:** Milestone 1

---

### Milestone 6: Cloud Sync
**Deliverable:** GCS sync + git auto-snapshots working on schedule

**Definition of Done:**
- [ ] `sync_to_gcs`: rclone copy with bandwidth limiting
- [ ] `sync_from_gcs`: additive-only download
- [ ] `commit_and_push`: auto-snapshot to wip branches only
- [ ] `sync_status`: per-target diff summary
- [ ] GCS auth via macOS Keychain (not plaintext)
- [ ] `sync_targets.yaml` with sample GCS + git configs
- [ ] launchd plist for hourly GCS sync + 4h git snapshots
- [ ] Sync test: rclone dry-run to GCS, verify diff output

**Depends on:** Milestone 1

---

### Milestone 7: Polish + Autonomous Mode
**Deliverable:** Scheduled autonomous runs, notifications, comprehensive tests

**Definition of Done:**
- [ ] `claude -p` wrapper script for autonomous scheduled runs
- [ ] Weekly digest generation ("Here's what Smart Desk did this week")
- [ ] macOS notifications for all daemon actions
- [ ] End-to-end test: conversational flow through organize + search + sync
- [ ] All MCP servers have 80%+ test coverage
- [ ] Documentation: README, setup guide, config examples
- [ ] All launchd plists validated and tested

**Depends on:** All previous milestones

---

## 7. Project Setup & Tooling

### 7.1 Prerequisites
- Python >= 3.12
- uv >= 0.4 (Python package manager)
- Ollama (for local embeddings — optional, degrades gracefully)
- rclone (for GCS sync — install via Homebrew)
- macOS 14+ (Sonoma — for Apple Vision OCR framework)

### 7.2 Quick Start
```bash
git clone <repo-url>
cd smart-desk
cp .env.example .env
uv sync                        # Install all dependencies
uv run pytest                  # Run tests
```

### 7.3 Environment Variables
| Variable | Required | Description | Example |
|----------|----------|-------------|---------|
| SMART_DESK_HOME | No | Data directory | `~/.smart-desk` (default) |
| OLLAMA_HOST | No | Ollama API endpoint | `http://localhost:11434` (default) |
| RCLONE_CONFIG | No | rclone config path | `~/.config/rclone/rclone.conf` (default) |

Sensitive credentials (GCS service account key) are stored in macOS Keychain, not in environment variables.

### 7.4 Available Scripts
| Command | Description |
|---------|-------------|
| `uv run pytest` | Run all unit + integration tests |
| `uv run pytest --cov` | Run tests with coverage report |
| `uv run ruff check src/` | Lint with ruff |
| `uv run mypy src/` | Type checking |
| `uv run python -m src.mcp_servers.audit_mcp.server` | Start audit-mcp server |
| `uv run python -m src.daemons.downloads_watcher` | Start downloads watcher |
| `uv run python -m src.daemons.resource_monitor` | Start resource monitor |

### 7.5 Key Dependencies
| Package | Purpose | Why This One |
|---------|---------|-------------|
| `psutil` | Process/system monitoring | Definitive Python system lib, cross-platform |
| `watchdog` | FSEvents file watcher | Battle-tested, actively maintained |
| `chromadb` | Vector store | Embedded mode (no server), persists to disk |
| `llama-index` | RAG pipeline | Best OSS RAG framework for Python |
| `pdfminer.six` | PDF text extraction | Pure Python, no external deps |
| `python-docx` | DOCX text extraction | Standard library for Word docs |
| `pyobjc-framework-Vision` | macOS OCR | On-device, no API key needed |
| `xattr` | macOS extended attributes | Source URL reading for download routing |
| `pyyaml` | YAML config parsing | Standard YAML library |
| `pydantic` | Data validation + models | Input validation at MCP boundaries |
| `mcp` | MCP server SDK | Official Model Context Protocol Python SDK |
| `ruff` | Linting + formatting | Fast, replaces flake8 + black + isort |
| `mypy` | Type checking | Standard Python type checker |
| `pytest` | Testing | Standard Python test framework |

### 7.6 MCP Server Registration

Each server is registered in the Claude Code MCP config:

```json
// ~/.claude/mcp.json (or project .claude/mcp.json)
{
  "mcpServers": {
    "audit-mcp": {
      "command": "uv",
      "args": ["run", "--directory", "/Users/caleb/smart-desk", "python", "-m", "src.mcp_servers.audit_mcp.server"]
    },
    "filesystem-mcp": {
      "command": "uv",
      "args": ["run", "--directory", "/Users/caleb/smart-desk", "python", "-m", "src.mcp_servers.filesystem_mcp.server"]
    },
    "process-mcp": {
      "command": "uv",
      "args": ["run", "--directory", "/Users/caleb/smart-desk", "python", "-m", "src.mcp_servers.process_mcp.server"]
    },
    "sync-mcp": {
      "command": "uv",
      "args": ["run", "--directory", "/Users/caleb/smart-desk", "python", "-m", "src.mcp_servers.sync_mcp.server"]
    },
    "rag-search-mcp": {
      "command": "uv",
      "args": ["run", "--directory", "/Users/caleb/smart-desk", "python", "-m", "src.mcp_servers.rag_search_mcp.server"]
    }
  }
}
```

### 7.7 launchd Installation

```bash
# Copy plists to LaunchAgents
cp launchd/com.smartdesk.*.plist ~/Library/LaunchAgents/

# Load daemons
launchctl load ~/Library/LaunchAgents/com.smartdesk.downloads.plist
launchctl load ~/Library/LaunchAgents/com.smartdesk.resources.plist
launchctl load ~/Library/LaunchAgents/com.smartdesk.sync.plist

# Verify running
launchctl list | grep smartdesk
```

---

## 8. Risks & Mitigations (Implementation-Level)

| Risk | Severity | Mitigation | Verification |
|------|----------|------------|-------------|
| SIGSTOP on wrong process hangs macOS | HIGH | Mandatory allowlist checked before every SIGSTOP. SIP `EPERM` handled gracefully. PID identity verified via `create_time`. | Safety test: attempt suspend on every allowlisted process name |
| File move during iCloud/Dropbox sync | HIGH | Check `com.apple.cloud-docs.syncing` xattr before move. Skip files with active sync. | Integration test: mock xattr, verify skip |
| rclone `sync` deletes remote files | HIGH | Default to `copy`. `sync` mode requires agent to confirm with user. | Unit test: verify `sync` triggers confirmation prompt |
| Partial file reads on in-progress downloads | MEDIUM | 2s debounce after FSEvent + `lsof` check for open handles. Skip `.part`/`.crdownload`. | Integration test: create temp file, verify debounce |
| ChromaDB index corruption on crash | MEDIUM | ChromaDB uses SQLite under the hood — WAL mode provides crash recovery. Periodic backup of ChromaDB dir. | Recovery test: kill indexing mid-write, verify read still works |
| PID reuse causes SIGCONT on wrong process | MEDIUM | Store `create_time` alongside PID. Verify identity before SIGCONT. Clean stale entries. | Unit test: mock PID reuse scenario |
| Context window blow-up on large directories | MEDIUM | `scan_directory` paginates (100 files/page). `find_duplicates` returns summary counts. | Load test: scan directory with 10K files |
| macOS Keychain access denied | LOW | Prompt user to authorize on first run. Fall back to env var if Keychain unavailable. | Manual test: revoke Keychain access, verify fallback |

---

*Design document generated for Smart Desk. All diagrams are Mermaid-compatible and render in GitHub, VS Code, and most markdown viewers.*
