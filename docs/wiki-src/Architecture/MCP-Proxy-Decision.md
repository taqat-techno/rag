# Architecture: MCP Proxy Decision

| | |
|---|---|
| **Owner** | TBD (proposed: eng lead) |
| **Last validated against version** | 3.5.3 |
| **Last reviewed** | 2026-12-07 |
| **Related decisions** | `docs/decisions.md` — Decision 7 (MCP proxy mode), Decision 1 (single-process) |

## Context

Claude CLI spawns the MCP server per-session. If the MCP server opened Qdrant directly on every launch it would (a) conflict with a running service via the single-process invariant and (b) add 5-10 s to every Claude session via encoder cold-start. The proxy decision is the mechanism that avoids both problems.

## Decision link

- `docs/decisions.md` — MCP proxy mode.
- [Single-Process Invariant](Core-Concepts-Single-Process-Invariant).

## Diagram

```mermaid
flowchart TD
    Boot([MCP server starts]) --> Init["_initialize():<br/>load Settings, register tools<br/>mode = pending<br/>no network, no model"]
    Init --> Call([First tool call])
    Call --> Probe["_resolve_mode():<br/>GET service_host:service_port/health<br/>timeout 1s"]
    Probe --> OK{200 OK?}
    OK -- yes --> Proxy["Proxy mode:<br/>httpx client to the service<br/>no encoder, no Qdrant"]
    OK -- no --> B{"storage_backend?"}
    B -- embedded --> Direct["Direct mode:<br/>load encoder (5-10s)<br/>open embedded store per tool call"]
    B -- managed / external --> Down["service_down:<br/>no model loaded<br/>re-probe on later calls (every 2s at most)"]
    Down -. service comes up .-> Proxy
    Proxy --> ToolsP[Tool calls forward via HTTP]
    Direct --> ToolsD[Tool calls execute locally]
```

## Walkthrough

1. **Initialization does no I/O.** `_initialize()` loads settings, builds the ops state and registers tools, then sets the mode to `pending`. It does not probe the service or load the model, so the client's handshake is answered immediately (until 3.5.2 it probed twice with 2 s timeouts and could load the model before answering).

2. **Mode is decided on the first tool call.** Every tool calls `_resolve_mode()`, which makes one HTTP `GET /health` with a 1 s timeout.

3. **Proxy mode.** On a `200`, the server stores an `httpx` client for the service (connect 5 s, read 120 s) carrying the client-profile header when one is configured. It never loads the encoder or opens Qdrant.

4. **Direct mode (embedded only).** If the probe fails and `storage_backend` is `embedded`, the server loads the encoder for the session and opens the embedded store for each tool call. Write tools refuse outside proxy mode.

5. **Service-down mode (managed / external).** If the probe fails and the store is reachable only through the service, the server loads nothing and returns a "service is not running" error. Later calls re-probe (at most every 2 s), so a service started after the client connected is picked up without restarting the session.

6. **Proxy and direct are final for the session.** There is no switch out of `proxy` or `direct`. If the service dies mid-session while the MCP is in proxy mode, tool calls start failing — the MCP will not "take over" direct Qdrant access, because doing so would violate the single-process invariant if the service restarts.

7. **Tool routing.** Retrieval tools (`search_knowledge_base`, `search_project_context`, `find_definition`, `list_projects`, `index_status`) branch on the resolved mode. Optional tools are registered only if enabled in the admin panel's MCP Tool Access settings.

## Code paths

- `src/ragtools/integration/mcp_server.py:_initialize` — startup without I/O.
- `src/ragtools/integration/mcp_server.py:_resolve_mode` — probe + mode selection.
- `src/ragtools/integration/mcp_server.py:_enter_proxy_mode` / `_enter_direct_mode` / `_enter_service_down`.
- `src/ragtools/integration/mcp_server.py:_proxy_search` and the `_direct_*` helpers.

## Edge cases

- **Service starting at the first tool call.** The probe gets no `200`. With the embedded backend the MCP enters direct mode for the rest of the session and can collide with the service's lock once it finishes starting. Mitigation: start the service before launching Claude CLI. With managed/external storage the MCP enters `service_down` and picks the service up on a later call.
- **Port reachable but returns non-200** (e.g. a different listener on the service port): probe fails, same branches as above. See [Port 21420 In Use](Runbooks-Port-21420-In-Use).

## Invariants

- Startup never blocks on the network or on model loading.
- Once in `proxy` or `direct`, an MCP session never switches modes.
- In proxy mode the MCP server never opens Qdrant.
- Direct mode exists only for the embedded backend.
