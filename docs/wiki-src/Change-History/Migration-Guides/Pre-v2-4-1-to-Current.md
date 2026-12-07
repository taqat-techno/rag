# Migration Guide: Pre-v2.4.1 to Current

| | |
|---|---|
| **Owner** | TBD |
| **Last validated against version** | 3.5.3 |
| **Last reviewed** | 2026-12-07 |
| **Status** | Partial — schema delta details blocked on [Q-7](Development-SOPs-Documentation-Open-Questions) |

> **Partial.** Whether v2.4.1 changed any on-disk schema (Qdrant collection vs. SQLite state DB vs. config TOML) is not documented; the repo's `CHANGELOG.md` records 2.4.1 only as the packaged config-path hotfix. This guide covers the two paths that work today — clean upgrade and manual clean-slate. In-place migration will be added when Q-7 resolves.

## Who this applies to

Any install whose `rag version` reports a version **older than 2.4.1**, including installs that have been upgraded-in-place without a clean reset.

## Why you cannot just reset

The reset paths are the rag-plugin's `/rag:reset` command (`--soft`, `--data`, `--nuclear`); ragtools itself has no `rag reset` CLI command. `/rag:reset` parses `rag version` and refuses when the installed version is below 2.4.1, because the pre-v2.4.1 config-write-path bug can make a reset lose more data than intended. See [Pre-v2.4.1 Reset Blocked](Runbooks-Pre-v2-4-1-Reset-Blocked).

## Path A — clean upgrade (recommended)

1. **Back up the data directory** so nothing is lost irrecoverably:
   - Windows: `robocopy "%LOCALAPPDATA%\RAGTools" "%USERPROFILE%\rag-backup" /E`
   - macOS: `cp -R ~/Library/Application\ Support/RAGTools ~/rag-backup/`
   - Dev: `cp -R ./data ./data.bak/`

2. **Back up the config file** if you have custom settings:
   - Installed (Windows): `%LOCALAPPDATA%\RAGTools\config.toml`
   - Installed (macOS): `~/Library/Application Support/RAGTools/config.toml`
   - Dev: `./ragtools.toml`

3. **Install the current release** via [Fresh Install (Packaged)](Operational-SOPs-Installation-Fresh-Install-Packaged) or [Fresh Install (Dev)](Operational-SOPs-Installation-Fresh-Install-Dev).

4. **Start the service** and run `rag doctor`. Two outcomes:
   - **OK.** The old data directory was adopted cleanly. Done.
   - **Errors / inconsistent search.** Continue to step 5.

5. **Nuclear reset** via [Nuclear Reset](Operational-SOPs-Repair-Nuclear-Reset) to start with an empty state, then re-index from your original Markdown source.

6. **Restore config** if you backed it up in step 2: copy it back to the resolved config path and restart the service.

## Path B — manual clean-slate (if reset is blocked and you cannot upgrade yet)

1. **Stop the service:**
   ```
   rag service stop
   ```

2. **Back up the data directory** (as in Path A step 1).

3. **Delete the data directory manually.** Do not use `/rag:reset` — it is blocked by design on this version.
   - Windows: `rmdir /S /Q "%LOCALAPPDATA%\RAGTools\data"`
   - macOS: `rm -rf ~/Library/Application\ Support/RAGTools/data`
   - Dev: `rm -rf ./data`

4. **Start the service** — it recreates an empty data tree.

5. **Re-index** your projects:
   - Admin panel: add each project via **Projects → Add project**.
   - Or CLI: `rag project add --name <name> --path <abs-path> [--id <id>]` for each, then `rag index` once the service is running.

## What does not migrate automatically

There is no in-place migrator specific to pre-v2.4.1 data. When Q-7 resolves, a `migrate_pre_v241` function will be specified here. Until then, only the backup and re-index paths above work.

What *does* happen automatically on any upgrade to 3.x: the config file is migrated to schema `version = 3` on first start (service or CLI; `rag upgrade --dry-run` shows the change first). A config with no explicit `storage_backend` / `collection_strategy` adopts `per_project` and, when the bundled engine is present, `managed` (otherwise `embedded`) — which triggers a one-time full re-index. Explicit values are preserved (`src/ragtools/upgrade/migrate.py:migrate_config`).

## Verification after migration

- `rag version` shows the version you installed.
- `rag doctor` shows no `MISSING` / `ERROR` / `NOT FOUND` rows (it exits 0 either way; `rag doctor --json` reports `"ok"`).
- `rag projects` lists the expected projects.
- `rag status` shows plausible chunk counts per project (similar order of magnitude to pre-upgrade; exact counts will differ because chunking params may have changed).
- `rag search "a term you know is indexed"` returns plausible results.

## Troubleshooting

| Symptom | Cause | Fix |
|---|---|---|
| Reset still blocked after upgrade | `rag version` still reports a pre-v2.4.1 version — usually an old `rag` earlier on `PATH` | Fix `PATH` (or open a new terminal) so `rag version` reports the new version; otherwise follow Path B. |
| Config lost after nuclear reset | Step 6 skipped | Restore from backup. |
| Re-index takes much longer than expected | Full re-embed of everything — expected | Let it finish; monitor via `rag status`. |
| Search quality differs from pre-upgrade | Model or chunking changed between versions | Expected. Evaluate with `scripts/eval_retrieval.py` if regression suspected. |

## Related

- [Pre-v2.4.1 Reset Blocked](Runbooks-Pre-v2-4-1-Reset-Blocked) — the runbook that triggers this guide.
- [Reset Escalation](Architecture-Reset-Escalation) — the full repair model.
- [Release Checklist](Development-SOPs-Release-Release-Checklist) — what a release is expected to preserve vs. replace.
- [docs/RELEASE_LIFECYCLE.md](../../../docs/RELEASE_LIFECYCLE.md) (in-repo) — the lifecycle contract.
- [Q-7](Development-SOPs-Documentation-Open-Questions) — the outstanding schema-delta question.
