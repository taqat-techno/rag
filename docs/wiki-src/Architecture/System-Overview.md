# Architecture: System Overview

| | |
|---|---|
| **Owner** | TBD (proposed: eng lead) |
| **Last validated against version** | 3.5.3 |
| **Last reviewed** | 2026-12-07 |
| **Related decisions** | `docs/decisions.md` — Decision 1 (single-process Qdrant), 6 (htmx admin), 7 (MCP proxy), 14 (CLI dual-mode), 19 (managed-engine ownership), 22 (engine lifecycle) |

## Context

Reg is several cooperating surfaces — the CLI, the MCP server, the admin panel and the tray — around one service process that owns the vector store. This page is the canonical component map that every other architecture page refers back to. If you only read one architecture page, read this one.

## Decision link

See [Architecture Decisions](Standards-and-Governance-Architecture-Decisions) — rendered index of `docs/decisions.md`.

## Diagram

```mermaid
flowchart TB
    subgraph Clients
        CLI["rag (Typer CLI)"]
        MCP["rag-mcp (MCP server)"]
        Browser["Browser → admin panel"]
        Tray["Tray app<br/>polls /health"]
    end

    Sup["Supervisor<br/>respawns the service on crash"]

    subgraph ServiceProcess["Service process (127.0.0.1:21420 installed / 21421 dev)"]
        API["FastAPI routes /api/*<br/>Host/Origin checks"]
        Panel["htmx + Jinja2 admin pages"]
        Owner["QdrantOwner<br/>encoder + client + RLock"]
        Router["CollectionRouter<br/>which collection(s)"]
        Watch["Watcher daemon thread<br/>watchfiles"]
        Jobs["Job worker + maintenance"]
        API --> Owner
        Panel --> Owner
        Watch --> Owner
        Jobs --> Owner
        Owner --> Router
    end

    Sup --> ServiceProcess
    CLI -->|"HTTP if up"| API
    MCP -->|"HTTP if up"| API
    Browser --> Panel
    Tray --> API

    subgraph Engine["Vector store (storage_backend)"]
        Q[("embedded: in-process, data/qdrant<br/>managed: qdrant.exe 1.15.5 on 21500/21501<br/>external: storage_url")]
    end

    subgraph Storage["Data directory"]
        DB[("SQLite: index_state.db, runtime.db,<br/>registry.db + frameworks.db (per_project)")]
        Logs[("logs/: service.log, service.stdout.log,<br/>qdrant.log")]
    end

    Owner --> Q
    Owner --> DB
    ServiceProcess --> Logs
    CLI -. "direct fallback (embedded only)" .-> Q
    MCP -. "direct fallback (embedded only)" .-> Q

    Config[("Config:<br/>env > TOML (RAG_CONFIG_PATH or app-dir config.toml<br/>or ./ragtools.toml) > .env > defaults")]
    Config -. startup .-> ServiceProcess
    Config -. per command .-> CLI
    Config -. startup .-> MCP
```

## Walkthrough

1. **Config resolves first.** Every surface resolves config before doing anything else; writers (service, CLI, supervisor) first migrate the file to the current schema. See [Configuration Resolution](Architecture-Configuration-Resolution-Flow).

2. **The service is the sole store owner when running.** The CLI probes `/health` per command; the MCP server probes on its first tool call. On success they go via HTTP; on failure they open an **embedded** store themselves transiently. A managed or external store is reachable only through the service. See [Single-Process Invariant](Core-Concepts-Single-Process-Invariant), [CLI Dual-Mode](Architecture-CLI-Dual-Mode), [MCP Proxy Decision](Architecture-MCP-Proxy-Decision).

3. **The storage engine is configurable.** `storage_backend` = `embedded` (default, in-process), `managed` (the service supervises a pinned `qdrant.exe` on 127.0.0.1, falling back to embedded with the reason on `/health` if it cannot), or `external` (a server at `storage_url`).

4. **The collection layout is configurable.** `collection_strategy` = `shared` (default: one `markdown_kb` collection, projects isolated by a `project_id` payload filter) or `per_project` (one `proj_<uuid>` collection per project plus shared `fw_*` corpora for shared dependencies). `CollectionRouter` is the one place that decides which collection a call touches. See [Project Model](Core-Concepts-Project-Model).

5. **QdrantOwner serializes Qdrant and encoder access.** API routes, admin-panel views, the job worker and the watcher thread all go through the same singleton with a `threading.RLock`; a separate index mutex allows one indexing run at a time.

6. **The watcher lives inside the service.** It's a daemon thread, not a subprocess, so it shares the owner with HTTP handlers. See [Watcher Flow](Architecture-Watcher-Flow).

7. **Admin panel is not a separate process.** htmx + Jinja2 templates served by the same FastAPI app. No npm, no React.

8. **The HTTP API is localhost-only.** It binds `service_host` (default `127.0.0.1`), refuses requests addressed to a non-loopback `Host` (unless listed in `allowed_hosts`) and writes carrying another site's `Origin`. Restricted MCP clients are scoped by client profiles; the default (no profile) is the owner.

## Code paths

- `src/ragtools/cli.py` — Typer entry + `_probe_service` + dual-mode dispatch.
- `src/ragtools/integration/mcp_server.py` — MCP mode resolution, proxy/direct/service_down.
- `src/ragtools/service/run.py` — service main.
- `src/ragtools/service/app.py` — lifespan, managed engine start, app factory.
- `src/ragtools/service/routes.py` — HTTP API; `src/ragtools/service/pages.py` — admin pages.
- `src/ragtools/service/hostcheck.py` — Host/Origin checks.
- `src/ragtools/service/owner.py` — `QdrantOwner`.
- `src/ragtools/collection_router.py` — `CollectionRouter`.
- `src/ragtools/storage.py`, `src/ragtools/service/managed_qdrant.py`, `src/ragtools/service/engine_lifecycle.py` — storage engines.
- `src/ragtools/service/watcher_thread.py` — watcher daemon.
- `src/ragtools/service/supervisor.py` — supervisor.
- `src/ragtools/config.py` — config and path resolution.

## Edge cases

- **Two CLI processes concurrently when the service is down (embedded).** Both will try to open Qdrant; one wins the lock, the other errors. See [Qdrant Lock Contention](Runbooks-Qdrant-Lock-Contention).
- **MCP and CLI both in direct mode.** Same failure class. Guidance: start the service.
- **Service port already bound** (21420 installed or 21421 dev). Service fails to start; `/health` probes by CLI/MCP fail and they fall back (embedded) or report the service as down (managed/external). See [Port 21420 In Use](Runbooks-Port-21420-In-Use).

## Invariants

- Only one process at a time holds the embedded store's lock.
- The service, when running, is the only process that writes the index.
- Every surface resolves config through the same precedence chain.
- `QdrantOwner` is the only object in the service that touches Qdrant.
- Which collection(s) a call touches is decided only by `CollectionRouter`.
