# SOP: Enable / Disable / Rebuild a Project

| | |
|---|---|
| **Owner** | TBD |
| **Last validated against version** | 3.5.3 |
| **Last reviewed** | 2026-12-07 |
| **Status** | Draft |

## Purpose
Toggle a project between active and inactive without removing it, or force a complete re-index of one project.

## Scope
Per-project operations. Global rebuild is [Soft Reset](Operational-SOPs-Repair-Soft-Reset).

## Trigger
- Temporarily suspend a noisy project (e.g. a heavy drafts area).
- Force a re-index after changing chunking or model settings.
- Clear stale points for a renamed or reorganized project.

## Preconditions
- [ ] Project exists (see [Add a Project](Operational-SOPs-Projects-Add-a-Project)).
- [ ] Service running (recommended).

## Inputs
- Project `id`.

## Steps

### Disable (stop watching + indexing)
```
rag project disable my-notes
```
- Sets `enabled = false` in the config; the watcher restarts without it and indexing skips it.
- It is no longer chosen as the implicit project scope for a session working inside its folder.
- The toggle itself deletes nothing, but the next index run over **all** projects — including the startup sync every time the service starts — treats a disabled project's files as gone and removes its vectors and state rows. Do not rely on a disabled project's content staying searchable.

### Enable (reverse of disable)
```
rag project enable my-notes
```
- Watcher re-subscribes.
- The next index run (or `rag index --project my-notes`) indexes whatever is not in the index — after the purge described above, that is the whole project.

### Rebuild (drop + re-embed just this project)
There is no `rag rebuild --project`; `rag rebuild` rebuilds **every** project. For one project:
- MCP tool `reindex_project` (needs a confirm token), or `POST /api/projects/my-notes/reindex` — drops the project's chunks and state rows (state DB backed up first), then runs a full index of that project. Other projects are untouched.
- CLI, without the drop: `rag index --full --project my-notes` re-indexes every file of the project and removes vectors for files no longer on disk (requires the service).

What is re-embedded follows the project's mode (`docs` / `code` / `general`), not only `.md` files.

## Validation / expected result
- After **disable**: `rag project list` shows it as Disabled.
- After **enable**: `rag project list` shows Enabled; watcher active again; new changes indexed.
- After **rebuild**: `rag project list` (or `project_status` via MCP) shows file/chunk counts matching the project tree for its mode.

## Failure modes
| Symptom | Likely cause | Fix |
|---|---|---|
| Disable has no effect on the running watcher | Service not running; only the TOML was updated | Start the service; it reads the config at start. |
| Rebuild refused (HTTP 409) | Another index run, a pending migration, or unreachable storage — destructive operations are checked before anything is deleted | Wait or fix the reported cause, then retry. |
| Rebuild fails mid-way | Encoder crash; storage became unreachable | Check service log; retry; escalate to [Soft Reset](Operational-SOPs-Repair-Soft-Reset) if repeated. |
| Rebuild leaves orphans | Project was renamed before rebuild | Keep `id` stable; or do a soft reset. |

## Recovery / rollback
- Re-run the inverse command.
- For a botched rebuild: re-run it, or soft reset the whole index. State-DB backups are in `{data_dir}/backups` (`rag backup list`).

## Related code paths
- `src/ragtools/service/routes.py` — `/api/projects/{id}/toggle`, `/api/projects/{id}/reindex`, `/api/index`, `/api/rebuild`.
- `src/ragtools/service/owner.py` — `reindex_project`, `_purge_missing`.
- `src/ragtools/indexing/scanner.py:scan_configured_projects` — skips disabled projects.
- `src/ragtools/config.py:ProjectConfig.enabled`.

## Related commands
- `rag project enable / disable / list`, `rag index --full --project <id>`, `rag rebuild` (all projects).
- `/rag:projects` (rag Claude Code plugin).

## Change log
- 2026-04-18 — Initial draft.
