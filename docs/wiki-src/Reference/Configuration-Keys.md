# Reference: Configuration Keys

| | |
|---|---|
| **Owner** | TBD (proposed: eng lead) |
| **Last validated against version** | 3.5.3 |
| **Last reviewed** | 2026-12-07 |
| **Source of truth** | `src/ragtools/config.py` — `Settings` class (Pydantic `BaseSettings`) |

Every Reg configuration key. Each key can be set three ways — env var, TOML config file, or left at default — with the precedence documented in [Configuration Precedence](Operational-SOPs-Configuration-Configuration-Precedence). The full order is: init kwargs > `RAG_*` env vars > TOML config > `.env` file > code defaults (`config.py:settings_customise_sources`).

> **TOML sections only work where the flattened name is a real field.** `_load_toml` turns `[section].key` into `section_key`. That is why `[service].port` works (`service_port`) and `[startup].delay` works (`startup_delay`), but `[retrieval].top_k`, `[indexing].chunk_size` and `[service].log_level` do **not** — they become `retrieval_top_k`, `indexing_chunk_size`, `service_log_level`, which are not fields, and are silently ignored (`extra = "ignore"`). Put those keys at the top level.

## Index
- [Storage (Qdrant)](#storage-qdrant)
- [Embedding](#embedding)
- [Chunking and file support](#chunking-and-file-support)
- [Content and projects](#content-and-projects)
- [Shared dependencies](#shared-dependencies)
- [Retrieval](#retrieval)
- [State and data](#state-and-data)
- [Ignore rules and secrets](#ignore-rules-and-secrets)
- [Service](#service)
- [Startup](#startup)
- [Notifications, backups and housekeeping](#notifications-backups-and-housekeeping)
- [Search telemetry](#search-telemetry)
- [MCP tool access](#mcp-tool-access)
- [Process-level only](#process-level-only)

## Storage (Qdrant)

| Pydantic field | Env var | TOML | Default | Notes |
|---|---|---|---|---|
| `storage_backend` | `RAG_STORAGE_BACKEND` | top-level `storage_backend` | `embedded` | `embedded` \| `managed` \| `external`. Anything else is rejected at config load. |
| `storage_url` | `RAG_STORAGE_URL` | top-level `storage_url` | unset | **Required** for `external`. Not required for `managed` (the service fills it in). |
| `storage_api_key` | `RAG_STORAGE_API_KEY` | top-level `storage_api_key` | unset | API key for an `external` server. |
| `qdrant_binary` | `RAG_QDRANT_BINARY` | top-level `qdrant_binary` | unset | Explicit path to `qdrant.exe` for `managed`. A path that is set but missing is an error, not a silent downgrade. |
| `qdrant_http_port` | `RAG_QDRANT_HTTP_PORT` | top-level `qdrant_http_port` | unset → `21500` | Managed-engine HTTP port. |
| `qdrant_grpc_port` | `RAG_QDRANT_GRPC_PORT` | top-level `qdrant_grpc_port` | unset → `21501` | Managed-engine gRPC port. |
| `instance_id` | `RAG_INSTANCE_ID` | top-level `instance_id` | unset | Names this installation's engine. A deliberate second managed instance needs non-default ports **and** an `instance_id`. |
| `collection_strategy` | `RAG_COLLECTION_STRATEGY` | top-level `collection_strategy` | `shared` | `shared` (one collection + `project_id` filter) \| `per_project` (one collection per project). Rejected at load if anything else. A clean install's canonical config writes `per_project`. |
| `qdrant_path` | `RAG_QDRANT_PATH` | top-level `qdrant_path` | `{data_dir}/qdrant` | Embedded-mode storage directory. |
| `collection_name` | `RAG_COLLECTION_NAME` | top-level `collection_name` | `markdown_kb` | The single collection of the `shared` layout. `per_project` names collections `proj_<uuid>` / `fw_<slug>_<digest>` instead. Do not change casually. |

Change engine or layout with `rag storage backend …` / `rag storage strategy …` rather than by hand — both require a full re-index.

## Embedding

| Pydantic field | Env var | TOML | Default | Notes |
|---|---|---|---|---|
| `embedding_model` | `RAG_EMBEDDING_MODEL` | top-level `embedding_model` | `all-MiniLM-L6-v2` | Changing requires a full rebuild. |
| `embedding_dim` | `RAG_EMBEDDING_DIM` | top-level `embedding_dim` | `384` | Must match the model's output dimensionality. |

## Chunking and file support

| Pydantic field | Env var | TOML | Default | Notes |
|---|---|---|---|---|
| `chunk_size` | `RAG_CHUNK_SIZE` | top-level `chunk_size` | `400` | Target tokens per chunk. |
| `chunk_overlap` | `RAG_CHUNK_OVERLAP` | top-level `chunk_overlap` | `100` | Overlap tokens between adjacent chunks. |
| `index_source_code` | `RAG_INDEX_SOURCE_CODE` | top-level `index_source_code` | `false` | Global default only. Per project it is superseded by `ProjectConfig.mode`. |

## Content and projects

| Pydantic field | Env var | TOML | Default | Notes |
|---|---|---|---|---|
| `content_root` | `RAG_CONTENT_ROOT` | top-level `content_root` | `.` | **v1 legacy.** Each immediate subdirectory is a project unless explicit `[[projects]]` is set. |
| `projects` | (TOML only) | `[[projects]]` array | `[]` | Explicit list of `ProjectConfig` entries. |
| `config_version` | `RAG_CONFIG_VERSION` | top-level `version` | `1` (absent key) | Schema version of the config file. The current schema is `3` (`config.CONFIG_VERSION`); only the migrator (`rag upgrade`, or the service at startup) changes it. |

`ProjectConfig` fields (per entry in `[[projects]]`):

| Field | Type | Default | Notes |
|---|---|---|---|
| `id` | string | (required) | Unique, used in storage keys and payload filter. |
| `name` | string | `id` | Display name. |
| `path` | string | (required) | Absolute path to the project folder. |
| `enabled` | bool | `true` | Skip if `false`. |
| `ignore_patterns` | list[string] | `[]` | Per-project ignore patterns. |
| `mode` | `docs` \| `code` \| `general` | `docs` | What the project indexes. A legacy per-project `index_source_code` is converted on load (`true` → `general`, else `docs`). |
| `dependencies` | list[string] | `[]` | Ids from the `[[dependencies]]` catalog this project links. |
| `dependency_paths` | list[string] | `[]` | **Legacy.** Adopted into catalog entries + links at load, then emptied. |

## Shared dependencies

| Pydantic field | Env var | TOML | Default | Notes |
|---|---|---|---|---|
| `dependencies` | (TOML only) | `[[dependencies]]` array | `[]` | Catalog of shared dependency folders (`id`, `name`, `path`, `enabled`). Used only under `collection_strategy = "per_project"`. |

## Retrieval

| Pydantic field | Env var | TOML | Default | Notes |
|---|---|---|---|---|
| `top_k` | `RAG_TOP_K` | top-level `top_k` | `10` | Default number of search results. |
| `score_threshold` | `RAG_SCORE_THRESHOLD` | top-level `score_threshold` | `0.3` | Below this, results are excluded entirely. See [Confidence Model](Core-Concepts-Confidence-Model). |
| `stale_index_hours` | `RAG_STALE_INDEX_HOURS` | top-level `stale_index_hours` | `24` | Index older than this is flagged stale in `/api/status`, `/health` and `rag doctor`. |

## State and data

| Pydantic field | Env var | TOML | Default | Notes |
|---|---|---|---|---|
| `data_dir` | `RAG_DATA_DIR` | top-level `data_dir` | dev: `<cwd>/data` · installed: `%LOCALAPPDATA%\RAGTools\data` | Single anchor for logs, PIDs, backups, markers. Follows `qdrant_path`'s parent if only `qdrant_path` is set. |
| `state_db` | `RAG_STATE_DB` | top-level `state_db` | `{data_dir}/index_state.db` | SQLite state tracker for incremental indexing. |
| `pending_change_limit` | `RAG_PENDING_CHANGE_LIMIT` | top-level `pending_change_limit` | `2000` | Files queued per project while its index is being replaced; past it the project is marked for a full re-scan. |

## Ignore rules and secrets

| Pydantic field | Env var | TOML | Default | Notes |
|---|---|---|---|---|
| `ignore_patterns` | `RAG_IGNORE_PATTERNS` | `[ignore].patterns` | `[]` | Global ignore patterns applied to every project. |
| `use_ragignore_files` | `RAG_USE_RAGIGNORE_FILES` | `[ignore].use_ragignore_files` | `true` | Honor per-directory `.ragignore` files. |
| `secret_allowlist` | `RAG_SECRET_ALLOWLIST` | top-level `secret_allowlist` | `[]` | Globs that re-include specific secret-bearing files. Empty = strict. |

## Service

| Pydantic field | Env var | TOML | Default | Notes |
|---|---|---|---|---|
| `service_host` | `RAG_SERVICE_HOST` | `[service].host` or top-level `service_host` | `127.0.0.1` | Do not bind publicly — no auth. |
| `allowed_hosts` | `RAG_ALLOWED_HOSTS` | top-level `allowed_hosts` | `[]` | Extra `Host` names the HTTP API answers to beyond the loopback names and `service_host`. See [HTTP API](Reference-HTTP-API). |
| `service_port` | `RAG_SERVICE_PORT` | `[service].port` or top-level `service_port` | installed: `21420`  · dev: `21421` | Dev offsets to 21421 to coexist with an installed service on the same host. The admin panel writes the top-level form. |
| `log_level` | `RAG_LOG_LEVEL` | top-level `log_level` | `INFO` | `DEBUG` / `INFO` / `WARNING` / `ERROR`. |

## Startup

| Pydantic field | Env var | TOML | Default | Notes |
|---|---|---|---|---|
| `startup_enabled` | `RAG_STARTUP_ENABLED` | `[startup].enabled` | unset | Autostart choice. Unset: a packaged service registers its login task on first boot. `false`: it never re-registers one (written by `rag service uninstall` and by the installer when its autostart box is unticked). `true`: written by `rag service install`. Through 3.5.3 the default was `false` and the key was not read. |
| `startup_delay` | `RAG_STARTUP_DELAY` | `[startup].delay` | `30` | Seconds to wait after login before starting the service. |
| `startup_open_browser` | `RAG_STARTUP_OPEN_BROWSER` | `[startup].open_browser` | `false` | Open the admin panel automatically after start. |

## Notifications, backups and housekeeping

| Pydantic field | Env var | TOML | Default | Notes |
|---|---|---|---|---|
| `desktop_notifications` | `RAG_DESKTOP_NOTIFICATIONS` | top-level | `true` | Desktop toasts for service events. |
| `notification_cooldown_seconds` | `RAG_NOTIFICATION_COOLDOWN_SECONDS` | top-level | `30.0` | Minimum gap between repeated notifications. |
| `backup_keep` | `RAG_BACKUP_KEEP` | top-level | `10` | State-DB backups kept (taken before destructive operations). |
| `reap_generations` | `RAG_REAP_GENERATIONS` | top-level | `false` | Let the generation reaper delete orphaned `proj_<uuid>_g<n>` collections. Off = dry run only. |
| `reap_grace_hours` | `RAG_REAP_GRACE_HOURS` | top-level | `24.0` | How long a generation collection must have been seen orphaned first. |

## Search telemetry

Recorded in `runtime.db`.

| Pydantic field | Env var | TOML | Default | Notes |
|---|---|---|---|---|
| `usage_record_query_text` | `RAG_USAGE_RECORD_QUERY_TEXT` | top-level | `false` | Store the query text. Off by default; other fields are always recorded. |
| `usage_retention_days` | `RAG_USAGE_RETENTION_DAYS` | top-level | `90` | Days of search rows kept. |
| `searches_keep` | `RAG_SEARCHES_KEEP` | top-level | `200000` | Row cap regardless of age. |
| `events_keep` | `RAG_EVENTS_KEEP` | top-level | `20000` | Activity events kept. |

## MCP tool access

| Pydantic field | Env var | TOML | Default | Notes |
|---|---|---|---|---|
| `mcp_tools` | `RAG_MCP_TOOLS` (JSON) | `[mcp].tools` table | project tools on, diagnostic tools off | Per-tool enable map for optional MCP tools. Core tools are always registered. See [MCP Tools](Reference-MCP-Tools). |

## Process-level only

These are not fields on `Settings` — they are environment variables consulted at path-resolution or process start:

| Env var | Purpose |
|---|---|
| `RAG_CONFIG_PATH` | Explicit path to the TOML config file. Overrides the `%LOCALAPPDATA%` / `./ragtools.toml` search. |
| `RAG_DATA_DIR` | Override the data directory. Honored in both dev and installed modes (also feeds `data_dir`). |
| `RAG_ENV_FILE` | Explicit `.env` path. Default: `<app_dir>\.env` when packaged, `./.env` in dev. |
| `RAG_PROFILE` | Runtime profile `installed` \| `dev` (`devenv.resolve_profile`). |
| `RAG_CLIENT_PROFILE` | Which client profile an MCP process serves. Unset = owner. |
| `RAG_EMBEDDING_OFFLINE_ONLY` | Never reach the Hugging Face Hub when loading the model (`embedding/encoder.py`). |

## TOML-to-field mapping rules

`config.py:_load_toml` flattens the TOML file into Pydantic field names with these rules:

- `[section]` + `key = value` → `section_key` (e.g. `[service].port` → `service_port`). If `section_key` is not a field, the value is ignored.
- `[ignore].patterns` → `ignore_patterns` (special case).
- `[ignore].use_ragignore_files` → `use_ragignore_files` (special case).
- Top-level `version = N` → `config_version` (renamed).
- Top-level `[[projects]]` array → `projects` list.
- Top-level scalar keys (e.g. `chunk_size = 500`) → field of the same name.

## Code paths
- `src/ragtools/config.py:Settings` (lines 413-616) — field definitions.
- `src/ragtools/config.py:_enforce_storage_contract` (lines 618-659) — engine / layout validation.
- `src/ragtools/config.py:_load_toml` (lines 321-349) — TOML flattening rules.
- `src/ragtools/config.py:_default_service_port` (line 405) — dev vs installed port policy.

## Deprecations
- `content_root` — v1 legacy. New configs should use `[[projects]]`. At runtime, `migrate_v1_to_v2` auto-discovers projects from `content_root` when `[[projects]]` is empty (see `config.py:migrate_v1_to_v2`, lines 797-832). No TOML is written back — that step is in-memory only.
- `dependency_paths` and per-project `index_source_code` — adopted into `dependencies` / `mode` at load.
