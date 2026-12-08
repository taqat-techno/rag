# SOP: Installed App vs Standalone Behavior

| | |
|---|---|
| **Owner** | TBD (proposed: ops lead) |
| **Last validated against version** | 3.5.3 |
| **Last reviewed** | 2026-12-07 |
| **Status** | Draft |

## Purpose
Reconcile behavioral differences between the packaged installer build and the dev/source install. Use this page when a user says "it works on my dev box but not on my installed box" (or vice versa), or when copying config/data between hosts.

## Scope
Covers runtime differences between the two install modes. Does not cover how to install (see [Fresh Install (Dev)](Operational-SOPs-Installation-Fresh-Install-Dev) / [Fresh Install (Packaged)](Operational-SOPs-Installation-Fresh-Install-Packaged)) or the code-level detection flow (see [Install Decision Tree](Architecture-Install-Decision-Tree)).

## Trigger
- Config, ports, or paths differ between two Reg hosts.
- A user on installed mode reports behavior different from dev docs (or vice versa).
- Preparing to migrate config or data between machines.

## Preconditions
- [ ] Know which install mode is active on each host.
- [ ] Ability to run `rag doctor` on each.

## Inputs
- `rag doctor` output from both hosts, for comparison.

## Detection

```
rag doctor --json
```
prints `install_mode` (`packaged` / `source`), `version`, the service URL (port) and `log_path` (which sits under the data dir). `rag upgrade --dry-run` prints the resolved config file. With the service up, `GET /identity` reports `data_dir` and `bound_port` (its own `install_mode` field is derived differently and is not reliable for a frozen build — use `rag doctor --json`).

## Steps — comparison table

| Aspect | Installed (packaged) | Standalone (dev) |
|---|---|---|
| Detection | `sys.frozen` is `True` | `sys.frozen` not set |
| Binary location | Windows: `%LOCALAPPDATA%\Programs\RAGTools\` (per-user default)  · macOS / Linux: wherever the release bundle was extracted | source checkout (venv) |
| Data dir default | Windows: `%LOCALAPPDATA%\RAGTools\data\`  · macOS: `~/Library/Application Support/RAGTools/data/`  · Linux: `$XDG_DATA_HOME/RAGTools/data/` or `~/.local/share/RAGTools/data/` | `./data/` (CWD) |
| Config file default | `<app dir>/config.toml` (Windows `%LOCALAPPDATA%\RAGTools\config.toml`; macOS / Linux as above without `data/`) | `./ragtools.toml` (CWD) |
| `.env` file | `<app dir>/.env` | `./.env` (CWD) |
| Service port default | `21420` | `21421` |
| Storage engine on a clean install | `managed` — the bundled `qdrant` binary is found, so the canonical config selects it | `embedded` — no bundled binary (unless `qdrant_binary` is set, one is in `<data_dir>/bin`, or `qdrant` is on `PATH`) |
| Collection layout on a clean install | `per_project` | `per_project` |
| Logging | Rotating file `{data_dir}/logs/service.log`, 10 MB × 3 | Same file under `./data/logs/`; also echoed to stderr when run in a terminal |
| PATH registration | Windows installer adds the program dir to the user `PATH` (optional task) | Venv-scoped |
| Startup task | Registered by the installer; the service also re-registers it on start if missing, unless `[startup] enabled = false` (set by `rag service uninstall` or an unticked installer box) | Not auto-registered; `rag service install` registers the venv interpreter |

`RAG_DATA_DIR` overrides the data dir in **both** modes. A source checkout never reads the installed app's config or data dir, even if they exist.

Any of these can be overridden per-process via `RAG_*` env vars or TOML — see [Environment Variables](Reference-Environment-Variables) and [Configuration Keys](Reference-Configuration-Keys).

## Validation / expected result
- `rag doctor` reports the expected mode on each host.
- Cross-host config copy works after adjusting paths (or, simpler, using env overrides to match the target mode).

## Failure modes
| Symptom | Likely cause | Fix |
|---|---|---|
| Dev box reads installed config unexpectedly | `RAG_CONFIG_PATH` or `RAG_DATA_DIR` set globally | Unset or re-point. |
| Installed service cannot find CWD config | Installed mode does not read `./ragtools.toml` | Place config at `%LOCALAPPDATA%\RAGTools\config.toml` or set `RAG_CONFIG_PATH`. |
| Config copied from dev to installed fails | Paths reference the dev tree | Use env overrides, or rewrite paths to the installed data dir. |
| Copied config, but search is empty on the target | `storage_backend` / `collection_strategy` in the copied file differ from what the target's index was built with; the index lives in the data dir, not the config | Re-index on the target (the config only lists projects), or keep the target's storage keys. See `rag storage show`. |
| Same query, different results on the two hosts | Different engine/layout (`managed` vs `embedded`), or different project modes | Compare `rag storage show` and `rag project list` on both. |

## Recovery / rollback
N/A — this SOP is diagnostic.

## Related code paths
- `src/ragtools/config.py:is_packaged` — mode detection.
- `src/ragtools/config.py:_resolve_data_dir` / `get_data_dir` — data dir resolution.
- `src/ragtools/config.py:_find_config_path`, `_default_env_file` — config / `.env` resolution.
- `src/ragtools/config.py:_default_service_port` — port defaults.
- `src/ragtools/upgrade/migrate.py:_recommended_backend` — engine chosen on a clean install.

## Related commands
- `rag doctor --json`, `rag upgrade --dry-run`, `rag storage show`.

## Change log
- 2026-04-18 — Initial draft.
