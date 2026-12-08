# Glossary

| | |
|---|---|
| **Owner** | TBD (proposed: docs lead) |
| **Last validated against version** | 3.5.3 |
| **Last reviewed** | 2026-12-07 |
| **Status** | Draft |

One-page domain vocabulary. Every term used elsewhere in this wiki should be defined here. If you find a term used in another page that isn't in this glossary, open a PR to add it.

## Terms

- **`.ragignore`** — Per-directory ignore file (gitignore syntax, including `!` negation). One of three ignore-rule layers. See [Architecture Decisions](Standards-and-Governance-Architecture-Decisions).

- **Admin panel** — The htmx + Jinja2 web UI served by the service at `127.0.0.1:21420` (installed) or `127.0.0.1:21421` (dev). No npm, no React.

- **`all-MiniLM-L6-v2`** — The embedding model. 384-dimensional, cosine-distance, normalized. Changing the model requires rebuilding the entire index.

- **Barometer mode** — *BLOCKED: definition required.* Not defined in code or docs (no occurrence in `src/` or `docs/` as of 3.5.3). Tracked as Q-1 on the [Open Questions](Development-SOPs-Documentation-Open-Questions) page.

- **Chunk** — A span of text within an indexed file. Markdown is split at heading boundaries (`##`, `###`, `####`) with paragraph and sentence fallback; source code and config files have their own structure-aware chunkers. Target 400 tokens, 100-token overlap. Each chunk produces one embedding and one Qdrant point.

- **Chunk UUID** — Deterministic chunk ID computed from `sha256(project_id::file_path::chunk_index)` formatted as a UUID string. Re-indexing the same file produces the same IDs (idempotent upsert).

- **Client profile** — A named MCP client's allowed tools and projects. With no profile configured the caller is the owner (all tools, all projects). Managed with `rag client`.

- **Collection** — A Qdrant collection. Under the `shared` layout, one collection `markdown_kb` holds all projects, isolated by payload filter. Under `per_project`, each project has its own `proj_<uuid>` collection, and each shared-dependency build has an `fw_<slug>_<digest>` corpus.

- **Collection strategy** — `collection_strategy`: `shared` (default) or `per_project`. Which collection a call touches is decided by `CollectionRouter`. Switching requires a full re-index.

- **Confidence band** — Bucket assignment for a retrieval result: **HIGH** (score ≥ 0.7), **MODERATE** (0.5-0.7), **LOW** (< 0.5, but ≥ threshold). See [Confidence Model](Core-Concepts-Confidence-Model).

- **Content root** — Legacy (v1) setting `RAG_CONTENT_ROOT` (default `.`): the directory whose immediate subdirectories were treated as projects. Current installs list projects explicitly under `[[projects]]`; the content root is still used by the offline `rag rebuild` path.

- **Data directory** — Where Qdrant files, SQLite state, and logs live (`Settings.data_dir`). Dev: `./data/`. Installed: `%LOCALAPPDATA%\RAGTools\data\` on Windows (platform equivalent elsewhere). `RAG_DATA_DIR` overrides it in every mode.

- **Dual-mode CLI** — Service-aware CLI commands probe `127.0.0.1:<service_port>/health` (21420 installed / 21421 dev); if the service is up they forward over HTTP, otherwise some fall back to the embedded store directly and some (`rag index`, `rag watch`) require the service. See [CLI Dual-Mode](Architecture-CLI-Dual-Mode).

- **Encoder** — The SentenceTransformer instance wrapping `all-MiniLM-L6-v2`. In the service it is held by `QdrantOwner` for the process lifetime and used under the owner's `threading.RLock`.

- **Full index** — `rag index --full` (via the service): re-indexes every file of the configured projects regardless of hash, and removes vectors of files no longer on disk. It does not drop collections; `rag rebuild` does. Compare with incremental.

- **Heading-enriched text** — Chunk text with a context header prepended *only* at embedding time — for Markdown the heading hierarchy (e.g. `Architecture > Backend\n\n...`). The stored payload contains the raw text.

- **Incremental index** — Default mode. Skips files whose SHA-256 matches the state DB; re-indexes changed files and removes deleted ones.

- **Installed mode vs dev mode** — Installed: packaged build (Windows installer to `{autopf}\RAGTools`), config and data under `%LOCALAPPDATA%\RAGTools\`, detected via `sys.frozen`, service port 21420. Dev: source checkout, data in `./data/`, service port 21421.

- **Managed engine** — `storage_backend = "managed"`: the service starts and supervises a pinned native `qdrant.exe` (1.15.5) on 127.0.0.1 ports 21500/21501, with storage under `<data_dir>/qdrant-server`. If it cannot start or prove ownership, the service falls back to embedded and says why on `/health`.

- **MCP (Model Context Protocol)** — The protocol that exposes tools to Claude CLI. Reg's MCP server always registers six core tools (`search_knowledge_base`, `search_project_context`, `find_definition`, `secret_audit`, `list_projects`, `index_status`); optional diagnostic, inspection and write tools are registered only when enabled in the admin panel's MCP Tool Access settings.

- **MCP proxy / direct / service-down mode** — The MCP server starts in `pending` and decides on the first tool call by probing the service. Reachable: proxy mode (thin HTTP client). Not reachable with the embedded backend: direct mode (loads the encoder, opens the store per call). Not reachable with managed/external storage: service-down (nothing loaded, re-probed on later calls). Proxy and direct are final for the session.

- **Payload filter** — Qdrant query filter on the `project_id` payload field. How project isolation is enforced within the `shared` collection. (No payload index is created for it.)

- **Project / `project_id`** — A configured `[[projects]]` entry: `id`, `name`, absolute `path`, `enabled`, `mode`, `ignore_patterns`, `dependencies`. Its `id` is the `project_id`. See [Project Model](Core-Concepts-Project-Model).

- **Project mode** — What a project indexes: `docs` (documentation only, default), `code` (source + config only), `general` (both). Secret-bearing files are never indexed in any mode.

- **QdrantOwner** — Singleton in the service that wraps the Qdrant client and encoder, serialized by `threading.RLock`. The only object allowed to touch Qdrant while the service is running.

- **Reset escalation** — Three levels of repair offered by the rag plugin's `/rag:reset` command: **soft** (rebuild through the service), **data** (delete the data dir), **nuclear** (delete everything including config). See [Reset Escalation](Architecture-Reset-Escalation).

- **Score threshold** — Minimum cosine similarity to include a result. Controlled by `RAG_SCORE_THRESHOLD` (default `0.3`). Below threshold = excluded entirely.

- **Service** — The long-running FastAPI + Uvicorn process on `127.0.0.1:21420` (installed default) or `127.0.0.1:21421` (dev default), normally run under a supervisor that respawns it on crash. Sole owner of the vector store. See [Service Lifecycle](Architecture-Service-Lifecycle).

- **Shared dependency** — A vendored framework folder declared once in the `[[dependencies]]` catalog and linked by id from projects. Indexed once into a shared `fw_*` corpus and excluded from each linking project's own scan. Requires `collection_strategy = "per_project"`.

- **Single-process invariant** — Only one process at a time may own the vector store. The service is that process when running. See [Single-Process Invariant](Core-Concepts-Single-Process-Invariant).

- **State DB** — `index_state.db` (SQLite, in the data directory). Tracks per-file SHA-256, owning project and chunk count so incremental indexing can skip unchanged files.

- **Startup task** — The OS login registration that launches the service: a Task Scheduler task on Windows (systemd user unit / launchd agent elsewhere). A packaged build self-registers on first boot; `rag service install` registers explicitly.

- **Storage backend** — `storage_backend`: `embedded` (default, in-process store at `data/qdrant`), `managed` (see Managed engine) or `external` (a Qdrant server at `storage_url`).

- **Watcher** — Daemon thread in the service using the `watchfiles` library. Monitors enabled projects for changes to files their mode indexes, batches events over a 3 s debounce, and runs an incremental index per affected project.
