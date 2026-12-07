# Reference: HTTP API

| | |
|---|---|
| **Owner** | TBD (proposed: eng lead) |
| **Last validated against version** | 3.5.3 (v1 contract and Host/Origin sections only; the rest was last validated against 2.4.2) |
| **Last reviewed** | 2026-12-07 |
| **Source of truth** | `src/ragtools/service/routes.py` |

The Reg service exposes a FastAPI app at `127.0.0.1:<service_port>` (21420 installed, 21421 dev). No authentication — **bind localhost only; do not expose publicly**.

## Index
- [v1 contract](#v1-contract)
- [Host and Origin](#host-and-origin)
- [Health](#health)
- [Search](#search)
- [Indexing](#indexing)
- [Status](#status)
- [Project management](#project-management)
- [Configuration](#configuration)
- [Watcher](#watcher)
- [Semantic map](#semantic-map)
- [MCP connection](#mcp-connection)
- [Activity](#activity)
- [Crash history](#crash-history)
- [Shutdown](#shutdown)

## v1 contract

The routes and fields below are read by clients outside this repository (HTTP
clients that call the service directly, without the bundled MCP server). They
are a **stable contract**, pinned by `tests/test_http_contract_v1.py`.

**Compatibility policy.** Within major version 3 the contract is **additive
only**: fields and routes may be added; a field listed here is never renamed,
removed, or given another type. A change that needs any of those ships in a
major version. Clients must ignore fields they do not know.

**How clients call it.** `http://127.0.0.1:<service_port>`, no credentials. The
`Host` must be a loopback name (see [Host and Origin](#host-and-origin)).

| Route | Fields in the contract |
|---|---|
| `GET /health` | `status` (string; `"ready"` when searchable, `"migrating"` during a layout migration), `version` (string), `storage_reachable` (bool), `storage_error` (string or null) |
| `GET /api/projects` | `projects[]`.`project_id` (string) |
| `GET /api/projects/{id}/status` | `path` (string), `name` (string), `mode` (`docs` \| `code` \| `general`), `last_indexed` (string or null), `stale` (bool) |
| `GET /api/search?query=&project=&top_k=&structured=true` | `results[]`: `file_path` (string, **starts with `<project_id>/`**), `project_id` (string), `line_start` (int), `line_end` (int), `score` (float, 0–1), `text` (string), `chunk_type` (`code` \| `comment` \| `config` \| `documentation`) |
| `GET /api/definitions?symbol=&project=&top_k=` | `definitions[]`: `file_path` (string), `project_id` (string), `line_start` (int), `line_end` (int) |

Notes:

- `file_path` in structured results keeps its `<project_id>/` prefix. Clients
  strip it themselves. (The TEXT output prints each path once; that is a
  different format and not part of this contract.)
- `top_k` accepts 1–500. A larger value is a 422.
- A search needs `project=` or `projects=`; without one the answer is a 422
  `SCOPE_UNRESOLVED`.

## Host and Origin

The service has no authentication, and loopback is a network location rather
than an authorization. Two checks run before any route (`service/hostcheck.py`):

- **Host.** A request whose `Host` is not `127.0.0.1`, `localhost`, `[::1]`, the
  configured `service_host`, or a name in the `allowed_hosts` setting is refused:
  `403 {"error": ..., "code": "HOST_NOT_ALLOWED"}`.
- **Origin, on writes.** A `POST`/`PUT`/`PATCH`/`DELETE` carrying an `Origin`
  other than the service's own is refused:
  `403 {"error": ..., "code": "ORIGIN_NOT_ALLOWED"}`. A request with no `Origin`
  (every non-browser client) is unaffected, and reads are not checked on Origin.

## Health

### `GET /health`
Readiness probe.

**Stable contract.** Both the success and error paths are JSON. Consumers (`rag-plugin`, the admin panel, external monitors, `rag service status`) may rely on the keys documented below — they will only ever be added to, never removed or renamed.

**Response 200** (service is up and the QdrantOwner is wired)
```json
{
  "status": "ready",
  "collection": "markdown_kb",
  "version": "2.5.3",
  "watcher_running": true
}
```

| Field | Type | Notes |
|---|---|---|
| `status` | string | Always `"ready"` on a 200. Reserved for future expansion (e.g. `"degraded"`). |
| `collection` | string | Qdrant collection name in use. |
| `version` | string | Server-side `__version__`. Lets clients detect mismatched versions without an extra round trip. |
| `watcher_running` | boolean | Whether the watcher daemon thread is currently alive inside the service process. Watcher details live at `GET /api/watcher/status`; this field is the cheap one-bit summary. |

**Response 503** (service not ready — encoder still loading, or not yet wired)
```json
{"detail": "Service not ready"}
```
This is FastAPI's default `HTTPException` body shape. Callers should look for the `detail` key on any non-200 response from this endpoint and treat its absence as a hard error rather than retrying blindly.

**Response 5xx** (uncaught error)
FastAPI's default `{"detail": "Internal Server Error"}` JSON body. Same parsing strategy as 503.

## Search

### `GET /api/search`
Search the knowledge base.

| Query param | Type | Default | Notes |
|---|---|---|---|
| `query` | string | required | Natural-language query |
| `project` | string | null | Filter to a project id |
| `top_k` | int | 10 | Max results |
| `compact` | bool | false | Token-efficient output (used by MCP) |

Returns the result object produced by `QdrantOwner.search_formatted`.

## Indexing

### `POST /api/index`
Trigger indexing. Incremental by default.

**Body** (`IndexRequest`)
```json
{"project": null, "full": false}
```

**Response**
```json
{"stats": { /* pipeline stats */ }}
```

### `POST /api/rebuild`
Drop the collection and re-index everything from scratch. No body.

**Response**
```json
{"stats": { /* pipeline stats */ }}
```

## Status

### `GET /api/status`
Collection and index statistics. Includes the scale-warning record described below.

**`scale` field — stable enum contract**

Every response includes a `scale` object computed by `service.owner.compute_scale_warning`. The `level` is one of exactly three values; this set is **stable** — patch releases will not add a fourth level without a major-version bump.

| `level` | Range (`points_count`) | Meaning | Recommended consumer treatment |
|---|---|---|---|
| `ok` | `< 15_000` | Below local-mode soft warning. | Info / no action. |
| `approaching` | `15_000 – 19_999` | Past soft warning, below Qdrant's recommended hard limit. | Surface a moderate warning; suggest pruning ignore patterns or archiving completed projects. |
| `over` | `>= 20_000` | Past Qdrant's local-mode recommendation (search latency and memory may degrade). | Surface at least medium severity; suggest pruning the index or migrating Qdrant to server mode. |

```json
{
  "points_count": 23000,
  "scale": {
    "level": "approaching",
    "points_count": 23000,
    "soft_limit": 15000,
    "hard_limit": 20000,
    "message": "Collection has 23,000 points, approaching the local-mode limit of 20,000…"
  }
}
```

The same shape is exposed on `/api/system-health.checks[*].scale_level` for the doctor view.

### `GET /api/projects`
List **indexed** projects derived from the collection (file + chunk counts by project id).

### `GET /api/projects/configured`
List **configured** projects from the TOML config, with indexed stats joined in. Distinct from `/api/projects` — configured can include disabled or empty projects.

## Project management

### `POST /api/projects`
Create a project.

**Body** (`ProjectCreateRequest`)
```json
{
  "id": "my-notes",
  "name": "My notes",
  "path": "/abs/path",
  "enabled": true,
  "ignore_patterns": ["drafts/"]
}
```

Validation:
- `id` must match `^[a-z0-9][a-z0-9_-]*$`, max 64 chars — else 422.
- `id` must not collide with an existing configured project — else 422.
- `path` must resolve to an existing directory — else 422.
- Exact-duplicate `path` among existing projects — else 422.

Side effects: persists to TOML, calls `QdrantOwner.update_projects`, restarts watcher, schedules background auto-index (3 s delayed).

**Response 200**
```json
{"status": "created", "project": {"id": "...", "name": "...", "path": "..."}}
```

### `PUT /api/projects/{project_id}`
Update a project. Body (`ProjectUpdateRequest`) — all fields optional:
`name`, `path`, `enabled`, `ignore_patterns`.

### `DELETE /api/projects/{project_id}`
Remove the project and delete indexed data (Qdrant points + state DB rows).

**Response 200**
```json
{"status": "removed", "project_id": "...", "files_deleted": 47}
```

### `POST /api/projects/{project_id}/toggle`
Toggle `enabled`. Flips current value.

## Configuration

### `GET /api/config`
Return the effective subset of `Settings` that the admin panel surfaces. Not all fields — only: `embedding_model`, `chunk_size`, `chunk_overlap`, `top_k`, `score_threshold`, `collection_name`, `ignore_patterns`, `use_ragignore_files`, `service_port`, `service_host`, `log_level`, `qdrant_path`, `state_db`, `startup_enabled`, `startup_delay`, `startup_open_browser`.

### `PUT /api/config`
Partial update.

**Body** (`ConfigUpdateRequest`) — all optional:
`chunk_size` (100-2000), `chunk_overlap` (0 to min(500, chunk_size-1)), `top_k` (1-100), `score_threshold` (0.0-1.0), `service_port` (1024-65535), `log_level` (`DEBUG`/`INFO`/`WARNING`/`ERROR`).

**Hot-reload fields** — applied without restart:
`chunk_size`, `chunk_overlap`, `top_k`, `score_threshold`.

**Restart-required fields** — persisted to TOML but require `rag service restart` to take effect:
`service_port`, `log_level`.

**Response 200**
```json
{"updated": ["chunk_size"], "restart_required": false}
```

Validation failures return 422 with semicolon-joined error detail.

## Watcher

### `POST /api/watcher/start`
Start the watcher daemon thread. Idempotent.

**Response**
```json
{"status": "started", "project_count": 3}
```
or `{"status": "already_running"}`.

### `POST /api/watcher/stop`
Stop the watcher. Blocks up to 5 s waiting for the thread to join.

**Response**
```json
{"status": "stopped"}
```
or `{"status": "not_running"}`.

### `GET /api/watcher/status`

**Response (running, no recent failures)**
```json
{
  "running": true,
  "paths": ["/abs/a", "/abs/b"],
  "project_count": 2,
  "last_started_at": "2026-05-08T19:31:48.901Z",
  "last_error": null,
  "last_error_at": null,
  "consecutive_failures": 0
}
```

**Response (running, recovered after retries)**
```json
{
  "running": true,
  "paths": ["/abs/a"],
  "project_count": 1,
  "last_started_at": "2026-05-08T19:32:11.000Z",
  "last_error": "OSError: [Errno 13] Permission denied: 'D:\\\\…'",
  "last_error_at": "2026-05-08T19:31:55.121Z",
  "consecutive_failures": 2
}
```

**Response (gave up — watcher dead)**
```json
{
  "running": false,
  "last_started_at": "2026-05-08T19:30:00.000Z",
  "last_error": "RuntimeError: …",
  "last_error_at": "2026-05-08T19:32:25.000Z",
  "consecutive_failures": 5
}
```

| Field | Type | Notes |
|---|---|---|
| `running` | boolean | Daemon thread is alive. |
| `paths` | string[] | Watched project paths (only present when `running`). |
| `project_count` | int | Watched-project count (only present when `running`). |
| `last_started_at` | ISO-8601 string \| null | UTC timestamp the most recent watch loop entered. `null` until first start. |
| `last_error` | string \| null | Most recent error captured by the retry/give-up path. `"<ExceptionType>: <message>"`. Cleared on successful (re)start. |
| `last_error_at` | ISO-8601 string \| null | UTC timestamp of the most recent error. Cleared with `last_error`. |
| `consecutive_failures` | int | Number of consecutive failures since the last successful start. `0` while healthy. Reaches `_MAX_RETRIES + 1` on terminal give-up. |
| `state` | string | Derived lifecycle label (see below). Always present. |
| `desired` | string | `"run"` or `"stopped"` — the user's desired-state. `"stopped"` only after an explicit `POST /api/watcher/stop`. Always present. |
| `autostart_error` | string | Only present when a lifecycle autostart failed to construct/start the thread; `"<ExceptionType>: <message>"`. |
| `autostart_error_at` | ISO-8601 string | UTC timestamp of the autostart failure; present with `autostart_error`. |

**`state` values** (Decision 17): `running` (thread alive) · `autostart_failed` (a lifecycle autostart could not start it) · `gave_up` (exhausted `_MAX_RETRIES`) · `crashed` (exited with a recorded error) · `stopped` (an explicit user stop is in effect) · `exited` (started then exited cleanly, e.g. no enabled projects) · `inactive` (never started / not yet autostarted).

`last_error` may include absolute filesystem paths from the underlying exception (e.g. `Permission denied: 'D:\\…'`). The endpoint is localhost-only by design (Decision 5 — Localhost Auth) so paths are not redacted; operators need them to debug.

These fields are **additive** — older clients that only looked at `running` / `paths` / `project_count` continue to work. The `state` / `desired` / `autostart_error*` fields were added with the lifecycle-owned watcher autostart (Decision 17); the `/api/system-health` watcher check likewise additively gained `state` + `autostart_error`.

## Semantic map

### `GET /api/map/points`
2D coordinates for each indexed file (UMAP/projection result).

| Query param | Type | Default | Notes |
|---|---|---|---|
| `project` | string | null | Filter by project id |

**Response**
```json
{"points": [/* ... */], "count": 42}
```

### `POST /api/map/recompute`
Force recomputation of map coordinates.

## MCP connection

### `GET /api/mcp-config`
Return the right `mcpServers` entry for the current install:

- **Installed / frozen exe** — uses `sys.executable` + `serve`.
- **Dev with `rag-mcp` on PATH** — uses `rag-mcp` entry point under the name `ragtools-dev` (so dev + installed can coexist in the same `.mcp.json`).
- **Fallback** — `python -m ragtools.integration.mcp_server`.

**Response**
```json
{"config": {"mcpServers": {"ragtools": {"command": "...", "args": ["serve"]}}}}
```

## Activity

### `GET /api/activity`
Recent activity events for the admin-panel log.

| Query param | Type | Default | Notes |
|---|---|---|---|
| `limit` | int | 50 | Max events |
| `after` | int | 0 | Return events with `id > after` (for polling) |

**Response**
```json
{"events": [/* ... */], "count": 50}
```

## Crash history

### `GET /api/crash-history`
Unreviewed crash markers. Events older than 30 days are filtered out. The admin panel calls this on every page load and shows a dismissable banner if non-empty.

### `POST /api/crash-history/{dismiss_key}/dismiss`
Mark a crash marker as reviewed. The underlying file is renamed with a `.reviewed` suffix (preserved for post-mortem).

**Response 200**
```json
{"dismissed": "<dismiss_key>"}
```

## Shutdown

### `POST /api/shutdown`
Graceful shutdown. Stops the watcher, sets the shutdown event, then sends `SIGINT` to the current process after a 500 ms delay so the HTTP response returns first.

**Response**
```json
{"status": "shutting_down"}
```

## Error conventions

- Validation failures → 422 with `detail` as a single string, semicolon-joined if multiple.
- Not found → 404 with `detail`.
- Not ready (health) → 503 with `detail: "Service not ready"`.
- Route handlers should not raise bare exceptions — catch and return `HTTPException`.

## Code paths

- `src/ragtools/service/routes.py` — all routes.
- `src/ragtools/service/app.py` — `get_owner`, `get_settings`, `get_shutdown_event` DI.
- `src/ragtools/service/owner.py` — business logic (routes stay thin).
- `src/ragtools/service/pages.py` — admin-panel HTML view routes (not listed here — this page covers only `/api/*` + `/health`).

## Deprecations

None as of v2.4.2.
