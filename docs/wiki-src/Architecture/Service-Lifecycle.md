# Architecture: Service Lifecycle

| | |
|---|---|
| **Owner** | TBD (proposed: eng lead) |
| **Last validated against version** | 3.5.3 |
| **Last reviewed** | 2026-12-07 |
| **Related decisions** | `docs/decisions.md` — Decision 1 (single-process), Decision 8 (service lifecycle), Decision 9 (logging), Decision 22 (engine has one owner), Decision 26 (whatever ends startup stops what startup started) |

## Context

The service is a long-running process that owns Qdrant exclusively. Start and stop sequences must be reliable on Windows (no `fork`), must recover cleanly when a prior run left stale PID files, and — with the managed storage engine — must start and stop the `qdrant.exe` child it owns.

## Decision link

- `docs/decisions.md` — service lifecycle, single-process Qdrant, engine ownership, startup teardown.

## Diagram

```mermaid
stateDiagram-v2
    [*] --> Off
    Off --> Starting : rag service start<br/>(supervisor spawns service)
    Starting --> Starting : PID file written<br/>config migrated<br/>managed engine started (if managed)<br/>encoder loaded + QdrantOwner created
    Starting --> Ready : uvicorn serving<br/>/health returns 200
    Ready --> Ready : watcher autostart<br/>runtime store + maintenance<br/>post-startup: autostart self-registration, startup sync
    Ready --> Stopping : POST /api/shutdown?confirm=instance_id
    Stopping --> Off : watcher stopped<br/>engine stopped<br/>PID files removed
    Ready --> Off : force-kill by PID (fallback)
```

## Walkthrough

### Start

1. `rag service start` spawns a detached process (`CREATE_NO_WINDOW | DETACHED_PROCESS` on Windows, a new session elsewhere) whose stdout/stderr go to `{data_dir}/logs/service.stdout.log`. By default that process is the **supervisor** (`rag service supervise`), which writes `supervisor.pid` and spawns the real service, respawning it if it exits non-zero (gives up after 5 failures in 300 s). `--no-supervise` launches the service directly.
2. The service runs `python -m ragtools.service.run` (source) or `rag service run` (packaged).
3. `run.main()` migrates the config (`bootstrap.ensure_config_current_once`), loads `Settings`, sets up `service.log`, and writes `{data_dir}/service.pid`.
4. uvicorn starts the FastAPI app; its lifespan runs `_start_service()` inside a `try`/`finally`:
   - config migration check, `Settings()`;
   - if `storage_backend = "managed"`: `EngineLifecycle` starts (or reattaches to) the pinned `qdrant.exe`, or the service falls back to embedded and records why;
   - the encoder loads and `QdrantOwner` is constructed (store opened, collections ensured) — 5-10 s on CPU;
   - the runtime store (`runtime.db`) and job worker start;
   - the watcher is started by `autostart_watcher()`;
   - the maintenance scheduler starts.
5. uvicorn binds `127.0.0.1:<service_port>` — `21420` installed, `21421` dev (`Settings.service_port`). `/health` returns **503** if the owner is not available and **200** once it is; the 200 body's `status` is `ready`, or `migrating` while a layout migration is in progress.
6. A post-startup thread waits for `/health` to return 200, then:
   - self-registers autostart if packaged and not yet registered;
   - sends a once-per-boot "service started" toast;
   - after 5 s, runs the startup sync: resume a pending layout migration, or replay changes captured during an interrupted rebuild and run an incremental index;
   - opens the admin panel in a browser only if launched with `--from-scheduler` and `startup_open_browser` (`[startup].open_browser`) is true.

### Shutdown (graceful)

1. `rag service stop` reads `instance_id` from `GET /identity` and sends `POST /api/shutdown?confirm=<instance_id>`. A caller with a restricted client profile also needs the `shutdown_service` capability.
2. The service stops the watcher (without recording a user stop), sets the shutdown event, and raises `SIGINT` inside its own process so uvicorn exits normally.
3. Lifespan teardown (`_stop_service`) stops background writers, asks `EngineLifecycle` to stop the managed engine (intent first, so the exit is not read as a crash), and closes the owner.
4. The process exits and `service.pid` is removed; the supervisor sees a clean exit and exits too.

### Shutdown (fallback)

`rag service stop` waits up to 6 s for the PID files to clear. If they don't, or `/api/shutdown` was unreachable, it force-kills by PID through the platform adapter — the supervisor first, so it cannot respawn the service — and removes both PID files.

## Code paths

- `src/ragtools/service/run.py` — `main()`, logging, PID file, `_post_startup`.
- `src/ragtools/service/app.py` — `lifespan`, `_start_service`, `_stop_service`.
- `src/ragtools/service/process.py` — detached spawn, PID files, `stop_service`.
- `src/ragtools/service/supervisor.py` — restart policy.
- `src/ragtools/service/engine_lifecycle.py` — managed engine start/supervision/stop.
- `src/ragtools/service/routes.py` — `/health`, `/identity`, `/api/shutdown`.
- `src/ragtools/service/owner.py` — `QdrantOwner`.
- `src/ragtools/service/watcher_thread.py` — watcher start/stop.
- `src/ragtools/service/startup.py` — autostart registration (via `ragtools.platform`).

## Edge cases

- **Stale PID file** from a crashed prior run: `rag service start` detects the PID is not alive, removes the file and continues.
- **Service port already bound** (21420 installed / 21421 dev) by another process: bind fails and the service exits; `rag service status` reports `port_occupied_foreign` when the listener is not ragtools. See [Port 21420 In Use](Runbooks-Port-21420-In-Use).
- **Embedded store locked** by a rogue process: Qdrant open fails; startup fails and teardown runs. See [Qdrant Lock Contention](Runbooks-Qdrant-Lock-Contention).
- **Managed engine port occupied by something it cannot prove is its own**: nothing is spawned; the service falls back to embedded and reports the reason on `/health` (`storage_degraded_reason`).
- **Startup raises after the engine started**: the `finally` around startup stops the engine, so it is not orphaned.
- **Shutdown while the watcher is mid-batch**: indexing holds the `QdrantOwner` lock per window of files; shutdown proceeds at the next boundary.

## Invariants

- At most one service process exists per data directory.
- `/health` never returns 200 until Qdrant is open and the encoder is loaded.
- The PID file reflects the running process while the service is alive; a surviving PID file with no live process is a recoverable error that the start path handles.
- Whatever startup started, teardown stops — including after a failed startup.
