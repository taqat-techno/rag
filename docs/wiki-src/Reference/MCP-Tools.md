# Reference: MCP Tools

| | |
|---|---|
| **Owner** | TBD (proposed: eng lead) |
| **Last validated against version** | 3.5.3 |
| **Last reviewed** | 2026-12-07 |
| **Source of truth** | `src/ragtools/integration/mcp_server.py`; defaults in `src/ragtools/config.py:Settings.mcp_tools` |

Reg exposes one MCP server to Claude CLI with **per-tool access control**: six core tools are always registered, and optional tools are registered only when enabled in the `mcp_tools` setting (admin panel → "MCP Tool Access", or `[mcp].tools` in config). A disabled tool is never registered, so the agent never sees it. The server runs as `rag-mcp` (entry point), `rag serve` (CLI subcommand), or `python -m ragtools.integration.mcp_server`. It runs in **proxy mode** (service is up) or a fallback mode (service unavailable) — see [MCP Proxy Decision](Architecture-MCP-Proxy-Decision) and [Startup behavior](#startup-behavior).

## Tool summary

### Core tools — always registered

| Tool | Arguments | Returns |
|---|---|---|
| `search_knowledge_base` | `query: str`, `project: str \| None = None`, `projects: list[str] \| None = None`, `top_k: int = 10`, `structured: bool = False`, `snippet_chars: int = 600` | Formatted context string with source attribution + confidence bands; a dict when `structured=True` |
| `search_project_context` | `query: str`, `project`, `projects`, `top_k: int = 10` | Codebase-first layered retrieval (Relevant Files / Existing Implementation block) |
| `find_definition` | `symbol: str`, `project: str \| None = None`, `top_k: int = 25` | Likely definition sites as file:line leads |
| `secret_audit` | `project: str \| None = None` | Files holding secret material (file:line + rule names, never values). Requires the service. |
| `list_projects` | none | Formatted project list with file and chunk counts |
| `index_status` | none | Formatted status (mode, collection, files, chunks, embedding model) |

Core tools return **plain-text strings** (or a dict for `search_knowledge_base(structured=True)`). Errors are returned as strings prefixed `[RAG ERROR]` or `[RAG STATUS]`.

### Optional tools — registered per `mcp_tools`

| Group | Tools | Default |
|---|---|---|
| Project inspection | `project_status`, `project_summary`, `list_project_files`, `get_project_ignore_rules`, `preview_ignore_effect` | on |
| Project writes | `run_index`, `reindex_project` (needs `confirm_token` = project id), `add_project`, `set_project_mode`, `add_project_ignore_rule`, `remove_project_ignore_rule` | on |
| Shared dependencies | `list_dependencies`, `add_dependency`, `set_project_dependencies`, `remove_dependency` (needs `confirm_token`) | on |
| Diagnostics | `service_status`, `recent_activity`, `tail_logs`, `crash_history`, `get_config`, `get_ignore_rules`, `get_paths`, `system_health`, `list_indexed_paths` | off |

Optional tools return the envelope `{ok, mode, as_of, data|error, hint?}`. Write tools refuse outside proxy mode and are rate-limited per session. A tool missing from the `mcp_tools` dict is registered (enabled). No MCP tool deletes a project or shuts down the service.

### Client profiles

`RAG_CLIENT_PROFILE` names the client profile an MCP process serves (stored in `{data_dir}/profiles.db`). Unset = the owner: every tool, every project. A named profile is re-checked server-side on every call for both the tool name (capability) and the search scope; a named-but-absent profile fails closed.

## `search_knowledge_base(query, project=None, projects=None, top_k=10, structured=False, snippet_chars=600)`

Search the local knowledge base (documentation, plus code for projects in `code` / `general` mode).

### Arguments
- `query: str` — natural language query. Empty or whitespace-only returns `[RAG ERROR] Query cannot be empty.`
- `project: str | None` — one project ID. Use `list_projects` first to discover IDs.
- `projects: list[str] | None` — several project IDs (union). Wins over `project`.
- `top_k: int` — maximum number of results (default 10).
- `structured: bool` — return `{context, results, meta}` instead of a string.
- `snippet_chars: int` — characters of text per result (50–20000, default 600).

### Scope
Every search is scoped; nothing searches all projects. With neither `project` nor `projects`, the owner's search uses **the project the session is working in**, resolved from `CLAUDE_PROJECT_DIR` (else the process working directory) via `GET /api/scope` in proxy mode. The first line of the result names the resolved project. If the folder is not inside exactly one project, the call is refused with `SCOPE_UNRESOLVED` and the candidate project ids. A restricted client profile is narrowed to its own projects instead.

### Behavior
- **Proxy mode:** forwards to `GET /api/search?query=...&top_k=...&compact=true[&project=...|&projects=...][&structured=true]`. Returns the service's `formatted` field (or the structured body).
- **Direct mode:** loads the encoder on first use and opens the embedded Qdrant store from the MCP process.

### Confidence labeling
Results are surfaced with their confidence band (HIGH / MODERATE / LOW) per [Confidence Model](Core-Concepts-Confidence-Model). Callers are expected to hedge their own responses accordingly.

### Example

```
search_knowledge_base(query="how does the watcher debounce work", project="rag", top_k=5)
```
Returns a multi-line string with numbered results, each showing `(score) project/file | heading` plus a snippet.

## `list_projects()`

List all indexed projects.

### Returns
- `f"Indexed projects (N):\n  - {project_id} ({files} files, {chunks} chunks)\n..."` — in both proxy and direct mode.
- Empty: `"No projects found in the knowledge base."`

### Use before `search_knowledge_base`
Claude typically calls `list_projects` first to learn valid `project` values when the session folder does not identify one.

## `index_status()`

Report whether the knowledge base is ready and, if so, what's in it.

### Returns (proxy mode)
```
[RAG STATUS] Knowledge base is ready (proxy mode).
  Collection: markdown_kb
  Total files: 47
  Total chunks: 612
  Points: 612
  Projects: docs-internal, notes, ...
  Embedding model: all-MiniLM-L6-v2
  Score threshold: 0.3
  Mode: proxy (forwarding to service)
```

### Returns (direct mode)
```
[RAG STATUS] Knowledge base is ready (direct mode).
  Collection: markdown_kb
  Total files: 47
  Total chunks: 612
  Points: 612
  Projects: docs-internal, notes, ...
  Embedding model: all-MiniLM-L6-v2
  Score threshold: 0.3
  Mode: direct (per-request Qdrant access — lock released between queries)
```

`Collection` is the routed display name — under `per_project` it is not `markdown_kb`.

### Returns (empty collection)
```
[RAG STATUS] Collection exists but is empty. Run `rag index <path>` to populate it.
```

### Returns (not initialized)
```
[RAG STATUS] Knowledge base not initialized. Run `rag index <path>` ...
```

## Startup behavior

Startup does **no network I/O and loads no model**, so the client's handshake is answered immediately. The mode is decided on the **first tool call** (`_resolve_mode`): a `/health` probe (1 s timeout) that answers 200 → **proxy** mode. Otherwise:

- `storage_backend = embedded` → **direct** mode (the MCP process loads the encoder and opens the store itself).
- `managed` / `external` → **service_down**: no model is loaded, tools return "start the service", and the service is re-probed at most every 2 s, so a service started later is picked up **without restarting the session**.

Proxy and direct modes are kept once entered. If initialization itself crashes, the server stays alive in a `failed` mode and tools return a `[RAG STARTUP ERROR]` message. See [MCP Proxy Decision](Architecture-MCP-Proxy-Decision).

## Logging

The MCP server sends all logs to **stderr** (level WARNING) so stdout stays clean for the MCP stdio transport. `httpx` and `httpcore` logs are raised to WARNING for the same reason.

## MCP config JSON

The service exposes `GET /api/mcp-config` which returns the correct `mcpServers` entry for the running install (frozen exe → `sys.executable serve`; dev → `rag-mcp`; fallback → `python -m ragtools.integration.mcp_server`). This is the canonical way to connect Claude CLI — paste the output into `.mcp.json`. See [Reference: HTTP API](Reference-HTTP-API#mcp-connection).

## Code paths

- `src/ragtools/integration/mcp_server.py:_initialize` (line 162) — settings + optional-tool registration.
- `src/ragtools/integration/mcp_server.py:_resolve_mode` (line 195) — proxy / direct / service_down selection.
- `src/ragtools/integration/mcp_server.py:_register_ops_tools` (line 340) — optional tools and their `mcp_tools` gate.
- `src/ragtools/integration/mcp_server.py:search_knowledge_base` (line 418) — tool definition.
- `src/ragtools/integration/mcp_server.py:_implicit_scope` (line 1820) — session-folder scope.
- `src/ragtools/integration/mcp_server.py:main` (line 2226) — entry point.
- `src/ragtools/config.py:Settings.mcp_tools` — per-tool defaults.

## Deprecations

None.
