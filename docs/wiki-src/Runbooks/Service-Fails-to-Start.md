# Runbook: Service Fails to Start

| | |
|---|---|
| **Owner** | TBD (proposed: ops lead) |
| **Last validated against version** | 3.5.3 |
| **Last reviewed** | 2026-12-07 |
| **Related failure codes** | TBD — see [Known Failure Codes](Reference-Known-Failure-Codes) |
| **Status** | Draft |

## Symptom

One or more of:
- `rag service start` returns, but `rag service status` stays **down** or **starting** for more than 60 s. (`rag service start --wait` fails instead of returning.)
- `curl http://127.0.0.1:<port>/health` never returns **200**.
- `rag doctor` shows **Service: NOT RUNNING** after an explicit start.
- Service process exits immediately on launch (no PID file, or PID file appears and then disappears).

Not a start failure: `/health` answering 200 with `status: "migrating"` (a layout re-index is running — `rag service status` reports this as **starting**), or with `degraded: true` and a non-empty `storage_degraded_reason` (the managed engine could not be started or its port was held by something it does not own, so the service fell back to the embedded engine). Read `/health` → `issues` before treating either as a dead service.

## Quick check

```
rag service status
rag doctor
```

Then tail the logs in `{data_dir}/logs/` — installed: `%LOCALAPPDATA%\RAGTools\data\logs\`, dev: `./data/logs/`:
- `service.log` — the service's own log.
- `service.stdout.log` — raw stdout/stderr of the supervisor and the service child (tracebacks from before logging is set up land here).
- `last_crash.json` / `supervisor_gave_up.json` — crash record and the supervisor's give-up marker (5 crashes inside 300 s).

Or run in the foreground to see errors directly: `rag service run` (or `python -m ragtools.service.run` in dev).

## Diagnostic commands

| Command | What it tells you |
|---|---|
| `rag service status` | Is the service running, starting, down, or is a foreign process on the port |
| `rag doctor` | Python, dependencies, service, data dir, state DB, collection scale status |
| `Get-NetTCPConnection -LocalPort 21420` / `21421` (PowerShell) | Who, if anyone, is bound to the service port |
| `rag storage show` | Which storage engine and collection layout are configured |
| `type {data_dir}\logs\service.log` | Startup errors (encoder load, Qdrant open, config parse) |
| `type {data_dir}\logs\service.stdout.log` | Early tracebacks and supervisor output |
| `rag service run` | Run in foreground to see errors directly |

## Root causes

Ordered by frequency:

1. **Port in use.** Another process holds 21420/21421. → [Port 21420 In Use](Runbooks-Port-21420-In-Use).
2. **Qdrant lock contention (embedded backend only).** Another process (CLI direct path, a direct-mode MCP session, external viewer) already owns the data dir. → [Qdrant Lock Contention](Runbooks-Qdrant-Lock-Contention).
3. **Encoder failed to load.** The model is loaded from the local cache first with the network disabled — installed builds ship it in `<install dir>\model_cache` — and the Hub is contacted only on a cache miss (never when `RAG_EMBEDDING_OFFLINE_ONLY=1`). Failure raises `ModelUnavailable` naming the caches searched; `last_crash.json` records `subsystem: encoder`. Causes: cache miss with no network, corrupt cache, disk full.
4. **Data dir not writable.** `RAG_DATA_DIR` points at an unwritable path, or `%LOCALAPPDATA%\RAGTools\` lost permissions.
5. **Packaging defect (installed mode).** PyInstaller hidden-import missing — `ModuleNotFoundError` during import.
6. **Stale PID file + live process.** `service.pid` / `supervisor.pid` names a PID that is alive but belongs to an unrelated process (PID reuse); `rag service start` refuses with "Service already running" / "Supervisor already running". PID files naming a dead PID are removed automatically.
7. **Config error.** `ragtools.toml` / `config.toml` has invalid TOML or types, or breaks the storage contract checked at load (`storage_backend` must be `embedded` / `managed` / `external`, `collection_strategy` must be `shared` / `per_project`, `external` requires `storage_url`).

## Fix procedure

### If cause = port in use
Go to [Port 21420 In Use](Runbooks-Port-21420-In-Use).

### If cause = Qdrant lock
Go to [Qdrant Lock Contention](Runbooks-Qdrant-Lock-Contention).

### If cause = encoder load failure
1. Read `last_crash.json` / `service.log` for the `ModelUnavailable` message — it lists the caches searched.
2. Installed build: confirm `<install dir>\model_cache` exists; if not, repair or reinstall (the installer ships the model there).
3. Dev / source install: the cache is `SENTENCE_TRANSFORMERS_HOME`, `HF_HUB_CACHE` or `HF_HOME` if set, otherwise the default Hugging Face cache (`~/.cache/huggingface/hub/models--sentence-transformers--all-MiniLM-L6-v2/`). Delete it if corrupt; on a cache miss confirm access to `huggingface.co`, or pre-warm the model elsewhere and copy the cache.
4. Retry `rag service start`.

### If cause = data dir not writable
1. Check the resolved data dir with `rag doctor`.
2. Fix permissions, or override with a writable path via `RAG_DATA_DIR`.
3. Retry start.

### If cause = PyInstaller missing import
1. Installed build only. Reproduce by running `rag service run` (not `start`) so errors surface.
2. If a hidden import is missing, the fix is in `rag.spec` — this is a release defect, not a user-fixable issue. File an issue with the traceback.

### If cause = stale PID file + live other process
1. `type {data_dir}\service.pid` and `{data_dir}\supervisor.pid` — note the PIDs.
2. Confirm whether each PID is a live Reg process (`tasklist /FI "PID eq <pid>"`).
3. If it is **not** a Reg process, delete that PID file and retry. Do not kill the unrelated process that happens to hold the reused PID.

### If cause = config error
1. Run any `rag` command (e.g. `rag doctor`) — settings load fails and the TOML or validation error names the key and bad value.
2. Fix the TOML. See [Configuration Keys](Reference-Configuration-Keys).
3. Retry.

## Verification

- `rag service status` shows **ready** with a valid PID and port.
- `curl http://127.0.0.1:<port>/health` returns **200** with `"status": "ready"` (or `"migrating"` during a layout re-index) and `"degraded": false`. `collection` names the routed layout's knowledge base (not necessarily `markdown_kb` — under `per_project` there is no collection by that name).
- `rag doctor` shows green across Service, Data directory, and Collection (embedded backend: run it with the service stopped — see [Qdrant Lock Contention](Runbooks-Qdrant-Lock-Contention)).
- No repeating error lines in the recent tail of `service.log`.

## Escalation

If none of the causes match and `service.log` does not explain the failure:
1. Capture: `rag doctor` output, the last 100 lines of `service.log` and `service.stdout.log`, `last_crash.json` if present, `rag version`.
2. Try starting in foreground: `rag service run` — capture the full traceback.
3. File an issue with all three artifacts.

## Related
- SOP: [Start and Stop Service](Operational-SOPs-Service-Start-and-Stop-Service).
- Architecture: [Service Lifecycle](Architecture-Service-Lifecycle).
- Reference: [Known Failure Codes](Reference-Known-Failure-Codes).
