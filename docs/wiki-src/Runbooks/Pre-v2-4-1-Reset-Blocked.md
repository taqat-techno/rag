# Runbook: Pre-v2.4.1 Reset Blocked

| | |
|---|---|
| **Owner** | TBD |
| **Last validated against version** | 3.5.3 |
| **Last reviewed** | 2026-12-07 |
| **Related failure codes** | F-001 in the rag-plugin's `references/known-failures.md` — see also [Known Failure Codes](Reference-Known-Failure-Codes) |
| **Status** | Draft |

Where the gate lives: the `rag` CLI has **no `reset` command**. The version gate is in the **rag-plugin** `/reset` command (Claude Code; levels `--soft`, `--data`, `--nuclear`), which runs `rag version` and refuses on anything older than 2.4.1. The plugin never runs destructive commands itself — it gates, then shows the commands for you to run.

## Symptom

- `/reset` (or `/reset --data` / `/reset --nuclear`) stops with `BLOCKED: pre-v2.4.1 detected (you are on v<installed>)`.
- `/reset` refuses because `rag version` output could not be parsed (it never assumes a version).

## Quick check

```
rag version
```
If the reported version is **< 2.4.1**, the gate is engaged — this is by design.

## Root causes

1. **Install is pre-v2.4.1.** v2.4.1 was a hotfix for config path resolution in packaged mode: after a restart the launcher VBScript inherited `C:\Windows\System32` as its working directory, so config was read from and written to the wrong place (fix: `get_config_write_path()` always uses `%LOCALAPPDATA%\RAGTools\config.toml` in packaged mode — `CHANGELOG.md` § 2.4.1, `src/ragtools/config.py` `get_config_write_path`). On such a version the post-reset startup may not see your config and may treat configured projects as orphaned, so a reset can lose more than intended. It was **not** a collection or state-DB schema change.
2. **`rag version` unparseable.** Broken install or a `rag` on PATH that is not ragtools; the plugin refuses rather than guess.

## Fix procedure

### Preferred path — upgrade cleanly

1. Back up the data directory:
   - Windows: `robocopy %LOCALAPPDATA%\RAGTools %USERPROFILE%\rag-backup /E`
   - macOS: `cp -R ~/Library/Application\ Support/RAGTools ~/rag-backup/`
   - Dev: `cp -R ./data ./data.bak/`
2. Download and install the current release via [Fresh Install (Packaged)](Operational-SOPs-Installation-Fresh-Install-Packaged).
3. Start the service. On first start the config is migrated to the current schema (v3) by `bootstrap.ensure_config_current()`, with a backup. A pre-v3 config has no `storage_backend` / `collection_strategy` keys, so migration adopts the recommended `managed` engine (or `embedded` when no engine binary is present) and the `per_project` layout, and a one-time full re-index runs; `/health` reports `status: migrating` until it finishes. Preview with `rag upgrade --dry-run`.
4. If the start succeeds and search looks right: you are done.
5. If the start fails or search looks wrong: escalate to [Nuclear Reset](Operational-SOPs-Repair-Nuclear-Reset) (re-index from source; data backup remains).

### Alternate path — manual clean-slate

If upgrading is not yet an option and reset is blocked:
1. Stop the service.
2. Back up the data directory (as above).
3. Manually delete the data directory.
4. Start the service — fresh state.
5. Re-index projects.

### What changed at v2.4.1

The v2.4.1 change was the packaged-mode config path fix described under Root causes (`CHANGELOG.md` § 2.4.1). [Q-7](Development-SOPs-Documentation-Open-Questions) assumed a collection/state schema change; the changelog records none for 2.4.1. The [Pre-v2.4.1 to Current](Change-History-Migration-Guides-Pre-v2-4-1-to-Current) guide covers the same two paths as this page.

## Verification

- `rag version` reports the new version, and `/reset` no longer blocks.
- `rag doctor` shows no ERROR / MISSING / NOT FOUND rows (it always exits 0, so read the table).
- Searches return plausible results; `rag status` shows plausible chunk counts.

## Escalation

If the gate is hit on a v2.4.1+ install (i.e. the gate is misfiring), capture:
- Full `rag version` output (the plugin parses it; a non-semver line triggers the refusal).
- `rag doctor`.
- The rag-plugin version and the exact gate message.

## Related
- Architecture: [Reset Escalation](Architecture-Reset-Escalation).
- SOP: [Repair Broken Installation](Operational-SOPs-Repair-Repair-Broken-Installation).
- Change History: [Pre-v2.4.1 to Current migration guide](Change-History-Migration-Guides-Pre-v2-4-1-to-Current).
- Open Questions: [Q-7](Development-SOPs-Documentation-Open-Questions).
