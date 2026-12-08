# Single-Process Invariant

| | |
|---|---|
| **Owner** | TBD (proposed: eng lead) |
| **Last validated against version** | 3.5.3 |
| **Last reviewed** | 2026-12-07 |
| **Related decision** | `docs/decisions.md` — Decision 1 (single-process model), Decision 19 (managed-engine ownership) |

## The rule

**Only one process at a time may own the vector store.**

With the default embedded engine, Qdrant's local mode (`QdrantClient(path=<data_dir>/qdrant)`) takes an exclusive lock on the storage directory. A second process that tries to open the same path will fail — or, worse, silently corrupt state. This is the most important operational constraint in Reg.

With the `managed` or `external` engine, a Qdrant server holds the files and accepts concurrent clients, but the rule still holds at the product level: the service is the only ragtools process that writes the index, and other surfaces reach the store only through the service.

## Who owns the store

| Situation | Owner |
|---|---|
| Service running | The service process (via `QdrantOwner`). With `managed`, the service also owns the `qdrant.exe` child. |
| Service not running, embedded, CLI command in flight | The CLI process, transiently, for the duration of that one command. |
| Service not running, embedded, MCP direct mode | The MCP server process, transiently, for each tool call (the encoder stays loaded for the session). |
| Service not running, managed or external | Nobody — CLI direct paths cannot reach the store (`rag rebuild` refuses explicitly) and the MCP server reports that the service is required. |

## What everything else does

All other clients reach Qdrant by going through the service over HTTP instead of opening Qdrant themselves:

```mermaid
flowchart LR
    CLI["rag (CLI)"] -->|probe /health| S[(Service<br/>127.0.0.1:21420 / 21421 dev)]
    MCP["rag-mcp (Claude CLI)"] -->|probe /health| S
    Admin["Admin panel<br/>htmx + Jinja2"] --> S
    S --> Q[(Vector store<br/>embedded / managed / external)]
    CLI -.fallback if no service, embedded only.-> Q
    MCP -.fallback if no service, embedded only.-> Q
```

- **CLI** probes `/health` per command, forwards over HTTP if alive, falls back to the embedded store if not. `rag index` and `rag watch` require the service. See [CLI Dual-Mode](Architecture-CLI-Dual-Mode).
- **MCP server** probes on its first tool call; once in proxy or direct mode it stays there for the session. See [MCP Proxy Decision](Architecture-MCP-Proxy-Decision).
- **Admin panel** always goes via the service (the admin panel *is* the service).

## How violation shows up

- Second process gets a lock error on startup (Qdrant storage already open).
- Or, worse, both processes appear to open it and the store silently corrupts.
- Symptoms include missing or duplicated points, failed upserts, and inconsistent search results.

See [Qdrant Lock Contention](Runbooks-Qdrant-Lock-Contention).

## Do not

- Run the offline `rag rebuild` (service stopped) while Claude CLI has an active MCP session in direct mode.
- Open `<data_dir>/qdrant/` with an external Qdrant client or viewer.
- Point a second managed ragtools instance at the default engine ports; a deliberate secondary must set both non-default `qdrant_http_port`/`qdrant_grpc_port` and an explicit `instance_id`.
- Copy a live data directory to a second machine and run both against it.

## Do

- Start the service once (`rag service start`) and let everything else go through it.
- Check `rag service status` before any direct-mode operation.
- When repairing, stop the service first (`rag service stop`), then run repair tools, then restart.

## Related

- [Service Lifecycle](Architecture-Service-Lifecycle).
- [CLI Dual-Mode](Architecture-CLI-Dual-Mode).
- [MCP Proxy Decision](Architecture-MCP-Proxy-Decision).
- [Qdrant Lock Contention](Runbooks-Qdrant-Lock-Contention).

## Code paths

- `src/ragtools/service/owner.py` — `QdrantOwner` singleton + `threading.RLock` + index mutex.
- `src/ragtools/config.py` — `Settings.get_qdrant_client`.
- `src/ragtools/storage.py` — `resolve_backend` (embedded / managed / external clients).
- `src/ragtools/service/engine_ownership.py` — proof that a managed engine is this installation's.
