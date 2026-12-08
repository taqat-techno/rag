# Standards & Governance: Coding Standards

| | |
|---|---|
| **Owner** | TBD (proposed: eng lead) |
| **Last validated against version** | 3.5.3 |
| **Last reviewed** | 2026-12-07 |

Conventions for writing Python in this repo. Enforced by review, not by an automated linter (as of v3.5.3, `pyproject.toml` carries no `[tool.ruff]` / `[tool.black]` / `[tool.mypy]` config — adding these is a candidate future ADR).

## Language and runtime

- **Python:** `>=3.10` (per `pyproject.toml`). Target 3.12 for development (CI and release builds use 3.12); avoid language features newer than 3.10 unless guarded.
- **Stdlib TOML:** use `tomllib` (3.11+) with a `tomli` fallback for 3.10 — the pattern in `src/ragtools/config.py:_load_toml` (line 321).

## Type hints

- **Required** on public module-level functions, class `__init__`, and any function signature touched by multiple modules.
- **Optional** on private helpers and one-liners.
- Use modern syntax: `list[str]`, `dict[str, int]`, `str | None` (PEP 604) — consistent with existing code.
- Pydantic models are preferred for structured data (see `Settings`, `ProjectConfig`, route request/response models).

## Imports

Ordering (matches existing files):

1. Stdlib.
2. Third-party.
3. Local (`ragtools.*`).

Blank line between groups. Prefer explicit imports over `from x import *`. **Avoid eager imports of heavy dependencies** at module top level if only used in one code path — `import httpx` inside the function that calls it is the pattern used in `src/ragtools/cli.py` to keep CLI startup fast.

## Error handling

- **At system boundaries** (user input, HTTP routes, subprocess results): validate and return clear errors. `HTTPException(status_code=422, detail="...")` for API; `raise typer.Exit(1)` with `console.print` for CLI.
- **Internally**: trust framework guarantees. Don't wrap every call in try/except "just in case."
- **Never swallow exceptions silently**. If you catch, log and surface.
- Route handlers must not leak tracebacks to the client — catch and convert to `HTTPException`.

## Logging

Use `logging.getLogger("ragtools.<component>")`. Per ADR-9:

- `ragtools.service` for the FastAPI app and routes.
- `ragtools.indexing` for the pipeline.
- `ragtools.watcher` for watchfiles-related code.
- `ragtools.mcp` for the MCP server.
- `ragtools.config` for config resolution.
- Newer components follow the same scheme with their own name (e.g. `ragtools.supervisor`, `ragtools.jobs`, `ragtools.bootstrap`, `ragtools.registry`).

Format (set in the service, `src/ragtools/service/run.py`): `%(asctime)s %(levelname)-8s %(name)s %(message)s`. The service's `service.log` has exactly one writer (its own rotating handler); never hand a child process that file — child stdout/stderr go to `service.stdout.log` (`service/logfiles.py`). MCP logs go to stderr exclusively; stdout is reserved for MCP stdio transport.

## Comments

- **Default to no comments.** Well-named identifiers and types do the work.
- Write a comment only when the WHY is non-obvious — a hidden constraint, a workaround for a specific bug, behavior that would surprise a reader.
- **Do not** describe what the code does; do not reference the task or PR; do not leave "TODO" without an issue link.

## Public API surfaces to respect

- The config schema is versioned by `CONFIG_VERSION` (currently `3`), defined once in `src/ragtools/config.py`. Adding a field is free; renaming or removing requires migration planning. The current migrator is `src/ragtools/upgrade/migrate.py:migrate_config`, invoked only through `bootstrap.ensure_config_current()` (ADR-18); config writers preserve the version a file declares and never stamp their own.
- HTTP route paths (`/api/*`) are a user contract once shipped. Renaming is a breaking change. `/health` and the other ADR-16 endpoints may only gain keys.
- MCP tool names are a Claude CLI contract — the six core tools (`search_knowledge_base`, `search_project_context`, `find_definition`, `secret_audit`, `list_projects`, `index_status`) and every optional tool name.
- `QdrantOwner` method signatures: changing them ripples into every route handler.

## What not to do

- Do **not** re-instantiate `QdrantClient` inside route handlers — use `get_owner()` (per ADR-1, ADR-12).
- Do **not** hard-code or read `settings.collection_name` to pick a collection — ask `collection_router.CollectionRouter`; under `per_project` no collection carries that name.
- Do **not** add dependencies without updating `pyproject.toml` and considering the packaging impact — each new dependency grows the PyInstaller bundle.
- Do **not** introduce async anywhere without a concrete reason. Reg is a single-process synchronous service — async adds complexity without throughput gain at current scale.
- Do **not** write JS or add `package.json` — the admin panel is htmx + Jinja2 (ADR-6).
- Do **not** add `--no-verify`, `--no-gpg-sign`, or other commit bypasses.

## Reference code patterns

- **CLI dual-mode:** `src/ragtools/cli.py:search` (line 180) — full pattern with fallback.
- **CLI service-required:** `src/ragtools/cli.py:index` (line 109) — pattern with explicit error exit.
- **HTTP route:** `src/ragtools/service/routes.py:search` (line 522) — adapter over `QdrantOwner` (scope resolution and telemetry included).
- **Pydantic request model:** `IndexRequest` (line 134 of `routes.py`).
- **Validation helper:** `_validate_project_id` (line 1123 of `routes.py`) — returns `None` or error string.
- **Domain error → HTTP status:** register the exception type in `src/ragtools/service/errors.py` (ADR-30) rather than catching it per route.

## Related

- [Testing Standards](Standards-and-Governance-Testing-Standards).
- [Review and Merge Standards](Standards-and-Governance-Review-and-Merge-Standards).
- [Architecture Decisions](Standards-and-Governance-Architecture-Decisions).
