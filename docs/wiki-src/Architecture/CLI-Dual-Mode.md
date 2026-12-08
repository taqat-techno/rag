# Architecture: CLI Dual-Mode

| | |
|---|---|
| **Owner** | TBD (proposed: eng lead) |
| **Last validated against version** | 3.5.3 |
| **Last reviewed** | 2026-12-07 |
| **Related decisions** | `docs/decisions.md` — Decision 14 (CLI dual-mode), Decision 1 (single-process) |

## Context

CLI users should not have to think about whether the service is running. Commands that read Qdrant route around it: if the service is up, go through its HTTP API; if not, some commands open the store directly for the command's duration. Commands that write the index (`rag index`, `rag watch`) require the service.

## Decision link

- `docs/decisions.md` — CLI dual-mode.
- [Single-Process Invariant](Core-Concepts-Single-Process-Invariant).

## Diagram

```mermaid
flowchart TD
    Cmd(["User runs rag search q -p proj"]) --> Probe["_probe_service():<br/>GET service_host:service_port/health<br/>timeout 1s"]
    Probe --> OK{200 OK?}
    OK -- yes --> Fwd["Forward via httpx<br/>GET /api/search"]
    OK -- no --> Direct["Direct fallback:<br/>load encoder<br/>open store via storage backend<br/>route via CollectionRouter<br/>run query, close"]
    Fwd --> Out[Return results]
    Direct --> Out
```

## Walkthrough

1. **Entry.** Every service-aware command begins with `settings = _get_settings()`, which first runs `bootstrap.ensure_config_current_once()` (config schema migration) and then builds `Settings()`.

2. **Probe.** `_probe_service(settings)` makes a 1-second HTTP `GET` to `/health` on `settings.service_host:settings.service_port`. It swallows exceptions — a failure here is a signal, not a crash. Only a `200` counts as "up".

3. **Forward.** On probe success, the command calls the matching `/api/*` endpoint using `httpx` and prints the response. The command never opens Qdrant.

4. **Direct fallback.** On probe failure, commands that have a direct path load what they need (state DB, or encoder + store) for that one command and release it before returning. The store is opened through the configured storage backend, so a direct path is only meaningful for `storage_backend = "embedded"`; a `managed` or `external` store is reachable only through the service.

## Affected vs non-affected commands

| Command | Dual-mode? | Notes |
|---|---|---|
| `rag search` | Yes | Service: `GET /api/search`. The service refuses an unscoped search with `422 SCOPE_UNRESOLVED`; the CLI prints the available projects and exits `2` — pass `-p`. Direct: encoder + store, routed through `CollectionRouter`. |
| `rag index` | **Service required** | Exits with "Service is not running" if the probe fails. Via the service, `POST /api/index` enqueues a job and the CLI polls `GET /api/jobs/{job_id}` until it finishes. |
| `rag status` | Yes | HTTP `/api/status` or direct read of `index_state.db`. |
| `rag projects` | Yes | HTTP `/api/projects` or direct read of `index_state.db`. |
| `rag rebuild` | Yes | Service: `POST /api/rebuild` (a `409` refusal is printed and exits `2`). Direct: embedded backend only — refuses for `managed`/`external`, checks the destructive-operation gate, deletes `qdrant_path` and `state_db`, then re-indexes. |
| `rag watch` | **Service required** | Calls `POST /api/watcher/start`; the watcher lives in the service. |
| `rag project list / add / remove / enable / disable / mode` | Yes | HTTP `/api/projects*` or a direct edit of the TOML config. |
| `rag usage` | Yes | HTTP `/api/usage` or a direct read of `runtime.db`. |
| `rag service start / stop / status / run / supervise / install / uninstall` | No | Manage the service itself. |
| `rag doctor` | No | Local diagnostic; probes the service and reads its watcher status when it is up. |
| `rag serve` | No | Starts the MCP server (stdio). |
| `rag version` | No | Pure local. |
| `rag ignore list / test` | No | Pure local; reads `.ragignore` + config. `--project <id>` uses that project's folder and its own patterns, as the scanner does. |

## Code paths

- `src/ragtools/cli.py` — `_probe_service`, `_service_url`, dual-mode pattern per command.
- `src/ragtools/service/routes.py` — matching `/api/*` endpoints.
- `src/ragtools/storage.py` — `resolve_backend`, used by the direct paths.

## Edge cases

- **Service starting** — until startup finishes the probe gets no `200`, so the CLI falls back to direct. With the embedded backend that can collide with the service's lock once it finishes starting. Recommendation: wait, or check `rag service status`.
- **Managed or external storage with the service down** — the direct path cannot reach the store; `rag rebuild` refuses explicitly, other direct paths fail. Start the service.
- **Firewall blocks localhost** — probe times out; direct fallback kicks in; works if the embedded store's lock is free.
- **Service port is resolved from `Settings.service_port`**, not hardcoded: default is 21420 (installed) or 21421 (dev/source). `RAG_SERVICE_PORT` or `[service].port` in the TOML config override the default. The CLI and MCP probes both read the same `Settings` object, so CLI and service agree as long as they see the same config.

## Invariants

- A probe failure never causes the command to fail by itself; it triggers fallback, or a clear "service required" exit for commands that have no direct path.
- The direct fallback releases the store before the command returns.
- The CLI never keeps Qdrant open across commands.
