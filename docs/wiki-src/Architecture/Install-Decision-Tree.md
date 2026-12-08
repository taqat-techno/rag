# Architecture: Install Decision Tree

| | |
|---|---|
| **Owner** | TBD (proposed: eng lead) |
| **Last validated against version** | 3.5.3 |
| **Last reviewed** | 2026-12-07 |
| **Related decisions** | `docs/decisions.md` — Decision 9 (logging), Decision 10 (data directories), Decision 11 (startup strategy) |

## Context

Reg behaves differently when running from source (`pip install -e`) versus a packaged build (the Windows installer, or the macOS/Linux bundles). The behavioral fork is `config.py:is_packaged()`, which returns `True` iff `sys.frozen` is set — i.e. we are inside a PyInstaller bundle. Path-resolving and platform-integrating decisions branch off this one flag; the OS-specific paths come from the platform adapter (`ragtools.platform`).

## Decision link

- `docs/decisions.md` — data directories, startup strategy, logging.

## Diagram

```mermaid
flowchart TD
    Start([Process starts]) --> F{"sys.frozen set?<br/>PyInstaller bundle?"}
    F -- yes --> I[Installed mode]
    F -- no --> D[Dev mode]

    I --> ID["Data dir = app dir\data<br/>(Windows: %LOCALAPPDATA%\RAGTools\data)"]
    I --> IC["Config = app dir\config.toml<br/>(else ./ragtools.toml)"]
    I --> IP["Service port default = 21420"]
    I --> IT["Autostart self-registers on first boot"]

    D --> DD["Data dir = ./data/"]
    D --> DC["Config = ./ragtools.toml"]
    D --> DP["Service port default = 21421"]
    D --> DT["Autostart only via rag service install"]

    I --> L["Logs (both modes) = {data_dir}/logs/service.log<br/>SafeRotatingFileHandler 10MB x 3"]
    D --> L
```

## Walkthrough

1. **Detection.** `is_packaged()` checks `sys.frozen`. PyInstaller sets it; source installs do not.

2. **Data directory resolves.** `Settings.data_dir` (from `config.py:_resolve_data_dir`) is `RAG_DATA_DIR` if set (in every mode), else `<app dir>/data` in packaged mode, else `./data` resolved against the CWD. The app dir is `%LOCALAPPDATA%\RAGTools` on Windows, `~/Library/Application Support/RAGTools` on macOS, `$XDG_DATA_HOME/RAGTools` or `~/.local/share/RAGTools` on Linux. `qdrant_path` and `state_db` default under it.

3. **Config defaults.** In the absence of `RAG_CONFIG_PATH`, installed mode looks at `<app dir>/config.toml`, then `./ragtools.toml`; dev mode looks only at `./ragtools.toml`. See [Configuration Resolution](Architecture-Configuration-Resolution-Flow).

4. **Service port.** `Settings.service_port` defaults to 21420 when packaged and 21421 from source, so a source checkout does not collide with an installed service.

5. **Logging.** The service writes `{data_dir}/logs/service.log` in both modes through `SafeRotatingFileHandler` (10 MB, 3 backups), and echoes to stderr only when stderr is a terminal. The detached supervisor and service child's raw stdout/stderr go to `{data_dir}/logs/service.stdout.log`.

6. **Startup integration.** On a packaged boot the service self-registers autostart (`service/run.py:_ensure_autostart` → `startup.install_task`) if it is not already registered and `[startup] enabled` is not `false` (the opt-out `rag service uninstall` and an unticked installer box write); a source checkout skips auto-registration. `rag service install` registers explicitly in either mode — from source it registers the running interpreter (`python -m ragtools.cli service run ...`). The mechanism comes from the platform adapter: a Task Scheduler task on Windows, a systemd/launchd registration elsewhere.

## Code paths

- `src/ragtools/config.py:is_packaged` — PyInstaller detection.
- `src/ragtools/config.py:_resolve_data_dir` — data dir resolution (`Settings.data_dir`).
- `src/ragtools/config.py:_find_config_path` — config file resolution.
- `src/ragtools/config.py:_default_service_port` — 21420 vs 21421.
- `src/ragtools/service/logfiles.py` — log file names, rotation.
- `src/ragtools/service/startup.py` + `src/ragtools/platform/` — autostart registration.
- `installer.iss` — Inno Setup installer script (installs to `{autopf}\RAGTools`, `PrivilegesRequired=lowest`).

## Edge cases

- Running the frozen binary with `RAG_DATA_DIR=./data/` explicitly — honored; effectively "portable" mode.
- Running from source on Windows with `%LOCALAPPDATA%\RAGTools\` already present (from a prior installed build) — dev mode ignores it unless `RAG_CONFIG_PATH` or `RAG_DATA_DIR` point there.

## Invariants

- Installed and dev builds never share a data directory by default.
- `sys.frozen` is set once at process start; mode cannot change mid-run.
