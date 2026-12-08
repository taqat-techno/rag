# Reference: File Layout

| | |
|---|---|
| **Owner** | TBD (proposed: ops lead) |
| **Last validated against version** | 3.5.3 |
| **Last reviewed** | 2026-12-07 |
| **Source of truth** | `src/ragtools/config.py` — `_resolve_data_dir`, `get_data_dir`, `_get_app_dir`, `_find_config_path`; `installer.iss`; `rag.spec` |

Where every file Reg creates or reads lives. Behavior differs between dev and installed modes — see [Install Decision Tree](Architecture-Install-Decision-Tree).

Everything the service writes lives under one anchor, the **data dir** (`settings.data_dir`): `<cwd>/data` in a source checkout, `<app_dir>/data` when packaged, or `RAG_DATA_DIR` if set (`config.py:_resolve_data_dir`).

## Data dir contents (both modes)

```
<data_dir>/
├── qdrant/                       # Embedded-engine storage (storage_backend = embedded)
├── qdrant-server/                # Managed-engine storage (storage_backend = managed)
├── bin/                          # Optional location for qdrant.exe (managed)
├── index_state.db                # SQLite state (per-file hash)
├── registry.db                   # Project identity (per_project layout only)
├── frameworks.db                 # Shared-dependency corpora (per_project layout only)
├── runtime.db                    # Activity events + search telemetry
├── profiles.db                   # Client profiles
├── pending_changes.db            # Changes queued while a project's index is replaced
├── qdrant-owner.json             # Managed-engine ownership manifest
├── engine-identity.json          # Managed-engine identity
├── rebuild-intent.json           # Present while a destructive rebuild is in progress
├── boot_marker.json              # Service boot marker
├── service.pid                   # PID file (while service is running)
├── supervisor.pid                # Supervisor PID file
├── tray.pid                      # Tray PID file
├── backups/                      # State-DB backups taken before destructive operations
└── logs/
    ├── service.log               # SafeRotatingFileHandler, 10 MB x 3 (service.log.1..3)
    ├── service.stdout.log        # Raw stdout/stderr of supervisor + service child, rotated at start
    ├── qdrant.log                # Managed-engine output, rotated at engine start
    └── supervisor_gave_up.json   # Written when the supervisor stops restarting the service
```

Not every file exists on every install — the layout- and engine-specific ones appear only when that mode is in use.

## Dev mode (source install, `sys.frozen` is false)

Paths are relative to the current working directory (CWD) of the process — usually the repo root.

```
<cwd>/
├── ragtools.toml                 # Optional config file (not checked in)
├── .env                          # Optional env-var overrides (not checked in)
└── data/                         # The data dir — see above
```

- Dev mode writes the same `data/logs/service.log` as an installed service; log records are additionally echoed to stderr only when stderr is a terminal (`service/run.py`).
- A dev runtime started with `--profile dev` / `RAG_PROFILE=dev` may use an isolated per-worktree data dir under `RAGTools-dev` (`devenv.py:dev_data_dir`).

## Installed mode — Windows

Binaries are installed by Inno Setup to `{autopf}\RAGTools` — `C:\Program Files\RAGTools\` for an all-users install, or `%LOCALAPPDATA%\Programs\RAGTools\` for the default per-user install (`PrivilegesRequired=lowest`). User data is per-user.

```
{autopf}\RAGTools\                # Binaries (installer-managed)
├── rag.exe                       # Console CLI
├── ragw.exe                      # Windowed (no-console) sibling, used for autostart and tray
├── launch.vbs                    # Start-menu launcher
├── bin\qdrant.exe                # Pinned managed engine (fetched into the bundle at build)
└── _internal\                    # PyInstaller bundle (Python runtime, ragtools, bundled model_cache)

%LOCALAPPDATA%\RAGTools\          # App dir (user data, read/write)
├── config.toml                   # User-writable config
├── .env                          # Optional (packaged mode reads this, not the CWD's)
└── data\                         # The data dir — see above
```

- PATH (user `HKCU\Environment`) receives the install directory when the "Add to PATH" task is selected.
- Task Scheduler entries (registered via `rag service install` / `rag tray install`): `\RAGTools\Service` running `ragw.exe service run --host … --port … --profile …`, and `\RAGTools\Tray`.

## Installed mode — macOS

Binaries live in the app bundle or a bundled directory layout. User data:

```
~/Library/Application Support/RAGTools/
├── config.toml
└── data/                         # The data dir — see above
```

## Installed mode — Linux

App dir `$XDG_DATA_HOME/RAGTools` (default `~/.local/share/RAGTools`), same shape as macOS.

## Per-project files (checked into user repos)

```
<user-project>/
├── .ragignore                    # Optional per-directory ignore rules (gitignore syntax)
├── ...                           # Subdirectories can carry their own .ragignore
└── *.md                          # Indexed content (plus source/config when the project mode is code or general)
```

## What to never delete while the service is running

- `data/qdrant/` / `data/qdrant-server/` — the engine holds these open. Deleting live files will corrupt state. See [Single-Process Invariant](Core-Concepts-Single-Process-Invariant).
- `data/index_state.db`, `registry.db`, `frameworks.db`, `runtime.db` — live SQLite connections may be mid-write.
- `service.pid` — start path relies on it to detect stale processes.
- `qdrant-owner.json` — the only proof that a running managed engine is this installation's.

For wipes, stop the service first. See [Data Reset](Operational-SOPs-Repair-Data-Reset) and [Nuclear Reset](Operational-SOPs-Repair-Nuclear-Reset).

## Path resolution summary

| Want the path to... | Dev mode | Installed Windows | Installed macOS |
|---|---|---|---|
| Config file (on read) | `./ragtools.toml` | `%LOCALAPPDATA%\RAGTools\config.toml` | `~/Library/Application Support/RAGTools/config.toml` |
| Config file (on write) | `./ragtools.toml` | `%LOCALAPPDATA%\RAGTools\config.toml` | `~/Library/Application Support/RAGTools/config.toml` |
| Data dir | `./data/` | `%LOCALAPPDATA%\RAGTools\data\` | `~/Library/Application Support/RAGTools/data/` |
| Qdrant storage (embedded) | `./data/qdrant/` | `{data_dir}\qdrant\` | `{data_dir}/qdrant/` |
| Qdrant storage (managed) | `./data/qdrant-server/` | `{data_dir}\qdrant-server\` | `{data_dir}/qdrant-server/` |
| State DB | `./data/index_state.db` | `{data_dir}\index_state.db` | `{data_dir}/index_state.db` |
| Service log | `./data/logs/service.log` | `{data_dir}\logs\service.log` | `{data_dir}/logs/service.log` |
| PID file | `./data/service.pid` | `{data_dir}\service.pid` | `{data_dir}/service.pid` |

Any of these can be overridden — see [Environment Variables](Reference-Environment-Variables) (`RAG_CONFIG_PATH`, `RAG_DATA_DIR`, `RAG_QDRANT_PATH`, `RAG_STATE_DB`).

## Code paths

- `src/ragtools/config.py:_get_app_dir` (line 204) — platform app dir, via `ragtools.platform` adapter.
- `src/ragtools/config.py:get_data_dir` (line 219) — app dir resolution with `RAG_DATA_DIR` override.
- `src/ragtools/config.py:_find_config_path` (line 244) — config file resolution with `RAG_CONFIG_PATH` override.
- `src/ragtools/config.py:_resolve_data_dir` (line 371) — the data-dir anchor.
- `src/ragtools/config.py:_default_qdrant_path`, `_default_state_db` (lines 397-402) — default path factories.
- `src/ragtools/service/logfiles.py` — log file names and rotation sizes.
- `src/ragtools/service/managed_qdrant.py:find_qdrant_binary` — where `qdrant.exe` is looked for.
