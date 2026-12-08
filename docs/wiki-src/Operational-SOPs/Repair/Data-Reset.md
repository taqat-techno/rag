# SOP: Data Reset

| | |
|---|---|
| **Owner** | TBD |
| **Last validated against version** | 3.5.3 |
| **Last reviewed** | 2026-12-07 |
| **Status** | Draft |

## Purpose
Delete the data directory and let the service rebuild everything from the configured projects. There is no `rag reset --data` command: this is a manual delete (the rag Claude Code plugin's `/rag:reset --data` walks you through it and shows the command, but does not run it).

## Scope
Second escalation level. Destroys everything under the data directory but preserves the config file (`config.toml` / `ragtools.toml`), which lives one level up.

The data directory is `%LOCALAPPDATA%\RAGTools\data\` (packaged, Windows; `~/Library/Application Support/RAGTools/data/` on macOS, `$XDG_DATA_HOME/RAGTools/data/` or `~/.local/share/RAGTools/data/` on Linux), `./data/` in a source checkout, or `RAG_DATA_DIR` if set. `rag doctor`'s Logs row shows `<data dir>\logs\service.log` (its "Data directory" row is actually the embedded store, `<data dir>\qdrant`); the MCP `get_paths` tool prints `data_dir` directly.

What it holds, and therefore what is lost:
- the index: embedded store `qdrant/`, managed engine store `qdrant-server/`, `index_state.db`, `registry.db`, `frameworks.db`, `pending_changes.db`;
- **MCP client profiles** (`profiles.db`) — they must be re-created (`rag client add`);
- search telemetry and activity history (`runtime.db`);
- state-DB backups (`backups/`), logs (`logs/`), the managed engine's manifest and credentials (`qdrant-owner.json`, `engine-identity.json`).

## Trigger
- Soft reset did not fix the problem.
- Qdrant segments or SQLite state appear corrupt.
- Stale Qdrant lock persists after clean shutdown.

## Preconditions
- [ ] Service stopped (`rag service stop`) — this also stops the managed `qdrant.exe` it owns.
- [ ] Willing to lose everything listed above.
- [ ] Optional: copy `profiles.db` and `backups/` elsewhere first if you want to keep them.

## Inputs
None.

## Steps

1. **Stop the service:**
   ```
   rag service stop
   rag service status        # expect exit 1, "not running"
   ```

2. **Delete the data directory:**
   - Windows (PowerShell): `Remove-Item "$env:LOCALAPPDATA\RAGTools\data" -Recurse -Force`
   - macOS / Linux / dev: `rm -rf <data dir>`

3. **Start the service:**
   ```
   rag service start
   ```
   The service recreates the directory, the collections and the registry, and its startup sync indexes every enabled project from scratch.

## Validation / expected result
- Data directory exists again.
- `rag doctor` reports OK once the initial re-index completes.
- Config file is unchanged.

## Failure modes
| Symptom | Likely cause | Fix |
|---|---|---|
| Delete fails "file in use" | Service, supervisor, tray or `qdrant.exe` still running | `rag service stop`, wait, retry. Do not kill `qdrant.exe` by name if another installation may own one. |
| Re-index hangs after reset | Path issue, permission, encoder crash | Check `<data dir>/logs/service.log`; retry; consider [Nuclear Reset](Operational-SOPs-Repair-Nuclear-Reset). |
| Data dir on network share did not delete cleanly | Partial delete on flaky FS | Manually remove remaining files; retry. |
| MCP clients now refused | Client profiles were in `profiles.db` | Re-create them with `rag client add`. |

## Recovery / rollback
No rollback. Escalate to [Nuclear Reset](Operational-SOPs-Repair-Nuclear-Reset) if symptoms persist.

## Related code paths
- `src/ragtools/config.py:_resolve_data_dir` — data directory resolution.
- `src/ragtools/service/run.py` — startup sync (`run_incremental_index`).

## Related commands
- `rag service stop / start`; `rag client add`; `/rag:reset --data` (plugin).

## Change log
- 2026-04-18 — Initial draft.
