# SOP: Fresh Install (Packaged)

| | |
|---|---|
| **Owner** | TBD (proposed: ops lead) |
| **Last validated against version** | 3.5.3 |
| **Last reviewed** | 2026-12-07 |
| **Status** | Draft |

## Purpose
Install Reg on Windows using the supplied installer `.exe`. The installer bundles Python, all dependencies, the embedding model and the pinned Qdrant engine (`bin\qdrant.exe`, used by the `managed` storage backend) — no separate runtime required.

## Scope
Windows 11 only. Releases also ship `RAGTools-<version>-portable.zip` (Windows), `RAGTools-<version>-macOS-arm64.zip` and `RAGTools-<version>-linux-x86_64.tar.gz` bundles; those are not covered here (see [Fresh Install (Dev)](Operational-SOPs-Installation-Fresh-Install-Dev) for running from source). Does not cover upgrade-in-place (Phase 6 Release SOP) or nuclear cleanup (see [Nuclear Reset](Operational-SOPs-Repair-Nuclear-Reset)).

## Not sure which flow you want?

See the decision diagram on [Fresh Install (Dev)](Operational-SOPs-Installation-Fresh-Install-Dev#which-install-path-should-i-use).

## Trigger
- New Windows machine.
- End user wants Reg without touching Python.
- Provisioning a fresh service host.

## Preconditions
- [ ] Windows 11 target. Admin rights are **not** required: it is a per-user install to `%LOCALAPPDATA%\Programs\RAGTools\` by default (the installer offers an all-users install on request).
- [ ] No prior Reg installation, or prior installation has been cleanly uninstalled.
- [ ] No process holding port **21420** (service) or **21500/21501** (managed engine). See [Port Conflict Resolution](Operational-SOPs-Service-Port-Conflict-Resolution).
- [ ] Antivirus / SmartScreen policy permits unsigned installers (current builds are not code-signed — see the signing item in `docs/backlog-future-releases.md`).

## Inputs
- Installer: `RAGTools-Setup-<version>.exe` from the [GitHub Release page](https://github.com/taqat-techno/rag/releases).

## Steps

1. **Download** `RAGTools-Setup-<version>.exe` from the latest [GitHub Release](https://github.com/taqat-techno/rag/releases).

2. **Run the installer.** If Windows SmartScreen warns "unrecognized app":
   - Click **More info** → **Run anyway** (only if you trust the source).

3. **Accept installer defaults.** Inno Setup will:
   - Install binaries (`rag.exe`, the windowless `ragw.exe`, `bin\qdrant.exe`) to `%LOCALAPPDATA%\Programs\RAGTools\`.
   - Create the data/config directory at `%LOCALAPPDATA%\RAGTools\`.
   - Add the program directory to the **user** `PATH` (task "Add to PATH", checked by default).
   - "Start automatically on Windows login" (checked by default): register the `\RAGTools\Service` and `\RAGTools\Tray` scheduled tasks and launch the tray icon.
   - **Always** start the service (`ragw.exe service start --wait --timeout 180`) and wait until it answers.
   - "Start service and open admin panel" (checked by default): open `http://localhost:21420` in the browser.
   - Run `rag selfcheck` to verify the installation, and report a failure category if it does not pass.

4. **Open a fresh terminal.** A new shell is required for the updated `PATH` to take effect.

5. **Verify:**
   ```
   rag version
   rag selfcheck
   rag doctor
   ```

6. **If the service is not running** (e.g. after `rag service stop`):
   ```
   rag service start
   ```
   Then open `http://127.0.0.1:21420`.

7. **If you unticked auto-start and want it later:**
   ```
   rag service install
   ```
   Registers the `\RAGTools\Service` Task Scheduler entry. See [Install Startup Task](Operational-SOPs-Service-Install-Startup-Task). Note that the installed service registers this task itself on start when it is missing.

## Validation / expected result

- `rag version` prints the installed version.
- `rag selfcheck` passes (exit `0`).
- `rag doctor` shows no `ERROR` / `MISSING` / `NOT FOUND` rows; data dir under `%LOCALAPPDATA%\RAGTools\data\`.
- `%LOCALAPPDATA%\RAGTools\config.toml` exists — the first start writes a canonical v3 config with `storage_backend = "managed"` (the bundled engine was found) and `collection_strategy = "per_project"`. `rag storage show` reports what is actually in force.
- `curl http://127.0.0.1:21420/health` returns **200** with `"storage_backend": "managed"` and no `storage_degraded_reason`.
- Start menu contains "RAG Tools" (starts the service and opens the admin panel) and "Uninstall RAG Tools".

## Failure modes

| Symptom | Likely cause | Fix / Runbook |
|---|---|---|
| SmartScreen blocks installer | Unsigned binary | Click **More info** → **Run anyway** if trust is established. Signing is tracked in `docs/backlog-future-releases.md`. |
| `rag` not found after install | PATH not refreshed in current shell | Open a new terminal. |
| `rag service status` reports port 21420 occupied by a non-ragtools process | Another service on 21420 | [Port Conflict Resolution](Operational-SOPs-Service-Port-Conflict-Resolution). |
| Installer says the service did not start / selfcheck failed | Service could not come up within 180 s, or a process from a previous version still held files | Run `rag selfcheck` for the category and remedy; check the logs below. |
| Service will not start after install | Qdrant from a prior install still locked | [Qdrant Lock Contention](Runbooks-Qdrant-Lock-Contention). |
| `/health` shows `storage_backend: embedded` with a `storage_degraded_reason` | Managed engine unavailable or its port held by an engine this install cannot prove it owns | Read the reason; [Port Conflict Resolution](Operational-SOPs-Service-Port-Conflict-Resolution). |
| `rag service start` returns immediately but `/health` never goes 200 | Encoder still loading (5-10 s) or failed | Check `%LOCALAPPDATA%\RAGTools\data\logs\service.log` (and `service.stdout.log`, `qdrant.log` beside it). If load failed, see [Service Fails to Start](Runbooks-Service-Fails-to-Start). |

## Recovery / rollback

- Uninstall via **Settings → Apps → Installed apps → RAG Tools**, or the Start-menu "Uninstall RAG Tools".
- The uninstaller stops the service, removes the scheduled tasks and the program directory, then asks whether to also delete `%LOCALAPPDATA%\RAGTools\`. The default is **No** (data + config preserved). If you choose Yes, `config.toml` is first copied to `%LOCALAPPDATA%\RAGTools-config-backup-<timestamp>\`; if that copy fails, nothing is deleted.
- For a full wipe, follow [Nuclear Reset](Operational-SOPs-Repair-Nuclear-Reset).

## Related code paths
- `installer.iss` — Inno Setup script.
- `scripts/build.py` — PyInstaller + Inno Setup orchestration.
- `src/ragtools/service/startup.py`, `src/ragtools/platform/windows.py` — Task Scheduler registration.
- `src/ragtools/config.py:is_packaged` — installed-mode detection.
- `src/ragtools/upgrade/migrate.py:canonical_document` — the config a clean install receives.
- `src/ragtools/selfcheck.py` — installation verification.

## Related commands
- `rag version`, `rag selfcheck`, `rag doctor`, `rag storage show`, `rag service start / stop / install / uninstall`.

## Change log
- 2026-04-18 — Initial draft.
