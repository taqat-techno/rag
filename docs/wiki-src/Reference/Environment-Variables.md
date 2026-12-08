# Reference: Environment Variables

| | |
|---|---|
| **Owner** | TBD (proposed: eng lead) |
| **Last validated against version** | 3.5.3 |
| **Last reviewed** | 2026-12-07 |
| **Source of truth** | `src/ragtools/config.py` — `Settings` (prefix `RAG_`) + `get_data_dir` / `_resolve_data_dir` / `_find_config_path` |

Every environment variable Reg consults. Env values override TOML and `.env` — see [Configuration Precedence](Operational-SOPs-Configuration-Configuration-Precedence).

## Settings variables (prefix `RAG_`)

Every `Settings` field exposes an env var by uppercasing the field name and prefixing `RAG_`. See [Configuration Keys](Reference-Configuration-Keys) for types, defaults, and full descriptions. The most used:

| Env var | Controls |
|---|---|
| `RAG_STORAGE_BACKEND` | Storage engine: `embedded` / `managed` / `external`. |
| `RAG_STORAGE_URL` | Server address for `external` (required there). |
| `RAG_STORAGE_API_KEY` | API key for an `external` server. |
| `RAG_COLLECTION_STRATEGY` | Collection layout: `shared` / `per_project`. |
| `RAG_QDRANT_BINARY` | Path to `qdrant.exe` for `managed`. |
| `RAG_QDRANT_HTTP_PORT` | Managed-engine HTTP port (default `21500`). |
| `RAG_QDRANT_GRPC_PORT` | Managed-engine gRPC port (default `21501`). |
| `RAG_INSTANCE_ID` | Names this installation's managed engine. |
| `RAG_QDRANT_PATH` | Embedded-mode storage directory. |
| `RAG_COLLECTION_NAME` | Collection name of the `shared` layout (`markdown_kb`). |
| `RAG_EMBEDDING_MODEL` | Model ID for Sentence-Transformers. |
| `RAG_EMBEDDING_DIM` | Embedding dimensionality. Must match the model. |
| `RAG_CHUNK_SIZE` | Target tokens per chunk. |
| `RAG_CHUNK_OVERLAP` | Overlap tokens between adjacent chunks. |
| `RAG_INDEX_SOURCE_CODE` | Global default for code indexing; per project, `mode` wins. |
| `RAG_CONTENT_ROOT` | Legacy v1 content root. |
| `RAG_CONFIG_VERSION` | Config schema version. |
| `RAG_TOP_K` | Default number of search results. |
| `RAG_SCORE_THRESHOLD` | Minimum cosine score for inclusion. |
| `RAG_STALE_INDEX_HOURS` | Hours before the index is reported stale. |
| `RAG_STATE_DB` | Path to SQLite state DB. |
| `RAG_IGNORE_PATTERNS` | Global ignore patterns (gitignore syntax). |
| `RAG_USE_RAGIGNORE_FILES` | Honor per-directory `.ragignore` files (`true` / `false`). |
| `RAG_SECRET_ALLOWLIST` | Globs re-including specific secret-bearing files. |
| `RAG_SERVICE_HOST` | Service bind host. Keep `127.0.0.1` — no auth. |
| `RAG_ALLOWED_HOSTS` | Extra `Host` names the HTTP API accepts. |
| `RAG_SERVICE_PORT` | Service bind port. |
| `RAG_LOG_LEVEL` | `DEBUG` / `INFO` / `WARNING` / `ERROR`. |
| `RAG_STARTUP_ENABLED` | Register/respect auto-start on login. |
| `RAG_STARTUP_DELAY` | Seconds to wait after login before start. |
| `RAG_STARTUP_OPEN_BROWSER` | Open the admin panel on auto-start. |
| `RAG_USAGE_RECORD_QUERY_TEXT` | Store query text in search telemetry (default off). |
| `RAG_MCP_TOOLS` | Per-tool MCP enable map (JSON object). |

## Path-resolution and process variables

Not Pydantic fields — consulted directly by code before or outside `Settings`.

| Env var | Consulted by | Purpose |
|---|---|---|
| `RAG_CONFIG_PATH` | `config.py:_find_config_path` | Explicit path to the TOML config file. Highest priority in config-file resolution. If set but the file does not exist, **no config file is loaded** (not a silent fallthrough). |
| `RAG_DATA_DIR` | `config.py:get_data_dir`, `config.py:_resolve_data_dir` | Override the computed data directory. Honored in both dev and installed modes; also becomes the `data_dir` setting. |
| `RAG_ENV_FILE` | `config.py:_default_env_file` | Explicit path to the `.env` file. |
| `RAG_PROFILE` | `devenv.py:resolve_profile` | Runtime profile `installed` \| `dev`. Unset: packaged → `installed`, source → `dev`. |
| `RAG_CLIENT_PROFILE` | MCP server | Which client profile the MCP process serves. Unset = owner (all tools, all projects). A named-but-absent id fails closed. |
| `RAG_EMBEDDING_OFFLINE_ONLY` | `embedding/encoder.py` | Never reach the Hugging Face Hub when loading the model. |

## Platform variables Reg reads

Reg does not set these, but reads them when resolving paths (`src/ragtools/platform/`):

| Env var | Platform | Purpose |
|---|---|---|
| `LOCALAPPDATA` | Windows | Base for installed-mode app dir (`%LOCALAPPDATA%\RAGTools\`). Falls back to `~\AppData\Local`. |
| `APPDATA` | Windows | Base of the Startup folder. |
| `HOME` | macOS / Linux | Base for `~/Library/Application Support/RAGTools/` (macOS) and the XDG fallback (Linux). |
| `XDG_DATA_HOME` | Linux | Base for installed-mode app dir (`$XDG_DATA_HOME/RAGTools`, default `~/.local/share/RAGTools`). |

## `.env` file

`Settings` loads a `.env` file at a lower priority than real env vars (init > env > TOML > `.env` > defaults). Its location is **not** the process CWD in packaged mode: `config.py:_default_env_file` resolves `RAG_ENV_FILE` first, then `<app_dir>\.env` when packaged, and `./.env` only in a source checkout. Keys that are not `Settings` fields are ignored (`extra = "ignore"`). Use this for dev machines; do not commit it.

## Type coercion

Pydantic coerces env strings to field types. Expect:

- Integers and floats parsed directly. `RAG_TOP_K=not-a-number` → startup error.
- Booleans: `true` / `false` / `1` / `0` / `yes` / `no` — case-insensitive.
- Lists (e.g. `RAG_IGNORE_PATTERNS`): JSON array syntax — `RAG_IGNORE_PATTERNS='["drafts/", "*.tmp"]'`.
- Complex types (`projects`, `dependencies`, `mcp_tools`): accepted only as JSON (e.g. `RAG_PROJECTS='[{"id":"a","path":"C:/x"}]'`); use TOML instead.

## Code paths

- `src/ragtools/config.py:Settings` (lines 413-616).
- `src/ragtools/config.py:_find_config_path` (line 244).
- `src/ragtools/config.py:get_data_dir` (line 219).
- `src/ragtools/config.py:_resolve_data_dir` (line 371).
- `src/ragtools/config.py:_default_env_file` (line 270).
- `src/ragtools/config.py:_get_app_dir` (line 204) — delegates to the platform adapter.
