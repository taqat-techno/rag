# Architecture: Watcher Flow

| | |
|---|---|
| **Owner** | TBD (proposed: eng lead) |
| **Last validated against version** | 3.5.3 |
| **Last reviewed** | 2026-12-07 |
| **Related decisions** | `docs/decisions.md` — Decision 12 (thread safety), Decision 15 (watcher unavailable paths), Decision 17 (lifecycle-owned autostart) |

## Context

The watcher gives users "edit a file, search finds it seconds later" behavior without re-indexing everything. It runs as a daemon thread inside the service process and indexes through the same `QdrantOwner` as the HTTP API, so it cannot conflict with user-triggered indexes.

## Decision link

- `docs/decisions.md` — thread safety, watcher unavailable paths, lifecycle-owned autostart.

## Diagram

```mermaid
flowchart TD
    Start([Service ready]) --> Init["autostart_watcher():<br/>start daemon thread<br/>watch every enabled project path that exists"]
    Init --> Loop{"watchfiles batch<br/>(debounce 3000 ms)"}
    Loop --> RI{".ragignore in batch?"}
    RI -- yes --> Reload[Clear ignore-rule caches]
    RI -- no --> Filter
    Reload --> Filter{"Indexable for its project?<br/>supported type + project mode<br/>not secret, not ignored"}
    Filter -- no --> Skip[Drop]
    Filter -- yes --> Project["Attribute to the DEEPEST<br/>configured project containing it"]
    Project --> QIndex["owner.run_incremental_index(project_id)<br/>for each affected project"]
    QIndex --> Busy{busy?}
    Busy -- yes --> Pending["Queue changes in pending_changes.db<br/>for replay"]
    Busy -- no --> State[Encode + upsert in windows,<br/>update state DB + activity log]
    Pending --> Loop
    State --> Loop
    Skip --> Loop
```

## Walkthrough

1. **Initialization.** The watcher's startup is owned by the service lifecycle: once the encoder + Qdrant are ready, the FastAPI lifespan calls `autostart_watcher()`, which starts the daemon thread. The thread builds per-project ignore rules (global patterns + the project's own) and subscribes `watchfiles` to every enabled project whose path exists. This replaced an earlier delayed HTTP self-POST that could miss the readiness window and leave the watcher silently inactive. Autostart is idempotent (no duplicate threads) and respects desired-state — a watcher the user explicitly stopped is **not** auto-restarted.

2. **Event batch arrives.** `watchfiles` (Rust-based, uses OS primitives: inotify / FSEvents / `ReadDirectoryChangesW`) yields batches of create / modify / delete events, grouped over a 3000 ms debounce window. This collapses editor save-storms into one batch.

3. **`.ragignore` changes.** If any changed path is a `.ragignore`, every project's ignore-rule cache is cleared before the batch is filtered.

4. **Indexability filter.** A changed path is kept only if its file type is supported, the owning project's mode (`docs` / `code` / `general`) admits it, it is not secret-bearing, and the three-layer ignore engine (built-in defaults, global + per-project patterns, `.ragignore` files) does not match it.

5. **Project identification.** Each path is attributed to the **deepest** configured project root that contains it, so a nested child project's changes are not filtered by its parent's mode.

6. **Incremental index.** For each affected project, the watcher calls `owner.run_incremental_index(project_id=...)`. That walks only that project's tree, skips unchanged hashes, deletes vanished files, and encodes + upserts changed files in windows of 30, taking the owner lock per window so HTTP requests are not starved.

7. **Busy or failed.** Only one indexing run executes at a time. If another run (typically a rebuild) holds the index mutex, or indexing raises, the batch's changes for that project are recorded in `pending_changes.db` and replayed after the run, or at the next service start.

8. **Unavailable paths.** A project path that does not exist when the watcher starts is skipped with a warning; it is picked up when the watcher next restarts (project change or service restart). An error while watching makes the thread restart with exponential backoff (see Edge cases). The 60-second per-path retry described in Decision 15 is not implemented in the current code.

9. **Project changes.** Adding, removing, enabling, or disabling a project restarts a running watcher with the new subscription set. The restart runs in a background thread and calls the lock-free start/stop internals (never the lock-acquiring route handlers), so it cannot self-deadlock on the watcher lock.

## Code paths

- `src/ragtools/service/watcher_thread.py` — daemon thread, multi-project watch loop, deepest-match attribution, retry/give-up lifecycle, replay queueing.
- `src/ragtools/watcher/observer.py` — `is_indexable_change` (shared predicate); also the legacy standalone watcher.
- `src/ragtools/service/routes.py` — `autostart_watcher()`, desired-state, lock-free start/stop internals, derived `state`.
- `src/ragtools/service/app.py` — the lifespan invokes `autostart_watcher()`.
- `src/ragtools/ignore.py` — ignore rules and their cache.
- `src/ragtools/service/owner.py` — `run_incremental_index`, index mutex, pending-change ledger.

## Edge cases

- **Bulk change (git pull, IDE rename)** — one batch can touch many files; each affected project gets one incremental run, which serializes behind the index mutex.
- **File moved across projects** — treated as delete from the old project and add to the new.
- **Symlinks** — link handling is `watchfiles`' default; ragtools does not configure it. Avoiding infinite loops is the user's responsibility.
- **Permission denied on a subdirectory** — logged and skipped. See [Watcher Permission Denied](Runbooks-Watcher-Permission-Denied).
- **Watcher thread dies** — within a session the thread retries with exponential backoff (5 s base) up to `_MAX_RETRIES` (5), then gives up (state `gave_up`, a desktop toast, and a `watcher_gave_up.json` marker in `logs/`). A give-up is not silent: it shows in `state` on `/api/watcher/status`, the watcher row in `rag doctor` / `/api/system-health`, and `degraded` on `/health`. The service *process* is respawned by the supervisor on a crash and restarted by the OS autostart mechanism's restart policy; a fresh process re-arms autostart. In-process auto-restart of a *given-up* thread (without a service restart) remains a deliberate non-goal.

## Invariants

- The watcher never holds the `QdrantOwner` lock across a whole run — only per window of files during encode + upsert.
- The watcher subscribes only to enabled projects.
- An explicit user stop (`desired_run` False) is respected: lifecycle autostart and project-edit restarts will not re-start a watcher the user deliberately stopped (a service restart re-arms it).
- `.ragignore` changes always clear the ignore cache before the batch is filtered.
- A change the watcher could not index right now is queued, not dropped.
