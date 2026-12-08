# Architecture: Configuration Resolution Flow

| | |
|---|---|
| **Owner** | TBD (proposed: eng lead) |
| **Last validated against version** | 3.5.3 |
| **Last reviewed** | 2026-12-07 |
| **Related decisions** | `docs/decisions.md` — Decision 2 (config file format & location), Decision 10 (data directories), Decision 18 (config migration at a single bootstrap seam) |

## Context

Every surface (CLI, MCP server, service) must resolve config deterministically. Disagreement between surfaces — e.g. CLI thinks the data dir is `./data/` and the service thinks it is `%LOCALAPPDATA%\RAGTools\data\` — is a whole class of confusing bugs. This flow is the single source of truth for how config is found and layered.

## Decision link

- `docs/decisions.md` — "Config File Format & Location"; "Data Directory Layout"; "Configuration Migration Runs at a Single Bootstrap Seam".
- [Architecture Decisions](Standards-and-Governance-Architecture-Decisions).

## Diagram

```mermaid
flowchart TD
    Start([Process starts]) --> Boot["Writers only (service, CLI, supervisor):<br/>bootstrap.ensure_config_current()<br/>migrate the TOML to CONFIG_VERSION"]
    Boot --> Env{"RAG_CONFIG_PATH set?"}
    Env -- yes --> EX0{File exists?}
    EX0 -- yes --> F1[Load that file]
    EX0 -- no --> None0[No file - defaults only]
    Env -- no --> P{"is_packaged()?<br/>sys.frozen"}
    P -- yes --> LA["app dir config.toml<br/>(Windows: %LOCALAPPDATA%\RAGTools\config.toml)"]
    P -- no --> CWD["./ragtools.toml"]
    LA --> EX1{Exists?}
    EX1 -- yes --> F2[Load it]
    EX1 -- no --> CWD
    CWD --> EX2{Exists?}
    EX2 -- yes --> F3[Load it]
    EX2 -- no --> None2[No file - defaults only]
    F1 --> Merge
    F2 --> Merge
    F3 --> Merge
    None0 --> Merge
    None2 --> Merge
    Merge["Merge: defaults ← .env ← TOML ← env vars ← init kwargs"] --> Done([Effective Settings])
```

## Walkthrough

Configuration resolves in five steps.

1. **Schema migration (writers only).** The service, the CLI (`_get_settings`) and the supervisor call `bootstrap.ensure_config_current_once()` before reading `Settings()`. It rewrites the TOML to the current `CONFIG_VERSION` (3) when needed. Read paths (searcher, MCP, `selfcheck`) do not migrate. A file that cannot be rewritten is reported, not fatal.

2. **Config file path.** `config.py:_find_config_path()` returns:
   1. `$RAG_CONFIG_PATH` if set **and the file exists**. If it is set but missing, the result is `None` (defaults only) — the other locations are not tried.
   2. Otherwise, in packaged mode, `<app dir>/config.toml` if it exists (Windows `%LOCALAPPDATA%\RAGTools\`, macOS `~/Library/Application Support/RAGTools/`, Linux `$XDG_DATA_HOME/RAGTools/` or `~/.local/share/RAGTools/`).
   3. Otherwise `./ragtools.toml` (CWD-relative) if it exists — in both modes.
   4. Otherwise `None` — defaults-only mode.

3. **Load file if present.** TOML parsed and flattened: `[section] key` becomes `section_key` (e.g. `[service] port` → `service_port`), `[ignore].patterns` → `ignore_patterns`, `version` → `config_version`, `[[projects]]` and `[[dependencies]]` stay lists.

4. **Pydantic `Settings` load.** `settings_customise_sources` orders the sources: init kwargs > `RAG_*` environment variables > TOML file > `.env` file > code defaults. The `.env` file is ragtools' own (`RAG_ENV_FILE`, else `<app dir>/.env` in packaged mode, else `./.env`), never another application's.

5. **Validation.** The storage contract is checked at load: `storage_backend` ∈ {embedded, managed, external}, `collection_strategy` ∈ {shared, per_project}, and `external` requires `storage_url`. An invalid value fails at startup, not at first use.

## Precedence

Highest to lowest:

1. Init kwargs (code constructing `Settings(...)` explicitly).
2. `RAG_*` environment variables.
3. TOML config file (resolved as above).
4. `.env` file.
5. Code defaults in `Settings` class.

## Code paths

- `src/ragtools/config.py` — `Settings`, `_find_config_path`, `_load_toml`, `TomlConfigSource`, `_resolve_data_dir`, `_default_env_file`, `is_packaged`, `get_config_write_path`.
- `src/ragtools/config.py:1-16` — precedence stated in file header (it omits the `.env` layer).
- `src/ragtools/bootstrap.py` — `ensure_config_current` / `ensure_config_current_once`.

## Edge cases

- `RAG_CONFIG_PATH` points at a non-existent file → no config file is loaded; settings fall back to env + defaults. It is not an error, and the installed/dev locations are not consulted.
- Env var present but invalid type (e.g. `RAG_TOP_K=not-a-number`) → Pydantic validation error at startup.
- Packaged build with no `%LOCALAPPDATA%\RAGTools\config.toml` → `./ragtools.toml` in the current directory is used if one exists there.
- Dev mode never reads the installed app's `config.toml` unless `RAG_CONFIG_PATH` points at it.

## Invariants

- A running service and a CLI command on the same machine resolve to the same effective settings unless the user changed env or working directory between them.
- Config writers preserve the `version` a file declares; only the migrator changes it.
- Changing config after startup takes effect on restart, except settings the admin panel / `PUT /api/config` apply to the running service. The service also overwrites `storage_backend` / `storage_url` on its own in-memory `Settings` when the managed engine starts or falls back to embedded.
