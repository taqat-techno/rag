# SOP: Port Conflict Resolution

| | |
|---|---|
| **Owner** | TBD |
| **Last validated against version** | 3.5.3 |
| **Last reviewed** | 2026-12-07 |
| **Status** | Draft |

## Purpose
Diagnose and fix the case where the service cannot start because its configured port is already bound.

## Scope
Default service ports **21420** (installed) and **21421** (dev), or any overridden `service_port`. Also the managed storage engine's ports **21500** (HTTP) / **21501** (gRPC) when `storage_backend = "managed"`. Does not cover firewall/networking (everything binds 127.0.0.1).

## Trigger
- `rag service start` reports success but the service never answers (start does not check the port; the bind fails in the background and the supervisor gives up after 5 attempts).
- `rag service status` reports "Port N is occupied by a non-ragtools process" (exit 1). (`rag doctor` only shows the service as NOT RUNNING.)
- `/health` reports `storage_degraded_reason` saying the managed engine's port is held — the service fell back to the embedded engine.
- Two Reg installs on the same host colliding on a port.

## Preconditions
- [ ] The target port (see Inputs).
- [ ] Ability to list local TCP listeners.

## Inputs
- The configured port (`rag doctor` prints the service URL; or `service_port` / `[service].port` in the TOML config). Engine ports: `qdrant_http_port` / `qdrant_grpc_port` (or `RAG_QDRANT_HTTP_PORT` / `RAG_QDRANT_GRPC_PORT`).

## Steps

1. **Confirm the port is in use.**
   - Windows (PowerShell): `Get-NetTCPConnection -LocalPort 21420`
   - Windows (cmd): `netstat -ano | findstr 21420`
   - macOS / Linux: `lsof -iTCP:21420 -sTCP:LISTEN`

2. **Identify the offending process.**
   - Windows: look up the PID from `netstat -ano` in Task Manager.
   - macOS / Linux: `ps -p <pid>`.

3. **Decide.**
   - If it is a stray `rag` process → stop it (`rag service stop` or kill by PID).
   - If it is another app you need → change Reg's port.
   - If it is a `qdrant.exe` on 21500/21501 → it belongs to whichever installation started it. Do **not** kill it by name; stop the owning service. Ragtools reattaches only to an engine its own manifest (`<data_dir>/qdrant-owner.json`) vouches for and refuses any other. A deliberate second managed instance needs both non-default `qdrant_http_port`/`qdrant_grpc_port` **and** an explicit `instance_id`.

4. **Change the port — option A (env var, one-shot):**
   ```
   setx RAG_SERVICE_PORT 21430     # Windows (new shells)
   export RAG_SERVICE_PORT=21430   # macOS/Linux
   ```
   Start a new shell for the change to be visible to processes launched from it.

5. **Change the port — option B (TOML, persistent):**
   Edit the config file (see [Configuration Keys](Reference-Configuration-Keys)):
   ```toml
   [service]
   port = 21430
   ```
   (A top-level `service_port = 21430` is equivalent.) Or set the port on the admin panel Settings page, which writes the file. Restart the service.

6. **Restart and verify.**
   ```
   rag service start
   rag service status
   ```

## Validation / expected result
- `rag service status` shows running on the expected port.
- `curl http://127.0.0.1:<port>/health` returns **200**.
- The previously-occupying process is either stopped or on a different port.

## Failure modes
| Symptom | Likely cause | Fix |
|---|---|---|
| Change to TOML has no effect | Service not restarted | Restart the service. |
| Change to env has no effect | Service was launched from a shell that does not see the env var | Relaunch from the shell where the env is visible. |
| CLI/MCP still probe old port | They read their own `Settings` at launch | Ensure the same config source is visible to CLI/MCP as to the service. See [Configuration Precedence](Operational-SOPs-Configuration-Configuration-Precedence). |
| Autostart still uses the old port | The login task's command line carries `--port` from when it was registered | Re-run `rag service install` after changing the port. |
| New port also bound | Rare but possible on congested hosts | Pick another port; confirm first via step 1. |

## Recovery / rollback
- Revert the override; restart the service.

## Related code paths
- `src/ragtools/config.py:_default_service_port`.
- `src/ragtools/service/run.py` — bind step.
- `src/ragtools/service/process.py:service_status` — foreign-listener detection.
- `src/ragtools/service/engine_ownership.py` — managed-engine port ownership (reattach / refuse).

## Related commands
- `rag doctor`, `rag service status / start / stop`.

## Change log
- 2026-04-18 — Initial draft.
