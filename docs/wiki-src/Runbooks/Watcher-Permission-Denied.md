# Runbook: Watcher Permission Denied

| | |
|---|---|
| **Owner** | TBD |
| **Last validated against version** | 3.5.3 |
| **Last reviewed** | 2026-12-07 |
| **Related failure codes** | TBD — see [Known Failure Codes](Reference-Known-Failure-Codes) |
| **Status** | Draft |

## Symptom

- `service.log` shows `Watcher crashed (attempt n/5), restarting in Ns: ... permission denied / access denied`, or `Project '<id>' path unavailable: <path>`.
- Files in a specific subdirectory are never indexed, even though they exist and match the project's indexing mode (`docs` / `code` / `general`).
- After repeated failures the watcher stops: `Watcher giving up after N failures`, a `watcher_gave_up.json` marker in `{data_dir}/logs/`, and a desktop toast. The service itself keeps running (see [Watcher Flow § Unavailable paths](Architecture-Watcher-Flow)).

## Quick check

Ignore rules: `rag ignore test <path> --project <id>` checks the path against the same rules the scanner applies to that project (global + project patterns, `.ragignore` files, secret files). Without `--project` it checks global rules only. In 3.5.3 the command exits with a `TypeError`; there, use the MCP tool `preview_ignore_effect(project, pattern)`, `get_project_ignore_rules(project)`, or `POST /api/projects/{id}/ignore/preview`. If the path is ignored by rules, that explains the missing index. Otherwise, a real permission issue.

```
rag projects
```
Shows files / chunks per project; a zero count on a project that has files is a symptom. (`rag status` shows totals only.)

```
curl http://127.0.0.1:<port>/api/watcher/status
```
Shows `running`, the watched `paths`, `last_error`, `last_error_at` and `consecutive_failures`.

## Diagnostic commands

| Command | What it tells you |
|---|---|
| `preview_ignore_effect` (MCP) / `POST /api/projects/{id}/ignore/preview` | Whether ignore rules are filtering the file |
| `icacls <path>` (Windows) / `ls -l <path>` (Unix) | Filesystem ACL on the target |
| `type {data_dir}\logs\service.log` tail | Exact watcher error messages |
| `GET /api/watcher/status` | Watcher state, last error, failure count |
| `rag projects` | Per-project file / chunk counts — spot the outlier |

## Root causes

1. **Restrictive ACL on a subdirectory.** Admin-owned folder, OneDrive offline placeholder, system-protected path.
2. **Network share lost auth.** Credential expired mid-session; `watchfiles` cannot poll.
3. **File in use by another process.** Antivirus or indexer holding a handle; transient.
4. **Path inside a standard skip dir that was **not** actually skipped.** `.git/`, `node_modules/`, `.venv/` — usually filtered by the built-in ignore defaults (`BUILTIN_PATTERNS` in `src/ragtools/ignore.py`, the successor to the old `SKIP_DIRS`); occasional cases slip through nested layouts.
5. **Symlink loop or unreadable symlink target** inside a watched project.

## Fix procedure

### If cause = restrictive ACL
1. Fix the ACL: grant read/list to the user running the service.
   - Windows: `icacls <path> /grant "<user>":(RX)`
   - Unix: `chmod` / `chown` as appropriate.
2. Or, if the directory should not be indexed: add it to the project's `ignore_patterns` (in `[[projects]]`) or drop a `.ragignore` line in the parent directory.

### If cause = network share lost auth
1. Reconnect the share.
2. There is no fixed 60 s path retry. A watcher error restarts the whole watcher with exponential backoff (5, 10, 20, 40, 80 s); on the sixth failure it gives up (the counter is not reset by a successful restart). A path that is missing when the watcher starts is skipped and only re-checked on the next watcher start (crash restart, project edit, watcher stop + start, or service restart).
3. After reconnecting, restart the watcher: `POST /api/watcher/stop` then `rag watch` (which calls `POST /api/watcher/start`; on its own it is a no-op while a watcher thread is alive). Confirm with `GET /api/watcher/status`.
4. For persistent issues, either move content off the share or disable the project.

### If cause = file in use by another process
Usually transient. If persistent (AV quarantining `.md`): add the file to AV exclusions, or add the file pattern to `.ragignore`.

### If cause = standard skip dir not actually skipped
1. Capture the exact path from `service.log`.
2. Add the pattern explicitly in project `ignore_patterns` or global `[ignore].patterns` (see [Configuration Keys](Reference-Configuration-Keys)).
3. If this is a generic case that should be a built-in default, file an issue — `BUILTIN_PATTERNS` in `src/ragtools/ignore.py` should be updated.

### If cause = symlink loop
1. Inspect the target: `dir /AL` (Windows) or `ls -la` (Unix) inside the project path.
2. Remove the bad symlink, or add its pattern to `.ragignore`.

## Verification

- `service.log` no longer logs permission-denied lines for the fixed path.
- `rag projects` shows the expected file / chunk count for the project after the next index cycle.
- Watcher picks up a subsequent edit (touch an indexable file; watch the activity log). `GET /api/watcher/status` shows `consecutive_failures: 0`.

## Escalation

Capture:
- Last 50 lines of `service.log`, and `watcher_gave_up.json` if present.
- `rag projects` output and `GET /api/watcher/status`.
- ACL / ownership of the problem path.
- Project config entry for that project (from `/api/projects/configured`).

## Related
- Architecture: [Watcher Flow](Architecture-Watcher-Flow).
- Reference: [Configuration Keys § Ignore rules](Reference-Configuration-Keys#ignore-rules).
- SOP: [Add a Project](Operational-SOPs-Projects-Add-a-Project) (ignore patterns).
