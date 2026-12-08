# Project Model

| | |
|---|---|
| **Owner** | TBD (proposed: eng lead) |
| **Last validated against version** | 3.5.3 |
| **Last reviewed** | 2026-12-07 |

## The rule

**Projects are configured explicitly. Every chunk belongs to exactly one project. Searches are always scoped to projects.** How projects are separated in storage depends on the collection layout: one shared collection with a payload filter (default), or one collection per project.

## How projects are defined

Each project is a `[[projects]]` entry in the TOML config, added through the admin panel, `rag project add`, or the MCP `add_project` tool:

```toml
[[projects]]
id = "docs-internal"            # the project_id
name = "Internal docs"          # display name (defaults to id)
path = "C:\\work\\docs-internal" # absolute path to the project folder
enabled = true
mode = "docs"                   # docs | code | general
ignore_patterns = []            # per-project ignore patterns
dependencies = []               # shared-dependency catalog ids
```

- `mode` decides what is indexed: `docs` (documentation only, default), `code` (source + config only), `general` (both). Secret-bearing files are never indexed.
- Everything under `path` belongs to the project, except files a more deeply nested project claims: if project A is `C:/docs` and project B is `C:/docs/sub`, files in `sub/` belong only to B.
- Disabled projects are not scanned or watched.

**Legacy (v1).** Before explicit projects, each immediate subdirectory of `RAG_CONTENT_ROOT` (default `.`) became a project, skipping names starting with `.` or `_`. That discovery (`scanner.discover_projects`) survives only on the offline `rag rebuild` path; the service indexes `[[projects]]`.

## How isolation works

Every chunk is upserted as a Qdrant point whose payload carries, among other fields:

- `project_id` — the project this chunk belongs to.
- `file_path` — `<project_id>/<path relative to the project root>`, e.g. `docs-internal/guides/setup.md`.
- `headings` — heading hierarchy for the chunk.
- `text` — the raw (redacted) chunk text.
- `chunk_index` — position within the file.

Where the point is stored depends on `collection_strategy`:

- **`shared`** (default) — all projects in one collection, `markdown_kb`. A search adds a `project_id` payload filter for the requested project(s).
- **`per_project`** — each project in its own collection named from an immutable project UUID (`proj_<uuid>`), so it survives renames and path moves. A scoped search reads only that project's collection plus the shared-dependency corpora (`fw_*`) it links; other projects' vectors are never queried.

`CollectionRouter` is the one place that decides which collection(s) a call reads or writes.

## How scope works

Search is fail-closed — an unscoped search does not silently search everything:

- `GET /api/search` and `rag search` via the service — no `project`/`projects` → `422 SCOPE_UNRESOLVED`. `rag search "query" -p docs-internal` filters to `docs-internal`.
- `search_knowledge_base(query=..., project="docs-internal")` via MCP — same. With no project, an owner session resolves an implicit scope from the session folder (`CLAUDE_PROJECT_DIR`, else its working directory) when it identifies exactly one configured project; otherwise it refuses with `SCOPE_UNRESOLVED` and lists candidates.
- A restricted client profile can only search its allowed projects; with no project given it is narrowed to those.
- Exception: the offline `rag search` path (service down, embedded store) searches all projects when `-p` is omitted.

## Why a shared collection by default?

Locked in [Architecture Decisions](Standards-and-Governance-Architecture-Decisions):

- A single collection keeps multi-project search simple — no query fan-out.
- Payload filtering on `project_id` is cheap at the embedded engine's scale.
- Qdrant's per-collection overhead (schema, WAL, segments) multiplies with project count; one collection avoids that.

`per_project` trades that for isolation as a storage boundary rather than a filter, and for per-project rebuilds. Switching layout (`rag storage strategy`) requires a full re-index, so existing installs are never switched automatically.

## Related

- [Architecture Decisions](Standards-and-Governance-Architecture-Decisions).
- [Configuration Keys](Reference-Configuration-Keys) — `RAG_CONTENT_ROOT`, `collection_strategy`.
- [Add a Project](Operational-SOPs-Projects-Add-a-Project).

## Code paths

- `src/ragtools/config.py` — `ProjectConfig`, `mode_indexes`.
- `src/ragtools/indexing/scanner.py` — `scan_configured_projects` (nested-path ownership), `get_project_relative_path`, legacy `discover_projects`.
- `src/ragtools/collection_router.py` — layout routing.
- `src/ragtools/retrieval/searcher.py` — `project_id` payload filter.
- `src/ragtools/retrieval/scope.py` — `resolve_scope`, `resolve_from_cwd`.
- `src/ragtools/indexing/indexer.py` — `chunks_to_points` payload construction.
