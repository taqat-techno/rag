# Runbook: Port 21420 In Use

| | |
|---|---|
| **Owner** | TBD |
| **Last validated against version** | 3.5.3 |
| **Last reviewed** | 2026-12-07 |
| **Related failure codes** | TBD — see [Known Failure Codes](Reference-Known-Failure-Codes) |
| **Status** | Draft |

Covers installed default port **21420** and dev default **21421** interchangeably. This is the reactive triage view; for the operational "change the port" flow see [Port Conflict Resolution](Operational-SOPs-Service-Port-Conflict-Resolution).

Not covered here: the managed Qdrant engine's own ports (**21500** HTTP / **21501** gRPC). An occupied engine port is resolved before anything is spawned — the service reattaches only if its ownership manifest vouches for the listener, otherwise it refuses and falls back to the embedded engine with the reason in `/health` → `storage_degraded_reason`. Do not kill whatever holds 21500 to "fix" that.

## Symptom

- `rag service start` prints "Service started" (it only spawns a detached process), but the service never answers; the bind error is in `{data_dir}/logs/service.stdout.log` / `service.log`. With `--wait` the start fails after the timeout.
- `rag service status` prints **Port N is occupied by a non-ragtools process (PID x)** — a listener answered `/health` without the ragtools identity markers and no ragtools PID is alive.
- `rag doctor` disagrees with what you see on the port. Its Service row only checks for an HTTP 200 from `/health` and does not verify identity, so a foreign server returning 200 shows as RUNNING; use `rag service status`, which does.

## Quick check

- Windows (PowerShell): `Get-NetTCPConnection -LocalPort 21420`
- Windows (cmd): `netstat -ano | findstr 21420`
- macOS / Linux: `lsof -iTCP:21420 -sTCP:LISTEN`

Replace 21420 with 21421 on dev.

## Diagnostic commands

| Command | What it tells you |
|---|---|
| `netstat -ano \| findstr <port>` | PID of the current listener |
| `tasklist /FI "PID eq <pid>"` | What the listening PID actually is |
| `rag service status` | Whether the legitimate Reg service is that listener (exit 0 running/starting, 1 down or foreign listener, 2 internal error) |
| `rag doctor` | End-to-end config + service + collection health |

## Root causes

1. **Reg service already running.** Legitimate — the listener is the service you meant to start. `rag service status` confirms.
2. **Stray Reg process.** A prior `rag service start` did not fully clean up; process still alive.
3. **Another app on the same port.** Dev tool, developer proxy, custom HTTP server — anything can grab 21420/21421.
4. **Wrong mode on wrong port.** Installed mode bound to dev port or vice versa via env override.

## Fix procedure

### If cause = Reg service already running
Do nothing. `rag service start` refuses with "Service already running (PID n)" or "Supervisor already running (PID n)"; use `rag service status`, or `rag service stop` followed by `rag service start` if a restart is needed (there is no `rag service restart` command).

### If cause = stray Reg process
1. Get the PID from the netstat / lsof output.
2. `rag service stop` — reads the instance id from `GET /identity`, sends `POST /api/shutdown?confirm=<instance_id>`, waits up to 6 s, then force-kills the PIDs in `supervisor.pid` (first, so it cannot respawn) and `service.pid`.
3. If still running: kill directly — Windows: `taskkill /PID <pid> /F`; Unix: `kill -9 <pid>`. Only kill a PID you have confirmed is a `rag` process. A force-killed service using the managed backend leaves its `qdrant.exe` running; the next start reattaches to it through the ownership manifest, so do not kill the engine separately.
4. Retry `rag service start`.

### If cause = another app
Pick one. Either:
- **Move Reg** to another port. Follow [Port Conflict Resolution](Operational-SOPs-Service-Port-Conflict-Resolution) — env override for one-shot, TOML for persistent.
- **Move the other app** to another port. External-tool-specific.

### If cause = wrong mode on wrong port
Unset conflicting env vars (`RAG_SERVICE_PORT`), re-resolve with `rag doctor`, retry. See [Configuration Precedence](Operational-SOPs-Configuration-Configuration-Precedence).

## Verification

- `rag service status` shows running on the expected port.
- `curl http://127.0.0.1:<port>/health` returns **200**.
- Only one listener on that port — `netstat` / `lsof` shows a single line.

## Escalation

If the port appears free yet Reg still fails to bind, capture:
- `netstat -ano` full output.
- Windows Defender Firewall state (`netsh advfirewall show allprofiles` — ensure localhost is not blocked).
- `rag doctor` and `service.log` tail.

## Related
- SOP: [Port Conflict Resolution](Operational-SOPs-Service-Port-Conflict-Resolution).
- SOP: [Start and Stop Service](Operational-SOPs-Service-Start-and-Stop-Service).
- Architecture: [Service Lifecycle](Architecture-Service-Lifecycle).
