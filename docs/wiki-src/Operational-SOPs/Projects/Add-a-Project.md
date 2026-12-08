# SOP: Add a Project

| | |
|---|---|
| **Owner** | TBD |
| **Last validated against version** | 3.5.3 |
| **Last reviewed** | 2026-12-07 |
| **Status** | Draft |

## Purpose
Register a directory as a project so Reg indexes, watches, and searches it. What gets indexed depends on the project's **mode**: `docs` (default — Markdown / README / text only), `code` (source + config files only) or `general` (both). Secret-bearing files are never indexed.

## Scope
Adding a project via admin panel, CLI, or TOML edit. Project-level ignore rules covered in `ignore_patterns` of `ProjectConfig` (see [Configuration Keys](Reference-Configuration-Keys)). A project that vendors a framework (e.g. an Odoo core) should link it as a shared dependency instead of indexing it as its own code — see the admin panel's **Shared dependencies** page (`/dependencies`).

## Trigger
- First-time project onboarding.
- Adding an additional repo or notes tree to an existing Reg install.

## Preconditions
- [ ] Path to the target directory (resolved to absolute). It must exist and must not already be another project's folder.
- [ ] Directory contains files the chosen mode indexes (e.g. `.md` for `docs`).
- [ ] Service running (recommended) so the watcher picks up the new project immediately and the initial index runs.

## Inputs
- `id` — short unique identifier (used in storage keys and search scope). Lowercase letters, digits, `-` and `_`, starting with a letter or digit. Auto-generated from the name if omitted on the CLI.
- `path` — directory path.
- `name` — display name (required on the CLI).
- Optional: `mode` (`docs` default / `code` / `general`), `enabled` (default true), `ignore_patterns`, `dependencies` (shared-dependency ids).

## Steps

### Option A — admin panel (recommended)
1. Open `http://127.0.0.1:<port>` (port per [Installed App vs Standalone](Operational-SOPs-Runtime-Installed-App-vs-Standalone-Behavior)).
2. Go to **Projects**.
3. Click **Add project**; fill in the fields. Save.
4. The watcher restarts; the initial index runs in the background.

### Option B — CLI (dual-mode)
```
rag project add --name "My notes" --path /abs/path/to/notes [--id my-notes] [--mode docs|code|general]
```
If the service is running, the command forwards via HTTP (and the service schedules the initial index); otherwise it writes the TOML directly and nothing is indexed until the service starts. For many folders at once: `rag project add-from-glob "D:/Work/*/docs" [--dry-run]`.

### Option C — TOML (advanced / bulk)
Edit the config file:
```toml
[[projects]]
id = "my-notes"
name = "My notes"
path = "/abs/path/to/notes"
enabled = true
mode = "docs"
ignore_patterns = ["drafts/", "*.tmp"]
```
Restart the service to pick up the change.

### Option D — MCP
The `add_project` tool (enabled by default in the MCP tool-access settings) does the same through the service.

## Validation / expected result
- `rag project list` lists the new project (configured, with mode and counts); `rag projects` lists it once it has indexed content.
- `rag status` shows chunks indexed for `my-notes` after the initial index completes.
- `rag search "..." -p my-notes` returns results.
- Watcher picks up subsequent file changes in the path.

## Failure modes
| Symptom | Likely cause | Fix |
|---|---|---|
| Project added but zero chunks indexed | Mode does not match the content (e.g. `docs` on a code-only repo); or all files matched ignore rules | `rag project mode my-notes general`; check ignore rules with `rag ignore test <file> --project my-notes` / `rag ignore list --project my-notes` (3.5.4+; they raise a `TypeError` in 3.5.3) or the MCP tools `get_project_ignore_rules` / `preview_ignore_effect`; adjust ignore rules. |
| "path unavailable" warning in the activity log | Path on an offline network share or USB | Make the path reachable, or remove/disable the project. While the path is missing the watcher skips it, and an index run over all projects (including the one at service start) removes its indexed files — they are re-indexed when the path returns. |
| "already exists" / "already configured as project" | Another project uses the id or the same folder | Choose a unique id / folder. |
| TOML change not applied | Service was not restarted | Restart. |

## Recovery / rollback
- `rag project remove my-notes` (asks for confirmation). With the service running this also **deletes the project's indexed data**, and the prompt says so; offline it only removes the TOML entry, and the prompt says the data is not deleted. (Through 3.5.3 the prompt said "Indexed data will be kept" in both cases.)
- Or edit the TOML and restart.

## Related code paths
- `src/ragtools/config.py:ProjectConfig` — schema (`mode`, `dependencies`, `ignore_patterns`).
- `src/ragtools/identity.py:validate_project_id` — id rule.
- `src/ragtools/service/routes.py` — `POST /api/projects`, `DELETE /api/projects/{id}`.
- `src/ragtools/indexing/scanner.py:discover_projects` — v1 legacy auto-discovery.
- `src/ragtools/service/watcher_thread.py` — watcher restart on project change.

## Related commands
- `rag project add / add-from-glob / list / remove / enable / disable / mode`.
- `rag projects`.
- `/rag:projects` (rag Claude Code plugin).

## Change log
- 2026-04-18 — Initial draft.
