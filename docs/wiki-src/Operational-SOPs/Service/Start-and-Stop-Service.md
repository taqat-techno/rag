# SOP: Start and Stop the Service

| | |
|---|---|
| **Owner** | TBD (proposed: ops lead) |
| **Last validated against version** | 3.5.3 |
| **Last reviewed** | 2026-12-07 |
| **Status** | Draft |

## Purpose
Start, stop, and check the Reg service from the CLI. This is the canonical way to control the long-running process that owns Qdrant.

## Scope
`rag service start / stop / status`. Does not cover auto-start registration (see [Install Startup Task](Operational-SOPs-Service-Install-Startup-Task)) or lifecycle internals (see [Service Lifecycle](Architecture-Service-Lifecycle)).

## Trigger
- User needs the service running to use the admin panel or to accelerate CLI/MCP.
- User needs to stop the service before a data or nuclear reset.
- Troubleshooting: confirming whether the service is actually up.

## Preconditions
- [ ] Reg installed.
- [ ] No conflicting process on the configured service port — see [Port Conflict Resolution](Operational-SOPs-Service-Port-Conflict-Resolution).

## Inputs
None — commands read values from `Settings`.

## Steps

### Start
```
rag service start
```
Spawns a detached **supervisor** process, which starts the real service and respawns it on a non-zero exit (gives up after 5 crashes in 300 s). Control returns to the shell immediately. `--no-supervise` launches the service directly; `--wait [--timeout 180]` blocks until `/health` answers and exits `1` if it never does. First start takes 5-10 s for encoder load; `/health` returns **503** until ready, then **200** with `status` `ready` — or `migrating` while a post-upgrade re-index is running (that is still serving). If the service or supervisor is already running, `start` says so and does nothing.

With `storage_backend = "managed"`, the service also starts (or reattaches to) its own `qdrant.exe` on 127.0.0.1:21500/21501; stopping the service stops that engine with it.

### Status
```
rag service status
```
Prints status (`ready` or `starting`), PID, port and host. Exit codes: `0` running or starting, `1` down, `2` the command itself failed. If a non-ragtools process answers on the port, it says so (with the PID when it can find it) and exits `1`.

### Stop (graceful)
```
rag service stop
```
Reads the running instance's id from `GET /identity` and sends `POST /api/shutdown?confirm=<instance_id>` (a shutdown without the matching id is refused). Waits up to 6 s for exit, then force-kills — supervisor first so it cannot respawn the service, then the service.

### Restart
```
rag service stop
rag service start
```

## Validation / expected result
- After `start`: `curl http://127.0.0.1:<port>/health` returns **200** within 10 s (longer on first run, or `status: "migrating"` during a re-index). Check `degraded` / `issues` in that body too.
- After `stop`: connection refused on the port; `service.pid` and `supervisor.pid` removed.
- `rag service status` reflects the actual state.

## Failure modes
| Symptom | Likely cause | Runbook / Fix |
|---|---|---|
| `start` returns but `/health` never reaches 200 | Encoder still loading or failed | Tail `{data_dir}/logs/service.log` (raw child output: `service.stdout.log`). [Service Fails to Start](Runbooks-Service-Fails-to-Start). |
| `start` reports success but the service never answers; `status` reports the port occupied | Another process holds the port (start does not check the port; the service fails at bind) | [Port Conflict Resolution](Operational-SOPs-Service-Port-Conflict-Resolution). |
| `stop` is slow | Shutdown endpoint unreachable or slow Qdrant close | Force-kill follows the 6 s graceful wait (about 5 s per process); if still alive, kill the PIDs in `{data_dir}/supervisor.pid` and `{data_dir}/service.pid`. |
| Stale PID file from a crashed run | Liveness is checked on read; a dead PID's file is removed | No action needed. |
| `/health` shows `storage_degraded_reason` | Managed engine could not start or its port was held by something it could not prove is its own; fell back to embedded | Read the reason; see [Port Conflict Resolution](Operational-SOPs-Service-Port-Conflict-Resolution) for 21500/21501. |
| Two services running | Launched from two different configs/data dirs | Stop one; pick a single canonical config. See [Installed App vs Standalone](Operational-SOPs-Runtime-Installed-App-vs-Standalone-Behavior). |

## Recovery / rollback
- Force-kill via OS if `stop` fails repeatedly. Do not kill a `qdrant.exe` by image name — on a machine with more than one installation it may not be yours; stopping the service stops the engine it owns.
- Remove stale `{data_dir}/service.pid` / `supervisor.pid` manually only if the PID does not correspond to a live process.

## Related code paths
- `src/ragtools/service/run.py` — service main.
- `src/ragtools/service/process.py` — subprocess spawn + PID management.
- `src/ragtools/service/supervisor.py` — restart policy.
- `src/ragtools/service/routes.py` — `/health`, `/identity`, `/api/shutdown`.

## Related commands
- `rag service start / stop / status / install / uninstall`.

## Change log
- 2026-04-18 — Initial draft.
