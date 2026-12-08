# SOP: Nuclear Reset

| | |
|---|---|
| **Owner** | TBD |
| **Last validated against version** | 3.5.3 |
| **Last reviewed** | 2026-12-07 |
| **Status** | Draft |

## Purpose
Delete everything Reg owns — data, state, config, and logs. Equivalent to uninstall + reinstall for state purposes.

## Scope
Third and most destructive reset level. Config is destroyed and must be re-entered.

## Trigger
- Data and soft resets did not resolve the issue.
- Config file is corrupt or unreadable.
- Starting over for a clean-room reproduction.
- Preparing a stuck install for uninstall.

## Preconditions
- [ ] Service stopped.
- [ ] Config is either backed up or expendable.

## Inputs
None.

There is no `rag reset --nuclear` command: this is a manual delete. The rag Claude Code plugin's `/rag:reset --nuclear` gates it (typed `DELETE`, refuses before v2.4.1) and shows the command, but does not run it.

## Steps

1. **(Optional) Back up config.**
   - Windows: `copy %LOCALAPPDATA%\RAGTools\config.toml C:\path\to\backup`
   - macOS: `cp ~/Library/Application\ Support/RAGTools/config.toml ~/backup/`
   - Linux: `cp ~/.local/share/RAGTools/config.toml ~/backup/` (or under `$XDG_DATA_HOME`)
   - Dev: `cp ./ragtools.toml ./backup/`

2. **Stop the service** (this also stops the managed `qdrant.exe` it owns):
   ```
   rag service stop
   ```
   If you also want nothing to start at the next login: `rag service uninstall` and `rag tray uninstall`. (`rag service uninstall` records `[startup] enabled = false` in the config, which stops the service re-registering its login task. Step 3 deletes that config, so if you later start a packaged install again it self-registers on first boot; run `rag service uninstall` again then if you still want autostart off.)

3. **Delete the app directory:**
   - Windows: `%LOCALAPPDATA%\RAGTools\` — e.g. `Remove-Item "$env:LOCALAPPDATA\RAGTools" -Recurse -Force`
   - macOS: `~/Library/Application Support/RAGTools/`
   - Linux: `$XDG_DATA_HOME/RAGTools/` or `~/.local/share/RAGTools/`
   - Dev checkout: `./data/` **and** `./ragtools.toml` (and `RAG_DATA_DIR` if you set one)

   This removes config, index, client profiles, telemetry, backups and logs (see [Data Reset](Operational-SOPs-Repair-Data-Reset) for the data directory's contents).

4. **Re-establish config** (if backed up): copy it back to the resolved config path.

5. **Start and verify:**
   ```
   rag service start
   rag doctor
   ```

## Validation / expected result
- The app data directory is gone, then recreated on start.
- Without a restored config, the first start writes a fresh canonical v3 config with no projects (packaged: `storage_backend = "managed"`, `collection_strategy = "per_project"`). Projects must be re-added.
- Re-index grows from zero chunks.

## Failure modes
| Symptom | Likely cause | Fix |
|---|---|---|
| Binaries still in place | Binaries are not Reg-owned data — the installer owns them | Uninstall via **Settings → Apps → Installed apps → RAG Tools** to remove `%LOCALAPPDATA%\Programs\RAGTools\`. The uninstaller can also delete `%LOCALAPPDATA%\RAGTools\` for you (it copies `config.toml` to `%LOCALAPPDATA%\RAGTools-config-backup-<timestamp>\` first). |
| Running it twice | Idempotent; deleting an absent folder is safe | No action. |
| Partial delete due to permissions / file in use | A `rag.exe`, `ragw.exe` (tray) or `qdrant.exe` still holds files | Stop the service and tray; close any Reg process still using the tree; retry. |

## Recovery / rollback
Restore from config backup (or from a `RAGTools-config-backup-*` folder left by the uninstaller). No other rollback possible.

## Related code paths
- `src/ragtools/config.py:get_data_dir`, `_resolve_data_dir`, `_find_config_path` — locations.
- `src/ragtools/upgrade/migrate.py:canonical_document` — config written on a clean start.
- `installer.iss` — uninstaller data-deletion prompt and config backup.

## Related commands
- `rag service stop / start / uninstall`, `rag tray uninstall`, `rag doctor`; `/rag:reset --nuclear` (plugin).

## Change log
- 2026-04-18 — Initial draft.
