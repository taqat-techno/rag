# SOP: Install Startup Task (Windows)

| | |
|---|---|
| **Owner** | TBD |
| **Last validated against version** | 3.5.3 |
| **Last reviewed** | 2026-12-07 |
| **Status** | Draft |

## Purpose
Register or remove a Windows Task Scheduler entry so the Reg service starts automatically on login.

## Scope
Windows installed mode. The same command registers a systemd user unit (`ragtools.service`) on Linux and a LaunchAgent (`com.ragtools.service`) on macOS through the platform adapter; this SOP covers only Windows. From a source checkout the command also works, but it registers the venv interpreter (`python -m ragtools.cli service run ...`) and is not the intended setup.

## Trigger
- End user wants the service available after every reboot without manual start.
- Provisioning step on a production Windows host.
- `rag doctor` shows `Login startup` as `MISSING` or `WARN` (duplicate or legacy registrations).

## Preconditions
- [ ] Installed mode (`rag doctor --json` shows `"install_mode": "packaged"`).
- [ ] Windows with Task Scheduler.
- [ ] No admin rights needed — the task is registered for the current user only (logon trigger naming your account, `LeastPrivilege`).

## Inputs
None.

## Steps

### Register
```
rag service install
```
Creates (or replaces) the Task Scheduler task `\RAGTools\Service`, which runs `ragw.exe service run --host <service_host> --port <service_port> --profile installed` at your logon, after a delay (`--delay`, default 30 s). `ragw.exe` is the windowless sibling of `rag.exe`, so no console appears at login. The task restarts the service on failure (every 1 min, up to 3 times) and has no execution time limit. Registering also deletes superseded registrations: the v2 `RAGTools Service` / `RAGTools Watchdog` tasks and the `RAGTools.vbs` Startup-folder script. The config key `startup_enabled` is not consulted.

> The command's console output still prints `Task name: RAGTools Service` and `Command: python -m ragtools.service.run --from-scheduler`. Those lines are stale; the registered task is the one described above. It also prints "installed" even when registration failed — verify with the step below.

The tray icon has its own task, `\RAGTools\Tray` (`rag tray install`). The Windows installer registers both when "Start automatically on Windows login" is ticked.

### Verify
Task Scheduler UI → navigate to `\RAGTools\Service`. Or CLI:
```
schtasks /Query /TN "\RAGTools\Service" /V /FO LIST
```
`rag doctor` shows `Login startup  OK  task-scheduler · \RAGTools\Service`, or `WARN` with the problem if duplicate/legacy registrations exist.

### Unregister
```
rag service uninstall
```
Removes the service task (and any legacy registrations), and removes the `\RAGTools` folder once it is empty. Does not stop a running service — use [Start and Stop](Operational-SOPs-Service-Start-and-Stop-Service) for that.

> **The packaged service re-registers itself.** On every start, an installed service that finds no current registration registers one. So after `rag service uninstall`, the task comes back the next time the service starts. There is currently no setting that disables this.

## Validation / expected result
- Task visible at `\RAGTools\Service` in Task Scheduler.
- On next login, the service starts after the configured delay.
- `rag service status` shows running within roughly a minute of login.

## Failure modes
| Symptom | Likely cause | Fix |
|---|---|---|
| `install` fails | `schtasks /create` rejected the task definition | Check `{data_dir}/logs/service.log` for "Autostart registration failed"; re-run. Admin rights are not required. |
| Task exists but service does not start on login | The task names an absolute executable path from when it was registered (e.g. the program moved or was reinstalled elsewhere); or a long delay | Re-run `rag service install`; adjust `--delay`. |
| Service starts but port already in use | Port conflict from other apps | [Port Conflict Resolution](Operational-SOPs-Service-Port-Conflict-Resolution). |
| Task not visible in Task Scheduler | Filter/view, or wrong folder | Check the `\RAGTools\` folder in the Task Scheduler tree. |
| `rag doctor` shows `Login startup WARN` | More than one registration (e.g. a leftover v2 task or `.vbs`) | `rag service install` removes the legacy ones. |

## Recovery / rollback
- `rag service uninstall` removes the task.
- Manual removal: `schtasks /Delete /TN "\RAGTools\Service" /F`.

## Related code paths
- `src/ragtools/service/startup.py` — product-level registration spec (command, delay, profile).
- `src/ragtools/platform/windows.py` — task XML, legacy sweep, `\RAGTools\Service` / `\RAGTools\Tray`.
- `src/ragtools/service/run.py` — self-registration on packaged start.

## Related commands
- `rag service install [--delay N] / uninstall / status`, `rag tray install / uninstall`, `rag doctor`.

## Change log
- 2026-04-18 — Initial draft.
