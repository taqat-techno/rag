# Runbook: MCP Server Fails to Load

| | |
|---|---|
| **Owner** | TBD |
| **Last validated against version** | 3.5.3 |
| **Last reviewed** | 2026-12-07 |
| **Related failure codes** | TBD — see [Known Failure Codes](Reference-Known-Failure-Codes) |
| **Status** | Draft |

Note: the target wiki IA lists "Plugin Fails to Load" — Reg has no plugin system (see [Q-5](Development-SOPs-Documentation-Open-Questions)). The MCP server is the integration surface that actually exists, so this runbook owns that slot.

## Symptom

- Claude CLI does not show Reg MCP tools. The six core tools are always registered: `search_knowledge_base`, `search_project_context`, `find_definition`, `secret_audit`, `list_projects`, `index_status`. Optional tools appear only if enabled (see root cause 7).
- The MCP server crashes on startup.
- MCP tool calls return `[RAG ERROR]` strings for reasons other than a genuine search miss.
- The first tool call of a session is slow (5-10 s) and then still fails. Since v3.5.2 the server answers the client handshake without any network I/O or model load; proxy/direct mode is decided on the **first tool call**, so that is where slowness now shows.

## Quick check

Dev / pip install — confirm the entry point resolves (do not run `rag-mcp --help`: it takes no arguments and starts the stdio server):
```
where rag-mcp      (Windows)
which rag-mcp      (macOS / Linux)
```
Installed (packaged) builds have no `rag-mcp` executable; the MCP command is `rag.exe serve` from the install directory. If the configured command is not found, the Claude CLI will never launch it.

Verify Claude Code sees the server: in Claude Code, list available tools and look for `search_knowledge_base`.

Fetch the canonical MCP config from the service (if running):
```
curl http://127.0.0.1:21420/api/mcp-config
```
Compare to your `.mcp.json`.

## Diagnostic commands

| Command | What it tells you |
|---|---|
| `rag version` | The binary runs at all; version reported |
| `rag-mcp` (directly) | Launches stdio transport — should print nothing to stdout, logs to stderr (level WARNING) |
| `rag doctor` | Service state, Qdrant collection state, deps |
| `curl http://127.0.0.1:<port>/health` | Whether the probe can succeed (1 s timeout; 200 = proxy mode) |
| `rag serve` | Same as `rag-mcp`, but via CLI (prints a banner to stderr first) |

## Root causes

1. **`rag-mcp` not on PATH.** Dev install: venv not active. Installed: there is no `rag-mcp`; the config must call `rag.exe serve`.
2. **Malformed `.mcp.json`.** Typo, missing comma, wrong command, wrong args.
3. **Frozen-exe path wrong in `.mcp.json`.** Installed-mode config points at a non-existent or renamed `rag.exe`.
4. **Service down on a managed / external storage backend.** With `storage_backend` = `managed` or `external` the store is reachable only through the service, so the server enters `service_down` mode and every core tool returns a "The RAG service is not running ... start it with `rag service start`" error. It re-probes at most every 2 s, so starting the service fixes the session without a restart.
5. **Service down and direct mode failed (embedded backend only).** Direct mode loads the encoder and opens the embedded store in-process; it fails if the encoder cannot load or the store is locked by another process (see [Qdrant Lock Contention](Runbooks-Qdrant-Lock-Contention)).
6. **Collection never created (embedded, direct mode).** No index yet; direct mode returns `Knowledge base not initialized` or `No indexed collection found (expected ...)`.
7. **Optional tool missing.** Optional tools are registered only if enabled in the admin panel's MCP Tool Access card (`mcp_tools` setting). Registration happens once at MCP startup, so a change needs a new MCP session.
8. **Client profile refuses the call.** When `RAG_CLIENT_PROFILE` is set, tools outside that profile's capabilities are refused at call time; a profile id that does not exist fails closed.
9. **Dev and installed configs collide.** Both `ragtools` and `ragtools-dev` servers defined; Claude CLI uses one and you expect the other.

## Fix procedure

### If cause = `rag-mcp` not on PATH
- Dev: activate venv (`source .venv/bin/activate` or Windows equivalent).
- Installed: use the `rag.exe serve` entry from `/api/mcp-config` (below). If `rag` itself is not found in a new terminal, the install directory (`{autopf}\RAGTools`: `%LOCALAPPDATA%\Programs\RAGTools` for the default per-user install, `Program Files\RAGTools` for an all-users install) is not on PATH — repair the install.

### If cause = malformed `.mcp.json`
1. Get a known-good config from the service: `curl http://127.0.0.1:21420/api/mcp-config`.
2. Replace the Reg section in your `.mcp.json` with the `config.mcpServers` value.
3. Restart Claude CLI.

### If cause = frozen-exe path wrong
Same as above — always fetch from `/api/mcp-config`. The service auto-detects the right binary location.

### If cause = service down (managed / external) or direct mode failed (embedded)
1. Start the service: `rag service start`. The next tool call re-probes and enters proxy mode — no Claude restart needed.
2. If the service cannot start, go to [Service Fails to Start](Runbooks-Service-Fails-to-Start).

### If cause = collection never created
`rag index` runs only through the service (it takes no path argument; it indexes the configured projects):
```
rag service start
rag index
```

### If cause = optional tool missing
Enable it in the admin panel's MCP Tool Access card, then start a new Claude session so the MCP server re-registers its tools.

### If cause = client profile refusal
Check `rag client show <id>` for the profile named by `RAG_CLIENT_PROFILE`, or unset the variable to run as the owner (all tools).

### If cause = dev + installed collision
Pick one. For Claude Code contexts, use the installed `ragtools` entry. For local dev, use the `ragtools-dev` entry the dev service emits; a source checkout already defaults to port 21421 (`RAG_SERVICE_PORT` overrides it).

## Verification

- Claude CLI lists the six core tools (`search_knowledge_base`, `search_project_context`, `find_definition`, `secret_audit`, `list_projects`, `index_status`) in its tool catalog.
- `index_status()` from Claude returns `[RAG STATUS] Knowledge base is ready ...` (proxy mode reports `Mode: proxy`). Note that in direct / service-down mode an initialization error is also prefixed `[RAG STATUS]`, so read the message, not just the prefix.
- The MCP handshake completes immediately; the first tool call takes <1 s in proxy mode, or 5-10 s in direct mode (encoder load).

## Escalation

Capture:
- The exact `.mcp.json` section used.
- `rag version` and `rag doctor`.
- stderr output from `rag-mcp` launched directly.
- Response from `GET /api/mcp-config`.

File an issue with all four.

## Related
- SOP: [Start and Stop Service](Operational-SOPs-Service-Start-and-Stop-Service).
- Architecture: [MCP Proxy Decision](Architecture-MCP-Proxy-Decision).
- Reference: [MCP Tools](Reference-MCP-Tools), [HTTP API § MCP connection](Reference-HTTP-API#mcp-connection).
- Runbook: [Service Fails to Start](Runbooks-Service-Fails-to-Start).
