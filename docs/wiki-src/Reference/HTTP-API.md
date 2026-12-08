# Reference: HTTP API

| | |
|---|---|
| **Owner** | TBD (proposed: eng lead) |
| **Last validated against version** | 3.5.3 |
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
- [Other routes](#other-routes)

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

**Response 200** (service is up and the QdrantOwner is wired) — abridged:
```json
{
  "status": "ready",
  "collection": "markdown_kb",
  "version": "3.5.3",
  "watcher_running": true,
  "storage_reachable": true,
  "storage_error": "",
  "storage_backend": "managed",
  "collection_strategy": "per_project",
  "degraded": false,
  "issues": []
}
```

| Field | Type | Notes |
|---|---|---|
| `status` | string | `"ready"`, or `"migrating"` while a layout migration is filling the new collections (searches would otherwise look like an empty index). |
| `migration` | object \| null | Progress of an unfinished layout migration (`state`, `total`, `done`, `failed`, `pending`, `blocked`, `blocked_reason`, `blocked_reason_recorded`, `stalled`, `failures`, `retry`). `null` otherwise. |
| `collection` | string | Display name of what the router actually routes to (`markdown_kb` under `shared`). |
| `version` | string | Server-side `__version__`. Lets clients detect mismatched versions without an extra round trip. |
| `watcher_running` | boolean | Whether the watcher daemon thread is currently alive inside the service process. Details live at `GET /api/watcher/status`. |
| `storage_reachable` | boolean | Whether the vector store answers (cached probe). |
| `storage_error` | string | Why it does not, or empty. |
| `engine` | object \| null | Managed-engine lifecycle state. `null` = no managed engine in this configuration. |
| `storage_degraded_reason` | string | Why the running engine differs from the configured one (e.g. managed fell back to embedded), or empty. |
| `degraded` | boolean | `true` when `issues` is non-empty. |
| `issues` | string[] | Any of: `watcher_not_running`, `storage_unreachable`, `engine_crashed`, `engine_restarting`, `engine_restart_exhausted`, `engine_log_unavailable`, `rebuild_interrupted`, `recovery_unresolved`, `registry_integrity_unresolved`, `config_migration_failed`, `reindex_in_progress`, `reindex_incomplete`, `reindex_blocked`. |
| `storage_backend` | string | Engine in force (`embedded` / `managed` / `external`). |
| `collection_strategy` | string | Layout in force (`shared` / `per_project`). |
| `registry_integrity` | string \| null | Project→collection mapping verdict (`per_project`). |
| `recovery` | object \| null | An interrupted rebuild being re-driven. |
| `config_version` | int | Schema version of the loaded config. |
| `config_state` | string | What the schema migration did on this boot. |

**Response 503** (service not ready — encoder still loading, or not yet wired)
```json
{"detail": "Service not ready"}
```
This is FastAPI's default `HTTPException` body shape. Callers should look for the `detail` key on any non-200 response from this endpoint and treat its absence as a hard error rather than retrying blindly.

**Response 5xx** (uncaught error)
FastAPI's default `{"detail": "Internal Server Error"}` JSON body. Same parsing strategy as 503.

### `GET /identity`
Service identity: stable `service_id`, per-process `instance_id` (changes on every restart), bound host/port, install mode. `instance_id` is the token `POST /api/shutdown` requires.

## Search

### `GET /api/search`
Search the knowledge base. Every call (refusals included) is recorded in search telemetry.

| Query param | Type | Default | Notes |
|---|---|---|---|
| `query` | string | required | Natural-language query |
| `project` | string | null | One project id |
| `projects` | string[] | null | Several project ids (repeated and/or comma-separated). Wins over `project`. |
| `top_k` | int | 10 | Max results, 1–500 |
| `compact` | bool | false | Token-efficient output (used by MCP) |
| `snippet_chars` | int | null | Compact mode: characters of text per result (50–20000; default 600) |
| `structured` | bool | false | Return `{context, results, meta}` instead of the default shape |

A scope is mandatory: with neither `project` nor `projects` the answer is `422` with `detail.error_code = "SCOPE_UNRESOLVED"`. Without `structured`, returns the object produced by `QdrantOwner.search_formatted` (`query`, `count`, `results`, `formatted`).

### `GET /api/dev-search`
Codebase-first layered retrieval (Project Context Mode). Params `query`, `project`, `projects`, `top_k`. Same scope rule.

### `GET /api/definitions`
Likely definition sites for a symbol. Params `symbol`, `project`, `top_k` (1–100, default 25). Returns `{symbol, project, count, definitions}`.

### `GET /api/scope`
Which configured project a folder belongs to. Param `cwd`. Returns `{cwd, project, reason, candidates}`; `project` is set only when exactly one project contains the folder. Read-only.

## Indexing

### `POST /api/index`
Trigger indexing. Incremental by default.

**Body** (`IndexRequest`)
```json
{"project": null, "full": false}
```

**Default: asynchronous.** Returns `202` with a job object and a `Location: /api/jobs/<id>` header. An `Idempotency-Key` header de-duplicates submissions. Poll `GET /api/jobs/{job_id}`; cancel with `POST /api/jobs/{job_id}/cancel`.

**`?wait=true`** keeps the synchronous contract:
```json
{"stats": { /* pipeline stats */ }}
```

### `POST /api/rebuild`
Drop every collection and re-index everything from scratch. No body. A caller with a restricted client profile needs the `rebuild_index` capability and, when its profile requires it, `?confirm=rebuild`.

Refused with **409** (never 500) when the store is unreachable, a migration owns the index, an indexing run is active, or another destructive operation holds the lock; **403** for a missing capability; **428** for a missing confirmation.

**Response**
```json
{"stats": { /* pipeline stats */ }, "status": "completed", "failed_projects": []}
```

## Status

### `GET /api/status`
Collection and index statistics. Live and historical counts are named separately: `live_points` (what the store holds now; `null` when it cannot be counted), `historical_chunks` / `historical_files` (from the state DB), plus `index_availability`, `collections`, `collection_strategy`, `storage`, `freshness` and the scale-warning record described below. When storage is unreachable, the last snapshot is returned with `storage_reachable: false` and the live counts set to `null`.

**`scale` field — stable enum contract**

Every response includes a `scale` object computed by `service.owner.compute_scale_warning`. The `level` is one of exactly three values; this set is **stable** — patch releases will not add a fourth level without a major-version bump. (Before the first status has been computed, the placeholder snapshot carries `"unknown"`.)

| `level` | Range (`points_count`) | Meaning | Recommended consumer treatment |
|---|---|---|---|
| `ok` | `< 15_000` | Below local-mode soft warning. | Info / no action. |
| `approaching` | `15_000 – 19_999` | Past soft warning, below Qdrant's recommended hard limit. | Surface a moderate warning; suggest pruning ignore patterns or archiving completed projects. |
| `over` | `>= 20_000` | Past Qdrant's local-mode recommendation (search latency and memory may degrade). | Surface at least medium severity; suggest ignore rules or `rag storage backend managed`. |

The limits describe the **embedded** engine. On a managed or external server (HNSW) the level is always `ok`, `soft_limit`/`hard_limit` are `null` and `engine` is `"server"`.

```json
{
  "points_count": 17000,
  "scale": {
    "level": "approaching",
    "points_count": 17000,
    "soft_limit": 15000,
    "hard_limit": 20000,
    "message": "Collection has 17,000 points, approaching the local-mode limit of 20,000…"
  }
}
```

The same level is exposed on `/api/system-health.checks[*].scale_level` for the doctor view.

### `GET /api/projects`
List **indexed** projects derived from the collection (file + chunk counts by project id).

### `GET /api/projects/configured`
List **configured** projects from the TOML config, with indexed stats joined in. Distinct from `/api/projects` — configured can include disabled or empty projects.

### `GET /api/system-health`
JSON form of `rag doctor`.

## Project management

Writes go through the destructive-operation gate (`service/destructive.py`): a restricted client profile needs the matching capability, and index-mutating writes are refused while storage is unreachable or a migration owns the index.

### `POST /api/projects`
Create a project.

**Body** (`ProjectCreateRequest`)
```json
{
  "id": "my-notes",
  "name": "My notes",
  "path": "/abs/path",
  "enabled": true,
  "ignore_patterns": ["drafts/"],
  "mode": "docs",
  "dependency_paths": []
}
```

Validation:
- `id` must match `^[a-z0-9][a-z0-9_-]*$`, max 64 chars — else 422.
- `id` must not collide with an existing configured project — else 422.
- `path` must resolve to an existing directory — else 422.
- Exact-duplicate `path` among existing projects — else 422.

Side effects: persists to TOML, calls `QdrantOwner.update_projects`, restarts watcher, schedules background auto-index (3 s delayed), and schedules a framework sync when `dependency_paths` is given.

**Response 200**
```json
{"status": "created", "project": {"id": "...", "name": "...", "path": "..."}}
```

### `PUT /api/projects/{project_id}`
Update a project. Body (`ProjectUpdateRequest`) — all fields optional:
`name`, `path`, `enabled`, `ignore_patterns`, `mode`, `dependency_paths` (legacy input, adopted into the catalog). A mode change schedules a re-index. Response adds `dependencies_changed`.

### `DELETE /api/projects/{project_id}`
Remove the project and delete indexed data (Qdrant points + state DB rows). Gated like a rebuild (`delete_project` capability, `?confirm=<project_id>` when the caller's profile requires it, refused while storage is down).

**Response 200**
```json
{"status": "removed", "project_id": "...", "files_deleted": 47}
```

### `POST /api/projects/{project_id}/toggle`
Toggle `enabled`. Flips current value. Returns `{"status": "toggled", "project_id": "...", "enabled": true}`.

### `POST /api/projects/{project_id}/mode`
Body `{"mode": "docs" | "code" | "general"}`. Re-indexes if the mode changed.

## Configuration

### `GET /api/config`
Return the effective subset of `Settings` that the admin panel surfaces. Not all fields — only: `embedding_model`, `chunk_size`, `chunk_overlap`, `top_k`, `score_threshold`, `collection_name` (the routed display name), `ignore_patterns`, `use_ragignore_files`, `service_port`, `service_host`, `log_level`, `qdrant_path`, `state_db`, `startup_enabled`, `startup_delay`, `startup_open_browser`, `desktop_notifications`, `notification_cooldown_seconds`, `mcp_tools`, `storage_backend`, `storage_url`, `collection_strategy`. `storage_api_key` is deliberately never returned.

### `PUT /api/config`
Partial update.

**Body** (`ConfigUpdateRequest`) — all optional:
`chunk_size` (100-2000), `chunk_overlap` (0 to min(500, chunk_size-1)), `top_k` (1-100), `score_threshold` (0.0-1.0), `service_port` (1024-65535), `log_level` (`DEBUG`/`INFO`/`WARNING`/`ERROR`), `desktop_notifications` (bool), `mcp_tools` (object of tool → bool, saved under `[mcp].tools`).

**Hot-reload fields** — applied without restart:
`chunk_size`, `chunk_overlap`, `top_k`, `score_threshold`, `desktop_notifications`, `mcp_tools` (picked up by the next MCP client connection).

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
2D coordinates for a balanced sample of indexed files.

| Query param | Type | Default | Notes |
|---|---|---|---|
| `project` | string | null | Compute that project's collections (not a filter over the global sample). An unknown project is a 404. |

**Response**
```json
{"points": [/* ... */], "count": 42, "coverage": {}, "excluded": [], "space": "...", "cache": {}}
```

### `POST /api/map/recompute`
Force recomputation of map coordinates. Returns `{status: "recomputed", count, coverage, excluded, space}`.

## MCP connection

### `GET /api/mcp-config`
Return the right `mcpServers` entry for the current install:

- **Installed / frozen exe** — uses `sys.executable` + `serve`, under the name `ragtools`.
- **Dev with `rag-mcp` on PATH** — uses `rag-mcp` entry point under the name `ragtools-dev` (so dev + installed can coexist in the same `.mcp.json`).
- **Fallback** — `python -m ragtools.integration.mcp_server`, also under `ragtools-dev`.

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

### `GET /api/usage`
Search-telemetry summary over the last `days` (1–3650, default 7): totals per client, tool, project and outcome, latency percentiles, and `recording_query_text`. Never returns query text.

## Crash history

### `GET /api/crash-history`
Unreviewed crash markers. Events older than 30 days are filtered out. The admin panel calls this on every page load and shows a dismissable banner if non-empty. Returns `{"count": N, "items": [...]}`.

### `POST /api/crash-history/{dismiss_key}/dismiss`
Mark a crash marker as reviewed. The underlying file is renamed with a `.reviewed` suffix (preserved for post-mortem). Unknown key → 404.

**Response 200**
```json
{"dismissed": "<dismiss_key>"}
```

## Shutdown

### `POST /api/shutdown?confirm=<instance_id>`
Graceful shutdown. **Always** requires `confirm` equal to the current process's `instance_id` from `GET /identity` (a restricted client profile also needs the `shutdown_service` capability); otherwise `428`. Stops the watcher, sets the shutdown event, then — after a 500 ms delay so the HTTP response returns first — raises `SIGINT` inside the process so uvicorn's lifespan teardown runs (on Windows via `signal.raise_signal`, not `os.kill`).

**Response**
```json
{"status": "shutting_down"}
```

## Other routes

Listed for completeness; see `routes.py` for parameters.

| Route | Purpose |
|---|---|
| `GET /api/jobs`, `GET /api/jobs/{job_id}`, `POST /api/jobs/{job_id}/cancel` | Background job roster, status, cancellation. |
| `GET /api/events`, `GET /events` | Durable event feed (cursor `after`) and its Server-Sent Events stream. |
| `GET /api/secret-audit` | Secret material in indexed content (file:line + rule, never values). |
| `POST /api/migration/resume` | Resume a parked layout migration. |
| `GET /api/recovery`, `POST /api/recovery/retry` | State of an interrupted rebuild; retry it. |
| `GET /api/storage/orphans`, `POST /api/storage/reap` | Orphaned generation collections; drop them. |
| `GET /api/projects/{id}/status`, `/summary`, `/files` | Per-project inspection (the first is part of the v1 contract). |
| `GET/POST/DELETE /api/projects/{id}/ignore`, `POST /api/projects/{id}/ignore/preview` | Per-project ignore rules. |
| `POST /api/projects/{id}/reindex` | Drop and re-index one project. |
| `GET /api/files/chunks` | Every chunk stored for one indexed file. |
| `GET/POST /api/dependencies`, `PUT/DELETE /api/dependencies/{id}` | Shared-dependency catalog. |
| `GET/PUT /api/projects/{id}/dependencies`, `POST …/dependencies/preview`, `GET …/dependency-options` | A project's dependency links. |
| `GET /api/frameworks`, `POST /api/frameworks/sync` | Framework corpora; reconcile them. |
| `POST /api/notifications/test` | Fire a test desktop toast. |
| `GET /api/logs/tail` | Tail of a whitelisted log file. |

## Error conventions

- Route-level validation failures → 422 with `detail` as a single string, semicolon-joined if multiple. (FastAPI's own parameter validation returns its standard list-shaped `detail`.)
- Missing search scope → 422 with `detail.error_code = "SCOPE_UNRESOLVED"`.
- Not found → 404 with `detail`; an unknown project raised by the collection router → 404 `UNKNOWN_PROJECT`.
- Refused operations (`service/errors.py`): **403** capability denied / unknown profile, **428** confirmation required, **409** "not right now" (migration in progress, conflicting operation).
- Storage or model unavailable → 503 (storage adds `Retry-After: 15`).
- Not ready (health) → 503 with `detail: "Service not ready"`.
- Domain conditions are registered by type in `service/errors.py`; they must not fall through to a 500.

## Code paths

- `src/ragtools/service/routes.py` — all routes.
- `src/ragtools/service/hostcheck.py` — Host / Origin checks.
- `src/ragtools/service/errors.py` — domain exception → HTTP status mapping.
- `src/ragtools/service/destructive.py` — capability / confirmation / precondition gate for writes.
- `src/ragtools/service/app.py` — `get_owner`, `get_settings`, `get_shutdown_event` DI.
- `src/ragtools/service/owner.py` — business logic (routes stay thin).
- `src/ragtools/service/pages.py` — admin-panel HTML view routes (not listed here — this page covers only `/api/*`, `/health`, `/identity` and `/events`).

## Deprecations

- `ProjectCreateRequest` / `ProjectUpdateRequest` `dependency_paths` — legacy input; prefer the `/api/dependencies` catalog and `PUT /api/projects/{id}/dependencies`.
