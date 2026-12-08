# Runbook: Qdrant Lock Contention

| | |
|---|---|
| **Owner** | TBD |
| **Last validated against version** | 3.5.3 |
| **Last reviewed** | 2026-12-07 |
| **Related failure codes** | TBD — see [Known Failure Codes](Reference-Known-Failure-Codes) |
| **Status** | Draft |

Scope: this runbook applies to the **`embedded`** storage backend only (`QdrantClient(path=...)`, an exclusive file lock on `{data_dir}/qdrant/.lock`). The `managed` and `external` backends run a Qdrant server that accepts concurrent clients, so there is no directory lock to contend for; check `rag storage show` or `/health` → `storage_backend` first.

## Symptom

One or more of:
- An error containing `Storage folder ... is already accessed by another instance of Qdrant client` (raised by qdrant-client's local mode).
- Service start fails with that error.
- `rag search` / `rag rebuild` run while the service is not answering fail with the same error (their direct paths open the store; `rag status` and `rag projects` read only the state DB).
- `rag doctor` shows **Collection NOT FOUND — no routed collection could be read: Storage folder ... already accessed** while the embedded service is running. Expected: `rag doctor` opens the store directly even when the service is up, so with the service holding the lock this row cannot succeed.
- The MCP server in direct mode reports `Failed to initialize RAG server: ...` pointing at Qdrant.
- Searches return inconsistent results — possible silent corruption from a past violation.

## Quick check

```
rag service status
```
If the service is **running**, then by definition Qdrant is locked by the service — that is correct operation. Do not open Qdrant from another process; use the HTTP API / CLI dual-mode instead.

## Diagnostic commands

| Command | What it tells you |
|---|---|
| `rag service status` | Is the service the legitimate lock holder |
| `tasklist /FI "IMAGENAME eq rag.exe"` (Windows) or `ps aux \| grep rag` (Unix) | Any other Reg processes alive — including `rag-mcp` / `rag serve` sessions |
| `type {data_dir}\service.pid` / `supervisor.pid` | PIDs claimed by the service and its supervisor |
| `dir {data_dir}\qdrant\` | Qdrant storage files. The `.lock` file is always present and is not evidence of anything — the lock is an OS file lock held by a live process |

## Root causes

Ordered by frequency:

1. **Service is running and something else opened the store directly.** Not a bug — a workflow error. A CLI command took its direct path (service probe timed out after 1 s, or the command always opens the store, like `rag doctor`'s Collection row) while the service holds the lock. `rag index` and `rag watch` never open the store directly; they require the service.
2. **An MCP session in direct mode holds the lock.** A Claude session whose `rag-mcp` / `rag serve` found no service on its first tool call opened the embedded store in-process and keeps it for the whole session — the service then cannot start.
3. **Two services running.** Two launches against the same data dir — second one fails on the lock.
4. **A "stale" lock that is really a live process.** The lock is released by the OS when its holder exits, so it cannot outlive a crashed process. If the error persists, some process (an orphaned `rag.exe`, a Python shell, a direct-mode MCP session) is still alive and holding it.
5. **External Qdrant viewer / script.** A standalone tool opened `data/qdrant/` for inspection.
6. **Silent corruption evidence.** Rare. Past violation produced inconsistent segments; manifests as missing or duplicated points. Detect with `rag doctor` (scale warning or collection-not-found).

## Fix procedure

### If cause = service running, direct mode tried
1. Do not fight it. Use the dual-mode CLI: `rag search`, `rag status`, `rag rebuild`, `rag projects` all route through the service when it answers `/health`.
2. For commands that require the service (`rag index`, `rag watch`), the service must run — this is by design. See [Add a New Command § Pattern A](Development-SOPs-Commands-Add-a-New-Command#pattern-a--service-required-no-direct-fallback).
3. Ignore `rag doctor`'s Collection row while the embedded service is running; use `rag status` (service path) for counts.

### If cause = direct-mode MCP session
Close the Claude session(s), start the service with `rag service start`, then reopen them — with the service up, the MCP server enters proxy mode and never opens the store.

### If cause = two services
1. `rag service status` on each host.
2. Stop the unwanted one: `rag service stop`.
3. Only one service per data directory — ever. See [Single-Process Invariant](Core-Concepts-Single-Process-Invariant).

### If cause = "stale" lock
1. Find the live holder: `tasklist /FI "IMAGENAME eq rag.exe"` (Windows) or `ps aux | grep rag`; also check Python processes and open Claude sessions.
2. Stop it (`rag service stop` for the service; close the session or shell otherwise).
3. Do not delete `data/qdrant/.lock` — deleting the file does not release an OS lock, and qdrant-client recreates it on the next open. PID files with a dead PID are cleaned automatically by `rag service start` / `status`.
4. Retry `rag service start`.

### If cause = external Qdrant viewer
Close it. Do not open Reg's Qdrant storage from unrelated tools while Reg might use it.

### If cause = silent corruption suspected
1. Run `rag doctor` — scale warnings, missing collection, or anomalous counts are signals.
2. Escalate to [Soft Reset](Operational-SOPs-Repair-Soft-Reset); escalate further to [Data Reset](Operational-SOPs-Repair-Data-Reset) if soft does not fix it.
3. Do not try to "repair" the Qdrant segments by hand.

## Verification

- `rag service status` shows a single running service on the expected port.
- With the service running: `rag status` shows plausible counts. With the service stopped: `rag doctor` shows Collection OK with a plausible points count.
- Direct-mode commands that **should** work (search with service down) open and release cleanly.

## Escalation

Capture:
- `rag service status`, `rag doctor`, `rag version`.
- PID file contents and `tasklist` / `ps` output for Reg processes.
- Directory listing of `{data_dir}/qdrant/`.
- Last 50 lines of `service.log`.

## Related
- Core concept: [Single-Process Invariant](Core-Concepts-Single-Process-Invariant).
- Architecture: [Service Lifecycle](Architecture-Service-Lifecycle), [CLI Dual-Mode](Architecture-CLI-Dual-Mode).
- SOP: [Repair Broken Installation](Operational-SOPs-Repair-Repair-Broken-Installation).
