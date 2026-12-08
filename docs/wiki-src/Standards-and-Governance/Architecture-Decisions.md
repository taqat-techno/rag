# Standards & Governance: Architecture Decisions

| | |
|---|---|
| **Owner** | TBD (proposed: eng lead) |
| **Last validated against version** | 3.5.3 |
| **Last reviewed** | 2026-12-07 |
| **Source of truth** | `docs/decisions.md` |

`docs/decisions.md` holds thirty decisions. Decisions 1-15 were locked 2026-04-06 after a critical architecture review that identified the Qdrant single-process constraint as the central design driver; decisions 16-30 were appended later as further records.

**To read the full text of any decision, open `docs/decisions.md` — this page is an index.** Where the shipped code (3.5.3) has moved past a decision's text without a superseding record, the "Code today" note says so; the code is authoritative for current behaviour.

## Summary table

| # | Decision | Default | Wiki cross-references |
|---|---|---|---|
| 1 | Single-process model | Service owns Qdrant exclusively. Code today: strict for the `embedded` engine; with `managed` / `external` the store is a server and the service is its only ragtools client | [Single-Process Invariant](Core-Concepts-Single-Process-Invariant), [Service Lifecycle](Architecture-Service-Lifecycle) |
| 2 | Config format & location | TOML, env > `RAG_CONFIG_PATH` > `%LOCALAPPDATA%\RAGTools\config.toml` (packaged) > `./ragtools.toml` (dev) > defaults | [Configuration Resolution Flow](Architecture-Configuration-Resolution-Flow) |
| 3 | Ignore rules | `.ragignore` + `pathspec` + 3-layer precedence | [Watcher Flow](Architecture-Watcher-Flow), [Indexing Pipeline](Architecture-Indexing-Pipeline) |
| 4 | Service port | `127.0.0.1:21420` (installed) / `21421` (dev), no public binding | [Service Lifecycle](Architecture-Service-Lifecycle) |
| 5 | Localhost auth | None. Code today: still no authentication, but since 3.5.3 requests whose `Host` is not a loopback name (plus `allowed_hosts`), and mutating requests with a foreign `Origin`, are refused (`service/hostcheck.py`); optional per-client profiles (`RAG_CLIENT_PROFILE`) restrict MCP tools and scope | [HTTP API](Reference-HTTP-API) |
| 6 | Frontend | htmx + Jinja2, no JS build step | (admin panel — dedicated Architecture page not yet authored) |
| 7 | MCP proxy | Decision text: probe once at startup (2 s), mode locked for the session. Code today (since 3.5.2): no probe before the handshake; the first tool call probes `/health` (1 s) and picks proxy, direct (embedded only) or `service_down` (managed / external); `service_down` re-probes at most every 2 s; proxy stays proxy | [MCP Proxy Decision](Architecture-MCP-Proxy-Decision), [Reference: MCP Tools](Reference-MCP-Tools) |
| 8 | Service lifecycle on Windows | `CREATE_NO_WINDOW` + `DETACHED_PROCESS` + PID file + HTTP shutdown (now confirmed with the instance id from `/identity`); supervised by default | [Service Lifecycle](Architecture-Service-Lifecycle) |
| 9 | Logging | Rotating file handler (`SafeRotatingFileHandler`), 10 MB × 3 backups, `{data_dir}/logs/service.log`; one writer only — child stdout/stderr go to `service.stdout.log` | [File Layout](Reference-File-Layout), [Install Decision Tree](Architecture-Install-Decision-Tree) |
| 10 | Data directory | Dev `./data/`, installed `%LOCALAPPDATA%\RAGTools\` (Windows) or `~/Library/Application Support/RAGTools/` (macOS); stores live under its `data/` subdirectory | [Install Decision Tree](Architecture-Install-Decision-Tree), [File Layout](Reference-File-Layout) |
| 11 | Startup strategy | Task Scheduler (`rag service install`), not Startup Folder, not Windows Service | [Install Startup Task](Operational-SOPs-Service-Install-Startup-Task) |
| 12 | Encoder thread safety | `threading.RLock` in `QdrantOwner` serializes all encode + Qdrant ops | [Single-Process Invariant](Core-Concepts-Single-Process-Invariant), [Indexing Pipeline](Architecture-Indexing-Pipeline) |
| 13 | Dependencies | Decision text: `pathspec`, `tomli`/`tomli-w`, `fastapi`, `uvicorn`, `httpx`, `jinja2`. The current list (incl. `psutil`, `watchfiles`, `scikit-learn`, bounded `qdrant-client`) is in `pyproject.toml` | `pyproject.toml` |
| 14 | CLI dual-mode | Service-aware commands probe `/health` (1 s); forward on success, fall back on failure. Code today: `rag index` and `rag watch` have no fallback (service required); `rag rebuild` falls back only on the `embedded` engine | [CLI Dual-Mode](Architecture-CLI-Dual-Mode) |
| 15 | Watcher unavailable paths | Decision text: skip, warn, retry every 60 s; never crash. Code today: a missing path is skipped with a warning; there is no 60 s retry — a watcher error restarts the whole watcher with backoff (5-80 s) and it gives up after 6 failures (`watcher_gave_up.json`); the service never crashes | [Watcher Flow](Architecture-Watcher-Flow) |
| 16 | API contracts are additive | Stable `/health`, `/api/status`, `/api/projects`, `/api/watcher/status`, `/api/system-health` fields; `scale.level` closed set; `rag service status` exit codes 0/1/2 | [HTTP API](Reference-HTTP-API) |
| 17 | Watcher autostart ownership | Started by the service lifespan; user stop (desired-state) respected | [Watcher Flow](Architecture-Watcher-Flow) |
| 18 | Config migration seam | One call (`bootstrap.ensure_config_current()`), before any owner; writers only | [Configuration Resolution Flow](Architecture-Configuration-Resolution-Flow) |
| 19 | Managed-engine ownership | Proven by child liveness + API key (+ pid + image); manifest-gated; never inferred from a port | — |
| 20 | Destructive sweeps | Allow-list only; unattributed collections reported, never deleted | — |
| 21 | Selfcheck verdicts | Installation integrity vs runtime readiness; category exit codes | — |
| 22 | Engine lifecycle ownership | One owner for the engine's whole life; bounded restart | — |
| 23 | Child process stdio | Explicit sink or `DEVNULL`, never inheritance | — |
| 24 | Destructive preconditions | One shared guard (`service/destructive.py`) checked before any mutation; 409 not 500 | — |
| 25 | Client/server pin | `qdrant-client` bounded against the pinned engine; build gate | — |
| 26 | Startup teardown | Whatever ends startup stops what startup started (`try`/`finally`) | — |
| 27 | Bundled model offline | Load the model `local_files_only` first; network only on a classified cache miss | — |
| 28 | Status vs count | Reconcile records against the store; a count wins unless it could not be taken | — |
| 29 | Empty migration units | A unit is `done` only with points or a recorded `empty_reason` | — |
| 30 | Known conditions | Registered by exception type in `service/errors.py`; never an anonymous 500 | [HTTP API](Reference-HTTP-API) |

## Changing a decision

1. **Do not edit** `docs/decisions.md` after the locked date.
2. To change a decision, add a new decision record (ADR-16+) in `docs/decisions.md` that explicitly supersedes the earlier one.
3. Update this page's summary table and flip the superseded row's wiki cross-references to point at the new ADR.
4. Update any wiki pages that backref the old decision.

## When a new decision is warranted

Open an ADR when the change:
- Alters the single-process invariant.
- Changes the default service port or bind address.
- Introduces a new storage backend or swaps the embedding store.
- Alters the MCP proxy/direct contract (timeouts, retry counts, mode-switch rules).
- Adds network-exposed surfaces.
- Adds JS tooling or a build step to the admin panel.

Smaller refactors within an existing decision's scope do not require an ADR. Use the ADR format when a future reader would ask "why is it like this?" — the ADR answers that question.

## Related

- [Documentation Standards](Standards-and-Governance-Documentation-Standards) — how to maintain decision references in SOPs.
- [Review and Merge Standards](Standards-and-Governance-Review-and-Merge-Standards) — PR process for ADR changes.
